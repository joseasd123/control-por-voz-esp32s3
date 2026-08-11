// Captura de audio del micrófono PDM del XIAO ESP32-S3 Sense.
//
// Entrega frames de 20 ms (320 muestras a 16 kHz) y mantiene un ring buffer de
// pre-roll para que no se pierda el arranque de la frase: cuando el disparo
// llega (botón / wake word / VAD) el habla ya empezó hace 200-400 ms.
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"

#define AUDIO_SAMPLE_RATE 16000
#define AUDIO_FRAME_MS 20
#define AUDIO_FRAME_MUESTRAS ((AUDIO_SAMPLE_RATE / 1000) * AUDIO_FRAME_MS)  // 320
#define AUDIO_FRAME_BYTES (AUDIO_FRAME_MUESTRAS * 2)

esp_err_t audio_capture_init(void);

// Bloquea hasta tener un frame completo. `frame` debe tener AUDIO_FRAME_MUESTRAS.
// Además empuja el frame al ring de pre-roll automáticamente.
esp_err_t audio_capture_leer_frame(int16_t *frame, uint32_t timeout_ms);

// Cuántos ms de pre-roll hay guardados ahora mismo.
uint16_t audio_capture_preroll_ms(void);

// Copia el pre-roll acumulado (del más viejo al más nuevo) en `destino`, que
// debe tener espacio para audio_capture_preroll_muestras_max(). Devuelve cuántas
// muestras escribió.
size_t audio_capture_volcar_preroll(int16_t *destino, size_t capacidad);

size_t audio_capture_preroll_muestras_max(void);

// Descarta el pre-roll. Se llama al terminar una captura para que la siguiente
// no arrastre audio de la frase anterior.
void audio_capture_limpiar_preroll(void);
