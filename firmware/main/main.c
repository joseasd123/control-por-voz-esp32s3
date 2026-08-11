// control_por_voz — firmware del XIAO ESP32-S3 Sense.
//
// Captura voz del mic PDM, la recorta con VAD y la manda al PC por USB-CDC. El
// mismo cable expone un teclado HID para los atajos. Ver docs/arquitectura.md.

#include <stdarg.h>
#include <stdio.h>
#include <string.h>

#include <stdlib.h>

#include "audio_capture.h"
#include "boton.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "led_estado.h"
#include "link_proto.h"
#include "sdkconfig.h"
#include "usb_link.h"
#include "vad.h"
#include "wake_word.h"

static const char *TAG = "main";
#define FW_VERSION "0.1.0"

// Kconfig bool: el símbolo no existe cuando está en `n`, así que no se puede
// usar directo dentro de un `if`.
#ifdef CONFIG_CPV_BOTON_MANTENER
static const bool s_boton_mantener = true;
#else
static const bool s_boton_mantener = false;
#endif

// Config en tiempo de ejecución: el PC la puede cambiar con LINK_CONFIG sin
// reflashear, útil para ajustar el VAD probando en la pieza real.
static volatile bool s_vad_auto = false;  // arrancar captura solo con la voz
static volatile bool s_wake_on = false;

static volatile bool s_respuesta_pc = false;

// --- Logs ------------------------------------------------------------------
// Los ESP_LOG no pueden salir crudos por el CDC: corromperían el stream binario.
// Van a la UART0 (pines D6/D7 del XIAO) y se duplican como tramas LINK_LOG.

static vprintf_like_t s_log_original = NULL;

static int log_vprintf(const char *fmt, va_list args) {
    static char buf[256];
    // Evita recursión infinita si algo del camino de envío loguea.
    static volatile bool dentro = false;

    va_list copia;
    va_copy(copia, args);
    int n = s_log_original ? s_log_original(fmt, args) : 0;

    if (!dentro && usb_link_conectado()) {
        dentro = true;
        int largo = vsnprintf(buf, sizeof(buf), fmt, copia);
        if (largo > 0) {
            if (largo > (int)sizeof(buf) - 1) largo = sizeof(buf) - 1;
            usb_link_enviar(LINK_LOG, buf, (uint16_t)largo);
        }
        dentro = false;
    }
    va_end(copia);
    return n;
}

// --- Tramas entrantes del PC ------------------------------------------------

static void on_frame_pc(uint8_t tipo, const uint8_t *payload, uint16_t largo) {
    switch (tipo) {
        case LINK_SET_ESTADO:
            if (largo >= 1) {
                led_estado_set((estado_t)payload[0]);
                s_respuesta_pc = true;
            }
            break;

        case LINK_HID_TECLAS:
            if (largo >= 7) {
                usb_link_hid_teclas(payload[0], &payload[1], 20);
            }
            break;

        case LINK_HID_MULTIMEDIA:
            if (largo >= 2) {
                usb_link_hid_multimedia((uint16_t)payload[0] | ((uint16_t)payload[1] << 8));
            }
            break;

        case LINK_PING:
            usb_link_enviar(LINK_PONG, NULL, 0);
            break;

        case LINK_CONFIG:
            if (largo >= 2) {
                s_vad_auto = payload[0] != 0;
                s_wake_on = payload[1] != 0;
            }
            break;

        case LINK_BOOTLOADER:
            usb_link_reiniciar_bootloader();
            break;

        default:
            break;
    }
}

// --- Captura ----------------------------------------------------------------

// Hangover progresivo: crece con la duración de la frase.
//
// Una frase corta que se calla, terminó. Una frase larga que se calla,
// probablemente esté pensando. Un valor fijo obliga a elegir entre comandos
// lentos o dictados cortados a la mitad; esto da las dos cosas.
static int hangover_actual(uint32_t ms) {
    const int base = CONFIG_CPV_HANGOVER_MS;
    const int tope = CONFIG_CPV_HANGOVER_MAX_MS;
    const uint32_t desde = CONFIG_CPV_HANGOVER_DESDE_MS;
    const uint32_t hasta = CONFIG_CPV_HANGOVER_HASTA_MS;

    if (ms <= desde || hasta <= desde) return base;
    if (ms >= hasta) return tope;
    return base + (int)(((int64_t)(ms - desde) * (tope - base)) / (int64_t)(hasta - desde));
}

static esp_err_t enviar_audio(const int16_t *muestras, size_t n) {
    // El payload máximo es de 1024 B; troceamos en bloques de 512 muestras.
    const size_t por_trama = LINK_PAYLOAD_MAX / 2;
    size_t enviadas = 0;
    while (enviadas < n) {
        size_t bloque = n - enviadas;
        if (bloque > por_trama) bloque = por_trama;
        esp_err_t err = usb_link_enviar(LINK_AUDIO_DATOS, &muestras[enviadas],
                                        (uint16_t)(bloque * 2));
        if (err != ESP_OK) return err;
        enviadas += bloque;
    }
    return ESP_OK;
}

static void enviar_inicio(origen_captura_t origen, uint16_t preroll_ms) {
    uint8_t p[7];
    uint32_t sr = AUDIO_SAMPLE_RATE;
    memcpy(&p[0], &sr, 4);
    p[4] = (uint8_t)origen;
    memcpy(&p[5], &preroll_ms, 2);
    usb_link_enviar(LINK_AUDIO_INICIO, p, sizeof(p));
}

static void enviar_fin(uint32_t total_muestras, motivo_fin_t motivo) {
    uint8_t p[5];
    memcpy(&p[0], &total_muestras, 4);
    p[4] = (uint8_t)motivo;
    usb_link_enviar(LINK_AUDIO_FIN, p, sizeof(p));
}

static void tarea_audio(void *arg) {
    (void)arg;

    int16_t frame[AUDIO_FRAME_MUESTRAS];
    size_t preroll_cap = audio_capture_preroll_muestras_max();
    int16_t *preroll = heap_caps_malloc(preroll_cap * sizeof(int16_t), MALLOC_CAP_SPIRAM);
    if (!preroll) preroll = malloc(preroll_cap * sizeof(int16_t));
    if (!preroll) {
        ESP_LOGE(TAG, "sin memoria para el volcado del pre-roll");
        vTaskDelete(NULL);
        return;
    }

    vad_t vad;
    vad_init(&vad);

    bool capturando = false;
    origen_captura_t origen = ORIGEN_BOTON;
    uint32_t muestras_enviadas = 0;
    uint32_t ms_capturando = 0;
    bool hubo_voz = false;

    while (1) {
        if (audio_capture_leer_frame(frame, 200) != ESP_OK) {
            ESP_LOGW(TAG, "timeout leyendo el mic");
            continue;
        }

        bool voz = vad_procesar(&vad, frame);
        bool wake = s_wake_on && wake_word_procesar(frame);

        if (!capturando) {
            // Los flancos se consumen igual aunque no vayamos a capturar, si no
            // quedan encolados y disparan una captura fantasma más tarde.
            bool pulsado = boton_tomar_flanco_bajada();

            bool disparar = false;
            if (pulsado) {
                origen = ORIGEN_BOTON;
                disparar = true;
            } else if (wake) {
                origen = ORIGEN_WAKE;
                disparar = true;
            } else if (s_vad_auto && vad_inicio_habla(&vad)) {
                origen = ORIGEN_VAD;
                disparar = true;
            }

            if (!disparar) continue;

            if (!usb_link_conectado()) {
                ESP_LOGW(TAG, "disparo ignorado: el agente no esta conectado");
                led_estado_set(ESTADO_ERROR);
                continue;
            }

            // El pre-roll es lo que evita comerse la primera sílaba: cuando el
            // disparo llega, el habla ya empezó hace un rato.
            size_t n_pre = audio_capture_volcar_preroll(preroll, preroll_cap);
            uint16_t pre_ms = (uint16_t)(n_pre / (AUDIO_SAMPLE_RATE / 1000));

            led_estado_set(ESTADO_ESCUCHANDO);
            enviar_inicio(origen, pre_ms);
            enviar_audio(preroll, n_pre);

            capturando = true;
            muestras_enviadas = n_pre;
            ms_capturando = 0;
            hubo_voz = false;
            continue;
        }

        // --- capturando ---
        if (enviar_audio(frame, AUDIO_FRAME_MUESTRAS) != ESP_OK) {
            ESP_LOGE(TAG, "se cayo el enlace, aborto la captura");
            enviar_fin(muestras_enviadas, FIN_ABORTADO);
            capturando = false;
            led_estado_set(ESTADO_ERROR);
            audio_capture_limpiar_preroll();
            continue;
        }
        muestras_enviadas += AUDIO_FRAME_MUESTRAS;
        ms_capturando += AUDIO_FRAME_MS;
        if (voz) hubo_voz = true;

        motivo_fin_t motivo = FIN_SILENCIO;
        bool terminar = false;

        if (origen == ORIGEN_BOTON && s_boton_mantener) {
            // Pulsar-para-hablar: manda el usuario, no el VAD.
            if (boton_tomar_flanco_subida() || !boton_presionado()) {
                motivo = FIN_BOTON;
                terminar = true;
            }
        }

        if (!terminar && ms_capturando >= CONFIG_CPV_MAX_DURACION_MS) {
            motivo = FIN_MAX_DURACION;
            terminar = true;
        }

        // El corte por silencio solo aplica una vez que hubo voz: si no, un
        // disparo en una sala callada se corta antes de que el usuario hable.
        if (!terminar && hubo_voz && ms_capturando >= CONFIG_CPV_MIN_DURACION_MS &&
            vad_fin_habla(&vad, hangover_actual(ms_capturando))) {
            motivo = FIN_SILENCIO;
            terminar = true;
        }

        if (terminar) {
            enviar_fin(muestras_enviadas, motivo);
            capturando = false;
            audio_capture_limpiar_preroll();

            if (!hubo_voz) {
                ESP_LOGI(TAG, "captura sin voz, descarto");
                led_estado_set(ESTADO_IDLE);
            } else {
                ESP_LOGI(TAG, "captura %.1f s (motivo %d), esperando al PC",
                         muestras_enviadas / (float)AUDIO_SAMPLE_RATE, motivo);
                led_estado_set(ESTADO_PENSANDO);
                s_respuesta_pc = false;
            }
        }
    }
}

// Si el PC no contesta, el LED se queda respirando para siempre y parece colgado.
static void tarea_vigilancia(void *arg) {
    (void)arg;
    uint32_t esperando_ms = 0;
    while (1) {
        vTaskDelay(pdMS_TO_TICKS(200));
        if (led_estado_get() == ESTADO_PENSANDO && !s_respuesta_pc) {
            esperando_ms += 200;
            if (esperando_ms >= CONFIG_CPV_TIMEOUT_RESPUESTA_MS) {
                ESP_LOGW(TAG, "el agente no respondio en %d ms",
                         CONFIG_CPV_TIMEOUT_RESPUESTA_MS);
                led_estado_set(ESTADO_ERROR);
                esperando_ms = 0;
            }
        } else {
            esperando_ms = 0;
        }
    }
}

// Un init que falla no debe tumbar el firmware con ESP_ERROR_CHECK: si aborta,
// el USB nunca sube y desde el PC el board se ve idéntico a uno muerto. Mejor
// seguir vivo, marcar error en el LED y contarlo por el enlace, que es el único
// canal de diagnóstico que hay (la consola sale por UART0, pines físicos).
static esp_err_t s_err_init = ESP_OK;
static const char *s_paso_fallido = NULL;

#define PASO(nombre, expr)                    \
    do {                                      \
        if (s_err_init == ESP_OK) {           \
            esp_err_t _e = (expr);            \
            if (_e != ESP_OK) {               \
                s_err_init = _e;              \
                s_paso_fallido = (nombre);    \
            }                                 \
        }                                     \
    } while (0)

void app_main(void) {
    // El USB va PRIMERO a propósito, antes que el micrófono y el botón: si se
    // inicializa al final, cualquier fallo anterior es invisible desde el PC.
    PASO("led", led_estado_init());
    PASO("usb", usb_link_init(on_frame_pc));

    s_log_original = esp_log_set_vprintf(log_vprintf);

    PASO("boton", boton_init());
    PASO("audio", audio_capture_init());
    PASO("wake", wake_word_init());

    if (s_err_init != ESP_OK) {
        ESP_LOGE(TAG, "fallo al inicializar '%s': %s", s_paso_fallido,
                 esp_err_to_name(s_err_init));
        led_estado_set(ESTADO_ERROR);
    }

    // Prioridad alta: si esta tarea se atrasa se pierden frames del DMA del I2S.
    // Sin micrófono no tiene nada que leer, así que no se arranca.
    if (s_err_init == ESP_OK) {
        xTaskCreate(tarea_audio, "audio", 6144, NULL, 5, NULL);
    }
    xTaskCreate(tarea_vigilancia, "vigilancia", 2560, NULL, 1, NULL);

    // El HELLO se manda cuando el host abre el puerto, no antes: si sale ahora
    // el agente todavía no está escuchando y se pierde.
    bool anunciado = false;
    while (1) {
        vTaskDelay(pdMS_TO_TICKS(250));
        if (usb_link_conectado() && !anunciado) {
            usb_link_enviar(LINK_HELLO, FW_VERSION, strlen(FW_VERSION));
            led_estado_set(ESTADO_IDLE);
            anunciado = true;
            ESP_LOGI(TAG, "agente conectado, fw " FW_VERSION);
        } else if (!usb_link_conectado()) {
            anunciado = false;
        }
    }
}
