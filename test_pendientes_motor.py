"""Seis defectos latentes del motor y sus herramientas, cada uno con su caso a mano:
porcentaje e importe con coma decimal, compra inicial con un hueco de precio, años del
crecimiento anual, historial de IBKR en otra moneda base, casilla del ROC de cierre sin
número y fallo de mercado guardado seis horas en la vista de riesgo."""
import os
import sys

import pandas as pd
import pytest

import backtest
import fetch_roc_19a
import logic
from test_ventas_sobre_lo_comprado import COMPRA_10_A_100, _correr, _mercado

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools"))
import fetch_roc_ici  # noqa: E402


@pytest.mark.parametrize("texto, esperado", [
    ("12,5%", 12.5), ("0,5 %", 0.5), ("7,25", 7.25), ("12.5%", 12.5), ("100%", 100.0),
    ("0%", 0.0), ("—", None),
])
def test_el_porcentaje_con_coma_decimal_se_lee_entero(texto, esperado):
    assert fetch_roc_19a._parse_pct(texto) == esperado


@pytest.mark.parametrize("texto, esperado", [
    ("0,25", 0.25), ("$0,5", 0.5), ("0,125", 0.125), ("10,125", 10125.0), ("1,2345", 1.2345), ("$1,234.50", 1234.5),
    ("1,234", 1234.0), ("0.25", 0.25), ("$12", 12.0), ("n/a", None),
])
def test_el_importe_distingue_coma_decimal_de_separador_de_miles(texto, esperado):
    assert fetch_roc_19a._parse_money(texto) == esperado


def _historia(cierres):
    dias = pd.date_range("2024-01-01", periods=len(cierres), freq="D")
    return dias, pd.DataFrame({"Close": cierres, "Dividends": [0.0] * len(cierres)}, index=dias)


def test_la_simulacion_compra_el_primer_dia_que_tiene_cierre():
    dias, h = _historia([float("nan"), 10.0, 10.0, 12.0])
    r = backtest.run_backtest("F", dias[0], initial_capital=100.0, drip=True, history=h)
    assert r.initial_shares == pytest.approx(10.0), "100 entre el primer cierre válido, 10"
    assert r.daily["total_value"].iloc[-1] == pytest.approx(120.0)
    assert r.daily.index[0] == dias[1], "la corrida empieza el día de la compra"


def test_un_cierre_en_cero_tampoco_sirve_para_comprar():
    dias, h = _historia([0.0, 10.0, 12.0])
    r = backtest.run_backtest("F", dias[0], initial_capital=100.0, drip=True, history=h)
    assert r.initial_shares == pytest.approx(10.0) and r.daily.index[0] == dias[1]


def test_una_posicion_que_ya_existia_conserva_los_dias_sin_cierre():
    dias, h = _historia([float("nan"), 10.0, 10.0])
    h.loc[dias[0], "Dividends"] = 1.0
    r = backtest.run_backtest("F", dias[0], initial_shares=10.0, drip=True, nra_rate=0.0, history=h)
    assert len(r.daily) == 3 and r.daily["total_value"].iloc[-1] == pytest.approx(110.0)


def test_la_simulacion_sin_hueco_inicial_no_cambia():
    dias, h = _historia([10.0, float("nan"), 10.0, 12.0])
    r = backtest.run_backtest("F", dias[0], initial_capital=100.0, drip=True, history=h)
    assert r.initial_shares == pytest.approx(10.0) and len(r.daily) == 4
    assert r.daily["total_value"].iloc[-1] == pytest.approx(120.0)


def test_el_crecimiento_anual_cuenta_los_años_hasta_hoy_si_la_posicion_sigue_abierta(monkeypatch):
    mercado = _mercado([100.0] * 30 + [150.0] * 270)
    s = _correr(monkeypatch, [COMPRA_10_A_100,
                              dict(Date="2024-03-01", Action="Dividend", Amount=10.0)], mercado)
    años = (mercado.index[-1] - pd.Timestamp(COMPRA_10_A_100["Date"])).days / 365.25
    assert años > 0.5, "el caso solo sirve si el mercado sigue mucho después de la última fila"
    assert s["cagr"] == pytest.approx((1.5 ** (1 / años) - 1) * 100, abs=0.01)


_TH = ("Statement,Header,Field Name,Field Value\n"
       "Statement,Data,Title,Transaction History\n"
       "Summary,Header,Field Name,Field Value\n"
       "Summary,Data,{rotulo},{base}\n"
       "Transaction History,Header,Date,Account,Description,Transaction Type,Symbol,Quantity,"
       "Price,Price Currency,Gross Amount ,Commission,Net Amount\n"
       "Transaction History,Data,2025-01-21,U1,X,Buy,SCHD,10,25.00,USD,-250.00,-1.00,-251.00\n"
       "Transaction History,Data,2025-02-28,U1,X,Dividend,SCHD,,,USD,10.00,,10.00\n")


@pytest.mark.parametrize("rotulo", ["Base Currency", "Divisa base"])
def test_el_historial_de_ibkr_en_otra_moneda_base_no_se_cuenta_como_dolares(rotulo):
    df = logic.parse_ibkr_csv(_TH.format(rotulo=rotulo, base="EUR").encode())
    assert df.empty
    assert df.attrs["otra_moneda"] == {"total": 2, "por_moneda": {"EUR": 2}}


@pytest.mark.parametrize("base", ["USD", "", "Dólar"])
def test_el_historial_de_ibkr_en_dolares_o_sin_moneda_declarada_queda_igual(base):
    df = logic.parse_ibkr_csv(_TH.format(rotulo="Base Currency", base=base).encode())
    assert len(df) == 2 and "otra_moneda" not in df.attrs
    assert df["Amount"].astype(float).abs().sum() == pytest.approx(260.0)


def test_una_casilla_del_roc_sin_numero_no_es_un_cero():
    assert fetch_roc_ici._num(None) is None and fetch_roc_ici._num("-") is None
    assert fetch_roc_ici._num(0) == 0.0 and fetch_roc_ici._num(1.5) == 1.5
    assert fetch_roc_ici._num_str("") is None and fetch_roc_ici._num_str("0.00000000") == 0.0


def test_un_año_con_la_casilla_sin_llenar_queda_sin_cierre(capsys):
    filas = [("LLENO", 2025, 10.0, 4.0, "doc", "url"), ("LLENO", 2025, 10.0, 0.0, "doc", "url"),
             ("VACIO", 2025, 10.0, None, "doc", "url"), ("VACIO", 2025, 10.0, 5.0, "doc", "url"),
             ("VACIO", 2024, 10.0, 0.0, "doc", "url")]
    out = fetch_roc_ici.build_yaml_entries(fetch_roc_ici.aggregate(filas), "2026-01-01")
    assert out["LLENO"][2025]["roc_pct"] == 20.0
    assert 2025 not in out["VACIO"], "media casilla no da un porcentaje de cierre"
    assert out["VACIO"][2024]["roc_pct"] == 0.0, "el cero publicado sí se guarda"
    assert "VACIO 2025: 1 fila(s) sin número" in capsys.readouterr().err


def test_riesgo_no_guarda_seis_horas_un_fallo_de_mercado(monkeypatch):
    import price_cache
    from ui import riesgo

    llamadas = []

    class _R:
        def __init__(self, h):
            self.history = h

    estado = {"falla": True}

    def _load(t):
        llamadas.append(t)
        if t == "MALO" and estado["falla"]:
            raise RuntimeError("sin red")
        return _R(pd.DataFrame({"Close": [1.0], "Dividends": [0.0]}))

    monkeypatch.setattr(price_cache, "load_history", _load)
    riesgo._historias_riesgo_cacheado.clear()
    riesgo._historias_riesgo.clear()
    with pytest.raises(logic._NoCachear) as e:
        riesgo._historias_riesgo_cacheado(("BUENO", "MALO"))
    assert e.value.valor[1] == ["MALO"] and list(e.value.valor[0]) == ["BUENO"]
    historias, sin = riesgo._historias_riesgo(("BUENO", "MALO"))
    assert sin == ["MALO"] and list(historias) == ["BUENO"]

    estado["falla"] = False
    antes = len(llamadas)
    historias, sin = riesgo._historias_riesgo_cacheado(("BUENO", "MALO"))
    assert sin == [] and len(llamadas) == antes + 2, "el fallo no quedó guardado: se volvió a pedir"
    riesgo._historias_riesgo_cacheado(("BUENO", "MALO"))
    assert len(llamadas) == antes + 2, "el resultado completo sí se guarda"
    assert riesgo._historias_riesgo.__wrapped__ is not None
    riesgo._historias_riesgo_cacheado.clear()
    riesgo._historias_riesgo.clear()


def test_el_fallo_de_riesgo_dura_lo_mismo_que_en_el_cache_principal():
    fuente = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui", "riesgo.py"),
                  encoding="utf-8").read()
    assert ("@st.cache_data(ttl=logic._TTL_FALLO_DE_MERCADO_S, show_spinner=False)\n"
            "def _historias_riesgo(") in fuente


def test_la_calidad_ya_no_promete_un_nivel_que_nunca_sale():
    niveles = set()
    for flags in ([], ["low_coverage"], ["value_without_cost"], ["sells_exceed_buys"]):
        for incompleto in (False, True):
            s = {"shares": 10, "market_value": 100.0, "pocket_investment": 50.0,
                 "history_incomplete": incompleto, "csv_coverage_pct": 5.0 if "low_coverage" in flags else 90.0,
                 "data_quality_flags": [f for f in flags if f != "low_coverage"]}
            niveles.add(logic.assess_ticker_quality({"X": s}, "X")["level"])
    assert "partial" not in niveles
