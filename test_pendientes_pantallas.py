"""Cuatro avisos que las pantallas no daban: «Lo que toca vigilar» revisaba fondos cuyo
resultado no se puede medir, el pie de «Por portafolio» callaba las ventas y la línea de
la cuenta no decía qué fondos se quedaron sin precios. Cifras redondas inventadas."""
import os

import pytest

import logic
from ui import adapters, heredadas
from ui.adapters import portafolios_data, total_cuenta_data, vigilar_data

_RAIZ = os.path.dirname(os.path.abspath(__file__))

PIERDE = {"pocket_investment": 1000, "market_value": 700, "dividends_net_total": 100,
          "net_profit": -200, "roc_accumulated": 0.0}
ROTO = {"pocket_investment": 10, "market_value": 5000, "dividends_net_total": 50,
        "net_profit": 5040, "roc_accumulated": 0.0}
VENDIO = {"pocket_investment": 1000, "capital_comprado": 2500, "market_value": 1500,
          "dividends_net_total": 200, "net_profit": 1700}
SALUD = {"PIERDE": {"verdict": "mixed", "nav_cagr": -5.0},
         "ROTO": {"verdict": "mixed", "nav_cagr": -5.0}}


@pytest.fixture
def roto_es_poco_fiable(monkeypatch):
    monkeypatch.setattr(logic, "assess_ticker_quality",
                        lambda res, t: {"level": "unreliable" if t == "ROTO" else "ok"})


def test_vigilar_calla_las_alertas_que_salen_de_un_resultado_que_no_se_puede_medir(roto_es_poco_fiable):
    """ROTO «pierde» 5.040 al revés: su resultado no vale. Con el precio en señales mezcladas
    conserva esa alerta, que no sale del resultado, y pierde las que sí."""
    roto = dict(ROTO, net_profit=-5040, realized_yield=30.0, roc_accumulated=20.0)
    d = vigilar_data({"PIERDE": PIERDE, "ROTO": roto}, SALUD)
    por = {f["ticker"]: f for f in d["fondos"]}
    assert [f["clave"] for f in por["ROTO"]["flags"]] == ["precio", "roc"]
    assert {"cubre", "precio"} <= {f["clave"] for f in por["PIERDE"]["flags"]}
    assert por["ROTO"]["retorno"] == "sin medir" and por["ROTO"]["retorno_pct"] is None
    assert por["ROTO"]["tono"] == "" and por["ROTO"]["sin_resultado"] is True
    assert por["PIERDE"]["sin_resultado"] is False and por["PIERDE"]["retorno"] != "sin medir"
    assert [f["ticker"] for f in d["fondos"]] == ["PIERDE", "ROTO"], "sin cifra no encabeza la lista"
    assert d["sin_contar"] == [] and d["sin_medir"] is None


def test_vigilar_conserva_la_alerta_de_precio_de_un_fondo_sin_medir(roto_es_poco_fiable):
    salud = {"ROTO": {"verdict": "destructive", "nav_cagr": -30.0}}
    d = vigilar_data({"ROTO": ROTO}, salud)
    (fondo,) = d["fondos"]
    assert [(f["clave"], f["gravedad"]) for f in fondo["flags"]] == [("precio", "alto")]
    assert [r["clave"] for r in d["rutas"]] == ["real"], "la ruta a Comparación no se pierde"


def test_un_fondo_sin_medir_y_sin_alerta_de_precio_no_pasa_por_sano(roto_es_poco_fiable):
    d = vigilar_data({"PIERDE": PIERDE, "ROTO": ROTO},
                     {"PIERDE": SALUD["PIERDE"], "ROTO": {"verdict": "accounting", "nav_cagr": 2.0}})
    assert [f["ticker"] for f in d["fondos"]] == ["PIERDE"] and d["sanos"] is None
    assert d["sin_contar"] == ["ROTO"]
    assert d["sin_medir"] == "ROTO: sin alertas de precio; su historial no deja medir su resultado."
    assert d["eyebrow"].startswith("Portafolio Dividendos · 2 fondos")


def test_vigilar_con_todos_medibles_no_dice_nada_de_mas():
    d = vigilar_data({"PIERDE": PIERDE}, {"PIERDE": SALUD["PIERDE"]})
    assert d["sin_contar"] == [] and d["sin_medir"] is None
    assert d["fondos"][0]["sin_resultado"] is False


def test_vigilar_solo_con_fondos_sin_medir_lo_dice_en_vez_de_callar(roto_es_poco_fiable):
    d = vigilar_data({"ROTO": ROTO}, {"ROTO": {"verdict": "accounting", "nav_cagr": 2.0}})
    assert d is not None and d["fondos"] == [] and d["sin_contar"] == ["ROTO"]


def test_vigilar_pinta_la_linea_de_los_fondos_sin_medir():
    html = open(os.path.join(_RAIZ, "ui", "componentes", "vigilar.html"), encoding="utf-8").read()
    assert 'id="vig-sin-medir" hidden' in html
    assert "if (DATA.sin_medir) { sinMedir.textContent = DATA.sin_medir; sinMedir.hidden = false; }" in html


def test_por_portafolio_publica_lo_que_devolvieron_las_ventas():
    d = portafolios_data({"VENDIO": VENDIO, "PIERDE": PIERDE},
                         {"VENDIO": "mode_b", "PIERDE": "mode_a"})
    por_clave = {g["clave"]: g for g in d["grupos"]}
    assert por_clave["crec"]["ventas"] == pytest.approx(1500.0), "2.500 comprados − 1.000 que quedan"
    assert por_clave["div"]["ventas"] == 0.0


def _pie_de_portafolios(resultados, mapa):
    sync_api = pytest.importorskip("playwright.sync_api")
    from ui import componentes
    datos = portafolios_data(resultados, mapa)
    html = componentes._con_tema(componentes._plantilla("portafolios.html"), "Claro")
    assert html.count("{{DATA_JSON}}") == 1
    html = "<!doctype html>" + html.replace("{{DATA_JSON}}", componentes._json(datos, ensure_ascii=False))
    try:
        with sync_api.sync_playwright() as pw:
            nav = pw.chromium.launch()
            pagina = nav.new_page(viewport={"width": 1100, "height": 1200})
            pagina.set_content(html)
            pagina.wait_for_timeout(300)
            pie = pagina.evaluate("() => document.getElementById('foot').innerText")
            nav.close()
    except sync_api.Error as e:
        pytest.skip(f"Chromium no disponible: {e}")
    return pie


def test_el_pie_de_por_portafolio_cuenta_las_ventas_solo_si_las_hubo():
    con = _pie_de_portafolios({"VENDIO": VENDIO}, {"VENDIO": "mode_b"})
    sin = _pie_de_portafolios({"PIERDE": PIERDE}, {"PIERDE": "mode_a"})
    assert "+ lo que te devolvieron tus ventas − lo que compraste" in con
    assert sin.startswith("Retorno total = valor de hoy + efectivo cobrado − invertido.")


def test_la_linea_de_la_cuenta_dice_que_fondos_se_quedaron_sin_precios():
    d = total_cuenta_data({"PIERDE": PIERDE, "CAIDO": {"error": "sin precios"},
                           "OTRO": {"error": "sin precios"}, "CORTO": {"skipped": True}})
    assert d["sin_precios"] == ["CAIDO", "OTRO"], "un fondo descartado por corto no es un fallo de precios"
    nota = heredadas._notas_total_cuenta(d)
    assert "No pudimos traer los precios de CAIDO y OTRO: no están en estas cifras." in nota


def test_un_solo_fondo_sin_precios_va_en_singular_y_escapado():
    nota = heredadas._notas_total_cuenta({"sin_precios": ["<b>X"], "sin_contar": [], "cobrado_ventas": 0})
    assert "No pudimos traer los precios de &lt;b&gt;X: no está en estas cifras." in nota


def test_sin_fondos_caidos_la_linea_no_añade_nada():
    d = total_cuenta_data({"PIERDE": PIERDE})
    assert d["sin_precios"] == [] and "precios" not in heredadas._notas_total_cuenta(d)
