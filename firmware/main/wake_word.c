#include "wake_word.h"

#include "esp_log.h"

static const char *TAG = "wake";

esp_err_t wake_word_init(void) {
    ESP_LOGI(TAG, "sin modelo cargado, el disparo es por boton");
    return ESP_OK;
}

bool wake_word_procesar(const int16_t *frame) {
    (void)frame;
    // TODO: cuando exista el modelo entrenado:
    //   1. acumular frames en una ventana deslizante de ~1.5 s
    //   2. calcular los features (espectrograma de 40 bandas, stride 10 ms)
    //   3. correr el TFLite Micro y comparar contra el umbral elegido
    //      sobre el set de test ciego, no sobre validación
    return false;
}

bool wake_word_disponible(void) { return false; }
