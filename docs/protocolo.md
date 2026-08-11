# Protocolo del enlace USB-CDC

Enlace binario entre el firmware y el agente Python. Definido una sola vez acá y
espejado en `firmware/main/link_proto.h` y `agente/agente/protocolo.py` — si
cambias uno, cambia los tres.

## Trama

```
┌──────┬──────┬──────┬──────────┬───────────────┬──────┐
│ 0xA5 │ 0x5A │ tipo │ largo LE │    payload    │ xor  │
│  1B  │  1B  │  1B  │    2B    │  0..1024 B    │  1B  │
└──────┴──────┴──────┴──────────┴───────────────┴──────┘
```

- `largo` es uint16 little-endian, solo del payload.
- `xor` = XOR de `tipo`, los 2 bytes de `largo`, y todo el payload.
- El receptor resincroniza buscando el magic `A5 5A`; una trama con XOR malo se
  descarta entera y se sigue buscando magic. Nunca se bloquea esperando.

## Tipos ESP → PC

| Cód | Nombre | Payload |
|---|---|---|
| `0x01` | `HELLO` | ascii: versión de firmware |
| `0x02` | `AUDIO_INICIO` | `u32` sample_rate, `u8` origen, `u16` preroll_ms |
| `0x03` | `AUDIO_DATOS` | PCM 16-bit LE mono |
| `0x04` | `AUDIO_FIN` | `u32` total_muestras, `u8` motivo |
| `0x05` | `LOG` | ascii |
| `0x06` | `ESTADO` | `u8` estado actual |
| `0x07` | `PONG` | vacío |

`origen`: 0 botón · 1 wake word · 2 VAD automático
`motivo` de fin: 0 silencio · 1 duración máxima · 2 botón soltado · 3 abortado

## Tipos PC → ESP

| Cód | Nombre | Payload |
|---|---|---|
| `0x80` | `SET_ESTADO` | `u8` estado (mueve el LED) |
| `0x81` | `HID_TECLAS` | `u8` modificador, `u8[6]` keycodes |
| `0x82` | `HID_MULTIMEDIA` | `u16` usage code del consumer page |
| `0x83` | `PING` | vacío |
| `0x84` | `CONFIG` | `u8` vad_auto, `u8` wake_on, `i16` umbral_dbfs |
| `0x85` | `BOOTLOADER` | vacío — reinicia en modo descarga |

`HID_TECLAS` con todo en cero suelta las teclas. El firmware siempre manda el
release automáticamente después de cada pulsación, no hace falta pedirlo.

## Estados (LED)

| Val | Estado | LED |
|---|---|---|
| 0 | `IDLE` | apagado |
| 1 | `ESCUCHANDO` | fijo |
| 2 | `ENVIANDO` | parpadeo rápido |
| 3 | `PENSANDO` | respiración |
| 4 | `OK` | 2 flashes y vuelve a IDLE |
| 5 | `ERROR` | 4 flashes rápidos |
| 6 | `CONFIRMAR` | parpadeo lento — el agente espera un sí/no |

## Notas de implementación

**Los logs no pueden ir crudos por CDC**, corromperían el stream binario. El
firmware desvía `ESP_LOG` a UART0 (pines D6/D7 del XIAO, con un USB-TTL barato) y
además los duplica como tramas `LOG` para que el agente Python los muestre.

**El flasheo requiere BOOT+RESET manual** una vez que TinyUSB toma el puerto. Para
evitarlo, el agente puede mandar `BOOTLOADER` (`0x85`) y el ESP se reinicia solo
en modo descarga:

```bash
python -m agente --bootloader
```
