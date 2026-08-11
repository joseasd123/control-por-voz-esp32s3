// Detección de voz por frame.
//
// No es un umbral de amplitud fijo: eso se cae con el ventilador, música de
// fondo o el teclado. Usa un piso de ruido adaptativo (se recalibra solo cuando
// hay silencio) más histéresis y hangover, que es lo que evita cortar la frase
// en la pausa entre dos palabras.
//
// Si más adelante se agrega esp-sr, esta interfaz se puede reimplementar encima
// de `esp_vad` sin tocar main.c.
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "audio_capture.h"

#define VAD_CALIBRACION_FRAMES 15  // 300 ms

// El VAD mide la energía SOLO en la banda de voz, no en todo el espectro.
//
// Un ventilador de PC es casi todo retumbe bajo 300 Hz y el ruido de
// cuantización del PDM se concentra arriba. Midiendo en banda ancha los dos
// entran en la cuenta y la voz apenas sobresale del ruido, así que el VAD no
// sabe cuándo terminaste de hablar — aunque la transcripción salga perfecta,
// porque el reconocedor sí filtra y el VAD no.
#define VAD_BANDA_BAJA_HZ 300.0f
#define VAD_BANDA_ALTA_HZ 3400.0f

// Biquad en forma directa II traspuesta.
typedef struct {
    float b0, b1, b2, a1, a2;
    float z1, z2;
} biquad_t;

typedef struct {
    float piso_dbfs;       // piso de ruido estimado
    float energia_dbfs;    // energía del último frame
    bool hablando;         // estado con histéresis aplicada
    int frames_voz;        // frames consecutivos por encima del umbral
    int frames_silencio;   // frames consecutivos por debajo
    bool calibrado;
    int ms_hablando;       // cuánto lleva seguido en "hablando"
    float cal[VAD_CALIBRACION_FRAMES];
    int n_cal;
    biquad_t hp;           // pasa-altos 300 Hz, solo para medir
    biquad_t lp;           // pasa-bajos 3400 Hz, solo para medir
} vad_t;

void vad_init(vad_t *v);

// Procesa un frame de 20 ms. Devuelve true si el frame se considera voz.
// Actualiza el piso de ruido solo durante el silencio.
bool vad_procesar(vad_t *v, const int16_t *frame);

// True cuando acaba de empezar el habla (flanco de subida, ya con histéresis).
bool vad_inicio_habla(const vad_t *v);

// True cuando lleva `hangover_ms` de silencio seguido: fin de frase.
bool vad_fin_habla(const vad_t *v, int hangover_ms);

float vad_energia_dbfs(const vad_t *v);
float vad_piso_dbfs(const vad_t *v);
