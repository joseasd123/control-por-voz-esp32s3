#include "led_estado.h"

#include <math.h>

#include "driver/ledc.h"
#include "esp_check.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "sdkconfig.h"

static const char *TAG = "led";

#define LEDC_MODO LEDC_LOW_SPEED_MODE
#define LEDC_CANAL LEDC_CHANNEL_0
#define LEDC_TIMER_N LEDC_TIMER_0
#define LEDC_RES LEDC_TIMER_10_BIT
#define DUTY_MAX ((1 << 10) - 1)

#define PASO_MS 20

static volatile estado_t s_estado = ESTADO_IDLE;
static volatile uint32_t s_generacion = 0;  // sube en cada cambio, corta animaciones

static void set_brillo(uint16_t nivel) {
#if CONFIG_CPV_LED_ACTIVO_BAJO
    uint32_t duty = DUTY_MAX - nivel;  // el LED del XIAO enciende con nivel bajo
#else
    uint32_t duty = nivel;
#endif
    ledc_set_duty(LEDC_MODO, LEDC_CANAL, duty);
    ledc_update_duty(LEDC_MODO, LEDC_CANAL);
}

// Devuelve false si el estado cambió mientras dormíamos: así una animación
// larga (respiración) no retrasa el cambio al estado nuevo.
static bool dormir(uint32_t ms, uint32_t gen) {
    vTaskDelay(pdMS_TO_TICKS(ms));
    return s_generacion == gen;
}

static bool flashes(int n, uint32_t on_ms, uint32_t off_ms, uint32_t gen) {
    for (int i = 0; i < n; i++) {
        set_brillo(DUTY_MAX);
        if (!dormir(on_ms, gen)) return false;
        set_brillo(0);
        if (!dormir(off_ms, gen)) return false;
    }
    return true;
}

static void tarea_led(void *arg) {
    (void)arg;
    int fase = 0;
    while (1) {
        uint32_t gen = s_generacion;
        estado_t e = s_estado;

        switch (e) {
            case ESTADO_IDLE:
                set_brillo(0);
                dormir(100, gen);
                break;

            case ESTADO_ESCUCHANDO:
                set_brillo(DUTY_MAX);
                dormir(50, gen);
                break;

            case ESTADO_ENVIANDO:
                set_brillo(DUTY_MAX);
                if (!dormir(60, gen)) break;
                set_brillo(0);
                dormir(60, gen);
                break;

            case ESTADO_PENSANDO: {
                // Respiración: seno para que se vea suave, no lineal.
                float s = (sinf((float)fase * 0.15f) + 1.0f) * 0.5f;
                set_brillo((uint16_t)(s * s * DUTY_MAX));  // al cuadrado ≈ gamma
                fase++;
                dormir(PASO_MS, gen);
                break;
            }

            case ESTADO_OK:
                if (flashes(2, 80, 80, gen)) led_estado_set(ESTADO_IDLE);
                break;

            case ESTADO_ERROR:
                if (flashes(4, 60, 60, gen)) led_estado_set(ESTADO_IDLE);
                break;

            case ESTADO_CONFIRMAR:
                set_brillo(DUTY_MAX);
                if (!dormir(400, gen)) break;
                set_brillo(0);
                dormir(400, gen);
                break;
        }
    }
}

esp_err_t led_estado_init(void) {
    ledc_timer_config_t timer = {
        .speed_mode = LEDC_MODO,
        .timer_num = LEDC_TIMER_N,
        .duty_resolution = LEDC_RES,
        .freq_hz = 1000,
        .clk_cfg = LEDC_AUTO_CLK,
    };
    ESP_RETURN_ON_ERROR(ledc_timer_config(&timer), TAG, "ledc_timer_config");

    ledc_channel_config_t canal = {
        .gpio_num = CONFIG_CPV_PIN_LED,
        .speed_mode = LEDC_MODO,
        .channel = LEDC_CANAL,
        .timer_sel = LEDC_TIMER_N,
        .duty = 0,
        .hpoint = 0,
    };
    ESP_RETURN_ON_ERROR(ledc_channel_config(&canal), TAG, "ledc_channel_config");
    set_brillo(0);

    BaseType_t ok = xTaskCreate(tarea_led, "led", 2560, NULL, 2, NULL);
    ESP_RETURN_ON_FALSE(ok == pdPASS, ESP_ERR_NO_MEM, TAG, "no pude crear la tarea del led");
    return ESP_OK;
}

void led_estado_set(estado_t estado) {
    s_estado = estado;
    s_generacion++;
}

estado_t led_estado_get(void) { return s_estado; }
