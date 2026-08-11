# grabaciones/

Dataset para entrenar la wake word propia. **No va al repo** (está en
`.gitignore`): son cientos de MB de audio.

Lee [../docs/grabaciones.md](../docs/grabaciones.md) antes de empezar a grabar —
sobre todo la parte de por qué hay que usar el micrófono del XIAO y no el del
celular, y por qué el split va por sesión y no al azar.

```
crudo/
  hola_chispa/               positivos
  negativo_hola_chico/       negativos duros: frases parecidas
  negativo_hola/
  ambiente/                  tú hablando normal, sin la palabra
herramientas/
  grabar_dataset.py
```

## Grabar

```bash
python grabaciones/herramientas/grabar_dataset.py --etiqueta hola_chispa --n 25 --sesion 1
```

Usa `--sesion` distinto cada día. El split train/test se hace **por sesión**: si
mezclas clips de la misma sesión entre train y test, el modelo memoriza el ruido
de fondo de ese día y te reporta una precisión que no existe.

## Cuánto

| Qué | Cuánto |
|---|---|
| Positivos tuyos | 250–400, repartidos por la matriz de condiciones |
| Positivos sintéticos | miles, con `piper-sample-generator` (voces es_ES/es_MX) |
| Negativos duros | 100+ por cada frase parecida |
| Ambiente / habla normal | 1–2 horas |
