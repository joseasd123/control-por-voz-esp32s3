# Arquitectura

## El flujo real

```
ESP (captura y recorta)  →  PC (agente)  →  Groq (piensa)  →  PC o ESP (actúa)
```

Ni el ESP ni el PC "entienden" lenguaje. El único que procesa lenguaje es Groq.
El PC es el que tiene la llave, la lógica y las manos.

## Por qué el audio va por USB y no por WiFi

La versión intuitiva de este proyecto es ESP → WiFi → Groq → HID, sin software en
el PC. Suena mejor de lo que es:

| Problema | Con WiFi desde el ESP | Con USB al PC |
|---|---|---|
| API key | en el flash, se extrae con `esptool read_flash` | en `.env` del PC |
| Depurar | reflashear para cada cambio de lógica | editar un `.py` |
| Red | reconexiones, DNS, TLS, certificados en el device | no hay red |
| Layout de teclado | HID manda scancodes de **posición**; en un teclado es-LA los símbolos salen cambiados | el PC pega desde el portapapeles, a prueba de layout |
| Errores | invisibles | se imprimen |

Además el ESP **ya está enchufado al PC** para poder ser un teclado HID. Usar ese
mismo cable para el audio no cuesta nada y elimina la radio del sistema completo.

## Qué corre en cada lado

**ESP32-S3** (`firmware/`)
- Captura PDM a 16 kHz mono, 20 ms por frame.
- Ring buffer de pre-roll de 500 ms: cuando llega el disparo, el habla ya empezó.
- VAD con piso de ruido adaptativo e histéresis — no es un umbral fijo de
  amplitud, eso se cae con el ventilador o con música de fondo.
- Máquina de estados de captura con corte por silencio, duración máxima y botón.
- USB compuesto: CDC (protocolo binario) + HID (teclado real).
- LED de estado.

**PC** (`agente/`)
- Reensambla el audio, lo manda a Groq Whisper.
- Interpreta: regex → fuzzy → LLM (en ese orden, el LLM solo si hace falta).
- Ejecuta: abrir apps, URLs, pegar texto, mandar teclas.
- Confirma cualquier acción que salga hacia afuera.

**Groq**
- Whisper transcribe. El LLM solo entra en los comandos que no calzan con ningún
  patrón conocido, y su salida pasa por una lista blanca de acciones.

## Decisiones que importan

**El LLM no está en el camino crítico.** El 90% de los comandos son fijos
("sube el volumen", "abre spotify") y se resuelven con una tabla local en
microsegundos. Meter el LLM en todos agregaría latencia, costo y la posibilidad
de que aluciné una acción distinta a la pedida.

**Los envíos hacia afuera siempre se confirman.** El mensaje de WhatsApp queda
escrito en el chat pero el Enter final lo autoriza el usuario. Un reconocimiento
malo mandándole cualquier cosa a un contacto no tiene deshacer.

**El texto se pega, no se tipea.** Instantáneo y a prueba de distribución de
teclado.

**El botón existe aunque haya wake word.** La wake word va a fallar alguna vez;
cuando falla, el botón siempre funciona.

## Orden de construcción

1. **Agente con micrófono del PC.** `--fuente pc --pulsar`. Valida STT, intents y
   acciones sin tocar el firmware. ← *acá estamos*
2. Ajustar `config.yaml`: URL real del aula, rutas de las apps, contactos.
3. Compilar y flashear el firmware, probar el botón.
4. Cambiar a `--fuente esp` y verificar la cadena completa.
5. Afinar VAD y ganancia con el board en su posición final.
6. Wake word propia — ver [grabaciones.md](grabaciones.md).

Los pasos 1-4 dan un sistema usable. El 5 y 6 son pulido.

## Compilar y flashear

```bash
cd firmware && idf.py set-target esp32s3 && idf.py build
```

```bash
idf.py -p COM7 flash
```

Una vez que TinyUSB toma el puerto, el flasheo necesita BOOT+RESET manual. Para
evitarlo:

```bash
python -m agente --bootloader
```

Los logs del ESP salen por UART0 (pines D6/D7 del XIAO, con un USB-TTL) y también
se ven en la consola del agente como líneas `[esp]`.
