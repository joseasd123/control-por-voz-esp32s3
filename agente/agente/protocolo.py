"""Protocolo del enlace USB-CDC.

Espejo de firmware/main/link_proto.h — ver docs/protocolo.md. Si cambias uno,
cambia los tres.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from enum import IntEnum
from typing import Iterator

MAGIC = b"\xa5\x5a"
CABECERA_LEN = 5
PAYLOAD_MAX = 1024


class Tipo(IntEnum):
    # ESP -> PC
    HELLO = 0x01
    AUDIO_INICIO = 0x02
    AUDIO_DATOS = 0x03
    AUDIO_FIN = 0x04
    LOG = 0x05
    ESTADO = 0x06
    PONG = 0x07
    # PC -> ESP
    SET_ESTADO = 0x80
    HID_TECLAS = 0x81
    HID_MULTIMEDIA = 0x82
    PING = 0x83
    CONFIG = 0x84
    BOOTLOADER = 0x85


class Estado(IntEnum):
    IDLE = 0
    ESCUCHANDO = 1
    ENVIANDO = 2
    PENSANDO = 3
    OK = 4
    ERROR = 5
    CONFIRMAR = 6


class Origen(IntEnum):
    BOTON = 0
    WAKE = 1
    VAD = 2


class MotivoFin(IntEnum):
    SILENCIO = 0
    MAX_DURACION = 1
    BOTON = 2
    ABORTADO = 3


@dataclass
class Trama:
    tipo: int
    payload: bytes


def _xor(tipo: int, largo: int, payload: bytes) -> int:
    x = tipo ^ (largo & 0xFF) ^ ((largo >> 8) & 0xFF)
    for b in payload:
        x ^= b
    return x


def empaquetar(tipo: int, payload: bytes = b"") -> bytes:
    if len(payload) > PAYLOAD_MAX:
        raise ValueError(f"payload de {len(payload)} B, el máximo es {PAYLOAD_MAX}")
    largo = len(payload)
    return MAGIC + bytes([tipo]) + struct.pack("<H", largo) + payload + bytes([_xor(tipo, largo, payload)])


class Parser:
    """Parser incremental que resincroniza solo.

    Si se pierde un byte o entra basura, vuelve a buscar el magic en vez de
    quedarse esperando un largo inventado. Nunca bloquea.
    """

    def __init__(self) -> None:
        self._buf = bytearray()

    def alimentar(self, datos: bytes) -> Iterator[Trama]:
        self._buf.extend(datos)
        while True:
            i = self._buf.find(MAGIC)
            if i < 0:
                # Conserva el último byte: puede ser la mitad de un magic partido
                # entre dos lecturas del puerto.
                if len(self._buf) > 1:
                    del self._buf[: len(self._buf) - 1]
                return
            if i > 0:
                del self._buf[:i]
            if len(self._buf) < CABECERA_LEN + 1:
                return

            tipo = self._buf[2]
            largo = struct.unpack_from("<H", self._buf, 3)[0]
            if largo > PAYLOAD_MAX:
                del self._buf[:2]  # magic falso, sigue buscando
                continue
            total = CABECERA_LEN + largo + 1
            if len(self._buf) < total:
                return

            payload = bytes(self._buf[CABECERA_LEN : CABECERA_LEN + largo])
            recibido = self._buf[total - 1]
            del self._buf[:total]
            if recibido == _xor(tipo, largo, payload):
                yield Trama(tipo, payload)
            # checksum malo: la trama se descarta y seguimos con la siguiente


def desempaquetar_audio_inicio(p: bytes) -> tuple[int, Origen, int]:
    sample_rate, origen, preroll_ms = struct.unpack("<IBH", p[:7])
    return sample_rate, Origen(origen), preroll_ms


def desempaquetar_audio_fin(p: bytes) -> tuple[int, MotivoFin]:
    total, motivo = struct.unpack("<IB", p[:5])
    return total, MotivoFin(motivo)


def empaquetar_hid_teclas(modificador: int, keycodes: list[int]) -> bytes:
    keys = (keycodes + [0] * 6)[:6]
    return bytes([modificador]) + bytes(keys)
