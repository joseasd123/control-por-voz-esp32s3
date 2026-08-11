"""Medición y limpieza del audio antes de mandarlo a transcribir.

La calidad de la transcripción depende muchísimo más de lo que entra que del
modelo que se use. Estas funciones sirven para saber si el audio está bien y
para no mandarle a Whisper 6 segundos de silencio, que es lo que lo hace
alucinar palabras que nadie dijo.
"""

from __future__ import annotations

import numpy as np

FRAME_MS = 20


def _a_numpy(pcm: bytes) -> np.ndarray:
    return np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0


def _energias_dbfs(m: np.ndarray, sr: int) -> np.ndarray:
    n = max(1, sr * FRAME_MS // 1000)
    sobra = len(m) % n
    if sobra:
        m = m[:-sobra]
    if len(m) == 0:
        return np.array([-90.0])
    trozos = m.reshape(-1, n)
    rms = np.sqrt(np.mean(trozos * trozos, axis=1))
    return 20.0 * np.log10(np.maximum(rms, 1e-7))


class Diagnostico:
    def __init__(self, pico: float, voz: float, ruido: float, seg_voz: float, seg_total: float):
        self.pico_dbfs = pico
        self.voz_dbfs = voz
        self.ruido_dbfs = ruido
        self.snr_db = voz - ruido
        self.seg_voz = seg_voz
        self.seg_total = seg_total

    def __str__(self) -> str:
        return (
            f"pico {self.pico_dbfs:.0f} dBFS · voz {self.voz_dbfs:.0f} · "
            f"ruido {self.ruido_dbfs:.0f} · SNR {self.snr_db:.0f} dB · "
            f"voz {self.seg_voz:.1f}s de {self.seg_total:.1f}s"
        )

    @property
    def avisos(self) -> list[str]:
        """Problemas concretos, con la acción que los arregla."""
        a = []
        if self.pico_dbfs > -1.5:
            a.append("SATURADO: baja el volumen del micrófono o aléjate")
        elif self.pico_dbfs < -30:
            a.append("MUY BAJO: acércate al micrófono o súbele el nivel en Windows")
        if self.snr_db < 12:
            a.append(f"MUCHO RUIDO (SNR {self.snr_db:.0f} dB): necesitas 20+ dB para transcribir bien")
        if self.seg_total > 0 and self.seg_voz / self.seg_total < 0.35:
            a.append("mucho silencio en la captura: Whisper inventa palabras con eso")
        return a


def analizar(pcm: bytes, sr: int) -> Diagnostico:
    m = _a_numpy(pcm)
    if len(m) == 0:
        return Diagnostico(-90, -90, -90, 0, 0)
    e = _energias_dbfs(m, sr)
    pico = 20.0 * np.log10(max(float(np.max(np.abs(m))), 1e-7))
    # El ruido es el percentil 20 de la energía por frame y la voz el 90: robusto
    # frente a un golpe suelto o a una pausa larga.
    ruido = float(np.percentile(e, 20))
    voz = float(np.percentile(e, 90))
    umbral = ruido + 8.0
    seg_voz = float(np.sum(e > umbral)) * FRAME_MS / 1000.0
    return Diagnostico(float(pico), voz, ruido, seg_voz, len(m) / sr)


def aplicar_ganancia(pcm: bytes, ganancia, max_db: float = 30.0,
                     objetivo_dbfs: float = -6.0) -> tuple[bytes, float]:
    """Sube el nivel del audio. Devuelve (pcm, dB aplicados).

    El micrófono PDM del XIAO entrega muy bajo y el firmware usb_uac no aplica
    ninguna ganancia, así que llega a Whisper a -40 dBFS o menos. Ningún motor de
    STT transcribe bien eso.

    `ganancia` puede ser "auto" (normaliza el pico al objetivo, con tope) o un
    número fijo. El tope importa: sin él, una captura de puro silencio se
    amplificaría hasta convertir el ruido de fondo en algo que Whisper intenta
    transcribir.
    """
    m = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
    if len(m) == 0:
        return pcm, 0.0

    pico = float(np.max(np.abs(m))) / 32768.0
    if pico < 1e-6:
        return pcm, 0.0

    if isinstance(ganancia, str) and ganancia.lower() == "auto":
        db = objetivo_dbfs - 20.0 * float(np.log10(pico))
        db = max(0.0, min(db, max_db))
        factor = 10.0 ** (db / 20.0)
    else:
        factor = float(ganancia)
        db = 20.0 * float(np.log10(factor)) if factor > 0 else 0.0

    if abs(factor - 1.0) < 1e-3:
        return pcm, 0.0

    # Saturar, nunca dejar que dé la vuelta: un wrap suena a distorsión brutal.
    salida = np.clip(m * factor, -32768, 32767).astype(np.int16)
    return salida.tobytes(), db


def _stft(x: np.ndarray, n_fft: int, hop: int):
    win = np.hanning(n_fft).astype(np.float32)
    if len(x) < n_fft:
        x = np.pad(x, (0, n_fft - len(x)))
    marcos = np.lib.stride_tricks.sliding_window_view(x, n_fft)[::hop]
    return np.fft.rfft(marcos * win, axis=1), win


def _istft(S: np.ndarray, win: np.ndarray, hop: int, largo: int) -> np.ndarray:
    marcos = np.fft.irfft(S, axis=1) * win
    n_fft = len(win)
    salida = np.zeros(largo + n_fft, dtype=np.float32)
    norma = np.zeros(largo + n_fft, dtype=np.float32)
    w2 = win * win
    for i, m in enumerate(marcos):
        ini = i * hop
        salida[ini : ini + n_fft] += m
        norma[ini : ini + n_fft] += w2
    # El piso de la normalización NO puede ser ~0: en los bordes la ventana solo
    # cubre parcialmente y `norma` se hace diminuta. Con un espectro modificado
    # el numerador ya no encoge en proporción, así que dividir por 1e-8 amplifica
    # el artefacto de borde miles de veces y arruina la medición de toda la señal.
    return (salida / np.maximum(norma, 0.05 * float(norma.max())))[:largo]


def reducir_ruido(pcm: bytes, sr: int, agresividad: float = 2.0,
                  piso: float = 0.05, banda: tuple[float, float] = (90.0, 6500.0)) -> bytes:
    """Resta el ruido estacionario del espectro.

    El ruido del micrófono PDM es constante (un zumbido/siseo que siempre está),
    mientras que la voz va y viene. Eso permite estimar el perfil de ruido con el
    percentil bajo de cada banda de frecuencia y restarlo, sin necesidad de
    grabar el silencio aparte.

    `piso` deja pasar una fracción del ruido original en vez de llevarlo a cero:
    sonaría peor. Una resta demasiado agresiva produce "ruido musical" (tonos
    fantasma) que confunde a Whisper más que el siseo original.
    """
    m = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    if len(m) < 1024:
        return pcm

    n_fft, hop = 512, 128
    S, win = _stft(m, n_fft, hop)
    mag, fase = np.abs(S), np.angle(S)

    # Perfil de ruido: percentil 15 de cada bin a lo largo del tiempo. Robusto
    # aunque haya voz casi todo el rato, porque la voz no ocupa todos los bins.
    perfil = np.percentile(mag, 15, axis=0)

    limpio = mag - agresividad * perfil
    limpio = np.maximum(limpio, piso * mag)

    # Fuera de la banda de voz solo hay ruido: en un PDM el grueso del ruido de
    # cuantización está arriba, cerca de Nyquist, y abajo está el DC y el rumble.
    frecs = np.fft.rfftfreq(n_fft, 1.0 / sr)
    limpio[:, (frecs < banda[0]) | (frecs > banda[1])] *= 0.05

    y = _istft(limpio * np.exp(1j * fase), win, hop, len(m))
    return np.clip(y * 32768.0, -32768, 32767).astype(np.int16).tobytes()


def recortar_silencio(pcm: bytes, sr: int, margen_ms: int = 300) -> bytes:
    """Deja solo la parte con voz, más un margen a cada lado.

    Mandarle a Whisper 8 segundos donde solo 2 tienen voz es una de las causas
    más comunes de transcripciones inventadas: el modelo intenta poner palabras
    en el silencio. Recortar es gratis y mejora bastante.
    """
    m = _a_numpy(pcm)
    if len(m) == 0:
        return pcm
    e = _energias_dbfs(m, sr)
    umbral = float(np.percentile(e, 20)) + 8.0
    activos = np.flatnonzero(e > umbral)
    if len(activos) == 0:
        return pcm  # no se detectó voz: mejor no tocar nada

    n = max(1, sr * FRAME_MS // 1000)
    margen = max(0, margen_ms // FRAME_MS)
    ini = max(0, int(activos[0]) - margen) * n
    fin = min(len(m), (int(activos[-1]) + 1 + margen) * n)
    return np.frombuffer(pcm, dtype=np.int16)[ini:fin].tobytes()
