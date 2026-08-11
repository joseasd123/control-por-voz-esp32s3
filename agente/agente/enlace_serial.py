"""Enlace con el ESP32-S3 por USB-CDC.

Reensambla las tramas de audio en frases completas y las entrega al bucle
principal. Reconecta solo si desenchufas el cable.
"""

from __future__ import annotations

import queue
import threading
import time

import serial
from serial.tools import list_ports

from . import protocolo as P
from .config import Config

VID_ESP = 0x303A
PID_ESP = 0x4020


def buscar_puerto(producto: str | None = None) -> str | None:
    """Encuentra el COM del ESP por VID/PID, y si no por el nombre de producto."""
    candidatos = list(list_ports.comports())
    for p in candidatos:
        if p.vid == VID_ESP and p.pid == PID_ESP:
            return p.device
    if producto:
        for p in candidatos:
            texto = f"{p.description} {p.product or ''}"
            if producto.lower() in texto.lower():
                return p.device
    return None


# Los tres PID que puede mostrar el board, y qué significa cada uno. Sin esta
# tabla el diagnóstico es adivinanza: los tres se ven como "un COM más".
_PIDS = {
    0x4020: ("nuestro firmware, listo para usar", True),
    0x1001: ("puerto serie interno del chip — el firmware NO tomó el USB.\n"
             "        Desenchufa y vuelve a enchufar el cable (ver README)", False),
    0x0009: ("modo descarga (ROM) — listo para 'idf.py -p {dev} flash'", False),
}


def puerto_descarga() -> str | None:
    """COM del board listo para que esptool le escriba, o None.

    Es cualquier puerto del ESP que NO sea nuestro firmware: en modo descarga el
    XIAO aparece como ROM (0x0009) si entró por el USB-OTG, o como el serie
    interno del chip (0x1001) si entró por reset de software. Los dos sirven
    para flashear, así que se aceptan ambos en vez de casarse con uno.
    """
    candidatos = [p for p in list_ports.comports()
                  if p.vid == VID_ESP and p.pid != PID_ESP]
    for pid in (0x0009, 0x1001):
        for p in candidatos:
            if p.pid == pid:
                return p.device
    return candidatos[0].device if candidatos else None


def listar_puertos() -> None:
    """Muestra los COM y traduce el PID del ESP a algo accionable."""
    puertos = list(list_ports.comports())
    if not puertos:
        print("no hay ningún puerto serie")
        return
    for p in puertos:
        linea = f"{p.device:6}  {p.description}"
        if p.vid == VID_ESP:
            texto, ok = _PIDS.get(p.pid, (f"PID {p.pid:#06x} desconocido", False))
            marca = "OK " if ok else "-> "
            linea += f"\n        {marca}{texto.format(dev=p.device)}"
        print(linea)


class EnlaceESP:
    def __init__(self, cfg: Config, puerto: str | None = None) -> None:
        enlace = cfg.get("enlace", {})
        self.producto = enlace.get("producto_usb")
        self.puerto = puerto or enlace.get("puerto") or buscar_puerto(self.producto)
        self.baudios = enlace.get("baudios", 115200)
        self.ser: serial.Serial | None = None
        self.cola: queue.Queue = queue.Queue()
        self._parser = P.Parser()
        self._hilo: threading.Thread | None = None
        self._corriendo = False
        self._capturando = False
        self._buffer = bytearray()
        self._origen = P.Origen.BOTON
        self._sample_rate = 16000

    def abrir(self) -> None:
        if not self.puerto:
            raise RuntimeError(self._por_que_no_esta())
        # El baudrate es irrelevante en CDC (es USB, no una UART real) pero
        # pyserial lo exige igual.
        self.ser = serial.Serial(self.puerto, self.baudios, timeout=0.1)
        self._corriendo = True
        self._hilo = threading.Thread(target=self._leer, daemon=True)
        self._hilo.start()
        print(f"[esp] conectado en {self.puerto}")

    def _por_que_no_esta(self) -> str:
        """Mensaje de error que dice qué hacer, no solo qué falló.

        El caso más común no es "no está enchufado" sino "está enchufado pero
        recién lo flasheaste y le falta el corte de corriente". Los dos se ven
        igual desde acá si uno solo mira que no hay puerto.
        """
        otros = [p for p in list_ports.comports() if p.vid == VID_ESP]
        for p in otros:
            if p.pid == 0x1001:
                return (
                    f"el ESP está en {p.device} pero como puerto serie interno del chip: "
                    "el firmware no alcanzó a tomar el USB.\n"
                    "  -> Desenchufa el cable y vuelve a enchufarlo. Pasa siempre "
                    "después de flashear."
                )
            if p.pid == 0x0009:
                return (
                    f"el ESP está en {p.device} en modo descarga, esperando que lo flasheen.\n"
                    "  -> Desenchufa y vuelve a enchufar para que arranque el firmware."
                )
        vistos = ", ".join(f"{p.device} {p.description}" for p in list_ports.comports())
        return (
            "no encontré el ESP. Enchúfalo, o fija el COM en config.yaml (enlace.puerto).\n"
            f"  Puertos vistos: {vistos or 'ninguno'}"
        )

    def cerrar(self) -> None:
        self._corriendo = False
        if self._hilo:
            self._hilo.join(timeout=1.0)
        if self.ser and self.ser.is_open:
            self.ser.close()

    # --- lectura ------------------------------------------------------------

    def _leer(self) -> None:
        while self._corriendo:
            try:
                datos = self.ser.read(4096)
            except (serial.SerialException, OSError) as e:
                print(f"[esp] se cayó el puerto: {e}")
                self._reconectar()
                continue
            if not datos:
                continue
            for trama in self._parser.alimentar(datos):
                self._procesar(trama)

    def _reconectar(self) -> None:
        if self.ser:
            try:
                self.ser.close()
            except Exception:
                pass
        # Al reconectar se descarta lo que quedó a medias: mezclar audio de dos
        # sesiones da una transcripción sin sentido.
        self._capturando = False
        self._buffer.clear()
        self._parser = P.Parser()

        while self._corriendo:
            time.sleep(1.0)
            puerto = buscar_puerto(self.producto) or self.puerto
            try:
                self.ser = serial.Serial(puerto, self.baudios, timeout=0.1)
                self.puerto = puerto
                print(f"[esp] reconectado en {puerto}")
                return
            except (serial.SerialException, OSError):
                continue

    def _procesar(self, trama: P.Trama) -> None:
        t = trama.tipo
        if t == P.Tipo.HELLO:
            print(f"[esp] firmware {trama.payload.decode('utf-8', 'replace')}")
        elif t == P.Tipo.LOG:
            print(f"[esp] {trama.payload.decode('utf-8', 'replace').rstrip()}")
        elif t == P.Tipo.AUDIO_INICIO:
            sr, origen, preroll = P.desempaquetar_audio_inicio(trama.payload)
            self._sample_rate = sr
            self._origen = origen
            self._capturando = True
            self._buffer = bytearray()
            print(f"[esp] captura ({origen.name.lower()}, pre-roll {preroll} ms)")
        elif t == P.Tipo.AUDIO_DATOS:
            if self._capturando:
                self._buffer.extend(trama.payload)
        elif t == P.Tipo.AUDIO_FIN:
            total, motivo = P.desempaquetar_audio_fin(trama.payload)
            if self._capturando:
                self._capturando = False
                segundos = len(self._buffer) / 2 / self._sample_rate
                if motivo == P.MotivoFin.ABORTADO:
                    print("[esp] captura abortada, la descarto")
                elif segundos < 0.3:
                    print(f"[esp] captura muy corta ({segundos:.2f} s), la descarto")
                else:
                    self.cola.put((bytes(self._buffer), self._sample_rate))
                self._buffer = bytearray()

    # --- escritura ----------------------------------------------------------

    def _enviar(self, tipo: int, payload: bytes = b"") -> None:
        if not self.ser or not self.ser.is_open:
            return
        try:
            self.ser.write(P.empaquetar(tipo, payload))
        except (serial.SerialException, OSError) as e:
            print(f"[esp] no pude escribir: {e}")

    def set_estado(self, estado: P.Estado) -> None:
        self._enviar(P.Tipo.SET_ESTADO, bytes([int(estado)]))

    def hid_teclas(self, modificador: int, keycodes: list[int]) -> None:
        self._enviar(P.Tipo.HID_TECLAS, P.empaquetar_hid_teclas(modificador, keycodes))

    def hid_multimedia(self, usage: int) -> None:
        self._enviar(P.Tipo.HID_MULTIMEDIA, bytes([usage & 0xFF, (usage >> 8) & 0xFF]))

    def configurar(self, vad_auto: bool, wake_on: bool) -> None:
        self._enviar(P.Tipo.CONFIG, bytes([int(vad_auto), int(wake_on), 0, 0]))

    def reiniciar_bootloader(self) -> None:
        self._enviar(P.Tipo.BOOTLOADER)

    # --- interfaz común con FuentePC ---------------------------------------

    def escuchar(self):
        """Generador infinito de (pcm, sample_rate)."""
        while True:
            yield self.cola.get()
