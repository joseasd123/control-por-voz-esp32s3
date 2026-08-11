#include "boton.h"

#include "driver/gpio.h"
#include "esp_check.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "sdkconfig.h"

static const char *TAG = "boton";

#define MUESTREO_MS 10
#define ESTABLE_N 3  // 30 ms de lectura estable para aceptar un cambio

static volatile bool s_presionado = false;
static volatile bool s_flanco_bajada = false;
static volatile bool s_flanco_subida = false;

static void tarea_boton(void *arg) {
    (void)arg;
    int cuenta = 0;
    bool crudo_prev = false;

    while (1) {
        // El botón conecta a GND, con pull-up interno: nivel 0 = presionado.
        bool crudo = gpio_get_level(CONFIG_CPV_PIN_BOTON) == 0;

        if (crudo == crudo_prev) {
            if (cuenta < ESTABLE_N) cuenta++;
        } else {
            cuenta = 0;
            crudo_prev = crudo;
        }

        if (cuenta >= ESTABLE_N && crudo != s_presionado) {
            s_presionado = crudo;
            if (crudo) {
                s_flanco_bajada = true;
            } else {
                s_flanco_subida = true;
            }
        }

        vTaskDelay(pdMS_TO_TICKS(MUESTREO_MS));
    }
}

esp_err_t boton_init(void) {
    gpio_config_t cfg = {
        .pin_bit_mask = 1ULL << CONFIG_CPV_PIN_BOTON,
        .mode = GPIO_MODE_INPUT,
        .pull_up_en = GPIO_PULLUP_ENABLE,
        .pull_down_en = GPIO_PULLDOWN_DISABLE,
        .intr_type = GPIO_INTR_DISABLE,
    };
    ESP_RETURN_ON_ERROR(gpio_config(&cfg), TAG, "gpio_config");

    BaseType_t ok = xTaskCreate(tarea_boton, "boton", 2048, NULL, 3, NULL);
    ESP_RETURN_ON_FALSE(ok == pdPASS, ESP_ERR_NO_MEM, TAG, "no pude crear la tarea del boton");
    ESP_LOGI(TAG, "boton en GPIO%d", CONFIG_CPV_PIN_BOTON);
    return ESP_OK;
}

bool boton_presionado(void) { return s_presionado; }

bool boton_tomar_flanco_bajada(void) {
    if (!s_flanco_bajada) return false;
    s_flanco_bajada = false;
    return true;
}

bool boton_tomar_flanco_subida(void) {
    if (!s_flanco_subida) return false;
    s_flanco_subida = false;
    return true;
}
