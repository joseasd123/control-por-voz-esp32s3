# Comandos

Todos empiezan con la wake word **`oye grok`**. La lista de variantes está en
`agente/config.yaml` → `wake_palabras`, con la medición de por qué es esa y no
otra.

En manos libres (`--manos-libres`) la wake word no es opcional: el ESP dispara
con cualquier voz, y lo único que separa un comando de una conversación es que
la frase empiece con ella. Con botón sí es opcional — el botón es el disparador.

## Sin wake word: `sube` y `baja`

| Dices | Hace |
|---|---|
| **sube** | rueda del mouse hacia arriba |
| **baja** | rueda del mouse hacia abajo |

Son las únicas dos que funcionan sueltas, sin decir `oye grok`. Para leer no
sirve de otra forma: decir la wake word antes de cada vuelta de rueda hace que
nadie lo use.

Lo que las hace seguras es que el match es **exacto sobre la transcripción
completa** — la frase tiene que ser esa palabra, no contenerla. Con la regla de
"contiene", `ya bajo` y `baja la temperatura` disparaban.

### Por qué hay una lista de deformaciones y no un umbral

Whisper escribe distinto una palabra corta y suelta cada vez. Medido sobre una
sesión real con el ESP, antes de enumerar las variantes:

```
sube  ->  Sube.✓  ¡Súbe!✓  Sue.×3  Suve.        5 de 9
baja  ->  Baja.✓  Waha×3   Vaja.                4 de 8
```

El punto final **no** es el problema: la normalización se come signos, tildes y
mayúsculas antes de comparar, y `Sube.` y `¡Súbe!` funcionaron las dos veces.

Lo que decide el diseño es que `Waha` contra `baja` da **0.50** de parecido, por
debajo del piso de falsos positivos (0.75, donde viven `sabe`, `supe`, `bajo`,
`caja`). Ningún umbral difuso atrapa `Waha` sin dejar entrar palabras reales, así
que las deformaciones van enumeradas en `palabras_libres`.

`up` y `down` se probaron y salieron peor —`OPP`, `¡Hop!`, `Dawn`, `Don`,
`Da un…`— y encima `Don` es una palabra real. Quedaron descartadas.

### Reglas para agregar palabras libres

1. **Solo acciones reversibles.** Si se equivoca, la palabra contraria tiene que
   deshacerlo. Nada de cerrar, borrar ni enviar — esas siguen pidiendo `oye grok`.
2. **Solo no-palabras.** `sue`, `suve`, `waha` y `vaja` no significan nada en
   español, así que nadie las dice suelta. Palabras reales no, aunque suenen
   parecido. Por eso tampoco están `arriba` ni `abajo`, que funcionan pero con
   `oye grok`: `abajo` suelto es una respuesta normal a "¿dónde está?".

Las deformaciones van **en los dos lados**: `palabras_libres` decide si la
captura se escucha sin wake word, y los `patrones` del intent de scroll deciden
qué hace. `tests/test_palabras_libres.py` verifica que cuadren.

`sube el volumen` sigue siendo el volumen: no calza con el patrón anclado
`^sube$`, sigue de largo y lo agarra el intent de multimedia. La cantidad de
vueltas por comando es `comportamiento.scroll_cantidad` (3).

## Los que ya funcionan

| Dices | Hace |
|---|---|
| oye grok, **ábreme firefox y entra al aula virtual** | abre Firefox en la URL del aula |
| oye grok, **entra a youtube** | abre el sitio en el navegador por defecto |
| oye grok, **abre la calculadora** | lanza el programa |
| oye grok, **dile a claude que revise el vad** | pega el texto en la ventana de **Claude Code** y lo envía |
| oye grok, **dile a claude web que busque cómo funciona un motor stirling** | abre `claude.ai/new` en el navegador |
| oye grok, **escríbele a oscar que juguemos en la tarde** | abre WhatsApp Web, busca el chat, escribe — **y pide confirmación antes de enviar** |
| oye grok, **busca recetas de pan** | búsqueda en Google |
| oye grok, **ponme en youtube música para estudiar** | búsqueda en YouTube |
| oye grok, **escribe** *…lo que sea* | pega ese texto donde esté el cursor |
| **sube** / **baja** *(sin wake word)* | rueda del mouse |
| oye grok, **sube el volumen** / bájalo / silencio | teclas multimedia |
| oye grok, **pausa** / siguiente canción | control de reproducción |
| oye grok, **cambia de ventana** / cierra la ventana / muestra el escritorio | atajos |
| oye grok, **nueva pestaña** / cierra la pestaña | atajos del navegador |
| oye grok, **toma una captura** | Win+Shift+S |
| oye grok, **bloquea el pc** | Win+L |
| oye grok, **cancela** | no hace nada |

Lo que no calce con ninguno de estos cae al LLM, que solo puede devolver una
acción de la lista blanca (`acciones_permitidas` en el config). Si inventa
cualquier otra cosa, se descarta sin ejecutar.

## Probar sin hablar

```bash
python -m agente --texto "oye grok abre firefox" --simular
```

`--simular` interpreta pero no ejecuta. Es la forma rápida de afinar patrones:
un ciclo de prueba dura menos de un segundo.

## Agregar un comando

**Si es una frase fija** — agrégala a un intent con `frases`, el fuzzy match la
tolera con variaciones:

```yaml
- nombre: abrir_gestor
  accion: teclas
  params: {combo: "ctrl+shift+esc"}
  frases: [abre el administrador de tareas, muestra los procesos]
```

**Si lleva parámetros** — usa `patrones` con grupos con nombre; cada grupo se
convierte en un parámetro de la acción:

```yaml
- nombre: subir_n
  accion: multimedia
  params: {tecla: subir_volumen}
  patrones:
    - 'sube el volumen (?P<repetir>\d+) veces'
```

Los patrones corren sobre el texto **normalizado**: minúsculas, sin tildes, sin
signos. Escribe `pestana`, no `pestaña`.

**Si necesita lógica nueva** — agrega un método a `Ejecutor` en `acciones.py`. El
nombre del método es el nombre de la acción, el despacho es automático. Acuérdate
de sumarla a `acciones_permitidas` si quieres que el LLM también pueda usarla.

## Agregar una app o un sitio

```yaml
apps:
  obsidian:
    comando: ["C:/Users/Jose/AppData/Local/Obsidian/Obsidian.exe"]
    alias: [las notas, mis notas]

sitios:
  notas u:
    url: https://...
    alias: [la u, universidad]
```

Los `alias` son cómo lo dices tú de verdad, no el nombre oficial. Agrega también
la palabra al `groq.vocabulario` para que Whisper la transcriba bien.

## Cuando algo falla

| Síntoma | Causa habitual |
|---|---|
| Transcribe mal un nombre propio | falta en `groq.vocabulario` |
| "no conozco la app X" | falta en `apps`, o el ejecutable no está en el PATH |
| Corta la frase por la mitad | `CPV_HANGOVER_MS` muy bajo (sube a 900–1000) |
| Se pierde la primera palabra | `CPV_PREROLL_MS` muy bajo |
| WhatsApp escribe en el lugar equivocado | `comportamiento.esperas` muy cortas |
| "sube"/"baja" no mueven la página | el cursor no estaba sobre el contenido; el agente lo centra solo, pero si la ventana no está al frente la rueda va a otra parte |
| El scroll se queda corto | `comportamiento.scroll_cantidad`, o la app anima el scroll y se come pasos |
| Todo suena distorsionado | `CPV_GANANCIA_DIGITAL` muy alta, está saturando |
