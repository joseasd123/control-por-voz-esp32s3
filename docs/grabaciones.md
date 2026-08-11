# Grabar tu voz para la wake word

## Lo primero: qué mejora y qué no

**Tus grabaciones NO mejoran el reconocimiento de los comandos.** Los comandos los
transcribe Whisper en Groq, que es independiente del hablante y no se puede
ajustar con audio tuyo. Grabar tu voz sirve **solo** para entrenar la palabra de
activación.

Para mejorar los comandos las palancas son otras, y ya están puestas en el código:

- `groq.idioma: es` explícito — sin eso Whisper a veces detecta portugués.
- `groq.vocabulario` en `config.yaml` — se le pasa a Whisper como `prompt` y
  sesga la transcripción hacia esas palabras. **Esto sube la precisión mucho más
  que cualquier grabación.** Agrega ahí los nombres propios y de programas que
  uses.
- Fuzzy match en el intent local, que tolera "abre chrom" → chrome.

## Qué motor de wake word

| Opción | ¿Se entrena con tu voz? | Español |
|---|---|---|
| **WakeNet** (esp-sr) | **No.** Solo trae palabras prefijadas; una custom es un servicio pago de Espressif que necesita cientos de hablantes | algunas |
| **MultiNet** (esp-sr) | comandos locales, pero **no soporta español**, solo inglés y chino | no |
| **microWakeWord** | **Sí.** TFLite Micro, hecho para ESP32-S3, lo entrenas tú | sí (Piper tiene voces es_ES y es_MX) |

Por eso `firmware/main/wake_word.c` está pensado como hueco para un modelo TFLite
propio, no para esp-sr.

## La regla que decide si esto funciona o no

> **Graba con el micrófono del XIAO, no con tu celular ni el del notebook.**

El mismatch de canal (respuesta en frecuencia del PDM, la caja donde va montado)
destruye el modelo: uno entrenado con audio de celular pierde buena parte del
recall en el micro real. Y graba **con el board ya dentro de su carcasa final**,
porque la caja resuena y filtra.

Por eso la herramienta de grabación usa el mismo enlace que el sistema real:

```bash
python grabaciones/herramientas/grabar_dataset.py --etiqueta hola_chispa
```

## Elegir la palabra

3 o 4 sílabas, fonéticamente distintiva, que no aparezca en conversación normal.

- Mal: "oye esp" (muy corta → falsos positivos), "hola" (aparece todo el día).
- Bien: "hola chispa", "escucha rayo", "oye tornillo".

Evita palabras que empiecen con vocal suave o que suenen parecido a algo que
digas seguido.

## Cuánto grabar

**Positivos: 250–400 clips tuyos.** Cubriendo esta matriz — no 400 clips iguales:

| Variable | Valores |
|---|---|
| Distancia | 0.3 m · 1 m · 2 m · 3–4 m |
| Ángulo | de frente · 45° · 90° · de espaldas |
| Volumen | susurro · normal · gritando desde otra pieza |
| Velocidad | lento · normal · atropellado |
| Fondo | silencio · TV/podcast · música · ventilador · tecleando |
| Momento | mañana recién levantado · tarde · noche · resfriado |

El último no es broma: tu voz de las 8 AM y la de las 11 PM son distintas. Si
solo grabas una, el modelo falla a la otra hora.

**Sintéticos: miles.** Con `piper-sample-generator` y voces es_ES/es_MX generas
la masa del dataset. Tus grabaciones reales son las que lo anclan a tu micro y tu
pieza; los sintéticos son los que le dan volumen.

**Negativos: más importantes que los positivos.** Dos tipos:

1. *Genéricos* — varias horas de habla y ruido. Sirven sets públicos (Common
   Voice en español, AudioSet, música), no necesitan tu micro.
2. *Duros* — y acá está la diferencia real: frases parecidas dichas por ti.
   Para "hola chispa": "hola chico", "hola Cris", "chispa" sola, "hola" sola,
   "escucha". Más 1–2 horas tuyas hablando normal, en llamadas, viendo videos.
   **Cada falso positivo que grabes y etiquetes como negativo es un falso
   positivo menos en producción.**

## Nombrar los archivos

La herramienta lo hace sola con este formato:

```
hola_chispa__d1m__frente__normal__ruido-tv__s03__001.wav
   etiqueta   dist  ángulo  volumen   fondo   sesión  n
```

Vas a agradecerlo cuando quieras saber *en qué condición* falla el modelo.

## Los dos errores que arruinan el entrenamiento

**Split aleatorio.** Si mezclas clips de la misma sesión entre train y test, el
modelo memoriza el ruido de fondo de esa sesión y te reporta 99% de accuracy que
en la vida real es 70%. **Divide por sesión**: deja una sesión completa, grabada
otro día y a otra hora, como test ciego.

**Optimizar accuracy.** El número que importa no es accuracy sino **falsos
positivos por hora** con tu audio real de fondo. Apunta a menos de 1 por hora, y
elige el umbral sobre el test ciego, nunca sobre validación.

## Después de entrenar

El modelo TFLite se integra en `firmware/main/wake_word.c`: ventana deslizante de
~1.5 s, features de espectrograma (40 bandas, stride 10 ms), inferencia y
comparación contra el umbral. La máquina de estados de `main.c` no cambia — ya
llama a `wake_word_procesar()` en cada frame y el pre-roll ya está guardado.

Activarla en caliente, sin reflashear:

```python
enlace.configurar(vad_auto=False, wake_on=True)
```
