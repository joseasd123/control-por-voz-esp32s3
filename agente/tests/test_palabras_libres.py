"""Las palabras libres son las únicas que se ejecutan sin wake word.

Dos cosas que pueden romperse en silencio y que este test agarra:

  * que una palabra esté en `palabras_libres` pero no en ningún patrón — pasa el
    filtro y muere como "desconocido";
  * que se cuele una palabra española real en la lista, que es lo que convierte
    una conversación cualquiera en un comando.
"""

from __future__ import annotations

import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

from agente.config import Config, es_palabra_libre, normalizar  # noqa: E402
from agente.nlu import NLU  # noqa: E402

cfg = Config(RAIZ / "config.yaml")
nlu = NLU(cfg)
nlu.usar_llm = False          # sin red: acá interesan los patrones
LIBRES = cfg.get("palabras_libres", [])

# Acciones que se permiten sin wake word. La lista es corta a propósito: solo
# cosas que la palabra contraria deshace.
REVERSIBLES = {"scroll"}

# Palabras reales del español que NO pueden estar en la lista. Son las
# confusiones acústicas plausibles de Whisper sobre una palabra suelta; todas
# dan 0.75 contra "sube"/"baja", así que un umbral difuso las dejaría entrar.
PROHIBIDAS = [
    "sabe", "supe", "suave", "sube", "nube", "sobre", "subes", "suba",
    "bajo", "baja", "caja", "paja", "vaya", "bala", "raja", "maja", "abajo",
    "don", "dawn",
]
# "sube" y "baja" están arriba solo para documentar el choque: son las palabras
# de verdad y sí van en la lista. Se sacan antes de comparar.
PROHIBIDAS = [p for p in PROHIBIDAS if p not in {"sube", "baja"}]


def test_toda_palabra_libre_tiene_accion():
    for palabra in LIBRES:
        intencion = nlu.interpretar(palabra)
        assert intencion.accion in REVERSIBLES, (
            f"{palabra!r} pasa el filtro sin wake word pero el NLU la resuelve "
            f"como {intencion.accion!r}. Agrégala a los `patrones` del intent "
            f"de scroll en config.yaml."
        )


def test_ninguna_palabra_libre_es_palabra_real():
    for palabra in LIBRES:
        n = normalizar(palabra)
        if n in {"sube", "baja"}:
            continue          # las dos de verdad
        assert n not in PROHIBIDAS, (
            f"{palabra!r} es una palabra española real. Sin wake word, decirla "
            f"conversando ejecuta el comando."
        )


def test_frases_normales_no_disparan():
    # Lo que separa un comando de una conversación es que la captura ENTERA sea
    # la palabra. Estas la contienen y no deben pasar.
    for frase in [
        "ya bajo",
        "baja la temperatura",
        "el precio bajo este mes",
        "sube por la escalera",
        "sube el volumen",
        "no te bajes",
        "que suba",
        "sabe",
        "caja",
        "supe que venias",
        "gracias",
        "abajo",
    ]:
        assert not es_palabra_libre(frase, LIBRES), f"{frase!r} dispara sola"


def test_variantes_reales_de_whisper():
    """Las que salieron de verdad en una sesión con el ESP.

    Antes de enumerarlas la tasa era sube 5/9 y baja 4/8.
    """
    arriba = ["Sube.", "¡Súbe!", "Sue.", "Suve.", "SUBE", "sube"]
    abajo = ["Baja.", "Waha", "Vaja.", "¡Baja!", "baja"]

    for texto in arriba + abajo:
        assert es_palabra_libre(texto, LIBRES), f"{texto!r} no pasa el filtro"
        intencion = nlu.interpretar(texto)
        esperado = "arriba" if texto in arriba else "abajo"
        assert intencion.accion == "scroll", f"{texto!r} -> {intencion.accion}"
        assert intencion.params.get("direccion") == esperado, (
            f"{texto!r} -> {intencion.params.get('direccion')}, esperaba {esperado}"
        )


def test_el_volumen_sigue_siendo_el_volumen():
    """El choque que costó encontrar: "sube" a secas hace fuzzy 0.80 con
    "subile" del volumen, por encima del umbral de 0.72. Los patrones anclados
    lo resuelven porque se evalúan antes que el parecido."""
    for frase, tecla in [
        ("sube el volumen", "subir_volumen"),
        ("baja el volumen", "bajar_volumen"),
        ("subile", "subir_volumen"),
        ("bajale", "bajar_volumen"),
    ]:
        intencion = nlu.interpretar(frase)
        assert intencion.accion == "multimedia", f"{frase!r} -> {intencion.accion}"
        assert intencion.params.get("tecla") == tecla


if __name__ == "__main__":
    fallos = 0
    for nombre, fn in sorted(globals().items()):
        if not nombre.startswith("test_"):
            continue
        try:
            fn()
            print(f"  ok   {nombre}")
        except AssertionError as e:
            fallos += 1
            print(f"  FALLA {nombre}\n        {e}")
    print(f"\n{'todo bien' if not fallos else f'{fallos} fallas'}")
    sys.exit(1 if fallos else 0)
