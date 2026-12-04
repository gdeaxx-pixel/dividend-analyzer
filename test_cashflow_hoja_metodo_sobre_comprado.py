"""Cash flow, la hoja y el Método miden sus porcentajes sobre todo lo comprado (4-dic).

El motor ya dividía `roi_percent` por lo comprado; estas tres pantallas seguían dividiendo
por el capital aportado neto, que se encoge con cada venta. El mismo fondo daba 68 % arriba
y 170 % en su recorrido.

Lo que no cambia: los dólares. El recorrido sigue partiendo de lo que queda puesto y el
resultado es el mismo; cambia el divisor de cada porcentaje y la pantalla dice de dónde sale.

El caso se calcula a mano desde sus filas:

- VTI: compra 100 a 25 (2.500), cobra 1.200 de dividendos en efectivo, vende 50 a 30
  (1.500) y las 50 que quedan valen 30 (1.500). Queda puesto 1.000; resultado
  1.500 + 1.200 − 1.000 = 1.700, que sobre 2.500 es 68 % (sobre 1.000 daba 170 %).
- SCHD: compra 10 a 100 (1.000), valen 150 (1.500). Sin ventas: +500, 50 %.
"""
import json

import pandas as pd
import pytest

import logic
from ui import componentes
from ui.adapters import (STEP_LABELS, cashflow_data, hoja_data, metodo_real_data,
                         verificar_identidades)


def _mercado(precios, inicio="2024-01-02"):
    idx = pd.bdate_range(inicio, periods=len(precios))
    return pd.DataFrame({"Close": precios, "Dividends": 0.0, "Stock Splits": 0.0}, index=idx)


MERCADOS = {"VTI": _mercado([25.0] * 30 + [30.0] * 240),
            "SCHD": _mercado([100.0] * 30 + [150.0] * 240)}
COMPRA_VTI = dict(Ticker="VTI", Date="2024-01-02", Action="Buy", Quantity=100, Amount=-2500.0)
DIVIDENDO_VTI = dict(Ticker="VTI", Date="2024-06-03", Action="Dividend", Quantity=0, Amount=1200.0)
VENTA_VTI = dict(Ticker="VTI", Date="2024-09-03", Action="Sell", Quantity=50, Amount=1500.0)
COMPRA_SCHD = dict(Ticker="SCHD", Date="2024-01-02", Action="Buy", Quantity=10, Amount=-1000.0)
CON_VENTA = [COMPRA_VTI, DIVIDENDO_VTI, VENTA_VTI, COMPRA_SCHD]
SIN_VENTA = [COMPRA_VTI, DIVIDENDO_VTI, COMPRA_SCHD]


def _cartera(monkeypatch, filas):
    df = pd.DataFrame(filas)
    df["Date"] = pd.to_datetime(df["Date"])
    df["Price"] = 0.0
    monkeypatch.setattr(logic, "fetch_market_data", lambda t, d: (MERCADOS[t].copy(), None))
    monkeypatch.setattr(logic, "_descargar_benchmark",
                        lambda d, ticker="VOO": MERCADOS["VTI"].copy())
    return logic._analyze_portfolio_sin_cache(df), df


# ── El adaptador del recorrido ──────────────────────────────────────────────────────────

def test_el_recorrido_publica_lo_comprado_y_lo_que_devolvieron_las_ventas(monkeypatch):
    res, _ = _cartera(monkeypatch, CON_VENTA)
    cf = cashflow_data(res["VTI"], "VTI")
    assert cf["COMPRADO"] == pytest.approx(2500.0, abs=0.01)
    assert cf["VENTAS"] == pytest.approx(1500.0, abs=0.01)
    assert cf["POCKET"] == pytest.approx(1000.0, abs=0.01), "el recorrido sigue lo que queda puesto"
    assert cf["RESULTADO"] == pytest.approx(1700.0, abs=0.01), "los dólares no cambian"


def test_sin_ventas_lo_comprado_es_lo_que_pusiste(monkeypatch):
    res, _ = _cartera(monkeypatch, CON_VENTA)
    cf = cashflow_data(res["SCHD"], "SCHD")
    assert cf["VENTAS"] == 0.0
    assert cf["COMPRADO"] == cf["POCKET"] == pytest.approx(1000.0, abs=0.01)


def test_un_resultado_sin_lo_comprado_cae_a_lo_que_pusiste(monkeypatch):
    """Un resultado guardado antes de que el motor publicara `capital_comprado`."""
    res, _ = _cartera(monkeypatch, CON_VENTA)
    viejo = {k: v for k, v in res["VTI"].items() if k != "capital_comprado"}
    cf = cashflow_data(viejo, "VTI")
    assert cf["VENTAS"] == 0.0 and cf["COMPRADO"] == cf["POCKET"]


@pytest.mark.parametrize("vendidas", [0, 20, 50, 70])
def test_el_porcentaje_del_recorrido_es_el_del_motor(monkeypatch, vendidas):
    """Dos superficies del mismo número: el resultado del recorrido sobre lo comprado y el
    `roi_percent` que pintan las tarjetas."""
    filas = [COMPRA_VTI, DIVIDENDO_VTI, COMPRA_SCHD]
    if vendidas:
        filas.append(dict(VENTA_VTI, Quantity=vendidas, Amount=30.0 * vendidas))
    res, _ = _cartera(monkeypatch, filas)
    cf = cashflow_data(res["VTI"], "VTI")
    assert cf["RESULTADO"] / cf["COMPRADO"] * 100 == pytest.approx(res["VTI"]["roi_percent"], abs=0.01)
    assert res["VTI"]["roi_percent"] == pytest.approx(68.0, abs=0.01), "1.700 sobre 2.500"


def test_la_hoja_lleva_las_mismas_dos_cifras(monkeypatch):
    res, df = _cartera(monkeypatch, CON_VENTA)
    hoja = hoja_data(res["VTI"], "VTI", df)
    assert (hoja["COMPRADO"], hoja["VENTAS"]) == (2500.0, 1500.0)


def test_las_identidades_cuadran_lo_comprado_con_las_ventas(monkeypatch):
    res, _ = _cartera(monkeypatch, CON_VENTA)
    cf = cashflow_data(res["VTI"], "VTI")
    assert verificar_identidades(cf, res["VTI"]) == []
    roto = dict(cf, COMPRADO=cf["COMPRADO"] + 300.0)
    fallos = verificar_identidades(roto, res["VTI"])
    assert len(fallos) == 1 and fallos[0].startswith("bolsillo = comprado − ventas")


@pytest.mark.parametrize("clave", ["COMPRADO", "VENTAS"])
def test_una_cifra_no_finita_en_lo_comprado_o_las_ventas_se_rechaza(monkeypatch, clave):
    res, _ = _cartera(monkeypatch, CON_VENTA)
    cf = dict(cashflow_data(res["VTI"], "VTI"), **{clave: float("nan")})
    assert any(clave in f for f in verificar_identidades(cf, res["VTI"]))


# ── El Método ───────────────────────────────────────────────────────────────────────────

@pytest.fixture
def metodo(monkeypatch):
    res, df = _cartera(monkeypatch, CON_VENTA)
    return metodo_real_data(res, df, logic.RATE_UNDECLARED), res


def _fila(lista, ticker):
    return next(f for f in lista if f["t"] == ticker)


def test_el_metodo_mide_el_payback_y_el_retorno_sobre_lo_comprado(metodo):
    d, _ = metodo
    vti = _fila(d["ratios"], "VTI")
    assert vti["pb"] == pytest.approx(1200.0 / 2500.0, abs=1e-4), "sobre lo que queda puesto daba 1,20"
    assert vti["ret"] == pytest.approx(68.0, abs=0.01), "sobre lo que queda puesto daba 170"
    assert vti["retD"] == pytest.approx(1700.0, abs=0.01)


def test_el_retorno_del_metodo_es_el_del_motor(metodo):
    d, res = metodo
    for ticker in ("VTI", "SCHD"):
        assert _fila(d["ratios"], ticker)["ret"] == pytest.approx(res[ticker]["roi_percent"], abs=0.01)


def test_la_matriz_conserva_lo_que_queda_puesto_y_anade_lo_comprado(metodo):
    d, _ = metodo
    vti, schd = _fila(d["matriz"], "VTI"), _fila(d["matriz"], "SCHD")
    assert (vti["inv"], vti["comprado"], vti["ventas"]) == (1000.0, 2500.0, 1500.0)
    assert (schd["inv"], schd["comprado"], schd["ventas"]) == (1000.0, 1000.0, 0.0)
    assert d["tot"]["inv"] == 2000.0 and d["tot"]["comprado"] == 3500.0 and d["tot"]["ventas"] == 1500.0


def test_los_totales_del_metodo_van_sobre_todo_lo_comprado(metodo):
    d, _ = metodo
    assert d["ratiosTot"]["retD"] == pytest.approx(2200.0, abs=0.01)
    assert d["ratiosTot"]["ret"] == pytest.approx(2200.0 / 3500.0 * 100, abs=0.01)
    assert d["ratiosTot"]["pb"] == pytest.approx(1200.0 / 3500.0, abs=1e-4)
    assert d["escalera"]["realPct"] == pytest.approx(2200.0 / 3500.0 * 100, abs=0.01)
    assert d["escalera"]["hojaPct"] == pytest.approx(1200.0 / 3500.0 * 100, abs=0.01)
    assert d["ymMedido"]["VTI"]["yieldRealizadoPct"] == pytest.approx(48.0, abs=0.01)


def test_el_payback_neto_tambien_va_sobre_lo_comprado(monkeypatch):
    """Con país declarado y sin retención en el archivo, el neto es el bruto."""
    res, df = _cartera(monkeypatch, CON_VENTA)
    d = metodo_real_data(res, df, 30.0, "MX")
    assert _fila(d["ratios"], "VTI")["pbn"] == pytest.approx(1200.0 / 2500.0, abs=1e-4)
    assert d["ratiosTot"]["pbn"] == pytest.approx(1200.0 / 3500.0, abs=1e-4)


def test_sin_ventas_el_metodo_da_lo_mismo_por_las_dos_bases(monkeypatch):
    res, df = _cartera(monkeypatch, SIN_VENTA)
    d = metodo_real_data(res, df, logic.RATE_UNDECLARED)
    vti = _fila(d["ratios"], "VTI")
    assert vti["pb"] == pytest.approx(1200.0 / 2500.0, abs=1e-4)
    assert _fila(d["matriz"], "VTI")["inv"] == _fila(d["matriz"], "VTI")["comprado"] == 2500.0
    assert d["tot"]["ventas"] == 0.0


# ── Lo que pinta cada pantalla ──────────────────────────────────────────────────────────

def _pagina(plantilla, datos, **huecos):
    html = componentes._con_tema(componentes._plantilla(plantilla), "Claro")
    html = html.replace("{{DATA_JSON}}", json.dumps(datos, ensure_ascii=False))
    for hueco, valor in huecos.items():
        html = html.replace("{{%s}}" % hueco, str(valor))
    return "<!doctype html>" + html


def _leer(html, js):
    sync_api = pytest.importorskip("playwright.sync_api")
    try:
        with sync_api.sync_playwright() as pw:
            nav = pw.chromium.launch()
            pagina = nav.new_page(viewport={"width": 1100, "height": 1400})
            pagina.set_content(html)
            pagina.wait_for_timeout(300)
            leido = pagina.evaluate(js)
            nav.close()
    except sync_api.Error as e:
        pytest.skip(f"Chromium no disponible: {e}")
    return leido


_CASHFLOW = """() => {
  const t = id => document.getElementById(id);
  return {pct: t('vPct').innerText, grande: t('vBig').innerText, rotulo: t('ioInLab').innerText,
          pusiste: t('ioInGhost').innerText, nota: t('vVentas').hidden ? null : t('vVentas').innerText, paso: t('stepNote').innerText};
}"""


def _cashflow(monkeypatch, filas, ticker, paso):
    res, _ = _cartera(monkeypatch, filas)
    return _leer(_pagina("cashflow.html", cashflow_data(res[ticker], ticker), PASO=paso), _CASHFLOW)


FINAL = len(STEP_LABELS) - 1   # el paso en que abre la app


def test_el_recorrido_pinta_el_porcentaje_sobre_lo_comprado(monkeypatch):
    v = _cashflow(monkeypatch, CON_VENTA, "VTI", FINAL)
    assert "+68.0%" in v["pct"] and "+$1,700.00" in v["pct"]
    assert "170" not in v["pct"], "1.700 sobre los 1.000 que quedan puestos"
    assert v["grande"] == "+$1,700.00", "el último paso da el resultado, no el valor"


def test_un_paso_intermedio_tambien_divide_por_lo_comprado(monkeypatch):
    """Paso 1: bolsillo más dividendo bruto. 1.200 sobre 2.500 es 48 %."""
    v = _cashflow(monkeypatch, CON_VENTA, "VTI", 1)
    assert "+48.0%" in v["pct"] and "+$1,200.00" in v["pct"]


def test_el_recorrido_con_ventas_dice_de_donde_sale_cada_cifra(monkeypatch):
    v = _cashflow(monkeypatch, CON_VENTA, "VTI", FINAL)
    assert v["rotulo"].upper() == "QUEDA PUESTO" and v["pusiste"] == "$1,000.00"
    assert v["nota"] == ("Compraste $2,500.00 y tus ventas ya te devolvieron $1,500.00. El recorrido "
                         "sigue los $1,000.00 que quedan puestos; el rendimiento se mide sobre los "
                         "$2,500.00 que compraste.")
    assert "frente a lo que queda puesto ($1,000.00)" in v["paso"]


def test_el_primer_paso_con_ventas_explica_lo_que_queda_puesto(monkeypatch):
    v = _cashflow(monkeypatch, CON_VENTA, "VTI", 0)
    assert v["paso"].endswith("Lo que queda puesto de tu propio dinero: lo que compraste ($2,500.00) "
                              "menos lo que ya te devolvieron tus ventas ($1,500.00). De aquí parte "
                              "el recorrido.")


def test_el_recorrido_sin_ventas_queda_como_estaba(monkeypatch):
    v = _cashflow(monkeypatch, CON_VENTA, "SCHD", FINAL)
    assert "+50.0%" in v["pct"] and "+$500.00" in v["pct"]
    assert v["rotulo"].upper() == "PUSISTE" and v["nota"] is None
    assert "frente a lo que pusiste ($1,000.00)" in v["paso"]
    primero = _cashflow(monkeypatch, CON_VENTA, "SCHD", 0)
    assert "Lo que pusiste de tu propio dinero" in primero["paso"]


def test_el_ultimo_paso_dice_ganaste_o_perdiste_segun_el_signo(monkeypatch):
    gana = _cashflow(monkeypatch, CON_VENTA, "SCHD", FINAL)
    assert gana["grande"] == "+$500.00"
    assert "La diferencia es tu resultado: lo que ganaste." in gana["paso"]
    monkeypatch.setitem(MERCADOS, "SCHD", _mercado([100.0] * 30 + [60.0] * 240))
    pierde = _cashflow(monkeypatch, CON_VENTA, "SCHD", FINAL)
    assert pierde["grande"] == "−$400.00"
    assert "La diferencia es tu resultado: lo que perdiste." in pierde["paso"]
    for v in (gana, pierde):
        assert "mercado" not in v["paso"]


_HOJA = """() => {
  const t = id => document.getElementById(id);
  return {conclusion: t('heCompareNaive').textContent,
          real: t('heRetornoB').textContent, aparente: t('heRetornoA').textContent,
          inversion: t('heInversion').textContent,
          nota: t('heVentas').hidden ? null : t('heVentas').textContent};
}"""


def test_la_hoja_pinta_sus_porcentajes_sobre_lo_comprado(monkeypatch):
    res, df = _cartera(monkeypatch, CON_VENTA)
    v = _leer(_pagina("hoja.html", hoja_data(res["VTI"], "VTI", df)), _HOJA)
    assert "+$1,700.00" in v["real"] and "+68.0%" in v["real"]
    assert "+$1,700.00" in v["aparente"] and "+68.0%" in v["aparente"], "sin reinversión las dos filas coinciden"
    assert v["inversion"] == "$1,000.00"
    assert v["nota"] == ("Compraste $2,500.00 y tus ventas ya te devolvieron $1,500.00. La inversión "
                         "de la hoja son los $1,000.00 que quedan puestos; los porcentajes se miden "
                         "sobre los $2,500.00 que compraste.")


def test_la_hoja_sin_ventas_no_lleva_nota(monkeypatch):
    res, df = _cartera(monkeypatch, CON_VENTA)
    v = _leer(_pagina("hoja.html", hoja_data(res["SCHD"], "SCHD", df)), _HOJA)
    assert "+50.0%" in v["real"] and v["nota"] is None
    assert "solo $1,000.00 salieron de tu bolsillo" in v["conclusion"]


def test_la_hoja_con_ventas_no_dice_que_solo_eso_salio_del_bolsillo(monkeypatch):
    res, df = _cartera(monkeypatch, CON_VENTA)
    v = _leer(_pagina("hoja.html", hoja_data(res["VTI"], "VTI", df)), _HOJA)
    assert "solo $1,000.00 quedan puestos de tu bolsillo" in v["conclusion"]


@pytest.mark.parametrize("plantilla", ["cashflow.html", "hoja.html"])
def test_unos_datos_sin_lo_comprado_se_pintan_sobre_lo_que_pusiste(monkeypatch, plantilla):
    """Datos guardados antes de este cambio: sin `COMPRADO` ni `VENTAS` la pantalla divide
    por el bolsillo y no pone nota, en vez de pintar NaN."""
    res, df = _cartera(monkeypatch, CON_VENTA)
    datos = {k: v for k, v in hoja_data(res["VTI"], "VTI", df).items()
             if k not in ("COMPRADO", "VENTAS")}
    if plantilla == "cashflow.html":
        v = _leer(_pagina(plantilla, datos, PASO=FINAL), _CASHFLOW)
        assert "+170.0%" in v["pct"] and v["nota"] is None and v["rotulo"].upper() == "PUSISTE"
    else:
        v = _leer(_pagina(plantilla, datos), _HOJA)
        assert "+170.0%" in v["real"] and v["nota"] is None


_METODO = """() => {
  const celdas = [...document.querySelectorAll('#m2Grid > div')];
  const i = celdas.findIndex(c => c.innerText.trim() === 'VTI');
  const nota = document.getElementById('m2Ventas');
  const pb = [...document.querySelectorAll('#m2PaybackGrid > div')];
  const j = pb.findIndex(c => c.innerText.trim().startsWith('VTI'));
  const k = pb.findIndex(c => c.innerText.trim() === 'TOTAL');
  return {inversion: celdas[i + 2].innerText, dividendosEnVerde: celdas[i + 3].classList.contains('he-cash'),
          payback: pb[j + 1].innerText, retorno: pb[j + 3].innerText,
          paybackTotal: pb[k + 1].innerText, retornoTotal: pb[k + 3].innerText,
          escalera: [...document.querySelectorAll('.tm-step')].map(e => e.innerText).join(' | '),
          nota: nota.hidden ? null : nota.innerText};
}"""


def test_el_metodo_pinta_los_ratios_sobre_lo_comprado_y_lo_dice(monkeypatch):
    res, df = _cartera(monkeypatch, CON_VENTA)
    v = _leer(_pagina("metodo_real.html", metodo_real_data(res, df, logic.RATE_UNDECLARED)), _METODO)
    assert v["inversion"] == "$1,000.00"
    assert v["payback"].startswith("0.48"), "1.200 sobre 2.500"
    assert "68.0%" in v["retorno"]
    assert not v["dividendosEnVerde"], "1.200 cobrados no cubren los 2.500 comprados"
    assert v["nota"] == ("Con ventas: VTI (compró $2,500.00). En ese fondo la columna Inversión es lo "
                         "que queda puesto después de lo que devolvieron las ventas. El payback, el "
                         "retorno y el verde de Dividendos se miden sobre lo que compró, no sobre esa "
                         "columna. En el total del portafolio: $3,500.00 comprados, de los que las "
                         "ventas ya devolvieron $1,500.00.")
    assert v["paybackTotal"].startswith("0.34"), "1.200 sobre 3.500"
    assert "62.9%" in v["retornoTotal"], "2.200 sobre 3.500"
    assert "34.3%" in v["escalera"] and "62.9%" in v["escalera"]


def test_el_metodo_con_dos_fondos_con_ventas_los_nombra_y_el_verde_sigue_lo_comprado(monkeypatch):
    """SCHD cobra 1.000 de dividendos sobre 1.000 comprados y vende 5 a 150: cubre lo
    comprado, así que va en verde. VTI (1.200 sobre 2.500) no."""
    filas = CON_VENTA + [
        dict(Ticker="SCHD", Date="2024-06-03", Action="Dividend", Quantity=0, Amount=1000.0),
        dict(Ticker="SCHD", Date="2024-09-03", Action="Sell", Quantity=5, Amount=750.0)]
    res, df = _cartera(monkeypatch, filas)
    js = _METODO.replace("'VTI'", "'SCHD'")
    v = _leer(_pagina("metodo_real.html", metodo_real_data(res, df, logic.RATE_UNDECLARED)), js)
    assert v["inversion"] == "$250.00" and v["dividendosEnVerde"]
    assert v["payback"].startswith("1.00")
    assert v["nota"].startswith("Con ventas: SCHD (compró $1,000.00), VTI (compró $2,500.00). En esos "
                                "fondos la columna Inversión")
    assert "se miden sobre lo que compraron, no sobre esa columna" in v["nota"]
    assert v["nota"].endswith("$3,500.00 comprados, de los que las ventas ya devolvieron $2,250.00.")


def test_el_metodo_sin_ventas_no_lleva_nota(monkeypatch):
    res, df = _cartera(monkeypatch, SIN_VENTA)
    v = _leer(_pagina("metodo_real.html", metodo_real_data(res, df, logic.RATE_UNDECLARED)), _METODO)
    assert v["nota"] is None and v["payback"].startswith("0.48")


_ULTIMO_PASO = """() => {
  const t = id => document.getElementById(id);
  const mosaico = [...document.querySelectorAll('#waffle, .waffle-wrap, .wf-legend, .legend')].map(e => e.innerText).join(' ');
  return {columnas: document.querySelectorAll('.col').length,
          reservadas: [...document.querySelectorAll('.slot-ghost')].map(e => e.innerText),
          franja: (document.querySelector('.gap-band') || {}).innerText || null,
          linea: !!document.querySelector('.costline'),
          titulo: t('vKick').innerText, salida: t('ioOutLab').innerText,
          pagina: document.body.innerText};
}"""


def _ultimo_paso(monkeypatch, ticker, paso=FINAL):
    res, _ = _cartera(monkeypatch, CON_VENTA)
    return _leer(_pagina("cashflow.html", cashflow_data(res[ticker], ticker), PASO=paso), _ULTIMO_PASO)


def test_el_ultimo_paso_da_el_resultado_y_no_deja_columna_de_mas(monkeypatch):
    v = _ultimo_paso(monkeypatch, "VTI")
    assert v["columnas"] == len(STEP_LABELS), "una columna por paso, ni una más"
    assert v["reservadas"] == []
    assert "undefined" not in v["pagina"].lower()
    assert v["titulo"].upper() == "TU RESULTADO REAL" and v["salida"].upper() == "TIENES HOY"
    assert v["franja"] == "+$1,700.00" and v["linea"], "la franja del resultado y la línea de lo puesto"


def test_antes_del_ultimo_paso_no_hay_franja_ni_rotulo_sin_nombre(monkeypatch):
    v = _ultimo_paso(monkeypatch, "VTI", paso=FINAL - 1)
    assert v["columnas"] == len(STEP_LABELS)
    assert v["reservadas"] and all(r.strip().lower() == STEP_LABELS[-1].lower() for r in v["reservadas"])
    assert v["franja"] is None and not v["linea"]
    assert v["titulo"].upper() != "TU RESULTADO REAL" and v["salida"].upper() == "AHORA"


def test_el_mosaico_con_ventas_no_dice_capital_aportado(monkeypatch):
    con = _ultimo_paso(monkeypatch, "VTI")["pagina"]
    sin = _ultimo_paso(monkeypatch, "SCHD")["pagina"]
    assert "Lo que queda puesto — sigue entero." in con and "capital aportado" not in con.lower()
    assert "Tu capital aportado — sigue entero." in sin
