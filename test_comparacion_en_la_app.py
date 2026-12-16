"""«Comparación» y el aviso de retención de más, montados en Streamlit (2026-12-15).

Las cifras se vigilan en `test_comparacion_unida.py` y lo que pinta el componente en
`test_comparacion_componente.py`. Aquí, lo que pasa entre la sesión y la vista: qué caso recibe
el componente, cómo se declara el país, cuándo se recalcula y a dónde lleva el aviso.
"""
import os

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

import logic
from ui import adapters, estado, vistas

_RAIZ = os.path.dirname(os.path.abspath(__file__))

_VISTA = """
import sys
sys.path.insert(0, {path!r})
import streamlit as st
from ui import vistas
from ui.chrome import Ruta
vistas.render_vista(Ruta(categoria="comparacion", vista="comparacion", etf=None, tema="Claro"))
""".format(path=_RAIZ)

_AVISO = """
import sys
sys.path.insert(0, {path!r})
import streamlit as st
from ui import heredadas
heredadas._aviso_tratado(st.session_state["_vd_resultados"])
st.session_state["_ruta"] = (st.session_state.get("vd_categoria"), st.session_state.get("vd_vista"))
""".format(path=_RAIZ)


def _fondo(retenido=100.0):
    hist = pd.DataFrame([{"Date": pd.Timestamp(2026, m, 5), "Action": "NRA Tax Adj", "Symbol": "MSTY",
                          "Amount": -retenido / 10} for m in range(1, 11)])
    return {"pocket_investment": 100.0, "market_value": 500.0, "dividends_collected_drip": 630.0,
            "dividends_cash_net": 270.0, "dividends_collected_cash": 270.0, "history": hist,
            "dividends_gross_by_year": {2026: 1000.0}, "dividends_gross_total": 1000.0}


@pytest.fixture
def montado(monkeypatch):
    """Guarda lo que la vista le pasa al componente y cuántas veces se corre el motor."""
    visto = {"datos": [], "pcts": [], "faltantes": [], "hora": 1000.0}

    def series(pcts=()):
        visto["pcts"].append(pcts)
        if visto["faltantes"] is None:
            return None
        hay = {"MSTY": "2024-02-22", "SMH": "2024-01-10", "SCHB": "2024-01-10"}
        return {"inicio": hay, "faltantes": list(visto["faltantes"])}
    monkeypatch.setattr(vistas, "comparacion_series", series)
    monkeypatch.setattr(vistas, "render_comparacion", lambda d, tema: visto["datos"].append(d))
    monkeypatch.setattr(vistas, "_ahora", lambda: visto["hora"])
    return visto


def _app(guion, **sesion) -> AppTest:
    at = AppTest.from_string(guion, default_timeout=25)
    for clave, valor in sesion.items():
        at.session_state[clave] = valor
    return _corre(at)


def _corre(at):
    at.run()
    assert at.exception == [], [e.value for e in at.exception]
    return at


def test_sin_archivo_no_pregunta_el_pais_y_abre_en_el_ejemplo(montado):
    at = _app(_VISTA)
    assert not at.selectbox
    assert montado["datos"][-1]["cliente"] is None and montado["pcts"] == [()]


def test_declarar_el_pais_aqui_cambia_el_caso_y_vale_para_toda_la_app(montado):
    at = _app(_VISTA, _vd_resultados={"MSTY": _fondo()})
    assert (montado["datos"][-1]["cliente"]["pais"], montado["datos"][-1]["cliente"]["tasa"]) == (None, 30)
    assert "¿En qué país pagas impuestos?" in " ".join(m.value for m in at.markdown)
    at.selectbox(key="vd_cmp_pais").select("México")
    _corre(at)
    c = montado["datos"][-1]["cliente"]
    assert (c["pais"], c["derecho"], c["tasa"], c["pct"]) == ("México", 10, 10, {"MSTY": 70})
    assert at.session_state[estado._CLAVE_PAIS] == "México", "quedó solo en esta vista"
    assert not at.selectbox, "ya lo declaró: no se le vuelve a preguntar"
    assert montado["pcts"] == [(70,)], "declarar el país no cambia las corridas"


def test_lo_que_le_aplican_llega_al_componente(montado):
    at = _app(_VISTA, _vd_resultados={"MSTY": _fondo(retenido=300.0)})
    at.selectbox(key="vd_cmp_pais").select("México")
    _corre(at)
    c = montado["datos"][-1]["cliente"]
    assert (c["derecho"], c["tasa"]) == (10, 30)


def test_las_corridas_se_guardan_y_solo_se_repiten_si_cambia_su_porcentaje(montado):
    at = _app(_VISTA, _vd_resultados={"MSTY": _fondo()})
    montado["hora"] += 10_000
    _corre(at)
    assert montado["pcts"] == [(70,)], "estaban completas: no caducan"
    otro = _fondo()
    otro["dividends_cash_net"] = 630.0
    at.session_state["_vd_resultados"] = {"MSTY": otro}
    _corre(at)
    assert montado["pcts"] == [(70,), (50,)]


@pytest.mark.parametrize("fallo", [["NVDY"], None])
def test_si_falto_un_fondo_reintenta_a_los_cinco_minutos_y_no_antes(montado, fallo):
    montado["faltantes"] = fallo
    at = _app(_VISTA)
    assert bool(at.warning) == (fallo is None), "sin ningún fondo hay que decirlo"
    montado["hora"] += 299
    _corre(at)
    assert len(montado["pcts"]) == 1
    montado["hora"] += 2
    montado["faltantes"] = []
    _corre(at)
    assert len(montado["pcts"]) == 2 and not at.warning


# ── El aviso de Portafolios ───────────────────────────────────────────────────────────

def _perfil(monkeypatch, pais):
    monkeypatch.setattr(estado, "perfil_fiscal",
                        lambda: logic.build_fiscal_profile(country=pais, source="manual" if pais else None))


def test_el_aviso_sale_con_sus_cifras_y_lleva_a_impuestos(monkeypatch):
    _perfil(monkeypatch, "México")
    at = _app(_AVISO, _vd_resultados={"MSTY": _fondo(retenido=300.0)})
    texto = " ".join(m.value for m in at.markdown)
    assert "Te están reteniendo de más: 30% en vez de 10%" in texto and "W-8BEN" in texto
    at.button(key="vd_aviso_tratado_ir").click()
    _corre(at)
    assert at.session_state["_ruta"] == ("impuestos", "impuestos")


@pytest.mark.parametrize("pais, retenido", [("México", 100.0), ("Colombia", 300.0), (None, 300.0)])
def test_sin_nada_que_reclamar_no_hay_aviso(monkeypatch, pais, retenido):
    _perfil(monkeypatch, pais)
    at = _app(_AVISO, _vd_resultados={"MSTY": _fondo(retenido=retenido)})
    assert not at.button and "reteniendo de más" not in " ".join(m.value for m in at.markdown)


def test_portafolios_pinta_el_aviso(monkeypatch):
    """Que exista no basta: la vista tiene que llamarlo."""
    from ui import heredadas
    llamado = []
    for nombre in ("_render_total_cuenta", "_portafolio_dividendos"):
        monkeypatch.setattr(heredadas, nombre, lambda *a, **k: None)
    monkeypatch.setattr(heredadas, "_tus_dos_portafolios", lambda *a, **k: ([], []))
    monkeypatch.setattr(heredadas, "_aviso_tratado", lambda r: llamado.append(sorted(r)))
    heredadas.render_portafolios({"MSTY": _fondo()})
    assert llamado == [["MSTY"]]


def test_la_vista_pide_las_corridas_de_verdad():
    """Los dobles de arriba tienen que ocupar el sitio de la función real."""
    assert vistas.comparacion_series is adapters.comparacion_series
