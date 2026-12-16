"""«Alta» exige que algo se haya comparado.

Tres caminos daban «Confiabilidad alta» sin que ninguna fuente confirmara nada: un 1042-S
sin dividendos que cruzar, un reporte de ingresos que no toca ninguna posición y un fondo
sin precios. Ahora dicen «Sin contrastar». (Que Comparación diga que el 30 % es la tasa general
cuando no hay país declarado se vigila en `test_comparacion_componente.py`.)
"""
import pandas as pd
import pytest

from ui import componentes, validacion
from ui import estado
from ui.adapters import cobertura_data
from ui.validacion import (SIN_CONTRASTAR, _puntuacion_acertividad, clase_nivel,
                           hay_alertas, nivel_confiabilidad)

SIN_NADA = ["Sin discrepancias entre las fuentes disponibles."]
R_SIN_DIVIDENDOS = ("Tu archivo de transacciones no registra dividendos en 2025, el ano del "
                    "formulario. No hay solapamiento que comparar — no es un error.")
R_SIN_ANIO = ("El formulario no declara ano fiscal, asi que no se puede acotar la "
              "comparacion a un ano. Se muestran solo las cifras del 1042-S.")
R_INGRESOS = "El reporte de ingresos no se pudo cruzar con ninguna posición analizada."


class _FakeSt:
    def __init__(self):
        self.out = []
        self.session_state = {"_wizard_pos_confirmed": True}

    def markdown(self, h, **k):
        self.out.append(h)

    def caption(self, t, **k):
        pass

    def expander(self, titulo, **k):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def html(self):
        return " ".join(self.out)


@pytest.fixture
def fake(monkeypatch):
    f = _FakeSt()
    monkeypatch.setattr(validacion, "st", f)
    import streamlit
    monkeypatch.setattr(streamlit, "session_state", f.session_state)
    monkeypatch.setattr(estado, "perfil_fiscal",
                        lambda: {"rate_declared": True, "country": "Colombia",
                                 "rate_pct": 30.0, "has_treaty": False})
    return f


def _pendientes(cartera):
    return {s["clave"]: s["falta"] for s in cobertura_data(cartera)["segmentos"]
            if s["estado"] == "pendiente"}


def _ok():
    return {"history_incomplete": False, "csv_coverage_pct": 100.0,
            "valuation_date": "2026-09-20", "current_price": 17.5}


def _cartera():
    return {"MSTY": _ok(), "SCHB": _ok()}


def _hist(filas, ticker="MSTY"):
    return pd.DataFrame([{"Date": pd.Timestamp(d), "Action": a, "Amount": m, "Ticker": ticker}
                         for d, a, m in filas])


def _form(bruto, anio=2025):
    return {"tax_year": anio, "forms": [
        {"unique_form_id": "1", "income_code": "06", "gross_income": bruto,
         "federal_tax_withheld": round(bruto * 0.3), "withholding_credit": 0.0}]}


def test_sin_fuentes_extra_la_cartera_sana_sigue_en_alta(fake):
    assert _puntuacion_acertividad(_cartera()) == ("Alta", SIN_NADA)
    assert hay_alertas(_cartera()) is False
    assert _pendientes(_cartera()) == {}


# --- 1042-S ------------------------------------------------------------------------------

def test_un_1042s_sin_dividendos_que_cruzar_no_da_alta(fake):
    fake.session_state["_wizard_1042s"] = _form(1000.0)
    assert validacion.validacion_1042s(_cartera())["status"] == "no_overlap"
    assert _puntuacion_acertividad(_cartera()) == (SIN_CONTRASTAR, [R_SIN_DIVIDENDOS])
    assert _pendientes(_cartera()) == {
        "fiscal": "Tu 1042-S no se pudo comparar con tu archivo."}


def test_un_1042s_sin_anio_no_da_alta_ni_escribe_none(fake):
    cartera = _cartera()
    cartera["MSTY"]["history"] = _hist([("2025-06-01", "Cash Dividend", 1000.0)])
    fake.session_state["_wizard_1042s"] = _form(1000.0, anio=None)
    assert _puntuacion_acertividad(cartera) == (SIN_CONTRASTAR, [R_SIN_ANIO])
    validacion._render_1042s(cartera)
    assert "None" not in fake.html()
    assert "Dividendo bruto — Tu archivo" in fake.html()
    assert "Sin comparar" in fake.html() and "Sin año en común" not in fake.html()


def test_un_1042s_que_coincide_si_da_alta(fake):
    cartera = _cartera()
    cartera["MSTY"]["history"] = _hist([("2025-06-01", "Cash Dividend", 1000.0)])
    fake.session_state["_wizard_1042s"] = _form(1000.0)
    assert validacion.validacion_1042s(cartera)["status"] == "match"
    assert _puntuacion_acertividad(cartera) == ("Alta", SIN_NADA)
    assert _pendientes(cartera) == {}
    validacion._render_1042s(cartera)
    assert "Dividendo bruto 2025 — Tu archivo" in fake.html()


# --- Reporte de ingresos -----------------------------------------------------------------

def test_un_reporte_de_ingresos_que_no_cruza_con_nada_no_da_alta(fake):
    fake.session_state["_wizard_income_summary"] = {
        "tickers": {"ZZZ": {"received_total": 50.0}}}
    assert _puntuacion_acertividad(_cartera()) == (SIN_CONTRASTAR, [R_INGRESOS])
    assert _pendientes(_cartera()) == {
        "fiscal": "Tu reporte de ingresos no se pudo cruzar con ninguna posición."}


def test_basta_una_posicion_validada_contra_ingresos_para_alta(fake):
    cartera = _cartera()
    cartera["MSTY"]["history"] = _hist([("2025-06-01", "Cash Dividend", 100.0)])
    fake.session_state["_wizard_income_summary"] = {
        "tickers": {"MSTY": {"received_total": 100.0}}}
    assert _puntuacion_acertividad(cartera) == ("Alta", SIN_NADA)
    assert _pendientes(cartera) == {}


def test_una_alerta_de_ingresos_sigue_siendo_media(fake):
    cartera = _cartera()
    cartera["MSTY"]["history"] = _hist([("2025-06-01", "Cash Dividend", 100.0)])
    fake.session_state["_wizard_income_summary"] = {
        "tickers": {"MSTY": {"received_total": 5000.0}}}
    nivel, razones = _puntuacion_acertividad(cartera)
    assert nivel == "Media"
    assert R_INGRESOS not in razones


# --- Fondo sin precios -------------------------------------------------------------------

@pytest.mark.parametrize("rotos, razon, dona", [
    (["CONY"], "1 posición sin precios: no se pudo revisar.",
     "1 posición no tiene precios: no se pudo revisar."),
    (["CONY", "NVDY"], "2 posiciones sin precios: no se pudieron revisar.",
     "2 posiciones no tienen precios: no se pudo revisar."),
])
def test_un_fondo_sin_precios_no_da_alta(fake, rotos, razon, dona):
    cartera = dict(_cartera(), **{t: {"error": "sin precios"} for t in rotos})
    assert _puntuacion_acertividad(cartera) == (SIN_CONTRASTAR, [razon])
    assert _pendientes(cartera) == {"valoracion": dona}


def test_un_excluido_no_cuenta_como_fondo_sin_precios(fake):
    cartera = dict(_cartera(), ZZZ={"skipped": True, "reason": "not_known_etf",
                                    "error": "x"})
    assert _puntuacion_acertividad(cartera)[0] == "Alta"


def test_las_tres_causas_se_listan_juntas(fake):
    cartera = dict(_cartera(), CONY={"error": "sin precios"})
    fake.session_state["_wizard_1042s"] = _form(1000.0)
    fake.session_state["_wizard_income_summary"] = {
        "tickers": {"ZZZ": {"received_total": 50.0}}}
    assert _puntuacion_acertividad(cartera) == (
        SIN_CONTRASTAR,
        [R_SIN_DIVIDENDOS, R_INGRESOS, "1 posición sin precios: no se pudo revisar."])
    assert _pendientes(cartera) == {
        "fiscal": "Tu 1042-S no se pudo comparar con tu archivo.",
        "valoracion": "1 posición no tiene precios: no se pudo revisar."}


def test_una_discrepancia_real_manda_y_lo_no_comparado_se_sigue_diciendo(fake):
    cartera = dict(_cartera(), CONY={"error": "sin precios"})
    cartera["MSTY"]["history"] = _hist([("2025-06-01", "Cash Dividend", 100.0)])
    fake.session_state["_wizard_1042s"] = _form(1000.0)
    nivel, razones = _puntuacion_acertividad(cartera)
    assert nivel == "Media"
    assert len(razones) == 2 and "900.00 dolares mas" in razones[0]
    assert razones[1] == "1 posición sin precios: no se pudo revisar."
    assert set(_pendientes(cartera)) == {"fiscal", "valoracion"}


# --- Dónde se ve -------------------------------------------------------------------------

def test_la_cabecera_lo_trata_como_aviso(fake):
    cartera = dict(_cartera(), CONY={"error": "sin precios"})
    assert nivel_confiabilidad(cartera) == SIN_CONTRASTAR
    assert hay_alertas(cartera) is True


def test_el_panel_lo_escribe_con_su_clase(fake, monkeypatch):
    monkeypatch.setattr(validacion, "_render_calidad_datos", lambda r: None)
    monkeypatch.setattr(validacion, "_render_notas_tecnicas", lambda r: None)
    monkeypatch.setattr(validacion, "_render_excluidos", lambda r: None)
    validacion.render_validacion_datos(dict(_cartera(), CONY={"error": "sin precios"}))
    html = fake.html()
    assert '<div class="vd-val-score vd-val-score-sin-contrastar">' in html
    assert '<p class="vd-val-score-etiqueta">Confiabilidad sin contrastar</p>' in html
    assert "1 posición sin precios: no se pudo revisar." in html
    assert "Sin discrepancias" not in html


def test_cada_nivel_tiene_su_regla_de_estilo():
    for nivel in ("Alta", "Media", "Baja", SIN_CONTRASTAR):
        assert f".vd-val-score-{clase_nivel(nivel)} .vd-val-score-etiqueta" \
            in validacion.ESTILOS_VALIDACION, nivel
    assert " " not in clase_nivel(SIN_CONTRASTAR)
