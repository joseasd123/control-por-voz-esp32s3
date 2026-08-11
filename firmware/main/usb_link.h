// Enlace USB: dispositivo compuesto CDC (datos) + HID (teclado).
//
// El CDC transporta el protocolo binario de docs/protocolo.md. El HID es un
// teclado real ante el sistema operativo, así que los atajos funcionan aunque el
// agente Python no esté corriendo.
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"
#include "link_proto.h"

// Se llama desde el contexto de TinyUSB cuando llega una trama válida del PC.
// Tiene que devolver rápido: no bloquear ni hacer trabajo pesado acá.
typedef void (*usb_link_rx_cb_t)(uint8_t tipo, const uint8_t *payload, uint16_t largo);

esp_err_t usb_link_init(usb_link_rx_cb_t cb);

// True cuando el host abrió el puerto CDC (DTR activo). Si es false no tiene
// sentido mandar tramas: se pierden.
bool usb_link_conectado(void);

// Manda una trama completa. Thread-safe.
esp_err_t usb_link_enviar(uint8_t tipo, const void *payload, uint16_t largo);

// Teclado HID. `mod` son los modificadores (bit0 Ctrl izq, bit1 Shift izq,
// bit2 Alt izq, bit3 GUI izq, bits 4-7 los derechos), `keys` hasta 6 keycodes
// simultáneos. El release se manda solo después de `duracion_ms`.
esp_err_t usb_link_hid_teclas(uint8_t mod, const uint8_t keys[6], uint16_t duracion_ms);

// Tecla del consumer page (volumen, play/pausa, etc.).
esp_err_t usb_link_hid_multimedia(uint16_t usage);

// Reinicia en modo descarga para poder flashear sin apretar BOOT+RESET.
void usb_link_reiniciar_bootloader(void);
