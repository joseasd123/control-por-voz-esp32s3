#include "audio_capture.h"

#include <math.h>
#include <string.h>

#include "driver/i2s_pdm.h"
#include "esp_check.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "sdkconfig.h"

static const char *TAG = "audio";

#define PREROLL_MS CONFIG_CPV_PREROLL_MS
#define PREROLL_MUESTRAS ((AUDIO_SAMPLE_RATE / 1000) * PREROLL_MS)

static i2s_chan_handle_t s_rx = NULL;
static int16_t *s_preroll = NULL;
static size_t s_pr_escritura = 0;   // próxima posición a escribir
static size_t s_pr_llenas = 0;      // cuántas muestras válidas hay
static SemaphoreHandle_t s_pr_mutex = NULL;

// --- Cadena de filtrado -----------------------------------------------------

#if CONFIG_CPV_PDM_OVERSAMPLE
#define TASA_CAPTURA 48000
#define DECIMACION 3
#define FIR_TAPS 33
static float s_fir[FIR_TAPS];
static float s_fir_hist[FIR_TAPS];
static int s_fir_pos = 0;
static int16_t s_crudo[AUDIO_FRAME_MUESTRAS * DECIMACION];
#else
#define TASA_CAPTURA AUDIO_SAMPLE_RATE
#define DECIMACION 1
static int16_t s_crudo[AUDIO_FRAME_MUESTRAS];
#endif

#if CONFIG_CPV_HPF_HZ > 0
static float s_hpf_a = 0.0f;
static float s_hpf_x1 = 0.0f, s_hpf_y1 = 0.0f;
#endif

#if CONFIG_CPV_PDM_OVERSAMPLE
// Pasa-bajos por ventaneo de sinc. Se calcula al arrancar en vez de pegar una
// tabla de números mágicos: así se ve de dónde sale y se puede mover el corte.
static void fir_disenar(float fc_hz) {
    const int M = FIR_TAPS - 1;
    const float fc = fc_hz / (float)TASA_CAPTURA;  // normalizada
    float suma = 0.0f;
    for (int n = 0; n <= M; n++) {
        float k = (float)n - (float)M / 2.0f;
        float sinc = (fabsf(k) < 1e-6f) ? 2.0f * fc
                                        : sinf(2.0f * (float)M_PI * fc * k) / ((float)M_PI * k);
        // Ventana de Hamming: buen compromiso entre ancho de transición y
        // atenuación fuera de banda (~53 dB), que es lo que buscamos acá.
        float w = 0.54f - 0.46f * cosf(2.0f * (float)M_PI * (float)n / (float)M);
        s_fir[n] = sinc * w;
        suma += s_fir[n];
    }
    // Normalizar a ganancia 1 en continua, si no el filtro cambia el volumen.
    for (int n = 0; n <= M; n++) s_fir[n] /= suma;
}

static inline float fir_paso(float x) {
    s_fir_hist[s_fir_pos] = x;
    float acc = 0.0f;
    int idx = s_fir_pos;
    for (int i = 0; i < FIR_TAPS; i++) {
        acc += s_fir[i] * s_fir_hist[idx];
        idx = (idx == 0) ? FIR_TAPS - 1 : idx - 1;
    }
    s_fir_pos = (s_fir_pos + 1) % FIR_TAPS;
    return acc;
}
#endif

esp_err_t audio_capture_init(void) {
    s_pr_mutex = xSemaphoreCreateMutex();
    ESP_RETURN_ON_FALSE(s_pr_mutex, ESP_ERR_NO_MEM, TAG, "sin memoria para el mutex");

    // El pre-roll va en PSRAM: son ~16 KB que no vale la pena quitarle a la RAM
    // interna, y no está en el camino crítico de la ISR del I2S.
    s_preroll = heap_caps_malloc(PREROLL_MUESTRAS * sizeof(int16_t), MALLOC_CAP_SPIRAM);
    if (!s_preroll) {
        ESP_LOGW(TAG, "sin PSRAM, uso RAM interna para el pre-roll");
        s_preroll = heap_caps_malloc(PREROLL_MUESTRAS * sizeof(int16_t), MALLOC_CAP_INTERNAL);
    }
    ESP_RETURN_ON_FALSE(s_preroll, ESP_ERR_NO_MEM, TAG, "sin memoria para el pre-roll");

    // PDM RX en el S3 solo existe en I2S_NUM_0.
#if CONFIG_CPV_PDM_OVERSAMPLE
    // Corte holgado bajo la Nyquist del destino (8 kHz): deja la voz entera
    // (hasta ~7 kHz no aporta casi nada) y mata el ruido de arriba antes de
    // decimar, que es justo lo que se plegaría sobre la banda de voz.
    fir_disenar(6800.0f);
#endif
#if CONFIG_CPV_HPF_HZ > 0
    float rc = 1.0f / (2.0f * (float)M_PI * (float)CONFIG_CPV_HPF_HZ);
    float dt = 1.0f / (float)AUDIO_SAMPLE_RATE;
    s_hpf_a = rc / (rc + dt);
#endif

    i2s_chan_config_t chan_cfg = I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_0, I2S_ROLE_MASTER);
    chan_cfg.dma_desc_num = 6;
    chan_cfg.dma_frame_num = AUDIO_FRAME_MUESTRAS * DECIMACION;
    chan_cfg.auto_clear = true;
    ESP_RETURN_ON_ERROR(i2s_new_channel(&chan_cfg, NULL, &s_rx), TAG, "i2s_new_channel");

    i2s_pdm_rx_config_t pdm_cfg = {
        .clk_cfg = I2S_PDM_RX_CLK_DEFAULT_CONFIG(TASA_CAPTURA),
        .slot_cfg = I2S_PDM_RX_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_MONO),
        .gpio_cfg = {
            .clk = CONFIG_CPV_PIN_PDM_CLK,
            .din = CONFIG_CPV_PIN_PDM_DATA,
            .invert_flags = {.clk_inv = false},
        },
    };
    ESP_RETURN_ON_ERROR(i2s_channel_init_pdm_rx_mode(s_rx, &pdm_cfg), TAG, "init_pdm_rx");
    ESP_RETURN_ON_ERROR(i2s_channel_enable(s_rx), TAG, "i2s_channel_enable");

    ESP_LOGI(TAG, "PDM listo: captura %d Hz -> salida %d Hz, clk=%d din=%d, "
                  "HPF %d Hz, pre-roll %d ms",
             TASA_CAPTURA, AUDIO_SAMPLE_RATE, CONFIG_CPV_PIN_PDM_CLK,
             CONFIG_CPV_PIN_PDM_DATA, CONFIG_CPV_HPF_HZ, PREROLL_MS);
    return ESP_OK;
}

static void empujar_preroll(const int16_t *frame) {
    xSemaphoreTake(s_pr_mutex, portMAX_DELAY);
    for (size_t i = 0; i < AUDIO_FRAME_MUESTRAS; i++) {
        s_preroll[s_pr_escritura] = frame[i];
        s_pr_escritura = (s_pr_escritura + 1) % PREROLL_MUESTRAS;
    }
    if (s_pr_llenas < PREROLL_MUESTRAS) {
        s_pr_llenas += AUDIO_FRAME_MUESTRAS;
        if (s_pr_llenas > PREROLL_MUESTRAS) s_pr_llenas = PREROLL_MUESTRAS;
    }
    xSemaphoreGive(s_pr_mutex);
}

esp_err_t audio_capture_leer_frame(int16_t *frame, uint32_t timeout_ms) {
    const size_t bytes_crudo = sizeof(s_crudo);
    size_t leidos = 0;
    esp_err_t err = i2s_channel_read(s_rx, s_crudo, bytes_crudo, &leidos,
                                     pdMS_TO_TICKS(timeout_ms));
    if (err != ESP_OK) return err;
    if (leidos != bytes_crudo) {
        // Lectura corta: relleno con silencio en vez de propagar basura.
        memset((uint8_t *)s_crudo + leidos, 0, bytes_crudo - leidos);
    }

    for (size_t i = 0; i < AUDIO_FRAME_MUESTRAS; i++) {
#if CONFIG_CPV_PDM_OVERSAMPLE
        // El FIR se alimenta con TODAS las muestras a 48 kHz, pero solo se toma
        // la salida de cada tercera. Filtrar antes de tirar muestras es el punto
        // entero del ejercicio: decimar sin filtrar pliega el ruido de arriba
        // justo encima de la voz.
        float y = 0.0f;
        for (int d = 0; d < DECIMACION; d++) {
            y = fir_paso((float)s_crudo[i * DECIMACION + d]);
        }
#else
        float y = (float)s_crudo[i];
#endif

#if CONFIG_CPV_HPF_HZ > 0
        // Pasa-altos de un polo: quita el offset de continua y el retumbe.
        float hp = s_hpf_a * (s_hpf_y1 + y - s_hpf_x1);
        s_hpf_x1 = y;
        s_hpf_y1 = hp;
        y = hp;
#endif

#if CONFIG_CPV_GANANCIA_DIGITAL > 1
        y *= (float)CONFIG_CPV_GANANCIA_DIGITAL;
#endif

        // Saturar, nunca dejar que dé la vuelta: un wrap suena a distorsión
        // brutal y además arruina la estimación del VAD.
        if (y > 32767.0f) y = 32767.0f;
        if (y < -32768.0f) y = -32768.0f;
        frame[i] = (int16_t)y;
    }

    empujar_preroll(frame);
    return ESP_OK;
}

uint16_t audio_capture_preroll_ms(void) {
    xSemaphoreTake(s_pr_mutex, portMAX_DELAY);
    size_t n = s_pr_llenas;
    xSemaphoreGive(s_pr_mutex);
    return (uint16_t)(n / (AUDIO_SAMPLE_RATE / 1000));
}

size_t audio_capture_preroll_muestras_max(void) { return PREROLL_MUESTRAS; }

size_t audio_capture_volcar_preroll(int16_t *destino, size_t capacidad) {
    xSemaphoreTake(s_pr_mutex, portMAX_DELAY);
    size_t n = s_pr_llenas < capacidad ? s_pr_llenas : capacidad;
    // El más viejo está n posiciones antes del puntero de escritura.
    size_t inicio = (s_pr_escritura + PREROLL_MUESTRAS - n) % PREROLL_MUESTRAS;
    for (size_t i = 0; i < n; i++) {
        destino[i] = s_preroll[(inicio + i) % PREROLL_MUESTRAS];
    }
    xSemaphoreGive(s_pr_mutex);
    return n;
}

void audio_capture_limpiar_preroll(void) {
    xSemaphoreTake(s_pr_mutex, portMAX_DELAY);
    s_pr_llenas = 0;
    s_pr_escritura = 0;
    xSemaphoreGive(s_pr_mutex);
}
