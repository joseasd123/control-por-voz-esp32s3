"""Graba clips para el dataset de la wake word.

Usa el MISMO micrófono y el MISMO enlace que el sistema real. Eso no es un
detalle: un modelo entrenado con audio de otro micrófono pierde buena parte del
recall en el micro del XIAO. Ver docs/grabaciones.md.

    python grabar_dataset.py --etiqueta hola_chispa --n 25
    python grabar_dataset.py --etiqueta negativo_hola_chico --n 25
    python grabar_dataset.py --etiqueta ambiente --n 10 --fuente pc

Cada clip se guarda con sus condiciones en el nombre, para poder saber después
EN QUÉ CONDICIÓN falla el modelo:

    hola_chispa__d1m__frente__normal__ruido-tv__s03__001.wav
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(RAIZ / "agente"))

from agente import protocolo as P  # noqa: E402
from agente.config import Config, normalizar  # noqa: E402
from agente.stt import pcm_a_wav  # noqa: E402

OPCIONES = {
    "distancia": ["d03m", "d1m", "d2m", "d4m"],
    "angulo": ["frente", "45", "90", "espaldas"],
    "volumen": ["susurro", "normal", "fuerte"],
    "fondo": ["silencio", "ruido-tv", "ruido-musica", "ruido-ventilador", "ruido-teclado"],
}


def elegir(campo: str, opciones: list[str]) -> str:
    print(f"\n{campo}:")
    for i, o in enumerate(opciones, 1):
        print(f"  {i}. {o}")
    while True:
        r = input(f"  elige 1-{len(opciones)} (Enter = 1): ").strip()
        if not r:
            return opciones[0]
        if r.isdigit() and 1 <= int(r) <= len(opciones):
            return opciones[int(r) - 1]
        print("  no entendí")


def main() -> int:
    # Antes de parsear: si no, hasta el texto del --help sale roto en consolas
    # cp1252, que son las de Windows por defecto.
    for flujo in (sys.stdout, sys.stderr):
        try:
            flujo.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    ap = argparse.ArgumentParser(description="Grabador de dataset para la wake word")
    ap.add_argument("--etiqueta", required=True,
                    help="qué se va a decir, ej. hola_chispa o negativo_hola_chico")
    ap.add_argument("--n", type=int, default=20, help="cuántos clips grabar en esta tanda")
    ap.add_argument("--sesion", type=int, default=1,
                    help="número de sesión. IMPORTANTE: el split train/test se hace "
                         "por sesión, no al azar — usa una sesión distinta cada día")
    ap.add_argument("--fuente", choices=["esp", "pc"], default="esp")
    ap.add_argument("--puerto", help="COM del ESP")
    ap.add_argument("--salida", default=str(RAIZ / "grabaciones" / "crudo"))
    args = ap.parse_args()

    cfg = Config()
    etiqueta = normalizar(args.etiqueta).replace(" ", "_")

    print(f"Etiqueta: {etiqueta}   ·   {args.n} clips   ·   sesión {args.sesion}")
    condiciones = {campo: elegir(campo, ops) for campo, ops in OPCIONES.items()}

    if args.fuente == "esp":
        from agente.enlace_serial import EnlaceESP

        fuente = EnlaceESP(cfg, args.puerto)
    else:
        from agente.fuente_pc import FuentePC

        fuente = FuentePC(pulsar=True)

    fuente.abrir()

    carpeta = Path(args.salida) / etiqueta
    carpeta.mkdir(parents=True, exist_ok=True)
    sufijo = "__".join([
        condiciones["distancia"], condiciones["angulo"],
        condiciones["volumen"], condiciones["fondo"],
        f"s{args.sesion:02d}",
    ])

    # No pisar clips de una tanda anterior con las mismas condiciones.
    existentes = len(list(carpeta.glob(f"{etiqueta}__{sufijo}__*.wav")))
    if existentes:
        print(f"\nya hay {existentes} clips con estas condiciones, sigo desde ahí")

    print("\nGraba una repetición por vez.")
    if args.fuente == "esp":
        print("Mantén apretado el botón mientras hablas, suéltalo al terminar.")
    print("Ctrl+C para cortar.\n")

    n = 0
    try:
        for pcm, sr in fuente.escuchar():
            segundos = len(pcm) / 2 / sr
            if segundos > 4.0:
                print(f"  descarto: {segundos:.1f} s es demasiado para una wake word")
                continue

            n += 1
            idx = existentes + n
            ruta = carpeta / f"{etiqueta}__{sufijo}__{idx:03d}.wav"
            ruta.write_bytes(pcm_a_wav(pcm, sr))
            fuente.set_estado(P.Estado.OK)
            print(f"  [{n}/{args.n}] {ruta.name}  ({segundos:.2f} s)")

            if n >= args.n:
                break
    except KeyboardInterrupt:
        print("\ncortado")
    finally:
        fuente.cerrar()

    print(f"\n{n} clips nuevos en {carpeta}")
    print("Escúchalos antes de entrenar: un clip cortado o saturado envenena el dataset.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
