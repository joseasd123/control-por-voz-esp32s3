# control_por_voz

Agente de IA por voz que ejecuta comandos en el PC, con **XIAO ESP32-S3 Sense**
como micrófono y teclado.

Le hablas en lenguaje natural, y el sistema decide qué hacer y lo hace. El ESP
captura y recorta la voz, la manda por **un solo cable USB** al PC, el PC la
transcribe en Groq, interpreta la intención y ejecuta la acción. El mismo cable USB
expone además un **teclado HID nativo**, así que los atajos (multimedia, Alt+Tab,
Win) salen como teclas reales aunque el agente Python no esté corriendo.

```
XIAO S3 Sense                                        PC (Windows)
┌────────────────────────────┐                ┌───────────────────────────┐
│ mic PDM → I2S 16 kHz       │                │  agente Python            │
│   ↓                        │   USB-CDC      │   ↓                       │
│ ring buffer + pre-roll     │ ──audio PCM──> │  Groq Whisper (STT)       │
│   ↓                        │                │   ↓                       │
│ VAD / wake word / botón    │                │  intents locales          │
│   ↓                        │ <──teclas───   │   ↓ (fallback)            │
│ USB-HID teclado            │   USB-CDC      │  Groq LLM → JSON          │
└────────────────────────────┘                │   ↓                       │
                                              │  ejecutar acción          │
                                              └───────────────────────────┘
```

**Sin WiFi.** La API key vive en el PC, no en el flash. Toda la lógica que vas a
tocar seguido está en Python, se edita sin reflashear.

## Estructura

| Carpeta | Qué hay |
|---|---|
| `firmware/` | Proyecto ESP-IDF 5.5: captura PDM, VAD, protocolo CDC, HID compuesto |
| `agente/` | Agente Python que corre en el PC: STT, intents, ejecución de acciones |
| `docs/` | Arquitectura, protocolo del enlace, guía de grabación de voz |
| `grabaciones/` | Dataset para entrenar la wake word propia (vacío por ahora) |

## Uso diario

Doble clic en **`Control por voz.bat`**. Abre el agente en manos libres con el
ESP y deja la ventana abierta si algo falla, para que se pueda leer el motivo.

Acepta argumentos, así que sirve igual para probar:

```bash
"Control por voz.bat" --simular
"Control por voz.bat" --fuente pc --pulsar
```

Para tenerlo a mano: clic derecho sobre el `.bat` → *Enviar a* → *Escritorio
(crear acceso directo)*.

## Empezar

El orden importa — el agente se puede probar **hoy, sin firmware**, usando el
micrófono del PC:

```bash
cd agente && pip install -r requirements.txt
```

```bash
python -m agente --fuente pc --pulsar
```

Eso valida STT + intents + ejecución de acciones. Cuando eso funcione, se pasa al
firmware y se cambia `--fuente pc` por `--fuente esp`.

Ver [docs/arquitectura.md](docs/arquitectura.md) para el detalle y el orden de
construcción completo.

## Compilar y flashear el firmware

Doble clic en **`Boot agente de voz.bat`**. Hace los cinco pasos en orden:
cierra el agente (tiene el COM tomado), prepara ESP-IDF, compila, pone el board
en modo descarga y flashea en el puerto que haya aparecido.

Si prefieres a mano:

```bash
idf.py set-target esp32s3 && idf.py build
```

Para flashear hay que poner el board en modo descarga. Con el firmware ya
corriendo lo hace el propio agente, sin tocar botones:

```bash
python -m agente --bootloader
```

Si el board está muerto o tiene otro firmware: mantener **BOOT**, tocar
**RESET**, soltar BOOT. En los dos casos aparece un COM nuevo, y ahí:

```bash
idf.py -p COM8 flash
```

> Si escribes tus propios scripts para esto: resuelve la ruta a Python **antes**
> de llamar a `export.bat`. Ese script pone el Python de ESP-IDF al frente del
> PATH, así que después la palabra `python` deja de ser el tuyo y el agente se
> cae con `ModuleNotFoundError: numpy` en un paso que no tiene nada que ver.

> **Después de flashear hay que desenchufar y volver a enchufar el cable.** No es
> opcional y no es un detalle menor: el XIAO se programa por el USB-Serial/JTAG
> interno del chip, y ese periférico se queda con el PHY del USB. El reset por
> software no lo suelta, así que TinyUSB no llega a levantar y el board se ve
> exactamente igual que uno con el firmware roto — enumera como
> `VID_303A&PID_1001` (puerto serie del chip) en vez de `PID_4020` (nuestro
> dispositivo compuesto). Solo un corte de alimentación real lo libera.
>
> Para saber cuál de los dos casos es, sin adivinar:
>
> ```bash
> python -m agente --listar-puertos
> ```

## Por qué va por cable

El enlace es USB y eso es deliberado: **un solo cable alimenta el board, transporta
el audio y expone el teclado HID**. No hay batería que cargar, no hay emparejamiento
y no hay latencia de red — se enchufa y funciona.

La versión inalámbrica está pendiente, y no por el chip: el ESP32-S3 tiene WiFi y BLE
de sobra para esto. Lo que falta es resolver la alimentación, porque hoy no tengo una
fuente ni batería adecuada para el board. Mientras el PC esté al alcance, el cable es
más cómodo que estar pendiente de la carga.

Cuando llegue el momento, el cambio es acotado: el protocolo vive en `link_proto.h`
como framing binario independiente del transporte (magic, tipo, largo, XOR), y toda
la parte USB está aislada en `usb_link.c`. Cambiar el transporte no toca la captura,
el VAD ni el agente.

## Estado

- [x] Esqueleto del proyecto y protocolo del enlace
- [x] Agente Python: STT, intents, acciones, confirmaciones
- [x] Firmware: captura PDM, pre-roll, VAD, CDC+HID
- [ ] Probar firmware en el board real
- [ ] Wake word propia (microWakeWord) — ver [docs/grabaciones.md](docs/grabaciones.md)
