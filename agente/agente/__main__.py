"""Bucle principal del agente.

    python -m agente --fuente pc --pulsar      # probar sin el ESP
    python -m agente --fuente esp              # con el board enchufado
    python -m agente --texto "abre firefox"    # probar el NLU sin hablar
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
import time
from pathlib import Path

from . import audio_util, confirmar, protocolo as P
from .acciones import Ejecutor, ErrorAccion
from .config import Config
from .nlu import NLU
from .stt import STT, listar_modelos, pcm_a_wav


def _guardar(pcm: bytes, sr: int, texto: str, carpeta: Path) -> None:
    """Guarda la captura como WAV.

    Estos archivos son la materia prima del dataset de la wake word: son audio
    del micrófono real, en la sala real — que es exactamente lo que hace falta.
    Ver docs/grabaciones.md.
    """
    carpeta.mkdir(parents=True, exist_ok=True)
    marca = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    limpio = "".join(c if c.isalnum() or c in " -_" else "" for c in texto)[:60].strip()
    limpio = limpio.replace(" ", "_") or "sin_texto"
    ruta = carpeta / f"{marca}__{limpio}.wav"
    ruta.write_bytes(pcm_a_wav(pcm, sr))
    print(f"  [guardado] {ruta.name}")


def procesar(pcm, sr, stt, nlu, ejecutor, fuente, guardar_en, audio_cfg, cfg=None,
             exigir_wake=False) -> None:
    diag_entrada = audio_util.analizar(pcm, sr)

    # Primero limpiar, después nivelar: así la ganancia se calcula sobre el pico
    # de la voz ya limpia y no sobre el del ruido.
    if audio_cfg.get("reducir_ruido", True):
        pcm = audio_util.reducir_ruido(pcm, sr, audio_cfg.get("agresividad_ruido", 2.0))
    pcm, db = audio_util.aplicar_ganancia(
        pcm,
        audio_cfg.get("ganancia", "auto"),
        audio_cfg.get("ganancia_max_db", 30.0),
        audio_cfg.get("objetivo_pico_dbfs", -6.0),
    )
    diag = audio_util.analizar(pcm, sr)
    mejora = diag.snr_db - diag_entrada.snr_db
    print(f"\n[audio] {diag}"
          + (f" · ganancia +{db:.0f} dB" if db else "")
          + (f" · SNR {mejora:+.0f} dB vs entrada" if abs(mejora) >= 1 else ""))
    for aviso in diag.avisos:
        print(f"  ⚠ {aviso}")

    # Si la captura obviamente no trae un comando, ni se llama a Groq. El
    # diagnóstico de arriba ya lo sabe —dice "Whisper inventa palabras con
    # eso"— y hasta ahora lo llamaba igual: gastaba un request y encima se
    # arriesgaba a que la alucinación disparara una acción de verdad.
    #
    # Los umbrales son deliberadamente flojos. Perder un comando bueno es mucho
    # peor que gastar un request de más, así que esto solo descarta lo que no
    # tiene discusión. En una sesión real los comandos que funcionaron traían
    # SNR de 30 dB para arriba y 0,5-1,7 s de voz; el que se descartaba tenía
    # 0,2 s de voz y 7 dB.
    filtro = audio_cfg.get("descartar_sin_llamar", {}) or {}
    voz_min = filtro.get("voz_min_s", 0.3)
    snr_min = filtro.get("snr_min_db", 10.0)
    if diag.seg_voz < voz_min or diag.snr_db < snr_min:
        print(f"  [filtro] {diag.seg_voz:.1f}s de voz, SNR {diag.snr_db:.0f} dB "
              f"— no llamo a Groq (mínimos: {voz_min}s, {snr_min:.0f} dB)")
        fuente.set_estado(P.Estado.IDLE)
        return

    # Recortar el silencio de los extremos antes de transcribir.
    pcm = audio_util.recortar_silencio(pcm, sr)
    fuente.set_estado(P.Estado.PENSANDO)

    try:
        r = stt.transcribir(pcm, sr)
    except Exception as e:
        print(f"  [stt] error: {e}")
        fuente.set_estado(P.Estado.ERROR)
        return

    if guardar_en:
        _guardar(pcm, sr, r.texto, guardar_en)

    if r.descartar:
        # No es un error: es el sistema negándose a actuar sobre una
        # transcripción inventada. Actuar sobre eso es peor que no hacer nada.
        print(f'  [stt] descarto «{r.texto[:60]}» — {r.motivo}  ({r.ms:.0f} ms)')
        fuente.set_estado(P.Estado.IDLE)
        return

    print(f'  [stt] "{r.texto}"  ({r.ms:.0f} ms, no_speech {r.no_speech:.2f})')
    texto = r.texto

    # Manos libres: el ESP dispara con cualquier voz, así que lo único que separa
    # un comando de una conversación cualquiera en la pieza es la wake word. Sin
    # este filtro, hablar por teléfono al lado del board abre programas solo.
    if exigir_wake:
        from .config import UMBRAL_WAKE_GATE, es_palabra_libre, separar_wake

        # Las palabras libres se saltan la wake word. Son solo acciones
        # reversibles (scroll), así que un falso disparo se deshace diciendo la
        # contraria — y exigir "oye grok" antes de cada vuelta de rueda haría
        # que nadie use el scroll por voz.
        libre = es_palabra_libre(texto, cfg.get("palabras_libres", []) if cfg else [])
        if not libre:
            hay_wake, _ = separar_wake(
                texto, cfg.get("wake_palabras", []) if cfg else [], UMBRAL_WAKE_GATE
            )
            if not hay_wake:
                print("  [wake] no dijiste la palabra de activación, ignoro")
                fuente.set_estado(P.Estado.IDLE)
                return

    intencion = nlu.interpretar(texto)
    print(f"  [nlu] {intencion}")

    try:
        resultado = ejecutor.ejecutar(intencion)
        print(f"  [ok]  {resultado}")
        fuente.set_estado(P.Estado.OK)
    except ErrorAccion as e:
        print(f"  [err] {e}")
        fuente.set_estado(P.Estado.ERROR)
    except Exception as e:  # noqa: BLE001 — un fallo de una acción no debe tumbar el agente
        print(f"  [err] inesperado: {type(e).__name__}: {e}")
        fuente.set_estado(P.Estado.ERROR)


def main(argv: list[str] | None = None) -> int:
    # La consola de Windows suele venir en cp1252 y revienta al imprimir tildes o
    # símbolos. Mejor reemplazar el carácter que perder el mensaje de error.
    for flujo in (sys.stdout, sys.stderr):
        try:
            flujo.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    ap = argparse.ArgumentParser(prog="agente", description="Control del PC por voz")
    ap.add_argument("--fuente", choices=["pc", "esp"], default="pc",
                    help="de dónde sale el audio (defecto: pc, para probar sin el board)")
    ap.add_argument("--pulsar", action="store_true",
                    help="modo pulsar-para-hablar: Enter arranca la grabación")
    ap.add_argument("--manos-libres", action="store_true",
                    help="con --fuente esp: sin botón, dispara con la voz y filtra por wake word")
    ap.add_argument("--puerto", help="COM del ESP; por defecto se autodetecta")
    ap.add_argument("--texto", help="salta el audio e interpreta este texto directo")
    ap.add_argument("--simular", action="store_true",
                    help="interpreta pero no ejecuta nada")
    ap.add_argument("--guardar-audio", metavar="CARPETA",
                    help="guarda cada captura como WAV (para el dataset de la wake word)")
    ap.add_argument("--listar-micros", action="store_true",
                    help="lista los micrófonos del PC y sale")
    ap.add_argument("--micro", help="índice o nombre del micrófono a usar")
    ap.add_argument("--test-mic", action="store_true",
                    help="graba 4 s y mide nivel y ruido, sin llamar a Groq")
    ap.add_argument("--listar-modelos", action="store_true",
                    help="lista los modelos disponibles en Groq y sale")
    ap.add_argument("--bootloader", action="store_true",
                    help="pone el ESP en modo descarga para flashear y sale")
    ap.add_argument("--listar-puertos", action="store_true",
                    help="lista los puertos serie y dice en qué estado está el ESP")
    ap.add_argument("--puerto-descarga", action="store_true",
                    help="imprime solo el COM del ESP en modo descarga (para scripts)")
    ap.add_argument("--config", help="ruta a un config.yaml alternativo")
    args = ap.parse_args(argv)

    cfg = Config(Path(args.config) if args.config else None)

    if args.listar_micros:
        from .fuente_pc import listar_microfonos

        listar_microfonos()
        return 0

    if args.test_mic:
        from .fuente_pc import test_microfono

        return test_microfono(args.micro)

    if args.listar_puertos:
        from .enlace_serial import listar_puertos

        listar_puertos()
        return 0

    if args.puerto_descarga:
        # Salida pelada a propósito: la consume un `for /f` del .bat, así que
        # cualquier texto extra se convertiría en el nombre del puerto.
        from .enlace_serial import puerto_descarga

        com = puerto_descarga()
        if not com:
            return 1
        print(com)
        return 0

    if args.listar_modelos:
        for m in listar_modelos(cfg):
            print(m)
        return 0

    if args.bootloader:
        from .enlace_serial import EnlaceESP

        enlace = EnlaceESP(cfg, args.puerto)
        enlace.abrir()
        enlace.reiniciar_bootloader()
        time.sleep(0.5)
        enlace.cerrar()
        print("ESP en modo descarga. Ahora: idf.py -p <COM> flash")
        return 0

    segundos_conf = cfg.comportamiento.get("segundos_confirmacion", 20)
    nlu = NLU(cfg)
    ejecutor = Ejecutor(
        cfg,
        confirmar=lambda d: confirmar.pedir(d, segundos_conf),
        simular=args.simular,
    )

    # Modo texto: no toca el micrófono, sirve para afinar patrones rápido.
    if args.texto:
        intencion = nlu.interpretar(args.texto)
        print(f"[nlu] {intencion}")
        try:
            print(f"[ok] {ejecutor.ejecutar(intencion)}")
        except ErrorAccion as e:
            print(f"[err] {e}")
            return 1
        return 0

    if not cfg.api_key:
        print("falta GROQ_API_KEY: copia .env.example a .env y pon tu clave", file=sys.stderr)
        return 1

    stt = STT(cfg)
    guardar_en = Path(args.guardar_audio) if args.guardar_audio else None

    if args.fuente == "esp":
        from .enlace_serial import EnlaceESP

        fuente = EnlaceESP(cfg, args.puerto)
    else:
        from .fuente_pc import FuentePC, resolver_microfono

        captura = cfg.get("audio", {}).get("captura", {})
        fuente = FuentePC(
            pulsar=args.pulsar,
            dispositivo=resolver_microfono(args.micro),
            hangover_ms=captura.get("hangover_ms", 1000),
            hangover_max_ms=captura.get("hangover_max_ms", 4000),
            hangover_desde_ms=captura.get("hangover_crece_desde_ms", 2000),
            hangover_hasta_ms=captura.get("hangover_crece_hasta_ms", 8000),
            min_ms=captura.get("min_ms", 400),
            max_ms=captura.get("max_ms", 30000),
            preroll_ms=captura.get("preroll_ms", 500),
        )

    # El ejecutor se crea antes que la fuente (lo necesita el modo --texto), así
    # que el enlace se le engancha acá, cuando ya existe.
    ejecutor.enlace = fuente

    fuente.abrir()

    # Manos libres: el ESP arranca la captura solo, en cuanto oye voz. La wake
    # word se verifica en el PC sobre la transcripción, no en el ESP — el
    # detector del ESP todavía es un stub, así que se deja apagado.
    manos_libres = args.manos_libres and args.fuente == "esp"
    if manos_libres:
        fuente.configurar(vad_auto=True, wake_on=False)
        wakes = cfg.get("wake_palabras", []) or ["oye esp"]
        print(f"manos libres: di «{wakes[0]}» y después el comando (sin botón)")
    elif args.fuente == "esp":
        fuente.configurar(vad_auto=False, wake_on=False)
        print("mantén apretado el botón BOOT del XIAO para hablar")

    print(f"agente listo (fuente: {args.fuente}{', simulando' if args.simular else ''})")
    print("Ctrl+C para salir\n")

    try:
        for pcm, sr in fuente.escuchar():
            procesar(pcm, sr, stt, nlu, ejecutor, fuente, guardar_en, cfg.get("audio", {}),
                     cfg=cfg, exigir_wake=manos_libres)
    except KeyboardInterrupt:
        print("\nchao")
    finally:
        fuente.cerrar()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
