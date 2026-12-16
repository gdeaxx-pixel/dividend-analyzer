"""El motor viejo no puede volver a cablearse a una vista.

Hasta el 2026-08-21 la app mostraba **dos números distintos para el mismo fondo bajo la misma
etiqueta** (NVDY +250.85% y +232.0%, a dos submenús de distancia) porque cada vista de
Comparación corría un motor distinto, y uno metía el escudo del ROC dentro de la tasa. Desde el
2026-12-15 Comparación es una sola vista: lo que el motor recibe y que cada cifra salga de él se
vigila en `test_comparacion_unida.py`. Aquí quedan los guards sobre el código fuente.
"""
import os
import re

_UI = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui")


class TestElMotorViejoNoVuelve:
    """Tests sobre el CÓDIGO FUENTE, no sobre el resultado. `build_drip_comparison_series`,
    `build_roc_aware_withholding` y `build_total_return_series` se **borraron** de `logic.py`
    el 2026-08-21, al quedarse sin consumidor vivo. Hoy llamarlas reventaría con
    `AttributeError`, así que este guard ya no impide una llamada: impide que alguien las
    **reintroduzca** —copiándolas de `app_old.py` o del historial— para volver a modelar el
    escudo ROC dentro de la tasa. El nombre es la firma de esa regresión.
    """

    _PROHIBIDAS = ("build_drip_comparison_series", "build_roc_aware_withholding",
                   "build_total_return_series")

    def _fuentes_ui(self):
        for raiz, _, archivos in os.walk(_UI):
            for nombre in archivos:
                if nombre.endswith(".py"):
                    ruta = os.path.join(raiz, nombre)
                    with open(ruta, encoding="utf-8") as fh:
                        yield ruta, fh.read()

    def test_ninguna_vista_llama_al_motor_de_tasa_efectiva(self):
        """Busca LLAMADAS (`logic.x(`), no menciones: los docstrings de `ui/adapters.py` y
        `ui/vistas.py` nombran estas funciones a propósito, para explicar de dónde viene la
        vista y por qué se retiraron. Un guard que prohibiera la palabra obligaría a borrar
        la explicación."""
        patron = re.compile(r"logic\.(" + "|".join(self._PROHIBIDAS) + r")\s*\(")
        for ruta, src in self._fuentes_ui():
            m = patron.search(src)
            assert m is None, (
                f"{os.path.basename(ruta)} volvió a llamar a `{m.group(1)}` — ese motor "
                "mete el escudo ROC dentro de la tasa. La política fiscal de las vistas "
                "es `_politica_fiscal` + `backtest.run_backtest`.")

    def test_ninguna_vista_baja_precios_de_la_red_en_runtime(self):
        """`logic.fetch_market_data` va a yfinance. Hasta esa migración una vista llegaba a él
        indirectamente (vía `build_drip_comparison_series`), así que el
        chequeo mecánico del barrido —que solo mira llamadas directas a yfinance dentro
        de `ui/`— lo daba por bueno. Toda la historia de precio de la UI sale de
        `price_cache`."""
        patron = re.compile(r"logic\.fetch_market_data\s*\(")
        for ruta, src in self._fuentes_ui():
            assert patron.search(src) is None, (
                f"{os.path.basename(ruta)} llama a `fetch_market_data` — la UI lee del "
                "caché de precio (`price_cache.load_history`), nunca de la red.")
