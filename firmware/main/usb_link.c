#include "usb_link.h"

#include <string.h>

#include "class/hid/hid_device.h"
#include "esp_check.h"
#include "esp_log.h"
#include "esp_system.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "tinyusb.h"
#include "tusb_cdc_acm.h"
#include "usb_descriptors.h"

#if __has_include("soc/rtc_cntl_reg.h")
#include "soc/rtc_cntl_reg.h"
#endif

static const char *TAG = "usb";

static usb_link_rx_cb_t s_cb = NULL;
static SemaphoreHandle_t s_tx_mutex = NULL;
static volatile bool s_conectado = false;

// --- Parser de tramas entrantes -------------------------------------------
// Máquina de estados que resincroniza sola: si se pierde un byte o llega basura,
// vuelve a buscar el magic en vez de quedarse trabada esperando un largo falso.

typedef enum { P_MAGIC0, P_MAGIC1, P_TIPO, P_LARGO_LO, P_LARGO_HI, P_PAYLOAD, P_XOR } parser_est_t;

static struct {
    parser_est_t estado;
    uint8_t tipo;
    uint16_t largo;
    uint16_t recibidos;
    uint8_t xor;
    uint8_t payload[LINK_PAYLOAD_MAX];
} s_rx;

static void parser_reset(void) {
    s_rx.estado = P_MAGIC0;
    s_rx.recibidos = 0;
    s_rx.xor = 0;
}

static void parser_byte(uint8_t b) {
    switch (s_rx.estado) {
        case P_MAGIC0:
            if (b == LINK_MAGIC_0) s_rx.estado = P_MAGIC1;
            break;
        case P_MAGIC1:
            // Si no es el segundo magic puede ser el primero de otra trama.
            s_rx.estado = (b == LINK_MAGIC_1) ? P_TIPO : (b == LINK_MAGIC_0 ? P_MAGIC1 : P_MAGIC0);
            break;
        case P_TIPO:
            s_rx.tipo = b;
            s_rx.xor = b;
            s_rx.estado = P_LARGO_LO;
            break;
        case P_LARGO_LO:
            s_rx.largo = b;
            s_rx.xor ^= b;
            s_rx.estado = P_LARGO_HI;
            break;
        case P_LARGO_HI:
            s_rx.largo |= ((uint16_t)b) << 8;
            s_rx.xor ^= b;
            if (s_rx.largo > LINK_PAYLOAD_MAX) {
                ESP_LOGW(TAG, "trama con largo absurdo (%u), descarto", s_rx.largo);
                parser_reset();
            } else {
                s_rx.recibidos = 0;
                s_rx.estado = (s_rx.largo == 0) ? P_XOR : P_PAYLOAD;
            }
            break;
        case P_PAYLOAD:
            s_rx.payload[s_rx.recibidos++] = b;
            s_rx.xor ^= b;
            if (s_rx.recibidos >= s_rx.largo) s_rx.estado = P_XOR;
            break;
        case P_XOR:
            if (b == s_rx.xor && s_cb) {
                s_cb(s_rx.tipo, s_rx.payload, s_rx.largo);
            } else if (b != s_rx.xor) {
                ESP_LOGW(TAG, "checksum malo en tipo 0x%02x", s_rx.tipo);
            }
            parser_reset();
            break;
    }
}

static void cdc_rx_cb(int itf, cdcacm_event_t *evento) {
    (void)evento;
    static uint8_t buf[256];
    size_t leidos = 0;
    while (tinyusb_cdcacm_read(itf, buf, sizeof(buf), &leidos) == ESP_OK && leidos > 0) {
        for (size_t i = 0; i < leidos; i++) parser_byte(buf[i]);
        leidos = 0;
    }
}

static void cdc_line_state_cb(int itf, cdcacm_event_t *evento) {
    (void)itf;
    bool dtr = evento->line_state_changed_data.dtr;
    s_conectado = dtr;
    if (dtr) {
        // Puerto reabierto: el emisor del otro lado empieza de cero, nosotros
        // también, si no arrastramos media trama de la sesión anterior.
        parser_reset();
    }
}

// --- API -------------------------------------------------------------------

esp_err_t usb_link_init(usb_link_rx_cb_t cb) {
    s_cb = cb;
    s_tx_mutex = xSemaphoreCreateMutex();
    if (!s_tx_mutex) return ESP_ERR_NO_MEM;
    parser_reset();

    const tinyusb_config_t tusb_cfg = {
        .device_descriptor = &g_desc_device,
        .string_descriptor = g_desc_string,
        .string_descriptor_count = g_desc_string_count,
        .external_phy = false,
        .configuration_descriptor = g_desc_configuration,
        .self_powered = false,
    };
    ESP_RETURN_ON_ERROR(tinyusb_driver_install(&tusb_cfg), TAG, "tinyusb_driver_install");

    tinyusb_config_cdcacm_t acm_cfg = {
        .usb_dev = TINYUSB_USBDEV_0,
        .cdc_port = TINYUSB_CDC_ACM_0,
        .rx_unread_buf_sz = 512,
        .callback_rx = &cdc_rx_cb,
        .callback_rx_wanted_char = NULL,
        .callback_line_state_changed = &cdc_line_state_cb,
        .callback_line_coding_changed = NULL,
    };
    ESP_RETURN_ON_ERROR(tusb_cdc_acm_init(&acm_cfg), TAG, "tusb_cdc_acm_init");

    ESP_LOGI(TAG, "USB compuesto CDC+HID levantado");
    return ESP_OK;
}

bool usb_link_conectado(void) { return s_conectado; }

esp_err_t usb_link_enviar(uint8_t tipo, const void *payload, uint16_t largo) {
    if (largo > LINK_PAYLOAD_MAX) return ESP_ERR_INVALID_ARG;
    if (!s_conectado) return ESP_ERR_INVALID_STATE;

    const uint8_t *p = (const uint8_t *)payload;
    uint8_t cabecera[LINK_CABECERA_LEN] = {
        LINK_MAGIC_0, LINK_MAGIC_1, tipo, (uint8_t)(largo & 0xFF), (uint8_t)(largo >> 8),
    };
    uint8_t xor = tipo ^ cabecera[3] ^ cabecera[4];
    for (uint16_t i = 0; i < largo; i++) xor ^= p[i];

    xSemaphoreTake(s_tx_mutex, portMAX_DELAY);

    // write_queue puede aceptar menos de lo pedido si el FIFO está lleno; hay que
    // flushear y reintentar, no asumir que entró todo.
    esp_err_t err = ESP_OK;
    const uint8_t *tramos[3] = {cabecera, p, &xor};
    size_t largos[3] = {LINK_CABECERA_LEN, largo, 1};

    for (int t = 0; t < 3 && err == ESP_OK; t++) {
        size_t enviados = 0;
        int reintentos = 0;
        while (enviados < largos[t]) {
            size_t n = tinyusb_cdcacm_write_queue(TINYUSB_CDC_ACM_0, tramos[t] + enviados,
                                                  largos[t] - enviados);
            enviados += n;
            if (n == 0) {
                if (++reintentos > 50) {  // ~500 ms sin que el host consuma
                    err = ESP_ERR_TIMEOUT;
                    break;
                }
                tinyusb_cdcacm_write_flush(TINYUSB_CDC_ACM_0, pdMS_TO_TICKS(10));
            } else {
                reintentos = 0;
            }
        }
    }

    if (err == ESP_OK) {
        err = tinyusb_cdcacm_write_flush(TINYUSB_CDC_ACM_0, pdMS_TO_TICKS(50));
    }
    xSemaphoreGive(s_tx_mutex);
    return err;
}

static esp_err_t esperar_hid_listo(uint32_t timeout_ms) {
    uint32_t esperado = 0;
    while (!tud_hid_ready()) {
        if (esperado >= timeout_ms) return ESP_ERR_TIMEOUT;
        vTaskDelay(pdMS_TO_TICKS(2));
        esperado += 2;
    }
    return ESP_OK;
}

esp_err_t usb_link_hid_teclas(uint8_t mod, const uint8_t keys[6], uint16_t duracion_ms) {
    if (!tud_mounted()) return ESP_ERR_INVALID_STATE;
    ESP_RETURN_ON_ERROR(esperar_hid_listo(100), TAG, "hid ocupado");

    tud_hid_keyboard_report(REPORT_ID_TECLADO, mod, (uint8_t *)keys);
    vTaskDelay(pdMS_TO_TICKS(duracion_ms ? duracion_ms : 20));

    // El release siempre sale, aunque el host se haya puesto lento: si se queda
    // una tecla pegada el PC repite el caracter para siempre.
    esperar_hid_listo(100);
    uint8_t vacio[6] = {0};
    tud_hid_keyboard_report(REPORT_ID_TECLADO, 0, vacio);
    return ESP_OK;
}

esp_err_t usb_link_hid_multimedia(uint16_t usage) {
    if (!tud_mounted()) return ESP_ERR_INVALID_STATE;
    ESP_RETURN_ON_ERROR(esperar_hid_listo(100), TAG, "hid ocupado");

    tud_hid_report(REPORT_ID_MULTIMEDIA, &usage, 2);
    vTaskDelay(pdMS_TO_TICKS(20));

    esperar_hid_listo(100);
    uint16_t vacio = 0;
    tud_hid_report(REPORT_ID_MULTIMEDIA, &vacio, 2);
    return ESP_OK;
}

void usb_link_reiniciar_bootloader(void) {
#ifdef RTC_CNTL_OPTION1_REG
    ESP_LOGW(TAG, "reiniciando en modo descarga");
    vTaskDelay(pdMS_TO_TICKS(100));  // que alcance a salir el log
    REG_WRITE(RTC_CNTL_OPTION1_REG, RTC_CNTL_FORCE_DOWNLOAD_BOOT);
#endif
    esp_restart();
}
