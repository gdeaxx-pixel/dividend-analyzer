"""La narración de «Método · La matriz», como decidió la guía (14-nov).

`APPs/Dividend-Analyzer/guia-graficas.md` § «Cómo se revela una gráfica»: se anima **solo el
momento en que la hoja duplica el dividendo**, que es la demostración del error; la matriz
entera, no. Y una vez por visita: los chips y las pestañas se pulsan muchas veces, y lo que se
ve muchas veces no se anima. (La de Comparación está en `test_comparacion_componente.py`.)

Comprobado en la app local: el puente pasa de 0 a 1 después de que se dibujen los bordes de las
dos columnas.
"""
import re
from pathlib import Path

import pytest

COMPONENTES = Path(__file__).resolve().parent / "ui" / "componentes"


def _fuente(nombre):
    return (COMPONENTES / nombre).read_text(encoding="utf-8")


def _retardo(fuente, selector):
    """El `animation-delay` del selector.

    Un mismo selector sale dos veces: en la lista que declara la animación para todos y
    luego en su regla propia con el retardo. Por eso no vale la primera que aparece.
    """
    reglas = [m for m in re.finditer(re.escape(selector) + r"\s*\{([^}]*)\}", fuente)]
    assert reglas, f"no está la regla de «{selector}»"
    for m in reglas:
        d = re.search(r"animation-delay:\s*(\d+)ms", m.group(1))
        if d:
            return int(d.group(1))
    pytest.fail(f"«{selector}» no tiene retardo en ninguna de sus {len(reglas)} reglas")


# ── Método · La matriz ────────────────────────────────────────────────────────────────

def test_metodo_narra_la_duplicacion_en_dos_pasos():
    """Primero los bordes de las dos columnas que la hoja suma, después el puente que las
    une en el Total."""
    f = _fuente("metodo.html")
    marca = _retardo(f, ".narra-dup .he-h.he-mark .he-lab")
    puente = _retardo(f, ".narra-dup .he-bridge")
    assert marca < puente, f"el puente llega antes que las columnas ({marca} vs {puente})"
    assert puente <= 3000, puente


def test_metodo_no_anima_la_matriz_entera():
    """La guía pide el momento del error, no la tabla: si se animan las filas, vuelve a
    ser una gráfica que se dibuja sola."""
    f = _fuente("metodo.html")
    reglas = re.findall(r"\.narra-dup ([^{]+)\{", f)
    for r in reglas:
        assert "he-r" not in r and "he-c" not in r, f"también anima las celdas: {r}"


def test_metodo_se_narra_una_vez_por_visita():
    f = _fuente("metodo.html")
    assert 'sessionStorage.getItem("vd_narra_metodo_dup")' in f
    assert 'sessionStorage.setItem("vd_narra_metodo_dup", "1")' in f
    assert 'classList.add("narra-dup")' in f


def test_metodo_solo_marca_el_bloque_con_drip():
    """Una narración por pantalla: «Sin DRIP» cuenta lo mismo y duplicarla sería ruido."""
    f = _fuente("metodo.html")
    assert 'getElementById("tmConDripBlock")' in f
    assert 'classList.add("narra-dup")' in f
    assert f.count('classList.add("narra-dup")') == 1


def test_metodo_respeta_el_movimiento_reducido():
    f = _fuente("metodo.html")
    i = f.index("@keyframes dup-marca")
    bloque = f[i:i + 900]
    assert "@media (prefers-reduced-motion" in bloque
    assert "animation: none" in bloque[bloque.index("@media (prefers-reduced-motion"):]
