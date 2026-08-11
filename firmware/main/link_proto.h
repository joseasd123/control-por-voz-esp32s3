// Protocolo del enlace USB-CDC entre el firmware y el agente Python.
// Espejo de agente/agente/protocolo.py — ver docs/protocolo.md.
#pragma once

#include <stdint.h>

#define LINK_MAGIC_0 0xA5
#define LINK_MAGIC_1 0x5A

// Cabecera: magic(2) + tipo(1) + largo(2) ; cola: xor(1)
#define LINK_CABECERA_LEN 5
#define LINK_COLA_LEN 1
#define LINK_PAYLOAD_MAX 1024

// ESP -> PC
#define LINK_HELLO 0x01
#define LINK_AUDIO_INICIO 0x02
#define LINK_AUDIO_DATOS 0x03
#define LINK_AUDIO_FIN 0x04
#define LINK_LOG 0x05
#define LINK_ESTADO 0x06
#define LINK_PONG 0x07

// PC -> ESP
#define LINK_SET_ESTADO 0x80
#define LINK_HID_TECLAS 0x81
#define LINK_HID_MULTIMEDIA 0x82
#define LINK_PING 0x83
#define LINK_CONFIG 0x84
#define LINK_BOOTLOADER 0x85

// Por qué arrancó la captura
typedef enum {
    ORIGEN_BOTON = 0,
    ORIGEN_WAKE = 1,
    ORIGEN_VAD = 2,
} origen_captura_t;

// Por qué terminó la captura
typedef enum {
    FIN_SILENCIO = 0,
    FIN_MAX_DURACION = 1,
    FIN_BOTON = 2,
    FIN_ABORTADO = 3,
} motivo_fin_t;

typedef enum {
    ESTADO_IDLE = 0,
    ESTADO_ESCUCHANDO = 1,
    ESTADO_ENVIANDO = 2,
    ESTADO_PENSANDO = 3,
    ESTADO_OK = 4,
    ESTADO_ERROR = 5,
    ESTADO_CONFIRMAR = 6,
} estado_t;
