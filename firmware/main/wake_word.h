// Punto de enganche para la wake word.
//
// Hoy devuelve siempre false: el disparo real es el botón. Está acá para que
// cuando entrenes tu modelo con microWakeWord (ver docs/grabaciones.md) solo
// tengas que rellenar wake_word.c, sin tocar la máquina de estados de main.c.
//
// Ojo con la alternativa: WakeNet de esp-sr NO se puede entrenar con tus
// grabaciones — solo trae palabras prefijadas y una custom es un servicio pago
// de Espressif. Por eso el hook está pensado para un modelo TFLite propio.
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "esp_err.h"
#include "audio_capture.h"

esp_err_t wake_word_init(void);

// Alimenta un frame de 20 ms. Devuelve true en el frame donde se detecta la
// palabra. El llamador ya tiene el pre-roll guardado, así que no hace falta que
// esto conserve audio.
bool wake_word_procesar(const int16_t *frame);

bool wake_word_disponible(void);
