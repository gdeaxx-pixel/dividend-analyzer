"""Las cifras de `st.metric` siguen el tema de la app (2026-12-30).

Streamlit pinta la etiqueta y la cifra con su propio `textColor`, que `.streamlit/config.toml`
fija en #1a1a1a para los dos temas. En oscuro, las dos cifras del aviso del W-8BEN («Fondo por
fondo») y sus rótulos daban 1.06:1 contra el fondo: no se leían.

Lo que corre en el CI mira la hoja de estilos que se inyecta y que Streamlit siga llamando igual
a esos elementos. Que la regla GANE a la de Streamlit solo lo dice un navegador: esa prueba
arranca la app con el aviso de verdad y se salta sin Chromium.
"""
import glob
import os
import re

import pytest

from test_carga_un_camino import _reglas
from test_contraste_notas import MINIMO, _contraste
from ui import chrome
from ui.tokens import THEMES

_TESTIDS = ("stMetricLabel", "stMetricValue")
_TEMAS = ("Claro", "Oscuro")


def _estilos(tema, monkeypatch):
    """La hoja que se inyecta, sin comentarios: `_reglas` los pegaría al primer selector."""
    puesto = []
    monkeypatch.setattr(chrome.st, "markdown", lambda html, **k: puesto.append(html))
    chrome.inyectar_estilos(tema)
    return re.sub(r"/\*.*?\*/", "", "".join(puesto), flags=re.S)


def _token(css, selector, propiedad="color", manda=False):
    """El último token que las reglas con ese selector exacto le dan a la propiedad, o None.
    Con `manda`, solo cuentan las que llevan `!important`."""
    final = r"\s*!important" if manda else ""
    puestos = [m.group(1) for sel, cuerpo in _reglas(css) if selector in [s.strip() for s in sel.split(",")]
               for m in [re.search(rf"(?:^|[;\s]){propiedad}:\s*var\(--([\w-]+)\){final}", cuerpo)] if m]
    return puestos[-1] if puestos else None


def _faltan_en_streamlit(testids):
    st_dir = os.path.dirname(chrome.st.__file__)
    paquetes = glob.glob(os.path.join(st_dir, "static", "static", "js", "*.js"))
    assert paquetes, "no encontré los .js de Streamlit"
    textos = [open(p, encoding="utf-8").read() for p in paquetes]
    return [t for t in testids if not any(re.search(rf"[\"'`]{t}[\"'`]", js) for js in textos)]


@pytest.mark.parametrize("tema", _TEMAS)
@pytest.mark.parametrize("testid", _TESTIDS)
def test_la_cifra_y_su_rotulo_llevan_un_color_del_tema_que_se_lee(tema, testid, monkeypatch):
    token = _token(_estilos(tema, monkeypatch), f'[data-testid="{testid}"] p')
    assert token, f"ninguna regla le da color a {testid}: vuelve el #1a1a1a fijo de Streamlit"
    razon = _contraste(THEMES[tema][token], THEMES[tema]["ground"])
    assert razon >= MINIMO, f"tema {tema}: {testid} da {razon:.2f}:1 sobre el fondo"


def test_streamlit_sigue_llamando_igual_a_la_cifra_y_al_rotulo():
    faltan = _faltan_en_streamlit(_TESTIDS)
    assert not faltan, f"Streamlit ya no usa {faltan}: la regla de color dejó de aplicar"


_SCRIPT = """
import sys
sys.path.insert(0, {raiz!r})
import streamlit as st
from ui import chrome, vistas
chrome.inyectar_estilos(st.query_params["tema"])
vistas.logic.build_withholding_diagnosis = lambda *a, **k: dict(
    verdict="tratado_no_aplicado", label="Te retienen de más.", refund_roc=1.25, gap_w8ben=0.5)
vistas.render_aviso_retencion({{}}, "SCHB")
"""

# Texto, color y fondo de cada elemento; el fondo es el que se ve, con lo semitransparente sumado.
_LEER = r"""els => {
  document.getAnimations().filter(a => a instanceof CSSTransition).forEach(a => a.finish());
  const num = c => c.match(/[\d.]+/g).map(Number);
  const hex = v => '#' + v.slice(0, 3).map(n => Math.round(n).toString(16).padStart(2, '0')).join('');
  return els.map(p => {
    const capas = [];
    for (let e = p; e; e = e.parentElement) { const c = num(getComputedStyle(e).backgroundColor); capas.unshift(c); if (c.length < 4) break; }
    const fondo = capas.reduce((f, [r, g, b, a = 1]) => [r, g, b].map((x, i) => x * a + f[i] * (1 - a)), [255, 255, 255]);
    return [p.textContent, hex(num(getComputedStyle(p).color)), hex(fondo)];
  });
}"""


def _pintar(tmp_path_factory, script, leer):
    """`leer(pagina)` en cada tema, con el script corriendo en un Streamlit de verdad."""
    sync_api = pytest.importorskip("playwright.sync_api")
    from test_cierre_popover_navegador import _RAIZ, _arrancar
    ruta = tmp_path_factory.mktemp("contraste") / "app.py"
    ruta.write_text(script.format(raiz=_RAIZ), encoding="utf-8")
    with sync_api.sync_playwright() as pw:
        try:
            nav = pw.chromium.launch()
        except Exception as error:  # sin Chromium instalado (CI)
            pytest.skip(f"Chromium no disponible: {error}")
        proc, url = _arrancar(ruta)
        try:
            out = {}
            for tema in _TEMAS:
                pagina = nav.new_page()
                pagina.goto(f"{url}/?tema={tema}")
                out[tema] = leer(pagina)
                pagina.close()
            nav.close()
            return out
        finally:
            proc.terminate()
            proc.wait(10)


@pytest.fixture(scope="module")
def pintadas(tmp_path_factory):
    def leer(pagina):
        textos = pagina.locator('[data-testid="stMetric"] p')
        textos.nth(3).wait_for(timeout=60000)
        return textos.evaluate_all(_LEER)
    return _pintar(tmp_path_factory, _SCRIPT, leer)


@pytest.mark.parametrize("tema", _TEMAS)
def test_en_el_navegador_se_leen_las_dos_cifras_del_aviso_del_w8ben(pintadas, tema):
    textos = [t for t, _, _ in pintadas[tema]]
    assert textos == ["Puede volver solo (ROC)", "$1.25", "No vuelve solo (W-8BEN)", "$0.50"]
    razones = {t: round(_contraste(color, fondo), 2) for t, color, fondo in pintadas[tema]}
    assert min(razones.values()) >= MINIMO, f"tema {tema}: {razones}"
    fondos = {fondo for _, _, fondo in pintadas[tema]}
    assert fondos == {THEMES[tema]["ground"].lower()}, f"tema {tema}: medido sobre {fondos}, no sobre el de la app"
