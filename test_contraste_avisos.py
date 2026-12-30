"""El texto de los avisos y el botón elegido se leen en los dos temas (2026-12-30).

El mismo fallo de `test_contraste_metricas.py`: Streamlit pinta sus avisos (`st.warning`,
`st.info`, `st.error`) y la opción elegida de un grupo de botones con colores que no siguen el
tema de la app. En oscuro, los avisos daban entre 2.21:1 y 3.28:1 y el fondo elegido en «Fondo por
fondo», 2.69:1. En claro, tres de los cuatro avisos se quedaban entre 4.20 y 4.44.
"""
import re

import pytest

from test_contraste_metricas import _LEER, _TEMAS, _estilos, _faltan_en_streamlit, _pintar, _token
from test_contraste_notas import MINIMO, _contraste
from ui.tokens import THEMES

_AVISO = '[data-testid="stAlert"] p'
_ELEGIDO = '[data-testid="stButtonGroup"] button[aria-checked="true"]'


def _encima(rgba, fondo):
    """El color que se ve al poner un `rgba(…)` sobre un fondo opaco."""
    *rgb, a = map(float, re.findall(r"[\d.]+", rgba))
    return "#" + "".join(f"{round(c * a + int(fondo[i:i + 2], 16) * (1 - a)):02x}" for c, i in zip(rgb, (1, 3, 5)))


@pytest.mark.parametrize("tema", _TEMAS)
def test_el_texto_de_un_aviso_lleva_un_color_del_tema_que_se_lee(tema, monkeypatch):
    token = _token(_estilos(tema, monkeypatch), _AVISO)
    assert token, "ninguna regla le da color al texto de los avisos: vuelve el de Streamlit"
    razon = _contraste(THEMES[tema][token], THEMES[tema]["ground"])
    assert razon >= MINIMO, f"tema {tema}: el texto de un aviso da {razon:.2f}:1"


@pytest.mark.parametrize("tema", _TEMAS)
def test_el_boton_elegido_lleva_colores_del_tema_que_se_leen(tema, monkeypatch):
    """Con `!important`: sin él gana la hoja de Streamlit (lo mide la prueba del navegador)."""
    css, colores = _estilos(tema, monkeypatch), THEMES[tema]
    letra, relleno = (_token(css, _ELEGIDO, p, manda=True) for p in ("color", "background"))
    assert letra and relleno, "el botón elegido vuelve al azul fijo de Streamlit"
    razon = _contraste(colores[letra], _encima(colores[relleno], colores["ground"]))
    assert razon >= MINIMO, f"tema {tema}: el botón elegido da {razon:.2f}:1"


def test_streamlit_sigue_llamando_igual_a_los_avisos_y_a_los_grupos_de_botones():
    faltan = _faltan_en_streamlit(("stAlert", "stButtonGroup"))
    assert not faltan, f"Streamlit ya no usa {faltan}: la regla de color dejó de aplicar"


_SCRIPT = """
import sys
sys.path.insert(0, {raiz!r})
import streamlit as st
from ui import chrome
chrome.inyectar_estilos(st.query_params["tema"])
for tipo in ("warning", "info", "error", "success"):
    getattr(st, tipo)(tipo)
for clave in ("vd_etfs", "vd_secciones"):
    with st.container(key=clave):
        st.segmented_control(clave, (clave + " elegido", clave + " otro"), default=clave + " elegido")
"""


@pytest.fixture(scope="module")
def pintados(tmp_path_factory):
    def leer(pagina):
        botones = pagina.locator('[data-testid="stButtonGroup"] button p')
        botones.nth(3).wait_for(timeout=60000)
        return pagina.locator(_AVISO).evaluate_all(_LEER) + botones.evaluate_all(_LEER)
    return _pintar(tmp_path_factory, _SCRIPT, leer)


@pytest.mark.parametrize("tema", _TEMAS)
def test_en_el_navegador_se_leen_los_cuatro_avisos_y_los_botones(pintados, tema):
    razones = {t: round(_contraste(color, fondo), 2) for t, color, fondo in pintados[tema]}
    assert list(razones) == ["warning", "info", "error", "success", "vd_etfs elegido", "vd_etfs otro",
                             "vd_secciones elegido", "vd_secciones otro"]
    assert min(razones.values()) >= MINIMO, f"tema {tema}: {razones}"
    fondos = {fondo for _, _, fondo in pintados[tema][:4]} | {THEMES[tema]["ground"].lower()}
    assert len(fondos) == 5, f"tema {tema}: los avisos no se midieron sobre su propio color, sino sobre {fondos}"


@pytest.mark.parametrize("tema", _TEMAS)
def test_la_pestana_de_la_seccion_elegida_sigue_sin_recuadro(pintados, tema):
    """Las secciones son el mismo grupo de botones con su propio aspecto: la regla no las toca."""
    letra_y_fondo = {t: (color, fondo) for t, color, fondo in pintados[tema]}["vd_secciones elegido"]
    assert letra_y_fondo == (THEMES[tema]["ink"].lower(), THEMES[tema]["ground"].lower())
