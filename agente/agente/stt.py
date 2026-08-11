"""Transcripción con Whisper en Groq."""

from __future__ import annotations

import difflib
import io
import re
import struct
import time
import unicodedata
from dataclasses import dataclass

import requests

from .config import Config

URL_STT = "https://api.groq.com/openai/v1/audio/transcriptions"
URL_MODELOS = "https://api.groq.com/openai/v1/models"


def pcm_a_wav(pcm: bytes, sample_rate: int = 16000, canales: int = 1) -> bytes:
    """Envuelve PCM 16-bit LE en una cabecera WAV.

    Se hace a mano para no depender de escribir un archivo temporal: el audio
    nunca toca el disco.
    """
    bits = 16
    byte_rate = sample_rate * canales * bits // 8
    block_align = canales * bits // 8
    buf = io.BytesIO()
    buf.write(b"RIFF")
    buf.write(struct.pack("<I", 36 + len(pcm)))
    buf.write(b"WAVEfmt ")
    buf.write(struct.pack("<IHHIIHH", 16, 1, canales, sample_rate, byte_rate, block_align, bits))
    buf.write(b"data")
    buf.write(struct.pack("<I", len(pcm)))
    buf.write(pcm)
    return buf.getvalue()


@dataclass
class Transcripcion:
    texto: str
    no_speech: float = 0.0     # probabilidad de que no haya habla (0..1)
    logprob: float = 0.0       # confianza media del modelo
    descartar: bool = False
    motivo: str = ""
    ms: float = 0.0


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFD", s.lower())
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return re.sub(r"[^\w\s]", " ", s).strip()


def _es_repeticion(texto: str) -> bool:
    """Detecta la firma clásica de alucinación: la misma frase repetida."""
    partes = [p.strip() for p in re.split(r"[.!?]+", texto) if p.strip()]
    if len(partes) < 2:
        return False
    unicas = {_norm(p) for p in partes}
    return len(unicas) == 1


class STT:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.modelo = cfg.groq.get("modelo_stt", "whisper-large-v3-turbo")
        self.idioma = cfg.groq.get("idioma", "es")
        # Whisper trata el prompt como "lo que se dijo justo antes", no como una
        # instrucción. Por eso funciona mucho mejor un texto que se parezca a lo
        # que esperas oír que una lista de palabras sueltas: el modelo continúa
        # el estilo del prompt.
        partes = []
        contexto = cfg.groq.get("contexto")
        if contexto:
            partes.append(contexto.strip())
        vocab = cfg.groq.get("vocabulario", []) or []
        if vocab:
            partes.append(", ".join(vocab) + ".")
        self.prompt = " ".join(partes) if partes else None

        # Sobre estos valores la transcripción se considera inventada.
        self.umbral_no_speech = cfg.groq.get("umbral_no_speech", 0.6)
        self.umbral_logprob = cfg.groq.get("umbral_logprob", -0.9)

    def transcribir(self, pcm: bytes, sample_rate: int = 16000) -> Transcripcion:
        if not self.cfg.api_key:
            raise RuntimeError("falta GROQ_API_KEY — copia .env.example a .env y pon tu clave")

        wav = pcm_a_wav(pcm, sample_rate)
        datos = {
            "model": self.modelo,
            "language": self.idioma,
            "temperature": "0",
            # verbose_json trae, por segmento, no_speech_prob y avg_logprob. Sin
            # eso no hay forma de distinguir una transcripción real de una
            # inventada sobre silencio: el texto se ve igual de convincente.
            "response_format": "verbose_json",
        }
        if self.prompt:
            datos["prompt"] = self.prompt

        t0 = time.monotonic()
        resp = requests.post(
            URL_STT,
            headers={"Authorization": f"Bearer {self.cfg.api_key}"},
            files={"file": ("audio.wav", wav, "audio/wav")},
            data=datos,
            timeout=30,
        )
        ms = (time.monotonic() - t0) * 1000

        if resp.status_code != 200:
            raise RuntimeError(f"Groq STT {resp.status_code}: {resp.text[:300]}")

        j = resp.json()
        r = Transcripcion(texto=(j.get("text") or "").strip(), ms=ms)

        segmentos = j.get("segments") or []
        if segmentos:
            # Ponderado por duración: un segmento largo de silencio pesa más que
            # un "ajá" de medio segundo.
            total = sum(max(s.get("end", 0) - s.get("start", 0), 0.01) for s in segmentos)
            r.no_speech = sum(
                s.get("no_speech_prob", 0.0) * max(s.get("end", 0) - s.get("start", 0), 0.01)
                for s in segmentos
            ) / total
            r.logprob = min(s.get("avg_logprob", 0.0) for s in segmentos)

        r.texto = self._quitar_eco_final(r.texto)
        r.descartar, r.motivo = self._sospechosa(r)
        return r

    def _quitar_eco_final(self, texto: str) -> str:
        """Corta el vocabulario del prompt pegado al final de una frase real.

        Whisper no solo alucina el prompt sobre silencio: también lo añade
        DESPUÉS de habla legítima. El texto queda como
        «...abre Firefox. Firefox, Chrome, Spotify, WhatsApp, Oscar, volumen.»
        y la cola se lleva el comando por delante — ahí abrió WhatsApp en vez de
        Firefox. Los filtros de descarte no lo ven porque el principio sí es voz.
        """
        if not self.prompt:
            return texto
        p = _norm(self.prompt)
        partes = re.split(r"(?<=[.!?])\s+", texto)

        while len(partes) > 1:
            ultima = _norm(partes[-1])
            palabras = [w for w in ultima.split() if len(w) > 3]
            if len(palabras) < 4:
                break
            # Una frase real mezcla verbos y conectores; una lista de vocabulario
            # regurgitada es casi toda términos del prompt.
            del_prompt = sum(1 for w in palabras if w in p)
            if del_prompt / len(palabras) < 0.7:
                break
            partes.pop()

        return " ".join(partes).strip()

    def _sospechosa(self, r: Transcripcion) -> tuple[bool, str]:
        """Filtros de alucinación, del más fiable al más heurístico."""
        if not r.texto:
            return True, "vacío"

        if r.no_speech > self.umbral_no_speech:
            return True, f"sin habla (no_speech {r.no_speech:.2f})"

        if r.logprob < self.umbral_logprob:
            return True, f"confianza baja (logprob {r.logprob:.2f})"

        if _es_repeticion(r.texto):
            return True, "misma frase repetida"

        # Eco del prompt: sobre silencio, Whisper devuelve el propio prompt que
        # le pasamos para sesgar el vocabulario.
        #
        # El umbral es alto a propósito. Un filtro agresivo acá descarta comandos
        # de verdad: si el prompt menciona Firefox y tú dices "abre Firefox", el
        # parecido es alto sin que haya ninguna alucinación. Solo se descarta
        # cuando el texto reproduce el prompt casi entero.
        if self.prompt:
            t, p = _norm(r.texto), _norm(self.prompt)
            # Trozo literal del prompt: un comando real nunca aparece textual
            # dentro de una lista de vocabulario, así que esto no da falsos
            # positivos mientras el prompt no contenga frases de comando.
            if len(t) > 30 and t in p:
                return True, "eco del prompt"
            if len(t) > 30 and difflib.SequenceMatcher(None, t, p).ratio() > 0.7:
                return True, "eco del prompt"

        return False, ""


def listar_modelos(cfg: Config) -> list[str]:
    resp = requests.get(
        URL_MODELOS, headers={"Authorization": f"Bearer {cfg.api_key}"}, timeout=15
    )
    resp.raise_for_status()
    return sorted(m["id"] for m in resp.json().get("data", []))
