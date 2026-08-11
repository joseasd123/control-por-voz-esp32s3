"""Micrófono del PC como fuente de audio.

Sirve para desarrollar toda la cadena (STT → intents → acciones) antes de tener
el firmware andando. El VAD replica el del firmware para que el comportamiento
sea el mismo y puedas afinar los umbrales acá, que es mucho más rápido que
reflashear.
"""

from __future__ import annotations

import math
import queue
import sys

try:
    import msvcrt  # Windows: permite cortar la captura con una tecla
except ImportError:
    msvcrt = None

import numpy as np
import sounddevice as sd

from . import protocolo as P

SAMPLE_RATE = 16000
FRAME_MS = 20
FRAME_MUESTRAS = SAMPLE_RATE * FRAME_MS // 1000

UMBRAL_SUBIDA_DB = 9.0
UMBRAL_BAJADA_DB = 5.0
FRAMES_CONFIRMAR = 3
ADAPT_SUBIDA = 0.02
ADAPT_BAJADA = 0.25

# El VAD mide la energía SOLO en esta banda, no en todo el espectro.
#
# Un ventilador de PC es casi todo retumbe por debajo de 300 Hz, y el ruido de
# cuantización del micrófono PDM se concentra arriba. Medir en banda ancha mete
# los dos en la cuenta y hace que la voz apenas sobresalga del ruido: el VAD no
# distingue cuándo terminaste de hablar aunque Whisper transcriba perfecto,
# porque Whisper sí filtra y el VAD no.
#
# Entre 300 y 3400 Hz está el grueso de la inteligibilidad de la voz (es la
# banda del teléfono de toda la vida) y muy poco del ventilador.
VAD_BANDA_HZ = (300.0, 3400.0)

# El piso se calibra con la MEDIANA de estos frames, no con uno solo. Con un solo
# frame basta que ese frame caiga en un microsilencio para que el piso quede
# demasiado abajo; a partir de ahí el ruido ambiente queda siempre por encima del
# umbral, el VAD nunca ve silencio, y como el piso solo se adapta en silencio, ya
# no se recupera nunca: toda captura dura hasta el máximo.
CALIBRACION_FRAMES = 15  # 300 ms

# Segunda red: si el VAD dice "hablando" sin parar más de esto, algo se atascó
# (entró un ruido continuo nuevo). Se recalibra en vez de quedarse trabado.
MAX_HABLA_CONTINUA_MS = 4000


class VAD:
    """Misma lógica que firmware/main/vad.c: piso adaptativo + histéresis."""

    def __init__(self) -> None:
        self.piso = -60.0
        self.energia = -90.0
        self.hablando = False
        self.n_voz = 0
        self.n_silencio = 0
        self.calibrado = False
        self.ms_hablando = 0
        self.max_silencio = 0  # racha de silencio más larga vista, para diagnóstico
        self._cal: list[float] = []
        self._recientes: list[float] = []  # energías de los últimos 2 s
        self._mascara = None   # bins de la banda de voz, se calcula una vez

    def _recalibrar(self) -> None:
        self.calibrado = False
        self.hablando = False
        self.n_voz = 0
        self.n_silencio = 0
        self.ms_hablando = 0
        self._cal = []

    def _energia_banda(self, m: np.ndarray) -> float:
        """RMS en dBFS de la banda de voz.

        Se hace anulando los bins fuera de banda y reconstruyendo: es exacto y
        no hay que pelearse con normalizaciones. Son 320 muestras 50 veces por
        segundo, el costo es irrelevante.
        """
        X = np.fft.rfft(m)
        if self._mascara is None or len(self._mascara) != len(X):
            f = np.fft.rfftfreq(len(m), 1.0 / SAMPLE_RATE)
            self._mascara = (f >= VAD_BANDA_HZ[0]) & (f <= VAD_BANDA_HZ[1])
        y = np.fft.irfft(X * self._mascara, n=len(m))
        rms = math.sqrt(float(np.mean(y * y)))
        return 20.0 * math.log10(max(rms, 1e-7))

    def procesar(self, frame: np.ndarray) -> bool:
        m = frame.astype(np.float32) / 32768.0
        self.energia = self._energia_banda(m)

        if not self.calibrado:
            self._cal.append(self.energia)
            if len(self._cal) >= CALIBRACION_FRAMES:
                self.piso = sorted(self._cal)[len(self._cal) // 2]
                self.piso = min(max(self.piso, -75.0), -25.0)
                self.calibrado = True
                self._cal = []
            # Sin piso todavía no se puede decidir nada.
            return False

        umbral = self.piso + (UMBRAL_BAJADA_DB if self.hablando else UMBRAL_SUBIDA_DB)
        if self.energia > umbral:
            self.n_voz += 1
            # El contador de silencio solo se reinicia con voz CONFIRMADA, no con
            # un frame suelto por encima del umbral. Reiniciarlo con cualquier
            # pico hace que un ruido aislado cada tanto —un clic del mouse, el
            # ventilador, un golpe en el escritorio— impida para siempre acumular
            # el silencio necesario, y la captura corre hasta el tope.
            if self.n_voz >= FRAMES_CONFIRMAR:
                self.hablando = True
                self.n_silencio = 0
        else:
            self.n_silencio += 1
            self.n_voz = 0
            if self.n_silencio >= FRAMES_CONFIRMAR:
                self.hablando = False
            alfa = ADAPT_SUBIDA if self.energia > self.piso else ADAPT_BAJADA
            self.piso += alfa * (self.energia - self.piso)
            self.piso = min(max(self.piso, -75.0), -25.0)

        # Red de seguridad contra un piso mal calibrado hacia abajo: el piso no
        # puede quedar muy por debajo del frame más silencioso de los últimos
        # 2 s. Si quedó bajo, el ambiente supera el umbral, todo parece voz y la
        # captura no termina nunca. Esto lo corrige solo en 2 s, sin esperar al
        # anti-atasco de 4 s y sin tocar el caso normal.
        self._recientes.append(self.energia)
        if len(self._recientes) > 100:
            self._recientes.pop(0)
        if len(self._recientes) >= 25:
            minimo = min(self._recientes)
            if self.piso < minimo - 6.0:
                self.piso = minimo - 6.0

        self.max_silencio = max(getattr(self, "max_silencio", 0), self.n_silencio)

        if self.hablando:
            self.ms_hablando += FRAME_MS
            if self.ms_hablando >= MAX_HABLA_CONTINUA_MS:
                self._recalibrar()
                return False
        else:
            self.ms_hablando = 0

        return self.hablando

    def fin_habla(self, hangover_ms: int) -> bool:
        return not self.hablando and self.n_silencio * FRAME_MS >= hangover_ms

    def calibrar_desde(self, frames: list) -> None:
        """Fija el piso a partir de un bloque de audio ambiente ya grabado.

        Usa el percentil 25 de una ventana larga en vez de la mediana de 300 ms:
        el golpe de la tecla Enter entra al micrófono justo antes de empezar a
        grabar y, con una ventana corta, desplaza el piso 15 dB hacia arriba. Con
        el piso alto la voz no llega al umbral, el VAD nunca ve habla y la
        captura corre hasta el tope.
        """
        if not frames:
            return
        energias = sorted(self._energia_banda(f.astype(np.float32) / 32768.0) for f in frames)
        # Mediana, no percentil bajo. Sobre una ventana de ~2 s el golpe de la
        # tecla son 5-10 frames de 95, así que la mediana ya lo ignora. Un
        # percentil 25 además sesga el piso hacia abajo, y un piso bajo es peor
        # que uno alto: deja el ambiente por encima del umbral, el VAD cree que
        # hablas todo el rato y no corta nunca.
        self.piso = energias[len(energias) // 2]
        self.piso = min(max(self.piso, -75.0), -25.0)
        self.calibrado = True
        self._cal = []


def listar_microfonos() -> None:
    print("Micrófonos disponibles (usa --micro <índice>):\n")
    por_defecto = sd.default.device[0]
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] < 1:
            continue
        api = sd.query_hostapis(d["hostapi"])["name"]
        marca = " <- por defecto" if i == por_defecto else ""
        print(f"  {i:2d}  {d['name']}  [{api}]{marca}")
    print(
        "\nOjo: si aparece 'usb uac', ese ES el ESP32 haciendo de micrófono USB.\n"
        "Comprueba el nivel con --test-mic antes de culpar al modelo de IA: casi\n"
        "siempre el problema es el audio de entrada, no el reconocedor."
    )


def resolver_microfono(valor: str | None) -> int | str | None:
    """Acepta un índice ('3') o un trozo del nombre ('headset')."""
    if valor is None:
        return None
    if valor.isdigit():
        return int(valor)
    return valor


def test_microfono(micro: str | None = None, segundos: float = 4.0) -> int:
    """Graba y mide, sin llamar a Groq. Para saber si el problema es el audio."""
    from .audio_util import analizar

    dispositivo = resolver_microfono(micro)
    info = sd.query_devices(dispositivo, "input") if dispositivo is not None else sd.query_devices(kind="input")
    print(f"Micrófono: {info['name']}")
    print(f"\n1) Quédate CALLADO {segundos:.0f} s (mido el ruido de fondo)...")
    input("   Enter para empezar ")
    silencio = sd.rec(int(segundos * SAMPLE_RATE), samplerate=SAMPLE_RATE,
                      channels=1, dtype="int16", device=dispositivo)
    sd.wait()

    print(f"\n2) Ahora di «abre firefox» un par de veces durante {segundos:.0f} s...")
    input("   Enter para empezar ")
    habla = sd.rec(int(segundos * SAMPLE_RATE), samplerate=SAMPLE_RATE,
                   channels=1, dtype="int16", device=dispositivo)
    sd.wait()

    d_sil = analizar(silencio.tobytes(), SAMPLE_RATE)
    d_hab = analizar(habla.tobytes(), SAMPLE_RATE)
    snr = d_hab.voz_dbfs - d_sil.voz_dbfs

    print(f"\n  ruido de fondo : {d_sil.voz_dbfs:.0f} dBFS")
    print(f"  tu voz         : {d_hab.voz_dbfs:.0f} dBFS  (pico {d_hab.pico_dbfs:.0f})")
    print(f"  SNR            : {snr:.0f} dB")

    print()
    # El agente aplica resta espectral de ruido, que vale ~8 dB medidos. Lo que
    # importa para transcribir es el SNR resultante, no el crudo.
    efectivo = snr + 8
    if efectivo >= 25:
        print(f"  ✔ bien (≈{efectivo:.0f} dB tras la reducción de ruido del agente)")
    elif efectivo >= 18:
        print(f"  ~ justo (≈{efectivo:.0f} dB tras la reducción de ruido).")
        print("    Funciona, pero acércate al micrófono si falla seguido.")
    else:
        print(f"  ✘ INSUFICIENTE (≈{efectivo:.0f} dB incluso tras la reducción).")

    # El piso de ruido es el número que decide, y en un mic PDM casi nunca se
    # arregla hablando más fuerte.
    if d_sil.voz_dbfs > -45:
        print(f"\n    El piso de ruido está en {d_sil.voz_dbfs:.0f} dBFS; un micrófono sano")
        print("    anda por -60/-70. Eso es ruido del propio micrófono, no del ambiente.")
        print("    Por orden de impacto:")
        print("      1. Habla a 5-10 cm. Duplicar la distancia cuesta 6 dB de señal.")
        print("      2. Aleja la placa de la fuente USB y de cualquier cable de datos.")
        print("      3. En el firmware: filtro pasa-altos y captura a 48 kHz decimando")
        print("         a 16 kHz, que filtra mejor el ruido de cuantización del PDM.")
    if d_hab.pico_dbfs < -25:
        print("    El nivel está bajo: súbelo en Configuración > Sonido > Entrada.")
    if d_hab.pico_dbfs > -1.5:
        print("    Está saturando: bájale el nivel de entrada en Windows.")
    return 0


class FuentePC:
    """Interfaz igual a EnlaceESP, para poder intercambiarlas sin tocar el bucle."""

    def __init__(
        self,
        pulsar: bool = True,
        hangover_ms: int = 1000,
        hangover_max_ms: int = 4000,
        hangover_desde_ms: int = 2000,
        hangover_hasta_ms: int = 8000,
        min_ms: int = 400,
        max_ms: int = 30000,
        preroll_ms: int = 500,
        dispositivo: int | str | None = None,
    ) -> None:
        self.pulsar = pulsar
        self.hangover_ms = hangover_ms
        self.hangover_max_ms = max(hangover_max_ms, hangover_ms)
        self.hangover_desde_ms = hangover_desde_ms
        self.hangover_hasta_ms = max(hangover_hasta_ms, hangover_desde_ms + 1)
        self.min_ms = min_ms
        self.max_ms = max_ms
        self.preroll_frames = max(1, preroll_ms // FRAME_MS)
        self.dispositivo = dispositivo
        self._cola: queue.Queue = queue.Queue()

    def hangover(self, ms: int) -> int:
        """Hangover progresivo: crece con la duración de la frase.

        Una frase corta que se calla, terminó. Una frase larga que se calla,
        probablemente esté pensando. Un valor fijo obliga a elegir entre
        comandos lentos o dictados cortados a la mitad.
        """
        if ms <= self.hangover_desde_ms:
            return self.hangover_ms
        if ms >= self.hangover_hasta_ms:
            return self.hangover_max_ms
        t = (ms - self.hangover_desde_ms) / (self.hangover_hasta_ms - self.hangover_desde_ms)
        return int(self.hangover_ms + t * (self.hangover_max_ms - self.hangover_ms))

    def abrir(self) -> None:
        print(f"[pc] micrófono: {sd.query_devices(kind='input')['name']}")

    def cerrar(self) -> None:
        pass

    def set_estado(self, estado: P.Estado) -> None:
        # El "LED" en modo PC es una línea de consola.
        if estado in (P.Estado.PENSANDO, P.Estado.ESCUCHANDO):
            print(f"[pc] {estado.name.lower()}...")

    def configurar(self, *a, **k) -> None:
        pass

    def _cb(self, indata, frames, tiempo, estado):
        if estado:
            print(f"[pc] {estado}", file=sys.stderr)
        self._cola.put(indata[:, 0].copy())

    def escuchar(self):
        with sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=1,
            dtype="int16",
            blocksize=FRAME_MUESTRAS,
            device=self.dispositivo,
            callback=self._cb,
        ):
            while True:
                pcm = self._capturar_una()
                if pcm is not None:
                    yield pcm, SAMPLE_RATE

    def _capturar_una(self) -> bytes | None:
        vad = VAD()
        preroll: list[np.ndarray] = []
        capturando = False
        trozos: list[np.ndarray] = []
        ms = 0
        hubo_voz = False

        if self.pulsar:
            input("\n>>> Enter para hablar (Ctrl+C para salir) ")
            # Vaciar lo acumulado mientras esperábamos (si no, la captura arranca
            # con audio viejo) pero quedarse con los últimos frames: son el
            # ambiente justo antes de hablar, el mejor material posible para
            # calibrar el piso de ruido.
            viejos = []
            while not self._cola.empty():
                viejos.append(self._cola.get_nowait())
            # Descarta los últimos 200 ms: ahí está el golpe de la tecla. Toma
            # los 2 s anteriores, que son ambiente puro.
            ambiente = viejos[-105:-10] if len(viejos) > 25 else viejos[:-3]
            vad.calibrar_desde(ambiente)
            capturando = True
            listo = "" if vad.calibrado else "  ⚠ sin calibrar, espera un segundo en silencio"
            print(f"[pc] escuchando... (piso {vad.piso:.0f} dBFS){listo}")
            if msvcrt is not None:
                print("     pulsa cualquier tecla para cortar")

        while True:
            frame = self._cola.get()
            voz = vad.procesar(frame)

            if not capturando:
                preroll.append(frame)
                if len(preroll) > self.preroll_frames:
                    preroll.pop(0)
                if voz and vad.n_voz == FRAMES_CONFIRMAR:
                    capturando = True
                    trozos = list(preroll)
                    ms = len(trozos) * FRAME_MS
                    print("[pc] escuchando...")
                continue

            trozos.append(frame)
            ms += FRAME_MS
            if voz:
                hubo_voz = True

            # Lo normal es terminar por silencio. El tope es solo una red de
            # seguridad, y si se activa hay que decirlo: cortar a mitad de una
            # frase se ve idéntico a "el micrófono dejó de funcionar".
            # Escotilla de emergencia: cortar a mano siempre tiene que funcionar,
            # pase lo que pase con el VAD.
            if msvcrt is not None and msvcrt.kbhit():
                while msvcrt.kbhit():
                    msvcrt.getwch()
                print("[pc] cortado a mano")
                break

            if ms >= self.max_ms:
                print(f"  ⚠ corté por el tope de {self.max_ms/1000:.0f} s.")
                print(f"    piso {vad.piso:.0f} dBFS · voz detectada: "
                      f"{'sí' if hubo_voz else 'NO'} · silencio más largo que logró "
                      f"acumular: {vad.max_silencio*FRAME_MS/1000:.1f} s "
                      f"(necesitaba {self.hangover(ms)/1000:.1f} s)")
                sil = vad.max_silencio * FRAME_MS
                if not hubo_voz:
                    print("    El VAD nunca reconoció tu voz: el piso quedó mal calibrado.")
                    print("    Espera un segundo en silencio después de pulsar Enter.")
                elif sil >= self.hangover(ms) * 0.4:
                    # Acumuló bastante silencio: no es ruido, es que hablaste
                    # tanto que el tope llegó antes de cumplirse el hangover.
                    print("    Hablaste más de lo que cabe en el tope. Sube")
                    print("    audio.captura.max_ms, o baja hangover_max_ms.")
                else:
                    print("    Hay ruido intermitente que reinicia la cuenta de silencio.")
                break

            hg = self.hangover(ms)
            if hubo_voz and ms >= self.min_ms and vad.fin_habla(hg):
                print(f"[pc] fin de frase ({hg/1000:.1f} s de silencio)")
                break

        if not hubo_voz:
            print("[pc] no escuché voz, descarto")
            return None
        return np.concatenate(trozos).tobytes()
