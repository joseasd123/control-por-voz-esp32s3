#include "vad.h"

#include <math.h>

#include "sdkconfig.h"

// Cuánto tiene que superar el piso de ruido para contar como voz, y cuánto tiene
// que bajar para volver a silencio. La brecha entre ambos es la histéresis: sin
// ella el VAD tirita en el borde y parte la frase en pedazos.
#define UMBRAL_SUBIDA_DB 9.0f
#define UMBRAL_BAJADA_DB 5.0f

// Frames de 20 ms seguidos para confirmar. 3 = 60 ms, suficiente para ignorar un
// portazo o un click de mouse sin agregar latencia perceptible.
#define FRAMES_CONFIRMAR_VOZ 3

// El piso sube lento y baja rápido: si entra un ruido continuo nuevo (ventilador)
// queremos adaptarnos, pero sin que una frase larga lo arrastre hacia arriba y
// nos deje sordos.
#define ADAPT_SUBIDA 0.02f
#define ADAPT_BAJADA 0.25f

#define PISO_MIN_DBFS -75.0f
#define PISO_MAX_DBFS -25.0f

// Si el VAD dice "hablando" sin parar más que esto, algo se atascó (entró un
// ruido continuo nuevo, o el piso quedó mal calibrado). Se recalibra en vez de
// quedarse trabado: si no, como el piso solo se adapta durante el silencio y
// nunca hay silencio, no se recupera nunca y toda captura dura hasta el máximo.
#define MAX_HABLA_CONTINUA_MS 4000

// Biquads del cookbook de RBJ, Q = 0.707 (Butterworth de 2º orden).
static void biquad_pasa_altos(biquad_t *f, float fc, float fs) {
    float w0 = 2.0f * (float)M_PI * fc / fs;
    float c = cosf(w0), s = sinf(w0);
    float alfa = s / (2.0f * 0.70710678f);
    float a0 = 1.0f + alfa;
    f->b0 = ((1.0f + c) / 2.0f) / a0;
    f->b1 = (-(1.0f + c)) / a0;
    f->b2 = ((1.0f + c) / 2.0f) / a0;
    f->a1 = (-2.0f * c) / a0;
    f->a2 = (1.0f - alfa) / a0;
    f->z1 = f->z2 = 0.0f;
}

static void biquad_pasa_bajos(biquad_t *f, float fc, float fs) {
    float w0 = 2.0f * (float)M_PI * fc / fs;
    float c = cosf(w0), s = sinf(w0);
    float alfa = s / (2.0f * 0.70710678f);
    float a0 = 1.0f + alfa;
    f->b0 = ((1.0f - c) / 2.0f) / a0;
    f->b1 = (1.0f - c) / a0;
    f->b2 = ((1.0f - c) / 2.0f) / a0;
    f->a1 = (-2.0f * c) / a0;
    f->a2 = (1.0f - alfa) / a0;
    f->z1 = f->z2 = 0.0f;
}

static inline float biquad_paso(biquad_t *f, float x) {
    float y = f->b0 * x + f->z1;
    f->z1 = f->b1 * x - f->a1 * y + f->z2;
    f->z2 = f->b2 * x - f->a2 * y;
    return y;
}

void vad_init(vad_t *v) {
    biquad_pasa_altos(&v->hp, VAD_BANDA_BAJA_HZ, (float)AUDIO_SAMPLE_RATE);
    biquad_pasa_bajos(&v->lp, VAD_BANDA_ALTA_HZ, (float)AUDIO_SAMPLE_RATE);
    v->piso_dbfs = -60.0f;
    v->energia_dbfs = -90.0f;
    v->hablando = false;
    v->frames_voz = 0;
    v->frames_silencio = 0;
    v->calibrado = false;
    v->ms_hablando = 0;
    v->n_cal = 0;
}

static void recalibrar(vad_t *v) {
    v->calibrado = false;
    v->hablando = false;
    v->frames_voz = 0;
    v->frames_silencio = 0;
    v->ms_hablando = 0;
    v->n_cal = 0;
}

// Mediana por inserción. Son 15 elementos: no vale la pena nada más elaborado.
static float mediana(const float *v, int n) {
    float tmp[VAD_CALIBRACION_FRAMES];
    for (int i = 0; i < n; i++) tmp[i] = v[i];
    for (int i = 1; i < n; i++) {
        float x = tmp[i];
        int j = i - 1;
        while (j >= 0 && tmp[j] > x) {
            tmp[j + 1] = tmp[j];
            j--;
        }
        tmp[j + 1] = x;
    }
    return tmp[n / 2];
}

// Energía en la banda de voz. El filtrado es SOLO para medir: el audio que se
// manda a transcribir sigue saliendo en banda completa.
static float energia_dbfs(vad_t *v, const int16_t *frame) {
    float suma = 0.0f;
    for (int i = 0; i < AUDIO_FRAME_MUESTRAS; i++) {
        float m = (float)frame[i] / 32768.0f;
        m = biquad_paso(&v->lp, biquad_paso(&v->hp, m));
        suma += m * m;
    }
    float rms = sqrtf(suma / (float)AUDIO_FRAME_MUESTRAS);
    if (rms < 1e-7f) rms = 1e-7f;  // evita -inf
    return 20.0f * log10f(rms);
}

bool vad_procesar(vad_t *v, const int16_t *frame) {
    v->energia_dbfs = energia_dbfs(v, frame);

    if (!v->calibrado) {
        // El piso se calibra con la MEDIANA de varios frames, no con uno solo:
        // basta que ese único frame caiga en un microsilencio para que el piso
        // quede demasiado abajo y el ruido ambiente pase a estar siempre sobre
        // el umbral. A partir de ahí el VAD nunca ve silencio y se atasca.
        v->cal[v->n_cal++] = v->energia_dbfs;
        if (v->n_cal >= VAD_CALIBRACION_FRAMES) {
            v->piso_dbfs = mediana(v->cal, v->n_cal);
            if (v->piso_dbfs < PISO_MIN_DBFS) v->piso_dbfs = PISO_MIN_DBFS;
            if (v->piso_dbfs > PISO_MAX_DBFS) v->piso_dbfs = PISO_MAX_DBFS;
            v->calibrado = true;
            v->n_cal = 0;
        }
        return false;  // sin piso todavía no se puede decidir nada
    }

    float umbral = v->hablando ? v->piso_dbfs + UMBRAL_BAJADA_DB
                               : v->piso_dbfs + UMBRAL_SUBIDA_DB;
    bool frame_activo = v->energia_dbfs > umbral;

    if (frame_activo) {
        v->frames_voz++;
        // El contador de silencio solo se reinicia con voz CONFIRMADA, no con un
        // frame suelto por encima del umbral. Reiniciarlo con cualquier pico hace
        // que un ruido aislado cada tanto (un clic, el ventilador, un golpe en la
        // mesa) impida para siempre acumular el silencio necesario, y la captura
        // corre hasta el tope de duración.
        if (v->frames_voz >= FRAMES_CONFIRMAR_VOZ) {
            v->hablando = true;
            v->frames_silencio = 0;
        }
    } else {
        v->frames_silencio++;
        v->frames_voz = 0;
        if (v->frames_silencio >= FRAMES_CONFIRMAR_VOZ) v->hablando = false;

        // El piso solo se actualiza en silencio confirmado.
        float alfa = (v->energia_dbfs > v->piso_dbfs) ? ADAPT_SUBIDA : ADAPT_BAJADA;
        v->piso_dbfs += alfa * (v->energia_dbfs - v->piso_dbfs);
        if (v->piso_dbfs < PISO_MIN_DBFS) v->piso_dbfs = PISO_MIN_DBFS;
        if (v->piso_dbfs > PISO_MAX_DBFS) v->piso_dbfs = PISO_MAX_DBFS;
    }

    if (v->hablando) {
        v->ms_hablando += AUDIO_FRAME_MS;
        if (v->ms_hablando >= MAX_HABLA_CONTINUA_MS) {
            recalibrar(v);
            return false;
        }
    } else {
        v->ms_hablando = 0;
    }

    return v->hablando;
}

bool vad_inicio_habla(const vad_t *v) {
    return v->hablando && v->frames_voz == FRAMES_CONFIRMAR_VOZ;
}

bool vad_fin_habla(const vad_t *v, int hangover_ms) {
    return !v->hablando && (v->frames_silencio * AUDIO_FRAME_MS) >= hangover_ms;
}

float vad_energia_dbfs(const vad_t *v) { return v->energia_dbfs; }
float vad_piso_dbfs(const vad_t *v) { return v->piso_dbfs; }
