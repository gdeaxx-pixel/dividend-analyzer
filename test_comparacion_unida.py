"""«Comparación», la vista única: motor, datos y caso del cliente (2026-12-15).

Reemplaza a las pruebas de las dos vistas viejas. Los lados independientes de este archivo son
cuatro: cuentas a mano sobre series de pocos días, los retornos medidos en agosto contra el
snapshot congelado (cuando esta vista tenía otro adaptador), corridas directas del motor hechas
aquí, y lo que el motor RECIBE (un espía): una política fiscal equivocada da cifras plausibles.
"""
import os

import pandas as pd
import pytest

import backtest
import logic
import price_cache
from conftest import frozen_price_cache, frozen_roc_19a
from ui import adapters
from ui.adapters import (CMP_TASAS, TRG_UNIVERSO, TRG_YM, _politica_fiscal, aviso_tratado_data,
                         comparacion_cliente, comparacion_data, comparacion_pcts,
                         comparacion_series, pct_reinversion)

PCT = 37                                   # un porcentaje cualquiera que no es 0, 50 ni 100


# ── El motor: reinvertir solo una parte ───────────────────────────────────────────────

def _historia(dias, precios, repartos):
    return pd.DataFrame({"Close": precios, "Dividends": repartos}, index=pd.to_datetime(dias))


# $100 a 10 = 10 acciones. Paga 1,00 con precio 10 y 2,00 con precio 20; retención 30 %.
#   Al 50 %: 7,00 netos → 3,50 compran 0,35 y 3,50 quedan; 10,35 × 2 × 0,7 = 14,49 → 7,245
#   compran 0,36225 y 7,245 quedan. Al final, a precio 10: 107,1225 + 10,745.
#   Al 100 %: 10,7 acciones y luego 14,98 / 20 = 0,749 → 114,49. Al 0 %: 100 + 7 + 14 = 121.
_CINCO_DIAS = _historia(["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05", "2024-01-08"],
                        [10.0, 10.0, 5.0, 20.0, 10.0], [0.0, 1.0, 0.0, 2.0, 0.0])


@pytest.mark.parametrize("fraccion, invertido, efectivo", [
    (0.5, 107.1225, 10.745), (1.0, 114.49, 0.0), (0.0, 100.0, 21.0)])
def test_reinvertir_una_parte_da_la_cuenta_hecha_a_mano(fraccion, invertido, efectivo):
    r = backtest.run_backtest("X", start_date="2024-01-02", initial_capital=100.0, nra_rate=0.30,
                              history=_CINCO_DIAS, reinvest_fraction=fraccion)
    ult = r.daily.iloc[-1]
    assert ult["portfolio_value"] == pytest.approx(invertido, abs=1e-9)
    assert ult["cash_accum"] == pytest.approx(efectivo, abs=1e-9)
    assert ult["total_value"] == pytest.approx(invertido + efectivo, abs=1e-9)


def test_reinvertir_la_mitad_no_es_el_promedio_de_todo_y_nada():
    """Por esto se simula: el promedio de 114,49 y 121 es 117,745, y la cuenta da 117,8675."""
    r = backtest.run_backtest("X", start_date="2024-01-02", initial_capital=100.0, nra_rate=0.30,
                              history=_CINCO_DIAS, reinvest_fraction=0.5)
    assert r.daily["total_value"].iloc[-1] == pytest.approx(117.8675, abs=1e-9)
    assert r.daily["total_value"].iloc[-1] != pytest.approx((114.49 + 121.0) / 2, abs=0.01)


def test_la_devolucion_por_roc_se_reparte_igual_que_un_dividendo():
    """Precio fijo de 10, un pago de 10,00 en junio, retención 30 %, la mitad ROC: 1,50 por
    devolver. Al 40 %: 2,80 compran y 4,20 quedan; en marzo, 0,60 compran y 0,90 quedan."""
    h = _historia(["2024-06-03", "2024-06-04", "2025-02-28", "2025-03-03"],
                  [10.0] * 4, [0.0, 1.0, 0.0, 0.0])
    d = backtest.run_backtest("X", start_date="2024-06-03", initial_capital=100.0, nra_rate=0.30,
                              history=h, roc_pct_by_year={2024: 50.0}, reinvest_fraction=0.4).daily
    antes, despues = d.loc["2025-02-28"], d.loc["2025-03-03"]
    assert (antes["portfolio_value"], antes["cash_accum"], antes["roc_receivable"]) == (
        pytest.approx(102.8), pytest.approx(4.2), pytest.approx(1.5))
    assert (despues["portfolio_value"], despues["cash_accum"], despues["roc_receivable"]) == (
        pytest.approx(103.4), pytest.approx(5.1), pytest.approx(0.0))


@pytest.mark.parametrize("drip", [True, False])
def test_los_extremos_son_las_corridas_de_siempre(drip):
    with frozen_price_cache():
        h = price_cache.load_history("MSTY").history.sort_index()
    kw = dict(start_date=h.index.min(), initial_capital=100.0, nra_rate=0.30, history=h,
              roc_pct_by_year={2024: 60.0, 2025: 100.0})
    viejo = backtest.run_backtest("MSTY", drip=drip, **kw)
    # `drip` al revés a propósito: con `reinvest_fraction` no puede contar.
    nuevo = backtest.run_backtest("MSTY", drip=not drip, reinvest_fraction=1.0 if drip else 0.0, **kw)
    pd.testing.assert_frame_equal(viejo.daily, nuevo.daily)
    assert nuevo.reinvest_fraction == (1.0 if drip else 0.0)


@pytest.mark.parametrize("fuera", [-0.01, 1.01, 37])
def test_un_porcentaje_fuera_de_rango_no_corre(fuera):
    with pytest.raises(ValueError, match="reinvest_fraction"):
        backtest.run_backtest("X", start_date="2024-01-02", initial_capital=100.0,
                              history=_CINCO_DIAS, reinvest_fraction=fuera)


# ── Las series: $100 en cada fondo ────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def corrida():
    """Una sola construcción para todo el módulo, con el espía puesto."""
    llamadas, original = [], backtest.run_backtest

    def espia(ticker, **kw):
        llamadas.append({"tk": ticker, "desde": kw["start_date"], "tasa": kw.get("nra_rate", 0.0),
                         "roc": dict(kw.get("roc_pct_by_year") or {}),
                         "f": kw.get("reinvest_fraction")})
        return original(ticker, **kw)

    backtest.run_backtest = espia
    try:
        with frozen_price_cache(), frozen_roc_19a():
            series = comparacion_series((PCT,))
            politica = {(tk, modo, tasa): _politica_fiscal(
                tk, modo, logic.load_roc_19a(), logic.load_roc_ici(), base_rate=tasa / 100.0)
                for tk in TRG_UNIVERSO for modo in ("roc", "plano") for tasa in CMP_TASAS}
            historias = {tk: price_cache.load_history(tk).history.sort_index() for tk in TRG_UNIVERSO}
    finally:
        backtest.run_backtest = original
    return series, llamadas, politica, historias


@pytest.fixture(scope="module")
def series(corrida):
    return corrida[0]


def _hoy(series, tk, clave, desde=None):
    """Lo que valen hoy los $100: invertido + efectivo + por devolver."""
    return sum(series["s"][desde or series["inicio"][tk]][tk][clave][3:])


# Retorno total desde que nació cada fondo, en %, sin retención. Medido el 2026-08-23 contra el
# mismo snapshot con el adaptador anterior: (reinvirtiendo todo, cobrando todo).
_RETORNO_MEDIDO = {"NVDY": (347.7, 166.9), "TSLY": (37.1, 8.2), "CONY": (44.7, 81.8),
                   "MSTY": (45.8, 136.0)}


@pytest.mark.parametrize("tk", sorted(_RETORNO_MEDIDO))
def test_sin_retencion_da_los_retornos_ya_medidos(series, tk):
    todo, nada = _RETORNO_MEDIDO[tk]
    assert _hoy(series, tk, "0sin100") - 100 == pytest.approx(todo, abs=0.5)
    assert _hoy(series, tk, "0sin0") - 100 == pytest.approx(nada, abs=0.5)


def test_reinvertir_gana_en_tsly_y_pierde_en_msty(series):
    """La lección no puede quedarse en un solo sentido: depende del fondo."""
    assert _hoy(series, "TSLY", "0sin100") > _hoy(series, "TSLY", "0sin0")
    assert _hoy(series, "MSTY", "0sin100") < _hoy(series, "MSTY", "0sin0")


def test_todos_arrancan_el_mismo_dia_con_100_dolares(series):
    for dia, fondos in series["s"].items():
        assert set(fondos) == {t for t, i in series["inicio"].items() if i <= dia}, (
            f"{dia}: sobra o falta un fondo que ya existía ese día")
        largos = set()
        for tk, entradas in fondos.items():
            for clave, e in entradas.items():
                inv, caja, tot = (series["u"][k] for k in e[:3])
                assert (inv[0], caja[0], tot[0]) == (100.0, 0.0, 100.0), (dia, tk, clave)
                assert tot[-1] == pytest.approx(sum(e[3:]), abs=0.06), (dia, tk, clave)
                largos |= {len(inv), len(caja), len(tot)}
        assert len(largos) == 1, f"{dia}: las series no tienen los mismos meses {largos}"


def test_hay_un_arranque_por_cada_fecha_de_nacimiento(series):
    """El componente pide `s[la fecha más nueva de los elegidos]`: si falta una, se rompe."""
    assert set(series["s"]) == set(series["inicio"].values())
    assert len(series["s"]) >= 5, "el snapshot perdió variedad de fechas: esto no vigila nada"


def test_cada_fondo_trae_todas_las_combinaciones_que_se_pueden_elegir(series):
    esperadas = {f"{t}{m}{p}" for t in CMP_TASAS for m in (("dev", "sin") if t else ("sin",))
                 for p in (0, PCT, 100)}
    assert set(CMP_TASAS) == {int(t) for t, _ in logic.NRA_COUNTRY_RATES.values()}
    for dia, fondos in series["s"].items():
        for tk, entradas in fondos.items():
            assert set(entradas) == esperadas, (dia, tk)


@pytest.mark.parametrize("tk", ["MSTY", "NVDY", "TSLY", "SCHB", "NVDA"])
@pytest.mark.parametrize("tasa, modo, pct", [(0, "sin", 100), (10, "dev", PCT), (10, "sin", PCT),
                                             (15, "dev", 0), (30, "dev", 100), (30, "dev", PCT)])
def test_cada_cifra_es_la_de_una_corrida_directa_del_motor(corrida, tk, tasa, modo, pct):
    """Desde el día que nació el fondo más nuevo, que es donde la versión vieja fallaba: un
    arranque tardío arrastraba la cuenta por cobrar de antes."""
    series, _, politica, historias = corrida
    desde = max(series["inicio"].values())
    assert desde > series["inicio"][tk], "el arranque dejó de ser tardío para este fondo"
    pol = politica[(tk, "roc" if modo == "dev" else "plano", tasa)]
    d = backtest.run_backtest(tk, start_date=desde, end_date=series["fin"], initial_capital=100.0,
                              nra_rate=pol.rate, history=historias[tk],
                              roc_pct_by_year=pol.roc_pct_by_year,
                              reinvest_fraction=pct / 100.0).daily
    e = series["s"][desde][tk][f"{tasa}{modo}{pct}"]
    ult = d.iloc[-1]
    assert e[3:] == [round(float(ult[c]), 2) for c in
                     ("portfolio_value", "cash_accum", "roc_receivable")]
    for k, col in enumerate(("portfolio_value", "cash_accum", "total_value")):
        mes = d[col].resample("ME").last()
        esperado = [float(d[col].iloc[0])] + [float(v) for v in mes.iloc[1:]]
        assert series["u"][e[k]] == pytest.approx(esperado, abs=0.051), col


def test_la_retencion_que_llega_al_motor_es_la_del_pais_entera(corrida):
    """Meter el escudo del ROC dentro de la tasa da una tasa intermedia (p. ej. 17,6 %)."""
    tasas = {round(c["tasa"], 4) for c in corrida[1]}
    assert tasas == {t / 100.0 for t in CMP_TASAS}


def test_el_escudo_del_roc_va_aparte_y_solo_donde_toca(corrida):
    _, llamadas, politica, _ = corrida
    con_roc = {tk for (tk, modo, _), p in politica.items() if modo == "roc" and p.roc_pct_by_year}
    assert con_roc and con_roc < set(TRG_UNIVERSO), "sin fondos con y sin ROC esto no vigila nada"
    assert {c["tk"] for c in llamadas if c["roc"]} == con_roc
    for c in llamadas:
        if c["roc"]:
            assert c["tasa"] > 0, f"{c['tk']}: pide devolución sin haber retenido"
            assert c["roc"] == politica[(c["tk"], "roc", round(c["tasa"] * 100))].roc_pct_by_year


def test_cobrando_todo_mas_impuesto_nunca_deja_mas(series):
    """Estructural: sin comprar acciones no hay precio que lo invierta. Con reinversión NO es
    una regla (MSTY con devolución supera a no pagar nada) y por eso aquí no se afirma."""
    for tk in TRG_YM:
        libre = _hoy(series, tk, "0sin0")
        sin = [_hoy(series, tk, f"{t}sin0") for t in CMP_TASAS if t]
        assert [libre] + sin == sorted([libre] + sin, reverse=True) and libre > sin[-1], tk
        for t in CMP_TASAS:
            if t:
                assert _hoy(series, tk, f"{t}sin0") <= _hoy(series, tk, f"{t}dev0") + 0.01, tk
                assert _hoy(series, tk, f"{t}dev0") <= libre + 0.02, tk


@pytest.mark.parametrize("tk", ["TSLA", "COIN", "MSTR"])
def test_a_una_accion_sin_dividendos_le_da_igual_todo(series, tk):
    assert tk in series["sin_dividendos"]
    assert len({tuple(e) for e in series["s"][series["inicio"][tk]][tk].values()}) == 1


def test_lo_que_si_paga_no_se_declara_sin_dividendos(series):
    assert not {"NVDA", "SCHB"} & set(series["sin_dividendos"])
    assert _hoy(series, "NVDA", "30sin100") < _hoy(series, "NVDA", "0sin100")


def test_todo_el_universo_sale_del_cache(series):
    assert (series["degradado"], series["faltantes"]) == ([], [])
    assert set(series["orden"]) == set(series["col"]) == set(series["grupo"]) == set(TRG_UNIVERSO)


def test_el_azul_queda_para_lo_invertido(series):
    """Una línea azul de otro fondo se confundiría con la de lo que sigue invertido."""
    import colorsys
    for tk, color in series["col"].items():
        r, g, b = (int(color[i:i + 2], 16) / 255 for i in (1, 3, 5))
        tono, _, saturacion = colorsys.rgb_to_hls(r, g, b)
        assert saturacion < 0.15 or not 180 <= tono * 360 <= 250, f"{tk} va en azul ({color})"


# ── Con un fondo caído o con fechas distintas ─────────────────────────────────────────

def _falsas(sin=()):
    dias = pd.bdate_range("2026-01-01", "2026-03-20")
    frames = {tk: pd.DataFrame({"Close": [20.0 + 0.1 * i for i in range(len(dias))],
                                "Dividends": [0.5 if d.day == 15 else 0.0 for d in dias]}, index=dias)
              for tk in TRG_UNIVERSO if tk not in sin}
    if "CHPY" in frames:
        frames["CHPY"] = frames["CHPY"].loc["2026-03-05":]
    return frames


def _con_cache(monkeypatch, frames, fuente="cache"):
    def falso(tk, *a, **k):
        df = frames.get(tk)
        return price_cache.HistoryResult(history=df if df is not None else pd.DataFrame(),
                                         source=fuente, ticker=tk, cache_asof="2026-03-20")
    monkeypatch.setattr(price_cache, "load_history", falso)


def test_todos_terminan_el_dia_del_que_menos_datos_tiene(monkeypatch):
    frames = _falsas()
    frames["SCHB"] = frames["SCHB"].loc[:"2026-03-10"]
    _con_cache(monkeypatch, frames)
    s = comparacion_series()
    assert s["fin"] == "2026-03-10"
    esperado = 100.0 * frames["TSLA"]["Close"].loc["2026-03-10"] / 20.0
    assert s["s"]["2026-01-01"]["TSLA"]["0sin0"][3] == pytest.approx(
        esperado, abs=0.01), "TSLA siguió hasta el 20 de marzo"


def test_un_fondo_caido_desaparece_de_todas_partes_y_se_dice(monkeypatch):
    _con_cache(monkeypatch, _falsas(sin=("CHPY", "XLK")))
    s = comparacion_series()
    assert s["faltantes"] == ["CHPY", "XLK"]
    for clave in ("inicio", "grupo", "col"):
        assert not {"CHPY", "XLK"} & set(s[clave]), clave
    assert not {"CHPY", "XLK"} & set(s["orden"])
    assert all(not {"CHPY", "XLK"} & set(f) for f in s["s"].values())


def test_una_fuente_de_respaldo_se_dice(monkeypatch):
    _con_cache(monkeypatch, _falsas(), fuente="yfinance")
    assert comparacion_series()["degradado"] == sorted(TRG_UNIVERSO)


def test_sin_ningun_yieldmax_no_hay_vista(monkeypatch):
    _con_cache(monkeypatch, _falsas(sin=TRG_YM))
    assert comparacion_series() is None
    assert comparacion_data(None, None) is None


def test_una_excepcion_al_leer_un_fondo_no_tumba_la_vista(monkeypatch):
    _con_cache(monkeypatch, _falsas())
    sano = price_cache.load_history

    def revienta(tk, *a, **k):
        if tk == "COIN":
            raise RuntimeError("caché ilegible")
        return sano(tk)
    monkeypatch.setattr(price_cache, "load_history", revienta)
    assert comparacion_series()["faltantes"] == ["COIN"]


# ── El caso del cliente ───────────────────────────────────────────────────────────────

SIN_PAIS = logic.build_fiscal_profile(country=None, source=None)
MEXICO = logic.build_fiscal_profile(country="México", source="manual")
COLOMBIA = logic.build_fiscal_profile(country="Colombia", source="manual")
EEUU = logic.build_fiscal_profile(country="Estados Unidos", source="manual")


def _fondo(valor, drip=0.0, cash=0.0, **mas):
    return {"pocket_investment": 100.0, "market_value": valor, "dividends_collected_drip": drip,
            "dividends_cash_net": cash, "dividends_collected_cash": cash, **mas}


def test_el_porcentaje_es_el_del_neto_tambien_cuando_el_broker_declara_bruto():
    """Schwab: 63 reinvertidos y 27 cobrados netos; los 27 vienen de 38,57 brutos."""
    s = _fondo(1, drip=63.0, cash=27.0, dividends_collected_cash=38.57)
    assert pct_reinversion(s) == (63.0, 27.0)
    c = comparacion_cliente({"MSTY": s}, MEXICO)
    assert c["pct"] == {"MSTY": 70}


def test_sin_efectivo_neto_se_usa_el_que_haya_y_sin_pagos_no_hay_porcentaje():
    assert pct_reinversion({"dividends_collected_drip": 10, "dividends_collected_cash": 30}) == (10, 30)
    assert pct_reinversion(_fondo(1)) is None
    assert pct_reinversion({}) is None


def test_cada_fondo_lleva_su_porcentaje_y_la_cuenta_el_suyo_ponderado():
    """MSTY 90 de 100 y NVDY 10 de 100; YMAX no está en la vista pero sí es de la cuenta:
    (90 + 10 + 0) / 300 = 33 %, no el promedio de 90 y 10."""
    c = comparacion_cliente({"MSTY": _fondo(500, 90, 10), "NVDY": _fondo(900, 10, 90),
                             "YMAX": _fondo(700, 0, 100)}, MEXICO)
    assert c["pct"] == {"MSTY": 90, "NVDY": 10}
    assert c["pct_cuenta"] == 33
    assert c["mios"] == ["NVDY", "MSTY"], "va del que más vale al que menos"
    assert c["fuera"] == ["YMAX"]
    assert comparacion_pcts(c) == (10, 33, 90)


def test_lo_que_ya_vendio_no_sale_pero_sus_pagos_cuentan_en_la_cuenta():
    c = comparacion_cliente({"MSTY": _fondo(500, 100, 0), "TSLY": _fondo(0, 0, 100)}, MEXICO)
    assert c["mios"] == ["MSTY"] and c["pct"] == {"MSTY": 100}
    assert c["pct_cuenta"] == 50


def test_si_lo_vendio_todo_abre_con_lo_que_tuvo():
    assert comparacion_cliente({"MSTY": _fondo(0, 1, 1)}, MEXICO)["mios"] == ["MSTY"]


def test_un_fondo_sin_datos_no_entra_y_sin_archivo_no_hay_caso():
    c = comparacion_cliente({"MSTY": _fondo(5, 1, 1), "NVDY": {"error": "sin precios"},
                             "CONY": {"skipped": True}}, MEXICO)
    assert c["mios"] == ["MSTY"] and c["fuera"] == []
    assert comparacion_cliente({}, MEXICO) is None
    assert comparacion_cliente({"NVDY": {"error": "x"}}, MEXICO) is None
    assert comparacion_pcts(None) == ()


def test_sin_ningun_dividendo_no_se_inventa_un_porcentaje():
    c = comparacion_cliente({"MSTR": _fondo(500)}, COLOMBIA)
    assert c["pct"] == {} and c["pct_cuenta"] is None and comparacion_pcts(c) == ()


@pytest.mark.parametrize("perfil, pais, derecho, tasa", [
    (SIN_PAIS, None, None, 30), (MEXICO, "México", 10, 10),
    (COLOMBIA, "Colombia", 30, 30), (EEUU, "Estados Unidos", 0, 0)])
def test_la_retencion_con_la_que_abre(perfil, pais, derecho, tasa):
    c = comparacion_cliente({"MSTY": _fondo(500, 1, 1)}, perfil)
    assert (c["pais"], c["derecho"], c["tasa"]) == (pais, derecho, tasa)


def test_el_caso_abre_en_su_yieldmax_de_mas_valor(monkeypatch):
    _con_cache(monkeypatch, _falsas(sin=("NVDY",)))
    s = comparacion_series()

    def base(**valores):
        c = comparacion_cliente({t: _fondo(v, 1, 1) for t, v in valores.items()}, MEXICO)
        return comparacion_data(s, c)["cliente"]
    assert base(SCHB=900, TSLY=100, MSTY=300)["base"] == "MSTY"
    assert base(SCHB=900, XLK=100)["base"] == "SCHB"
    assert base(YMAX=900)["base"] is None
    caido = base(NVDY=900, TSLY=100)
    assert (caido["mios"], caido["caidos"], caido["base"]) == (["TSLY"], ["NVDY"], "TSLY")


def test_el_ejemplo_y_la_tabla_de_paises(series):
    d = comparacion_data(series, None)
    assert d["cliente"] is None and d["general"] == 30
    assert d["ejemplo"] == {"base": "MSTY", "cmp": ["SMH", "SCHB"]}
    assert {p[0]: (p[2], p[3]) for p in d["paises"]} == {
        p: (int(t), tr) for p, (t, tr) in logic.NRA_COUNTRY_RATES.items()}


# ── ¿Le retienen hoy más de lo que le toca? ───────────────────────────────────────────

def _con_retencion(por_anio, pagos=12):
    """Un fondo con `{año: (bruto, retenido)}`, la retención en filas aparte como en Schwab."""
    filas = [{"Date": pd.Timestamp(a, 1 + i % 12, 5), "Action": "NRA Tax Adj", "Symbol": "X",
              "Amount": -ret / pagos} for a, (_, ret) in por_anio.items() for i in range(pagos) if ret]
    brutos = {a: b for a, (b, _) in por_anio.items()}
    return _fondo(500, 1, 1, history=pd.DataFrame(filas, columns=["Date", "Action", "Symbol", "Amount"]),
                  dividends_gross_by_year=brutos, dividends_gross_total=sum(brutos.values()))


def test_mexico_retenido_al_30_se_dice_con_su_exceso():
    g = logic.current_treaty_gap({"MSTY": _con_retencion({2026: (1000.0, 300.0)})}, MEXICO)
    assert g == {"country": "México", "entitled_pct": 10.0, "applied_pct": 30.0, "year": 2026,
                 "excess": 200.0}


def test_manda_el_ultimo_ano_no_la_historia():
    """Ya renovó su W-8BEN: en 2025 le quitaban 30 % y en 2026 le quitan el 10 % que le toca."""
    viejo = _con_retencion({2025: (1000.0, 300.0), 2026: (1000.0, 100.0)})
    assert logic.current_treaty_gap({"MSTY": viejo}, MEXICO) is None
    al_reves = _con_retencion({2025: (1000.0, 100.0), 2026: (1000.0, 300.0)})
    assert logic.current_treaty_gap({"MSTY": al_reves}, MEXICO)["year"] == 2026


def test_el_ultimo_ano_es_el_de_la_cuenta_no_el_de_cada_fondo():
    """Un fondo que dejó de pagar en 2025 no habla de lo que le retienen hoy."""
    r = {"VIEJO": _con_retencion({2025: (1000.0, 300.0)}), "HOY": _con_retencion({2026: (1000.0, 100.0)})}
    assert logic.current_treaty_gap(r, MEXICO) is None


@pytest.mark.parametrize("perfil", [SIN_PAIS, COLOMBIA, EEUU, {}, None])
def test_sin_tratado_que_reclamar_no_hay_brecha(perfil):
    assert logic.current_treaty_gap({"MSTY": _con_retencion({2026: (1000.0, 300.0)})}, perfil) is None


@pytest.mark.parametrize("caso, por_anio", [
    ("le aplican lo que le toca", {2026: (1000.0, 100.0)}),
    ("menos de un dólar", {2026: (4.0, 1.2)}),
    ("un promedio que nadie aplica", {2026: (1000.0, 210.0)}),
    ("retención imposible", {2026: (1000.0, 600.0)}),
    ("sin dividendos", {}),
])
def test_cuando_no_se_puede_afirmar_no_se_avisa(caso, por_anio):
    assert logic.current_treaty_gap({"MSTY": _con_retencion(por_anio)}, MEXICO) is None, caso


def test_un_fondo_con_retencion_imposible_no_ensucia_a_los_demas():
    """33 % no lo retiene nadie: son reversos mal contados. Sumado al fondo sano daría 31,5 %,
    que se parece a 30 %, y el exceso saldría de $430 en vez de los $200 que hay."""
    g = logic.current_treaty_gap({"ROTO": _con_retencion({2026: (1000.0, 330.0)}),
                                  "SANO": _con_retencion({2026: (1000.0, 300.0)})}, MEXICO)
    assert g["excess"] == 200.0


def test_los_fondos_descartados_no_cuentan():
    malos = {"A": {"skipped": True, **_con_retencion({2026: (1000.0, 300.0)})},
             "B": {"error": "x", **_con_retencion({2026: (1000.0, 300.0)})}}
    assert logic.current_treaty_gap(malos, MEXICO) is None
    assert logic.current_treaty_gap(None, MEXICO) is None


def test_comparacion_muestra_lo_que_le_aplican_no_lo_que_le_toca():
    c = comparacion_cliente({"MSTY": _con_retencion({2026: (1000.0, 300.0)})}, MEXICO)
    assert (c["derecho"], c["tasa"]) == (10, 30)


def test_el_aviso_de_portafolios_dice_las_dos_tasas_y_que_hacer():
    a = aviso_tratado_data({"MSTY": _con_retencion({2026: (1000.0, 300.0)})}, MEXICO)
    assert a["titulo"] == "Te están reteniendo de más: 30% en vez de 10%"
    assert a["texto"] == ("De cada $1 de dividendo te quitan $0.30, y por el tratado de México te "
                          "corresponden $0.10. Revisa tu W-8BEN.")
    assert aviso_tratado_data({"MSTY": _con_retencion({2026: (1000.0, 300.0)})}, COLOMBIA) is None


def test_la_brecha_sale_igual_del_archivo_sintetico_de_schwab():
    """De punta a punta con un CSV: al 30 %, México tiene brecha y Colombia no."""
    from test_logic import _MKT_MOCK
    ruta = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "schwab_synth_1")
    csv = os.path.join(ruta, "synthetic_transactions.csv")
    viejo, logic.fetch_market_data = logic.fetch_market_data, _MKT_MOCK
    try:
        with open(csv, "rb") as fh:
            df = logic.normalize_csv(logic.load_and_detect_csv(fh)[0])
        r = logic.analyze_portfolio(df, version="BRECHA_TRATADO")
    finally:
        logic.fetch_market_data = viejo
    g = logic.current_treaty_gap(r, MEXICO)
    assert g is not None and (g["entitled_pct"], g["applied_pct"]) == (10.0, 30.0)
    assert logic.current_treaty_gap(r, COLOMBIA) is None
