"""Traduce lo que calcula `logic.py` al JSON que consumen los componentes HTML.

Esta capa **no calcula nada fiscal**: lee y reordena. Toda cifra de impuesto sale del
objeto `tax_summary` que ya construyó `analyze_portfolio` (Regla 3 del contrato
ROC/NRA: objeto fiscal único, se renderiza, no se recalcula).

El mapa cifra→campo está en `specs/port-artifact/mapa-datos.md` § 1, verificado corriendo
`analyze_portfolio` sobre los fixtures.
"""

from __future__ import annotations

import datetime
import math
import typing

import pandas as pd

import backtest
import logic
import price_cache
import riesgo_mezcla

# Universo del Total Return Graph — 5 fondos YieldMax + 3 ETFs de crecimiento + 4 acciones
# subyacentes. Paleta y agrupación literales del demo (`viaje-dinero-waterfall.html:2781`).
# Viven aquí (no en `ui/vistas.py`, que las tenía antes bajo `_TRG_*`) porque las consume
# `trg_real_data`; `ui.vistas` ya importa de `ui.adapters`, así que dejarlas en vistas.py
# habría creado un import circular en cuanto el adapter necesitara leerlas.
TRG_YM = ("NVDY", "TSLY", "CONY", "MSTY", "CHPY")
TRG_GROWTH = ("SCHB", "XLK", "SMH")
TRG_SUB = ("NVDA", "TSLA", "COIN", "MSTR")
TRG_UNIVERSO = TRG_YM + TRG_GROWTH + TRG_SUB
# La vista «Real» (trg_real_data) tiene sus chips hardcodeados aparte y nunca dibujaría los
# subyacentes: si compartiera TRG_UNIVERSO bajaría 4 tickers x 3 modos para tirarlos, y los
# listaría en su aviso «Sin datos». Se queda con el universo de 8.
TRG_UNIVERSO_REAL = TRG_YM + TRG_GROWTH
# Subyacente de cada YieldMax de un solo nombre. CHPY no tiene: no aparece en instruments.yaml
# ni en YIELDMAX_RISK_PROFILES.
TRG_PARES = {"NVDY": "NVDA", "TSLY": "TSLA", "CONY": "COIN", "MSTY": "MSTR"}
TRG_COLORES = {"NVDY": "#1f86c4", "TSLY": "#d1662f", "CONY": "#b95cae", "MSTY": "#a8b020",
               "CHPY": "#17a89a", "SCHB": "#b06a3d", "XLK": "#8f76d4", "SMH": "#c99a26",
               # Cada subyacente toma la variante oscura del color de su YieldMax (paleta
               # CVD-safe ya validada con la skill dataviz, ver app_old.py:6018-6020): el par
               # comparte familia de color y el ojo lo agrupa solo.
               "NVDA": "#006497", "TSLA": "#C05621", "COIN": "#A84C9E", "MSTR": "#98A000"}
TRG_MODOS = ("bruto", "roc", "plano")

# Destino de la tercera línea de «Sin DRIP» (Fase 3.3a-cosecha): cada distribución del
# fondo base, en vez de quedarse quieta como efectivo, compra este ticker el día que se
# cobra. Fijo por ahora -- el mecanismo (_serie_cosecha) no depende del destino, pero el
# selector en UI es una decision de producto aparte.
CMP_COSECHA_DESTINO = "SCHB"


# Etiquetas del rail: los mismos nombres que las columnas de la cascada (`lab` en
# `ui/componentes/cashflow.html`), aprobado por Daniel el 2026-10-30 (D5). Antes eran las
# abreviaturas del demo (`viaje-dinero-waterfall.html:2131`) y en los pasos 4, 5 y 7 el
# nombre del paso no coincidía con el de su columna.
# Siete desde el 19-nov (C5, idea de Daniel): «Efectivo cobrado» era «Efectivo apartado»
# otra vez —su texto decía «el mismo efectivo que apartaste en el paso 4 vuelve a sumar»—
# y el paso final ya dibujaba ese efectivo. Ninguna cifra cambió al quitarlo.
STEP_LABELS = (
    "Tu bolsillo", "Dividendo bruto", "Impuesto NRA", "Efectivo apartado",
    "Capital trabajando", "Impacto del mercado", "Resultado real",
)


class DatosIncompletos(ValueError):
    """El ticker no tiene lo mínimo para dibujar el recorrido."""


def _bruto_independiente_del_csv(history_df) -> float:
    """Recalcula el dividendo BRUTO desde cero, releyendo el historial fila por fila —
    para el guard de `verificar_identidades`, que necesita una fuente que NO pase por
    `_dividend_tax_netted`/`dividend_base_convention`.

    Auditoría al PR B (objeto fiscal único): la versión anterior de este guard leía
    `stats['dividend_base_convention']` para decidir si comparar contra NETO o BRUTO. Esa
    convención la calcula la MISMA función que el guard debería estar auditando
    (`logic._dividend_tax_netted`) — si esa detección se rompe, `dividend_base_convention`
    se rompe con ella y el guard compara el lado equivocado, cuadrando por casualidad.
    Comprobado: forzando `_dividend_tax_netted` a devolver siempre `True`, `BRUTO` vuelve a
    mostrar $600.60 en vez de $462.00 (el bug que arregló el PR B) y el guard viejo no lo
    veía.

    Este helper no depende de la convención: suma toda fila 'dividend'/'dividendo' EXCLUYENDO
    las de impuesto (nra tax/tax adj/withholding/foreign tax/retención/retencion) y las de
    compra DRIP ('Reinvest Shares', monto neto post-impuesto, no un cobro). CON SIGNO — hay
    reversos/correcciones negativas en el CSV real, `abs()` los convertiría en más dividendo.
    DELIBERADAMENTE no llama a `logic._is_tax_row_action`: es su única independencia real.
    Si comparte el predicado con lo que audita, un bug en el predicado cuadra los dos lados
    y el guard queda ciego justo cuando más falta hace.
    Verificado contra ground truth: Schwab MSTY $462.00, IB MSTY $7,224.59 (el bruto real en
    ambas convenciones, sin pasar por la detección que se está auditando).
    """
    if history_df is None or len(history_df) == 0 or 'Action' not in history_df.columns:
        return 0.0
    total = 0.0
    for _, row in history_df.iterrows():
        action = str(row.get('Action', '')).lower()
        if 'dividend' not in action and 'dividendo' not in action:
            continue
        is_tax = ('nra tax' in action or 'tax adj' in action or 'withholding' in action
                  or 'foreign tax' in action or 'retención' in action or 'retencion' in action)
        if is_tax:
            continue
        is_drip = 'reinvest' in action or 'reinversión' in action or 'drip' in action
        if is_drip and ('share' in action or 'acciones' in action):
            continue
        amount = logic._clean_money(row.get('Amount', 0))
        if amount != amount:  # NaN
            continue
        total += float(amount)
    return round(total, 2)


def _f(valor, defecto: float = 0.0) -> float:
    """Convierte a float tolerando None — `analyze_portfolio` deja campos vacíos cuando
    yfinance no responde, y ahí es mejor un cero explícito que un TypeError."""
    if valor is None:
        return defecto
    try:
        return float(valor)
    except (TypeError, ValueError):
        return defecto


def _tiene_datos(stats) -> bool:
    """Un ticker es utilizable si `analyze_portfolio` lo analizó de verdad.

    `classify_tickers` clasifica por IDENTIDAD del instrumento (SMH es un ETF de
    crecimiento pase lo que pase) y `analyze_portfolio` por CALIDAD DE LOS DATOS
    (una posición de menos de 14 días se descarta y solo deja
    `{"skipped": True, "reason": …}`). Las dos son correctas por separado; lo que
    no puede pasar es armar la lista con la primera y leer los números de la
    segunda — de ahí el `KeyError: 'pocket_investment'` de esta vista.

    Vive aquí (no en `ui/heredadas.py`) porque `trg_real_data` también lo necesita
    y `ui.heredadas` ya importa de `ui.adapters` — el helper no puede vivir en
    heredadas sin crear un import circular.
    """
    if not isinstance(stats, dict) or "error" in stats or stats.get("skipped"):
        return False
    valor = stats.get("market_value")
    return not (isinstance(valor, float) and not math.isfinite(valor))


# Tipo de `logic.classify_tickers` de los fondos de cada categoría con Cash flow (P3).
_MODO_DE_CATEGORIA = {"dividendos": "mode_a", "largo": "mode_b"}


def fondos_por_categoria(resultados: dict) -> dict:
    """Por categoría con Cash flow, los fondos que el archivo trae con datos: primero los de
    la lista del artifact (`ui.nav.CATS`), en su orden, y después los demás del mismo tipo
    según `logic.classify_tickers`, por orden alfabético.

    Hasta el 30-oct (P3) solo se ofrecía la lista fija, porque se creía que Cash flow solo
    sabía dibujar esos fondos (decisión del 2026-09-29). `cashflow_data` solo lee los
    `stats` del fondo: PLTY y NFLY se dibujan igual que MSTY. «Con datos» es el mismo
    criterio de `ui.vistas._stats_o_aviso`."""
    from ui import nav

    con_datos = {t for t, s in (resultados or {}).items() if s and _tiene_datos(s)}
    modos = logic.classify_tickers(sorted(con_datos))
    out = {}
    for cat, fijos in nav.CATS.items():
        otros = sorted(t for t in con_datos
                       if modos.get(t) == _MODO_DE_CATEGORIA.get(cat) and t not in fijos)
        out[cat] = tuple(t for t in fijos if t in con_datos) + tuple(otros)
    return out


def cashflow_data(stats: dict, ticker: str, tax_summary: dict = None) -> dict:
    """Las 12 constantes del Cash flow, más lo que el componente necesita para rotular.

    Equivale al bloque `viaje-dinero-waterfall.html:2124-2127`, pero con datos del CSV.

    `tax_summary` permite inyectar el objeto fiscal ya re-derivado por el país declarado
    (capa 2, `logic.build_tax_summaries`). Sin él se usa el cacheado en `stats` — que es la
    capa 1, SIN DECLARAR, y por tanto no trae devolución estimada. Nunca se recalcula el
    concepto aquí (Regla 3): o llega el objeto, o se lee el de `stats`.
    """
    if not stats or not _tiene_datos(stats):
        raise DatosIncompletos(f"{ticker}: sin datos analizables")

    pocket = _f(stats.get("pocket_investment"))
    drip = _f(stats.get("dividends_collected_drip"))
    valor_hoy = _f(stats.get("market_value"))

    # Regla 3: la retención sale del objeto fiscal único, no de una resta propia.
    # `withheld_tax_total` está en stats y coincide, pero la fuente canónica es
    # `tax_summary` — si algún día divergen, manda el objeto.
    tax = tax_summary if tax_summary is not None else (stats.get("tax_summary") or {})
    impuesto = _f(tax.get("withheld_real"), _f(stats.get("withheld_tax_total")))

    # Objeto fiscal único (`logic.build_dividend_tax_totals`, corrido dentro de
    # `analyze_portfolio`): bruto/neto NO se reconstruyen aquí sumando/restando el impuesto a
    # `total_dividends` — ese campo mezcla bases distintas según el broker (para Schwab sin
    # DRIP YA es el bruto; sumarle la retención de nuevo la duplica). `dividends_gross_total`/
    # `dividends_net_total` declaran su propia procedencia en `dividend_base_convention`.
    _gross_total = stats.get("dividends_gross_total")
    _net_total = stats.get("dividends_net_total")
    if _gross_total is None or _net_total is None:
        # Legado: stats sin el objeto fiscal único (fixture armado a mano, no vía
        # analyze_portfolio). Degrada al supuesto anterior — incorrecto para Schwab, pero
        # es la mejor aproximación disponible sin el CSV.
        neto = _f(stats.get("total_dividends"))
        bruto = neto + impuesto
        cash = _f(stats.get("dividends_collected_cash"))
    else:
        bruto = _f(_gross_total)
        neto = _f(_net_total)
        # `dividends_collected_cash` puede venir en base BRUTA (Schwab, retención en fila
        # aparte) — usarlo tal cual aquí inflaría CAPITAL_ACTUAL/RESULTADO con dinero que en
        # realidad se fue en impuesto. El efectivo que de verdad quedó líquido es el residuo
        # del neto ya declarado una vez descontado lo reinvertido (`drip`, que siempre es
        # neto: el DRIP se compra con el monto post-retención) — no se reconstruye sumando,
        # se deriva del objeto fiscal único que ya trae el neto correcto.
        # E4: el motor ya calcula este residuo con el detalle de filas fuente
        # (`_cash_collected_net`, logic.py) — reconstruirlo aquí como `neto - drip` sale
        # negativo cuando al export le faltan filas `Reinvest Dividend` del DRIP. El `_f`
        # con defecto conserva el camino legado de los `stats` armados a mano.
        cash = _f(stats.get("dividends_cash_net"), round(neto - drip, 2))

    # Efectivo que entró a la cuenta sin ser distribución (`is_misc_cash` en logic.py:
    # Cash In Lieu de un split inverso, ADR Mgmt Fee, …). Va como sumando propio del
    # capital actual, NUNCA dentro de `cash`: el recorrido del dinero cuenta la vida del
    # dividendo, y este dinero tiene otra base. Si se omitiera del capital actual, el
    # RESULTADO de esta vista dejaría de coincidir con el `net_profit` de Portafolios
    # (Regla 3b: dos vistas del mismo número) por el importe del Cash In Lieu.
    otros = _f(stats.get("misc_cash_total"))

    # Lo cobrado por ventas: lo comprado menos lo que queda puesto. El recorrido en dólares
    # parte de lo que queda puesto; los porcentajes se miden sobre todo lo comprado, la misma
    # base que `roi_percent` (Regla 1, nota del 2026-11-27).
    ventas = max(_todo_lo_comprado(stats) - pocket, 0.0)
    comprado = pocket + ventas

    total_trabajando = pocket + drip
    mercado = valor_hoy - total_trabajando
    capital_actual = valor_hoy + cash + otros
    resultado = capital_actual - pocket

    # El pico escala el mosaico: la mayor suma de categorías que se llega a mostrar en
    # cualquier paso. Sin esto, un paso con varias categorías desborda el "100%" de otro.
    # Son las sumas que el mosaico apila, no sus sumandos sueltos: bolsillo + bruto
    # (pasos 1-2), bolsillo + DRIP + efectivo (pasos 3-4, y el capital con sus cuadritos
    # destruidos cuando el mercado resta) y valor de hoy + efectivo cuando el mercado suma.
    # `otros` entra en valor absoluto porque el mosaico lo pinta así, entre o salga.
    otros_mosaico = abs(otros)
    pico = max(pocket + bruto,
               pocket + drip + cash + otros_mosaico,
               valor_hoy + cash + otros_mosaico)

    return {
        "ticker": ticker,
        "POCKET": round(pocket, 2),
        "COMPRADO": round(comprado, 2),
        "VENTAS": round(ventas, 2),
        "BRUTO": round(bruto, 2),
        "IMPUESTO": round(impuesto, 2),
        "NETO": round(neto, 2),
        "DRIP": round(drip, 2),
        "CASH": round(cash, 2),
        "OTROS": round(otros, 2),
        "OTROS_DETALLE": dict(stats.get("misc_cash_breakdown") or {}),
        "TOTAL_TRABAJANDO": round(total_trabajando, 2),
        "MERCADO": round(mercado, 2),
        "VALOR_HOY": round(valor_hoy, 2),
        "CAPITAL_ACTUAL": round(capital_actual, 2),
        "RESULTADO": round(resultado, 2),
        "PICO": round(pico, 2),
        "STEP_LABELS": list(STEP_LABELS),
        # Regla 2: cada cifra fiscal declara su base y su momento. El componente los
        # rotula; sin esto no puede distinguir la retención al cobro de la devolución
        # estimada tras la reclasificación anual.
        "impuesto_base": tax.get("basis", "gross_withheld"),
        "impuesto_momento": "al cobro",
        "devolucion_estimada": round(_f(tax.get("refund_estimated")), 2),
        "devolucion_es_estimacion": bool(tax.get("is_estimate", True)),
        "devolucion_momento": tax.get("moment", "annual_reclass_estimate"),
        # Sin residencia declarada la devolución no se estima (Regla 2: una cifra sin base
        # declarada no se publica). El componente debe ocultarla, no pintar $0 — que se
        # leería como "no te vuelve nada" en vez de "no lo sabemos todavía".
        "tasa_declarada": bool(tax.get("rate_declared", False)),
        "tasa_pais": tax.get("country"),
        "tasa_pct": tax.get("base_rate_pct"),
        # E4: al export le faltan filas fuente del DRIP (más `Reinvest Shares` que
        # `Reinvest Dividend`) — la vista puede rotular el dato incompleto. Clave de
        # cashflow_data, no de impuestos_data.
        "drip_sin_fuente": bool(stats.get("drip_sin_fuente")),
    }


def hoja_data(stats: dict, ticker: str, df, tax_summary: dict = None) -> dict:
    """Las 12 constantes del Cash flow más `INICIO`/`TICKER`, para la Hoja Excel.

    Equivale al bloque `viaje-dinero-waterfall.html:3000-3006` (`initHoja`), que no
    introduce datos nuevos: deriva `TOTALINV`/`APARENTE` de las mismas 12 constantes
    del Cash flow (mapa-datos.md § 2). `INICIO` es la fecha de la primera transacción
    del ticker en el CSV — el mismo criterio que usa `logic.py:687`
    (`ticker_df['Date'].min()`), no persistido en `stats`, así que se recalcula aquí
    leyendo el mismo `df` que ya validó la carga.
    """
    datos = cashflow_data(stats, ticker, tax_summary=tax_summary)
    primera = df.loc[df["Ticker"] == ticker, "Date"].min()
    datos["INICIO"] = "" if primera is None or primera != primera else primera.strftime("%Y-%m-%d")
    datos["TICKER"] = ticker
    return datos


def _todo_lo_comprado(stats: dict) -> float:
    """La base de los porcentajes: todo lo comprado, sin restar lo que devolvió una venta.
    Unos stats sin el campo usan el capital aportado, que es lo mismo mientras no haya ventas."""
    comprado = stats.get("capital_comprado")
    return _f(comprado if comprado is not None else stats.get("pocket_investment"))


def _poco_fiables(resultados: dict, tickers=None) -> list[str]:
    """Los fondos con datos que `logic.assess_ticker_quality` deja en «unreliable»: su
    resultado no entra en ningún total de la cuenta."""
    return sorted(t for t in (resultados if tickers is None else tickers)
                  if _tiene_datos(resultados.get(t))
                  and logic.assess_ticker_quality(resultados, t)["level"] == "unreliable")


def salud_nav_data(ticker: str, stats: dict) -> dict:
    """El veredicto de `logic.classify_roc_health` más el contexto numérico que lo
    explica — no hay diseño que extraer del demo (`panel-salud` es un placeholder,
    mapa-datos.md § 3), así que esta vista es nueva en el port.

    Regla 4: la destructividad se mide con la TENDENCIA del NAV, nunca con el ROC% —
    `classify_roc_health` ya respeta esto internamente; esta función solo junta sus
    parámetros. El retorno total es el `roi_percent` del motor, el mismo resultado económico
    que muestran Portafolios y cashflow: recalcularlo aquí con `dividends_collected_cash`
    sumaba el efectivo BRUTO en Schwab (bruto $100, retención $30: 10% en vez de 7%).
    """
    roc_pct = logic._roc_pct_for(ticker, stats)
    nav_cagr = stats.get("price_cagr_recent")
    if nav_cagr is None:
        nav_cagr = stats.get("price_cagr")
    tr_pct = stats.get("roi_percent") if _todo_lo_comprado(stats) > 0 else None

    asof_days = None
    r19a = logic.load_roc_19a().get(str(ticker).upper())
    if r19a and r19a.get("asof"):
        try:
            asof_days = (datetime.date.today()
                        - datetime.date.fromisoformat(r19a["asof"])).days
        except (ValueError, TypeError):
            asof_days = None

    prev_verdict = logic.latest_health_verdict(ticker)
    veredicto = logic.classify_roc_health(
        roc_pct=roc_pct, price_cagr=nav_cagr, total_return_pct=tr_pct,
        history_days=stats.get("price_history_days"), roc_asof_days=asof_days,
        prev_verdict=prev_verdict, underlying_cagr=stats.get("underlying_cagr_recent"))

    return {
        "ticker": ticker,
        "verdict": veredicto["verdict"],
        "label": veredicto["label"],
        "color": veredicto["color"],
        "reason": veredicto["reason"],
        "headline": veredicto["headline"],
        "plain": veredicto["plain"],
        "gauge_score": veredicto["gauge_score"],
        "nav_cagr": nav_cagr,
        "roc_pct": roc_pct,
        "total_return_pct": tr_pct,
    }


def _impuesto_local_cartera(peldanos: dict, ganancias: dict | None,
                            resultados: dict, ruta_a: dict | None = None,
                            sin_medir: dict | None = None) -> dict | None:
    """Sexto peldaño (Fase 4): qué te toca DECLARAR en tu país por esta renta extranjera.

    **Publica la base y el crédito. NO publica la tarifa, y eso es la decisión de diseño,
    no una carencia.** La tarifa del país de residencia es progresiva y se aplica sobre la
    renta GLOBAL del contribuyente (Colombia por tramos de UVT, México ISR, Perú y Chile
    igual). La app conoce tus dividendos; no conoce tu sueldo. Publicar «debes $X» exigiría
    inventar ese dato, que es exactamente lo que `RATE_UNDECLARED` impide un peldaño más
    arriba: una cifra cuya base no está declarada no se publica (Regla 2 del contrato).

    Esta capa NO calcula fiscalidad (Regla 3): lee los peldaños 1, 2 y 4 ya resueltos y el
    agregado de `_ganancias_capital_cartera`. Ni una resta nueva sobre `stats`.

    **No hay total, a propósito.** Sumar dividendos con ganancias de capital daría un número
    que no existe en ninguna declaración: son naturalezas fiscales distintas (renta ordinaria
    vs. ganancia ocasional en Colombia), con tarifas distintas y casillas distintas, y además
    momentos distintos —los dividendos son «al cobro», las ganancias «al cierre de la venta»—.
    La Regla 2 prohíbe esa suma. Cada cifra sale con su rótulo y se quedan separadas.
    """
    if not peldanos:
        return None

    bruto = _f((peldanos.get("bruto") or {}).get("monto"))
    gravable = _f((peldanos.get("gravable") or {}).get("monto"))
    retenido = _f((peldanos.get("retenido") or {}).get("monto"))

    # Ganancias REALIZADAS por tramo de tenencia. El corte (`CAPITAL_GAINS_TRAMO_DIAS`, 2
    # años) lo decide el motor y viene fechado por venta; aquí solo se agrupa. Importa porque
    # varios países cambian el tratamiento con la antigüedad —en Colombia ≥2 años es ganancia
    # ocasional, por debajo es renta ordinaria— y presentarlas juntas borraría esa frontera.
    tramos = {"ge_2y": {"monto": 0.0, "n_ventas": 0},
              "lt_2y": {"monto": 0.0, "n_ventas": 0},
              "sin_tramo": {"monto": 0.0, "n_ventas": 0}}
    # Ventas con compras a los dos lados del corte: el motor las pone enteras en el tramo de
    # su antigüedad promedio, así que el reparto de esas ventas es aproximado y se dice.
    ventas_tramo_aproximado = 0
    for _tk, _st in sorted((resultados or {}).items()):
        if not _tiene_datos(_st):
            continue
        _cg = (_st or {}).get("capital_gains") or {}
        if _cg.get("estado") != "ok":
            continue
        for _v in (_cg.get("realized") or []):
            _k = _v.get("tramo") or "sin_tramo"
            if _k not in tramos:
                _k = "sin_tramo"
            tramos[_k]["monto"] += _f(_v.get("gain"))
            tramos[_k]["n_ventas"] += 1
            if _v.get("tramo_aproximado"):
                ventas_tramo_aproximado += 1
    for _k in tramos:
        tramos[_k]["monto"] = round(tramos[_k]["monto"], 2)

    # Porción de lo retenido que el bróker devuelve al reclasificar el ROC (casilla 9 del
    # 1042-S). El objeto del #102 la publica aunque falte el país; `_vuelve_medido` distingue
    # «medí cero» de «no pude medirlo», que no son lo mismo delante de una cifra de dinero.
    _c9 = (ruta_a or {}).get("casilla9_esperada")
    _vuelve_medido = _c9 is not None
    _vuelve = _f(_c9) if _vuelve_medido else 0.0

    # Cobertura del crédito. La casilla 9 es la suma de lo que se PUDO medir: un fondo sin % de
    # ROC (o cuya retención al cobro no reconcilia) aporta $0, y su retención entera acaba en
    # el definitivo. Medido en `schwab_synth_1` quitando el ROC de MSTY: el definitivo pasaba
    # de $4.10 a $50.90 sin ningún motivo, mientras el peldaño 2 sí nombraba a MSTY en
    # `sin_roc`. No se publica `None` —un fondo amplio como SCHB no publica 19a y caería
    # siempre ahí—: se publica la cifra como TECHO, con los fondos y su retención, que es lo
    # que el contribuyente necesita para saber cuánto de ese crédito está en duda.
    _sm = sin_medir or {}
    _sm_fondos = list(_sm.get("fondos") or [])
    _sm_retenido = round(_f(_sm.get("retenido")), 2)
    _completa = not _sm_fondos

    no_realizado = None
    if ganancias and (ganancias.get("no_realizado") or {}).get("monto") is not None:
        no_realizado = round(_f(ganancias["no_realizado"]["monto"]), 2)

    return {
        # Lo que el fondo repartió, en BRUTO: es la cifra que viaja a la declaración, no el
        # neto que entró a la cuenta. La retención no desaparece — se declara como crédito.
        "dividendos": {
            "bruto": round(bruto, 2),
            # La parte que EE.UU. trató como renta (bruto menos ROC). Se publica junto al
            # bruto, y NO como «la base»: que tu país reconozca el ROC de un ETF
            # estadounidense es cuestión de su propia ley, no de la de EE.UU. Si no lo
            # reconoce, la base es el bruto. Dar una sola cifra aquí sería decidir por el
            # contribuyente un asunto que decide su jurisdicción.
            "gravable_eeuu": round(gravable, 2),
            "roc": round(bruto - gravable, 2),
            "base": "bruto",
            "momento": "al_cobro",
        },
        # Impuesto pagado en EE.UU., partido en DOS MOMENTOS — y esa partición es el punto.
        #
        # Lo retenido al cobro NO es todo acreditable: la porción que el bróker devuelve al
        # reclasificar el ROC nunca llegó a ser impuesto, y lo que no se pagó no se puede
        # descontar en el país de residencia. Publicar el total como «crédito» lo infla — en
        # el CSV sintético de Schwab, $56.65 de $61.05 (93%) vuelven con el cierre ICI de
        # 2025 (MSTY 100% ROC; antes del fix F1 la estimación 19a devolvía $41.29, 68%),
        # así que el crédito real es $4.40. Es la Regla 2 aplicada al crédito: `retenido`
        # es *al cobro* y un crédito fiscal vive *tras la reclasificación anual*;
        # presentarlos como el mismo número mezcla dos momentos.
        #
        # `vuelve_por_roc` sale de `ruta_a.casilla9_esperada` (el objeto del #102, que ya la
        # publica SIN país declarado); aquí no se recalcula nada (Regla 3).
        "credito_eeuu": {
            # Bruto del crédito: lo descontado al cobro. Se conserva porque es lo que dice el
            # CSV y lo que el cliente ve en su extracto.
            "monto": round(retenido, 2),
            "base": "bruto",
            "momento": "al_cobro",
            # Lo que vuelve solo y por tanto NO es crédito.
            "vuelve_por_roc": round(_vuelve, 2),
            # El crédito que de verdad puede descontar. `None` cuando no hay con qué medir la
            # devolución: sin ese dato, restar 0 afirmaría que no vuelve nada — un cero que no
            # se midió, justo lo que el #101 y el #102 corrigieron en los otros peldaños.
            "definitivo": (round(retenido - _vuelve, 2) if _vuelve_medido else None),
            "definitivo_momento": "tras_reclasificacion_anual",
            "definitivo_motivo": (("sin_dato_de_roc_recuperable" if not _vuelve_medido
                                   else (None if _completa else "cobertura_incompleta"))),
            # True cuando el definitivo incluye retención de fondos cuya devolución no se pudo
            # medir: la cifra es un máximo, no la final.
            "definitivo_es_techo": bool(_vuelve_medido and not _completa),
            "cobertura": {
                "completa": _completa,
                "fondos_sin_medir": _sm_fondos,
                "retenido_sin_medir": _sm_retenido,
            },
        },
        "realizado_por_tramo": tramos,
        "ventas_tramo_aproximado": ventas_tramo_aproximado,
        "corte_tramo_dias": logic.CAPITAL_GAINS_TRAMO_DIAS,
        # Lo NO realizado se nombra para decir que NO entra: una posición que no vendiste no
        # se declara todavía. Callarlo invita a sumarlo.
        "no_realizado_excluido": no_realizado,
        # Explícito, no ausente: quien lea el objeto tiene que ver que la tarifa falta a
        # propósito y por qué.
        "tarifa_pct": None,
        "tarifa_motivo": "progresiva_sobre_renta_global_no_declarada",
        "total": None,
        "total_motivo": "naturalezas_y_momentos_distintos_no_se_suman",
    }


def _ganancias_capital_cartera(resultados: dict) -> dict:
    """Agrega `stats['capital_gains']` de todos los tickers para el quinto peldaño.

    Esta capa NO calcula fiscalidad (Regla 3): solo suma lo que `logic.build_capital_gains`
    ya resolvió por ticker. Dos cosas que hace a propósito:

    - **Recorre TODOS los tickers**, no los `fondos` de la escalera. Esa lista excluye las
      posiciones sin distribuciones, y una acción de crecimiento sin dividendos sí tiene
      ganancia de capital.
    - **No suma realizado con no realizado.** Son momentos distintos (`al_cierre_de_la_venta`
      vs `a_precio_de_mercado_hoy`) y la Regla 2 prohíbe combinarlos en un total. Salen como
      dos cifras separadas, cada una con su rótulo.

    Un ticker en `'indeterminado'` NO aporta $0 al total: se aparta y se nombra. Sumarlo como
    cero es exactamente el cero falso que el motor evita.
    """
    realizado = no_realizado = valor_mercado = base_viva = 0.0
    # Gemelas fiscales (momento 'tras_reclasificacion_anual'). Se acumulan SOLO sobre los
    # fondos donde el ajuste por ROC se aplicó de verdad, y se publican con su propio alcance.
    # Mezclarlas con las de arriba —o completarlas con la base sin ajustar de los fondos que
    # no lo tienen— sería un total de base mixta, justo lo que la Regla 2 prohíbe.
    no_realizado_fiscal = base_fiscal = valor_mercado_fiscal = roc_aplicado = 0.0
    # Las MISMAS cifras sin ajustar, restringidas a los fondos que sí llevan ajuste. Sin esto
    # la vista solo puede contrastar contra los totales de arriba, que cubren MÁS fondos: en
    # `?demo=ib` son 5 contra 9, y la resta de dos alcances distintos no significa nada.
    no_realizado_mercado_alcance = base_mercado_alcance = roc_exceso = 0.0
    realizado_mercado_alcance = 0.0
    realizado_fiscal = 0.0
    n_ventas_fiscal = 0
    tickers_roc: list[str] = []
    # Fondos que PUBLICAN avisos 19a y aun así no llevan ajuste, porque su ROC se resolvió por
    # la ruta del bróker. No es lo mismo que un ETF amplio sin ROC: aquí sí hay ROC conocido y
    # la app no lo está midiendo. Se nombran para que el alcance no se lea como «los demás no
    # tienen ROC». Medido: la ruta se decide por si el costo del bróker quedó por DEBAJO de
    # (aportado + reinvertido), y PLTY del demo de IB cae a $0.72 de ese borde — dos centavos
    # al otro lado cambian su ROC de −$0.01 a $96.26.
    tickers_19a_sin_ajuste: list[str] = []
    # Fondos cuya base de costo NO sale del CSV sino de la captura del broker. Solo aportan
    # ganancia LATENTE: de lo ya vendido la captura no sabe nada (ver `build_capital_gains`).
    # Se nombran porque su cifra tiene otra procedencia y ningun tramo de tenencia, y la vista
    # no puede presentarla como si viniera del historial.
    tickers_base_captura: list[str] = []
    # Fondos que SI traen costo en la captura y aun asi quedan fuera, porque publican avisos
    # 19a: su costo de broker ya viene reducido por el ROC y el motor le aplicaria encima la
    # serie 19a. Se nombran aparte de los demas indeterminados porque su remedio es distinto —
    # no les falta ningun dato.
    tickers_captura_no_usada: list[str] = []
    n_ventas = 0
    n_ok = 0
    n_ok_latente = 0
    n_parcial = 0
    indeterminados: list[str] = []
    por_ticker: list[dict] = []
    hay_dato = False

    for ticker, stats in sorted((resultados or {}).items()):
        if not _tiene_datos(stats):
            continue
        cg = (stats or {}).get("capital_gains") or {}
        if not cg:
            continue
        _estado = cg.get("estado")
        if _estado not in ("ok", "parcial"):
            if cg.get("captura_no_usada"):
                tickers_captura_no_usada.append(ticker)
            indeterminados.append(ticker)
            por_ticker.append({"ticker": ticker, "estado": "indeterminado",
                               "motivo": cg.get("motivo"),
                               "realizado": None, "no_realizado": None, "tramo": None})
            continue

        if _estado == "parcial":
            # Solo la pierna latente, y con su procedencia declarada. NO entra en `realizado`
            # ni en `n_ventas`: `realized_total` es `None` (=«no lo se»), y sumarlo como cero
            # convertiria un hueco en un hecho. Tampoco entra en `fiscal_roc`: sobre una base
            # de captura no hay ajuste de ROC que aplicar.
            _u = cg.get("unrealized") or {}
            _ug = _u.get("gain")
            if _ug is None:
                indeterminados.append(ticker)
                por_ticker.append({"ticker": ticker, "estado": "indeterminado",
                                   "motivo": cg.get("motivo"),
                                   "realizado": None, "no_realizado": None, "tramo": None})
                continue
            hay_dato = True
            n_parcial += 1
            tickers_base_captura.append(ticker)
            no_realizado += _f(_ug)
            valor_mercado += _f(_u.get("market_value"))
            base_viva += _f(_u.get("basis"))
            por_ticker.append({
                "ticker": ticker,
                "estado": "parcial",
                "motivo": cg.get("motivo"),
                "realizado": None,
                "no_realizado": round(_f(_ug), 2),
                # La captura no trae fecha de compra: sin tramo, a proposito.
                "tramo": None,
                "basis_source": cg.get("basis_source"),
            })
            continue

        hay_dato = True
        n_ok += 1
        r_tot = _f(cg.get("realized_total"))
        realizado += r_tot
        n_ventas += len(cg.get("realized") or [])

        u = cg.get("unrealized") or {}
        u_gain = u.get("gain")
        u_val = u.get("market_value")
        if u_gain is not None:
            n_ok_latente += 1
            no_realizado += _f(u_gain)
            valor_mercado += _f(u_val)
            base_viva += _f(u.get("basis"))

        if not cg.get("roc_basis_adjustment_applied"):
            if (stats or {}).get("roc_19a_published"):
                tickers_19a_sin_ajuste.append(ticker)
        if cg.get("roc_basis_adjustment_applied"):
            tickers_roc.append(ticker)
            roc_aplicado += _f(cg.get("roc_basis_applied_total"))
            roc_exceso += _f(cg.get("roc_basis_excess"))
            if u.get("gain_roc_adjusted") is not None:
                no_realizado_fiscal += _f(u.get("gain_roc_adjusted"))
                base_fiscal += _f(u.get("basis_roc_adjusted"))
                valor_mercado_fiscal += _f(u_val)
                no_realizado_mercado_alcance += _f(u_gain)
                base_mercado_alcance += _f(u.get("basis"))
            if cg.get("realized"):
                realizado_fiscal += _f(cg.get("realized_total_roc_adjusted"))
                realizado_mercado_alcance += r_tot
                n_ventas_fiscal += len(cg.get("realized") or [])

        por_ticker.append({
            "ticker": ticker,
            "estado": "ok",
            "motivo": None,
            "realizado": round(r_tot, 2) if (cg.get("realized") or []) else None,
            "no_realizado": round(_f(u_gain), 2) if u_gain is not None else None,
            "tramo": u.get("tramo"),
            "tramo_aproximado": bool(u.get("tramo_aproximado")),
        })

    if not hay_dato and not indeterminados:
        return None

    return {
        "estado": ("ok" if hay_dato and not indeterminados and not n_parcial else
                   ("parcial" if hay_dato else "indeterminado")),
        "method": "costo_promedio_ponderado",
        # Cuántos fondos cubren las cifras de abajo, y sobre cuántos. Sin esto un total
        # PARCIAL se lee como el total de la cartera — que es la mentira más fácil de contar
        # aquí: medido en `?demo=schwab`, la ganancia latente cubre 3 fondos de 8.
        #
        # `n_fondos` cuenta SOLO los que tienen las dos piernas medidas desde el CSV, y es el
        # alcance de la cifra REALIZADA. La latente cubre más —los de base de captura también
        # aportan— y por eso lleva su propio contador: las dos cajas del peldaño ya no
        # comparten alcance, y darles uno solo sobre-declararía el realizado.
        "n_fondos": n_ok,
        "n_fondos_no_realizado": n_ok_latente + n_parcial,
        "n_fondos_total": n_ok + n_parcial + len(indeterminados),
        "realizado": ({"monto": round(realizado, 2), "n_ventas": n_ventas,
                       "n_fondos": n_ok}
                      if hay_dato and n_ventas else None),
        "no_realizado": ({"monto": round(no_realizado, 2),
                          "valor_mercado": round(valor_mercado, 2),
                          "base": round(base_viva, 2),
                          "n_fondos": n_ok_latente + n_parcial}
                         if hay_dato and valor_mercado > 0.005 else None),
        # Fondos cuya base salió de la captura del bróker: aportan a la latente y a NADA más.
        "tickers_base_captura": tickers_base_captura,
        # Fondos con costo en la captura que aun así quedan fuera (publican avisos 19a).
        "tickers_captura_no_usada": tickers_captura_no_usada,
        # El mensaje del peldaño, y el contraste con el de dividendos: para un no residente
        # sin presencia sustancial en EE.UU., la ganancia de capital de un ETF o acción normal
        # NO es renta de fuente estadounidense gravable. Mismo fondo que el peldaño 4,
        # resultado opuesto. No es una estimación: es cero por definición.
        "retencion_eeuu": 0.0,
        "tickers_indeterminados": indeterminados,
        "por_ticker": por_ticker,
        # La base fiscal: la misma posición tras la reclasificación del ROC. Va APARTE y con
        # su propio alcance (`n_fondos`, `tickers`) porque cubre menos fondos que las cifras
        # de arriba — solo aquellos cuyo ROC sale de los avisos 19a. Completar el resto con su
        # base sin ajustar daría un total de momento mixto (Regla 2), y presentarlo como el de
        # la cartera repetiría la mentira que `n_fondos` ya evita en el bloque de arriba.
        "fiscal_roc": ({
            "no_realizado": round(no_realizado_fiscal, 2),
            "base": round(base_fiscal, 2),
            "valor_mercado": round(valor_mercado_fiscal, 2),
            "realizado": (round(realizado_fiscal, 2) if n_ventas_fiscal else None),
            "roc_aplicado": round(roc_aplicado, 2),
            # ROC que superó la base de algún fondo: ganancia de capital inmediata, no una
            # base negativa. Cero en los tres demos; se publica igual para que la vista pueda
            # decirlo el día que ocurra en vez de omitirlo en silencio.
            "roc_exceso": round(roc_exceso, 2),
            # Contraparte sin ajustar, MISMO alcance. Es contra esto que se compara, nunca
            # contra los totales de la cartera.
            "no_realizado_mercado": round(no_realizado_mercado_alcance, 2),
            "base_mercado": round(base_mercado_alcance, 2),
            "realizado_mercado": (round(realizado_mercado_alcance, 2) if n_ventas_fiscal
                                  else None),
            "n_fondos": len(tickers_roc),
            "tickers": tickers_roc,
            "tickers_19a_sin_ajuste": tickers_19a_sin_ajuste,
        } if tickers_roc else None),
        "moment_fiscal_roc": "tras_reclasificacion_anual",
        "roc_basis_adjustment_applied": bool(tickers_roc),
    }


def impuestos_data(resultados: dict, perfil: dict, forms_1042s: list,
                   codigo_pais_1042s: str | None = None,
                   broker: str | None = None) -> dict | None:
    """La escalera de Impuestos, de CARTERA (Fase 2 de la vista fiscal).

    Cuatro peldaños, cada uno leído de un objeto fiscal que ya existe — esta capa NO
    calcula fiscalidad (Regla 3 de `specs/roc-nra-invariants.md`):

      1. «¿Cuánto te repartió el fondo?» — `stats['dividends_gross_total']` (BRUTO, declara
         su procedencia vía `build_dividend_tax_totals`).
      2. «¿Cuánto era renta de verdad?» — `tax_summary['roc_pct_used']`/`roc_source`;
         gravable = bruto × (1 − ROC/100). El % ROC y su fuente salen del objeto, no se
         re-derivan.
      3. «¿Cuánto te corresponde pagar?» — `perfil['rate_pct']` × gravable. Si
         `rate_declared` es False este peldaño devuelve `None` (Regla 2: sin país no se
         publica una cifra — `RATE_UNDECLARED` no es 0%).
      4. «¿Cuánto te retuvieron AL COBRO?», en TRES buckets que no se suman en uno solo
         (`build_withholding_diagnosis`): retención correcta (gris, permanente), exceso por
         ROC (ámbar, vuelve solo) y gap de tratado / W-8BEN (coral, no vuelve solo). Los
         tres viven en el MOMENTO «al cobro» — su minuendo es `diag['withheld_at_payment']`,
         NO `withheld_tax_total` (que netea los reembolsos ya acreditados). Restar cifras de
         distinto momento es exactamente lo que prohíbe la Regla 2 (fue un bucket gris de
         −$61 en la primera entrega). El reembolso que el bróker YA devolvió se muestra
         APARTE, fuera de la descomposición (`tax_summary['refund_observed']`, carril
         distinto de la Regla 4).

    Ruta A / Ruta B: `diagnose_broker_refund_from_forms` sobre el 1042-S cargado. Sin
    formulario, la leyenda de Ruta A va rotulada como estimada.

    `perfil` es `ui.estado.perfil_fiscal()`; `forms_1042s` es
    `(session_state['_wizard_1042s'] or {})['forms']`. Devuelve `None` si no hay resultados
    utilizables.

    `codigo_pais_1042s` es la casilla 13b del formulario
    (`session_state['_wizard_1042s']['recipient_country_code']`) y se publica en
    `residencia_1042s` SOLO para que los CTA sepan qué segunda vía ofrecerle al cliente. No
    declara nada: la residencia se sigue confirmando a mano en el Paso 2
    (`ui/carga._render_residencia_detectada`). El país sale de
    `logic.pais_desde_codigo_1042s` — el mismo mapeo del Paso 2, no uno nuevo — y **nunca de
    la tasa retenida**, que es ambigua (30% -> 5 países o W-8BEN ausente; 15% -> 3 países).

    `broker` es `session_state['_wizard_broker']` — lo que `logic.detect_broker` leyó del
    CSV ('schwab' | 'ibkr' | 'generic'). Se publica en `ruta_a.broker` SOLO para que «Cómo
    recuperarlo» resalte la ventana de reclasificación que le toca al cliente en vez de
    mostrarle las dos. **Ninguna cifra depende de él**, y 'generic' se normaliza a `None`:
    un bróker que no reconocemos no tiene ventana conocida, y mostrarle una sería inventar
    el dato. Mismo principio que el país: no se deduce de las cifras.

    `fondos[].grupo` (U2, dona de dos fases): clasificación Dividendos/Crecimiento de
    `logic.classify_tickers` — mismo criterio que `ui/heredadas.py:115-118`. Es el único
    campo añadido por U2; el componente agrupa la leyenda con él y ninguna cifra lo usa.
    """
    if not resultados:
        return None

    declarado = bool(perfil.get("rate_declared"))
    tasa_pct = float(perfil["rate_pct"]) if declarado else None
    pais = perfil.get("country")
    _tasa_arg = tasa_pct if declarado else logic.RATE_UNDECLARED

    # Capa 2 del objeto fiscal único (Regla 3): re-derivado por la residencia declarada.
    # SIEMPRE con ambos kwargs — `build_tax_summaries(resultados)` a secas significaría
    # «sin declarar» aunque el cliente sí lo haya hecho (ver `test_perfil_fiscal.py`).
    resumenes = logic.build_tax_summaries(resultados, base_rate_pct=_tasa_arg, country=pais)

    # Grupo Dividendos/Crecimiento de cada fondo (U2 §6›9 E): `logic.classify_tickers`,
    # MISMO criterio que `ui/heredadas.py::_tus_dos_portafolios` (mode_a = dividendos,
    # mode_b = crecimiento, mode_skip = ninguno de los dos). Se publica el valor crudo del
    # clasificador — la etiqueta la pone el componente. Es el único campo nuevo de este
    # adapter en U2: ninguna cifra depende de él.
    clasificacion = logic.classify_tickers(list((resultados or {}).keys()))

    fondos: list[dict] = []
    bruto_total = gravable_total = corresponde_total = 0.0
    retenido_cobro_total = ya_devuelto_total = 0.0
    correcta_total = refund_roc_total = gap_w8ben_total = 0.0
    # Acumulador propio de la casilla 9: el ROC recuperable se mide sin país (helper único en
    # logic.py), así que NO se gatea por `declarado` como `refund_roc_total`. Sí por `reconcilia`
    # —el guard de los reversos de split de IB—, y sin el `correcta < -0.01` de `desglose_ok`:
    # un residuo negativo invalida la partición de tres del peldaño 4, no la medición del ROC.
    refund_roc_casilla9_total = 0.0
    # Fondos con retención cuya devolución por ROC NO se pudo medir (sin % de ROC, retención al
    # cobro que no reconcilia, o tasa imposible). Aportan $0 a la casilla 9, así que toda su
    # retención cae en el crédito «definitivo» del peldaño 6: ese crédito pasa a ser un TECHO y
    # se dice (auditoría M4, ronda 2, R2-H2).
    credito_sin_medir: list[str] = []
    credito_retenido_sin_medir = 0.0
    foreign_tax_paid_total = 0.0
    fondos_sin_desglose: list[str] = []
    fondos_sin_roc: list[str] = []   # peldaño 2: sin dato de ROC → tributan sobre el 100% del bruto
    anios_archivo: set[int] = set()

    for ticker, stats in sorted((resultados or {}).items()):
        if not _tiene_datos(stats):
            continue
        ts = resumenes.get(ticker) or {}
        bruto = _f(stats.get("dividends_gross_total"))
        netted = _f(ts.get("withheld_real"), _f(stats.get("withheld_tax_total")))
        if bruto <= 0.005 and netted <= 0.005:
            continue  # posición de crecimiento sin distribuciones: no entra en la escalera
        for campo in ("dividends_gross_by_year", "withheld_by_year"):
            anios_archivo.update(int(a) for a, v in (stats.get(campo) or {}).items()
                                 if abs(_f(v)) > 0.005)

        try:
            fuente_bruto = logic.build_dividend_tax_totals(
                stats.get("history")).get("gross_source")
        except Exception:
            fuente_bruto = None

        roc_pct = ts.get("roc_pct_used")
        if roc_pct is None:
            fondos_sin_roc.append(ticker)
        gravable = bruto * (1.0 - (float(roc_pct) if roc_pct is not None else 0.0) / 100.0)
        corresponde = round(tasa_pct / 100.0 * gravable, 2) if declarado else None

        diag = logic.build_withholding_diagnosis(
            stats, ticker, entitled_pct=(tasa_pct if declarado else None), country=pais)
        refund_roc = _f(diag.get("refund_roc"))
        gap_w8ben = _f(diag.get("gap_w8ben"))
        # Reembolso YA acreditado, dato CRUDO del CSV (`stats`, no `tax_summary['refund_observed']`
        # que sale 0 sin país declarado). Desde 2026-08-29 `observed_tax_refund_by_year` cuenta
        # también las positivas GENUINAS de IB (huérfanas, sin negativa gemela): el clasificador
        # único `logic._classify_tax_rows` empareja los reversos de split 1:1 y deja fuera solo
        # esos.
        ya_devuelto = sum(_f(v) for v in
                          (stats.get("tax_refund_observed_by_year") or {}).values())

        # MOMENTO «al cobro». Los tres buckets se restan contra `withheld_at_payment` (sin
        # netear la devolución del ROC) — restar contra `withheld_real` (neteado) mezcla
        # momentos y da un bucket gris negativo (bug de la 1a entrega). El guard de
        # reconciliación se queda: protege contra otros brókers con la misma patología de
        # reversos que `logic.py` aún no separe. Para IB ya reconcilia —el clasificador único
        # descuenta los reversos de split de `withheld_at_payment` y expone las positivas
        # genuinas como reembolso—, así que este `if` deja de dispararse para los fondos IB.
        wap = _f(diag.get("withheld_at_payment"))
        economico = round(netted + ya_devuelto, 2)
        _tol = max(0.02, 0.01 * wap)
        reconcilia = abs(wap - economico) <= _tol
        retenido_cobro = wap if reconcilia else economico

        desglose_ok = declarado and reconcilia
        correcta = round(retenido_cobro - refund_roc - gap_w8ben, 2)
        if desglose_ok and correcta < -0.01:
            desglose_ok = False   # residuo negativo pese a reconciliar: no publicar
        if declarado and not desglose_ok:
            fondos_sin_desglose.append(ticker)

        fondos.append({
            "ticker": ticker,
            # Grupo Dividendos/Crecimiento (U2): valor crudo de `logic.classify_tickers`
            # ('mode_a' | 'mode_b' | 'mode_skip'), MISMO criterio que
            # `ui/heredadas.py:115-118`. `None` solo si el ticker no viene en la
            # clasificación (no debería pasar: se clasifica la misma lista de resultados).
            "grupo": clasificacion.get(str(ticker).upper().strip()),
            "bruto": round(bruto, 2),
            "bruto_fuente": fuente_bruto,
            "roc_pct": roc_pct,
            "roc_fuente": ts.get("roc_source"),
            "gravable": round(gravable, 2),
            "corresponde": corresponde,
            "retenido": round(retenido_cobro, 2),           # al cobro (o económico si no reconcilia)
            "ya_devuelto": round(ya_devuelto, 2),
            "impuesto_extranjero": round(_f(stats.get("foreign_tax_paid_total")), 2),
            "retencion_correcta": correcta if desglose_ok else None,
            "recuperable_roc": round(refund_roc, 2) if desglose_ok else None,
            "gap_w8ben": round(gap_w8ben, 2) if desglose_ok else None,
            "indeterminado": bool(declarado and not desglose_ok),
            "sin_retencion": retenido_cobro <= 0.01,
        })
        bruto_total += bruto
        gravable_total += gravable
        retenido_cobro_total += retenido_cobro
        ya_devuelto_total += ya_devuelto
        foreign_tax_paid_total += _f(stats.get("foreign_tax_paid_total"))
        if reconcilia:
            refund_roc_casilla9_total += refund_roc
        if retenido_cobro > 0.01 and (roc_pct is None or not reconcilia
                                      or diag.get("implausible")):
            credito_sin_medir.append(ticker)
            credito_retenido_sin_medir += retenido_cobro
        if declarado:
            corresponde_total += corresponde
        if desglose_ok:
            correcta_total += correcta
            refund_roc_total += refund_roc
            gap_w8ben_total += gap_w8ben

    if not fondos:
        return None

    # Estado del peldaño 4: 'sin_pais' (no declarado), 'parcial' (declarado pero ≥1 fondo
    # sin desglose fiable), 'ok'. En 'parcial' NO se publican los buckets de cartera: un
    # desglose que omite fondos engaña más de lo que informa.
    if not declarado:
        retenido_estado = "sin_pais"
    elif fondos_sin_desglose:
        retenido_estado = "parcial"
    else:
        retenido_estado = "ok"

    def _pct(valor: float):
        return round(valor / bruto_total * 100.0, 1) if bruto_total > 0.005 else None

    peldanos = {
        "bruto": {"monto": round(bruto_total, 2), "pct": _pct(bruto_total)},
        "gravable": {
            "monto": round(gravable_total, 2), "pct": _pct(gravable_total),
            # Cobertura del peldaño 2 (se declara ANTES de la cifra, como el peldaño 5 con
            # «solo 3 de tus 8 fondos»): los fondos sin dato de ROC tributan sobre el 100% del
            # bruto — dirección conservadora, la app muestra MÁS impuesto del que toca.
            "sin_roc": list(fondos_sin_roc),
            "cubiertos": len(fondos) - len(fondos_sin_roc),
            "total": len(fondos),
        },
        "corresponde": ({"monto": round(corresponde_total, 2), "pct": _pct(corresponde_total)}
                        if declarado else None),
        "retenido": {
            # Lo que el bróker descontó al cobro (económico cuando `withheld_at_payment` no
            # es fiable — ver el bloque del bucle).
            "monto": round(retenido_cobro_total, 2), "pct": _pct(retenido_cobro_total),
            # 'sin_pais' | 'parcial' | 'ok'. El componente decide qué dibuja: CTA, aviso de
            # desglose incompleto, o los tres buckets.
            "estado": retenido_estado,
            "fondos_sin_desglose": list(fondos_sin_desglose),
            "correcta": ({"monto": round(correcta_total, 2), "pct": _pct(correcta_total)}
                         if retenido_estado == "ok" else None),
            "recuperable_roc": ({"monto": round(refund_roc_total, 2),
                                 "pct": _pct(refund_roc_total)}
                                if retenido_estado == "ok" else None),
            "gap_w8ben": ({"monto": round(gap_w8ben_total, 2), "pct": _pct(gap_w8ben_total)}
                          if retenido_estado == "ok" else None),
            # Reembolso YA acreditado por el bróker — movimiento aparte, fuera de la
            # descomposición (carril distinto, Regla 4). Dato crudo del CSV.
            "ya_devuelto": {"monto": round(ya_devuelto_total, 2), "pct": _pct(ya_devuelto_total)},
            # Impuesto EXTRANJERO (`Foreign Tax Paid`, p. ej. ZIM/Israel) — NO es retención
            # NRA, NO es un cuarto bucket (los tres son la partición de la retención NRA).
            # Línea aparte: su remedio es crédito fiscal en el país de residencia, no el
            # 1040-NR. Solo presente si hubo. Independiente del estado del peldaño.
            "impuesto_extranjero": (
                {"monto": round(foreign_tax_paid_total, 2), "pct": _pct(foreign_tax_paid_total)}
                if foreign_tax_paid_total > 0.005 else None),
        },
    }

    concentracion = None
    if retenido_cobro_total > 0.01:
        ordenados = sorted(fondos, key=lambda f: f["retenido"], reverse=True)
        top = ordenados[0]
        menor = ordenados[-1] if len(ordenados) > 1 else None
        concentracion = {
            "ticker": top["ticker"],
            "retenido": top["retenido"],
            "pct": round(top["retenido"] / retenido_cobro_total * 100.0, 1),
            "otro_ticker": menor["ticker"] if menor else None,
            "otro_retenido": menor["retenido"] if menor else None,
        }

    ruta = logic.diagnose_broker_refund_from_forms(forms_1042s or [])
    retenido_1042s = round(_f(ruta.get("retenido")), 2)
    ruta_a = {
        "tiene_1042s": bool(forms_1042s),
        "veredicto": ruta.get("veredicto"),
        "devuelto": ruta.get("devuelto"),
        "retenido_1042s": retenido_1042s,
        "pendiente": ruta.get("pendiente"),
        # Lo que la casilla 9 («Overwithheld tax repaid to recipient») DEBERÍA decir si el
        # bróker ya reclasificó el ROC. No es un trámite que el cliente inicie: es un
        # resultado que se lee comparando las casillas 9 y 10 del formulario que le llega.
        "casilla9_esperada": round(refund_roc_casilla9_total, 2),
        # Nota del auditor de la Fase 1: una fila con 7a==0 y casilla 10==0 cae en veredicto
        # 'devuelto'. En la UI eso se lee como «el bróker te devolvió» cuando en realidad no
        # hubo retención. Se trata aquí, sin tocar `logic.py`.
        "sin_retencion": retenido_1042s <= 0.01 and ruta.get("retenido_completo", True),
        # Bróker detectado al leer el CSV, pasado por parámetro desde `ui/impuestos.py`
        # (mismo patrón que `codigo_pais_1042s`). 'schwab' | 'ibkr' | None cuando no se
        # pudo determinar ('generic' se normaliza a None: «genérico» no es un bróker con
        # ventana conocida, y prometer una sería inventarla).
        #
        # NO gobierna ninguna cifra — solo QUÉ ventana de reclasificación se muestra. Y NO
        # se deduce de las cifras: una tasa aplicada del 30% o un patrón de filas de
        # impuesto son compatibles con varios brókers, igual que el país no se deduce de la
        # tasa retenida (ver el docstring de arriba).
        "broker": (broker if broker in ("schwab", "ibkr") else None),
        # Ventanas de reclasificación anual del ROC, por bróker. Se publican SIEMPRE las
        # dos: el componente resalta la del cliente si se conoce, y las muestra ambas si
        # no. Meses 1-12; el AÑO no se publica a propósito — la ventana corresponde al
        # cierre fiscal del año analizado, que cae en el año calendario siguiente, y poner
        # un eje con año invitaría a leer «hoy» sobre él (Regla 2: dos momentos distintos).
        "ventanas": [
            {"broker": "ibkr", "label": "Interactive Brokers", "desde": 1, "hasta": 3},
            {"broker": "schwab", "label": "Schwab", "desde": 6, "hasta": 9},
        ],
    }

    # Qué sabe el 1042-S sobre la residencia. Tres estados, y los tres importan para el CTA:
    # sin formulario (ofrecer subirlo), con formulario y código traducible (ofrecer el clic de
    # confirmación del Paso 2), y con formulario cuyo código no está en la tabla (mandar a
    # elegirlo a mano, sin prometer un atajo que no existe).
    _cod = (str(codigo_pais_1042s).strip().upper()[:2] or None) if codigo_pais_1042s else None
    residencia_1042s = {
        "codigo": _cod,
        "pais_detectado": logic.pais_desde_codigo_1042s(_cod) if _cod else None,
    }

    _gc_cartera = _ganancias_capital_cartera(resultados)

    return {
        "declarado": declarado,
        "pais": pais,
        "tasa_pct": tasa_pct,
        "residencia_1042s": residencia_1042s,
        "tiene_tratado": bool(perfil.get("has_treaty")),
        "bruto_inicial": round(bruto_total, 2),
        "anios_archivo": sorted(anios_archivo),
        "peldanos": peldanos,
        "fondos": fondos,
        "concentracion": concentracion,
        "ruta_a": ruta_a,
        # Peldaño 5 (Fase 3). Llena el slot que la Fase 2 dejó reservado — no se crea uno
        # nuevo ni se reordenan los de arriba (Regla de UI de Daniel: nada se mueve entre
        # estados, solo aparece lo nuevo). `None` si no hay ni una posición medible, y
        # entonces el componente vuelve a pintar el «PRÓXIMAMENTE» de siempre.
        "ganancias_capital": _gc_cartera,
        # Peldaño 6 (Fase 4). Llena el slot que la Fase 2 dejó rotulado «PRÓXIMAMENTE» — no
        # se crea uno nuevo ni se mueven los de arriba. Publica BASE y CRÉDITO; la tarifa se
        # omite a propósito y el objeto lo dice en `tarifa_motivo` (ver el docstring).
        "impuesto_local": _impuesto_local_cartera(
            peldanos, _gc_cartera, resultados, ruta_a,
            sin_medir={"fondos": credito_sin_medir,
                       "retenido": round(credito_retenido_sin_medir, 2)}),
        # Ya no queda ninguna fase con slot reservado en esta vista. Se conserva la lista
        # (vacía) porque el componente la lee para pintar los «PRÓXIMAMENTE»: quitarla
        # obligaría a tocar el render sin necesidad.
        "slots_pendientes": [],
    }


# Las cifras que este guard compara. Todas tienen que ser números reales antes de
# entrar a cualquier resta: ver la nota sobre NaN en `verificar_identidades`.
_CLAVES_FINITAS = (
    "BRUTO", "NETO", "IMPUESTO", "DRIP", "CASH", "OTROS", "POCKET", "COMPRADO", "VENTAS",
    "TOTAL_TRABAJANDO", "MERCADO", "VALOR_HOY", "CAPITAL_ACTUAL", "RESULTADO",
)


def verificar_identidades(datos: dict, stats: dict = None, tolerancia: float = 0.02) -> list:
    """Comprueba las identidades contables del recorrido. Devuelve la lista de fallos.

    No es decorativo: son las relaciones que el waterfall dibuja. Si no se cumplen, las
    barras mienten aunque cada cifra por separado sea correcta.

    Antes de comparar nada, exige que las cifras sean **finitas**. Un NaN no falla una
    identidad: la desactiva (toda comparación con NaN es falsa), y el guard pasaría en
    silencio justo cuando los datos están rotos. Ver la nota extensa en el cuerpo.

    `stats` (opcional, el dict crudo de `analyze_portfolio` para este ticker): si se pasa,
    además reconcilia BRUTO/NETO contra una RELECTURA INDEPENDIENTE del CSV
    (`logic._csv_dividends_in_window` sobre `stats['history']`) — no contra la fórmula que
    los generó. Los checks de arriba (`bruto = neto + impuesto`, `neto = reinvertido +
    efectivo`, …) son identidades DEFINITORIAS de `cashflow_data`/`hoja_data`: cada cifra de
    la derecha participa en construir la de la izquierda, así que nunca pueden fallar por
    construcción — sirven para cazar un error de tecleo, no un bug real en el objeto fiscal.
    Este check sí es real: vuelve a sumar el ledger desde cero, sin tocar ningún campo ya
    cacheado en `stats`/`datos`, así que si `build_dividend_tax_totals` (o su cableado en
    `analyze_portfolio`/`cashflow_data`) se rompe, esto lo detecta.
    """
    # Un NaN no FALLA los checks de abajo: los DESACTIVA. Toda comparación con NaN es
    # falsa, así que `abs(nan - x) > tolerancia` da False y la identidad «pasa» — el guard
    # que existe precisamente para no dibujar algo que miente se queda ciego justo en el
    # caso donde más falta hace. Y el silencio es total: la posición tampoco aparecería
    # como ganadora ni como perdedora, porque esas comparaciones también son falsas.
    #
    # No es hipotético: yfinance devolvió cierres NaN el 2026-08-18, `market_value` salió
    # NaN y las cifras llegaron rotas a pantalla sin que nada lo reportara.
    # `metodo_real_data` ya se defendía por su cuenta con `math.isfinite`; el guard común
    # no, así que cada vista tenía que acordarse de hacerlo. Ahora lo hace el guard.
    #
    # Se comprueba ANTES de restar, y con `math.isfinite`, que también caza ±inf (un
    # infinito sí dispararía los checks, pero imprimiría «inf ≠ inf» en vez de decir qué
    # pasó). Se devuelve de inmediato: con una cifra no numérica en el objeto, cualquier
    # identidad que la toque es indecidible, y las que no la tocan no salvan la vista.
    no_finitos = [c for c in _CLAVES_FINITAS
                  if c in datos and not math.isfinite(_f(datos[c], float("nan")))]
    if no_finitos:
        return [f"cifra no numérica en {', '.join(no_finitos)} — sin precio de mercado "
                f"utilizable hoy la posición no se puede valorar"]

    fallos = []

    def check(nombre, izquierda, derecha):
        if abs(izquierda - derecha) > tolerancia:
            fallos.append(f"{nombre}: {izquierda:.2f} ≠ {derecha:.2f}")

    check("bruto = neto + impuesto",
          datos["BRUTO"], datos["NETO"] + datos["IMPUESTO"])
    check("neto = reinvertido + efectivo",
          datos["NETO"], datos["DRIP"] + datos["CASH"])
    check("capital trabajando = bolsillo + reinvertido",
          datos["TOTAL_TRABAJANDO"], datos["POCKET"] + datos["DRIP"])
    check("impacto de mercado = valor hoy − capital trabajando",
          datos["MERCADO"], datos["VALOR_HOY"] - datos["TOTAL_TRABAJANDO"])
    # `OTROS` (efectivo no distributivo: Cash In Lieu, ADR Mgmt Fee…) entra AQUÍ y sólo
    # aquí. No aparece en `neto = reinvertido + efectivo` porque no es un dividendo, y
    # meterlo en `CASH` era justo el defecto que este check destapó el 2026-09-24.
    check("capital actual = valor hoy + efectivo + otros",
          datos["CAPITAL_ACTUAL"],
          datos["VALOR_HOY"] + datos["CASH"] + _f(datos.get("OTROS")))
    check("resultado = capital actual − bolsillo",
          datos["RESULTADO"], datos["CAPITAL_ACTUAL"] - datos["POCKET"])
    if "COMPRADO" in datos:
        check("bolsillo = comprado − ventas",
              datos["POCKET"], datos["COMPRADO"] - _f(datos.get("VENTAS")))

    # Regla 1: el capital aportado es invariante. No puede depender de ninguna cifra
    # fiscal — si el bolsillo se moviera al aplicar ROC, esta comprobación no lo vería,
    # pero sí detecta el caso burdo de haberlo mezclado con el impuesto.
    if datos["POCKET"] < 0:
        fallos.append(f"bolsillo negativo: {datos['POCKET']:.2f}")

    history = (stats or {}).get("history")
    if history is not None and len(history):
        # Compara SIEMPRE contra BRUTO, sin mirar `dividend_base_convention` — ese campo es
        # el resultado de la misma detección (`_dividend_tax_netted`) que este guard debe
        # poder auditar. Leerlo para decidir qué lado comparar lo hacía tautológico: si la
        # detección se rompe, el campo se rompe con ella y el guard termina comparando
        # NETO (mal etiquetado) contra un ledger que por casualidad también da ese número.
        # `_bruto_independiente_del_csv` relee el CSV sin pasar por esa convención.
        bruto_independiente = _bruto_independiente_del_csv(history)
        if abs(bruto_independiente - datos["BRUTO"]) > tolerancia:
            fallos.append(
                f"BRUTO vs CSV releído independiente: {datos['BRUTO']:.2f} "
                f"≠ {bruto_independiente:.2f}")

    return fallos


def diagnosticar_bloqueo(datos: dict, stats: dict, fallos: list, sujeto: str = "Este recorrido") -> dict:
    """Traduce los fallos del guard a lo que el cliente puede hacer algo con ello.

    `verificar_identidades` habla en identidades contables («neto = reinvertido +
    efectivo: 18.15 ≠ 20.91»): correcto como diagnóstico técnico, inútil como aviso — no
    dice de quién es el problema ni qué hacer. El 2026-09-24 se atribuyeron a «al export le
    faltan filas» las 9 posiciones reales que se bloqueaban; el 2026-09-27 resultó que la
    mayoría eran filas que SÍ estaban y la calculadora no leía (historial migrado de TD
    Ameritrade, #172–#174). Por eso solo el bolsillo negativo culpa al export; las compras
    huérfanas se describen con cifras del propio CSV y ofrecen las dos salidas. Y el bolsillo
    negativo tampoco lo culpa cuando es el único fallo y las compras están todas: ahí las
    ventas devolvieron más de lo que costó la posición, y se dice eso.

    Devuelve `{'titular', 'cuerpo': [str, ...], 'accion', 'nuestro'}`. `nuestro=True`
    significa que la causa apunta al motor y no al export: ahí el aviso pide que lo
    reporten en vez de mandar al cliente a pelear con su bróker.
    """
    texto = " ".join(fallos)
    huerfanas = logic.drip_huerfanas((stats or {}).get("history"))
    pocket = _f((datos or {}).get("POCKET"))
    cuerpo = []

    # El guard independiente relee el CSV: si ESE falla, el descuadre no es del export
    # —el CSV dice una cosa y el motor otra— y la acción es avisarnos, no pedir datos.
    if "CSV releído" in texto:
        return {
            "titular": "Estas cifras no cuadran con el propio CSV — es un fallo nuestro, no de tu export.",
            "cuerpo": ["El dividendo bruto que calculó la app no coincide con el que sale de "
                       "releer tu archivo línea por línea."],
            "accion": "Repórtalo con el nombre del fondo: hay que arreglarlo en la calculadora.",
            "nuestro": True,
        }
    if "no numérica" in texto:
        return {
            "titular": "Hoy no hay precio de mercado utilizable para este fondo.",
            "cuerpo": ["Sin precio no se puede valorar la posición, así que el recorrido no se dibuja."],
            "accion": "Vuelve a intentarlo más tarde: es el proveedor de precios, no tus datos.",
            "nuestro": True,
        }

    if huerfanas["huerfanas"] > 0 and "reinvertido + efectivo" in texto:
        n_c, n_f, n_h = huerfanas["compras"], huerfanas["fuentes"], huerfanas["huerfanas"]
        cuerpo.append(
            f"Tu export trae **{n_c} compra{'s' if n_c != 1 else ''} de dividendo "
            f"reinvertido** (fila{'s' if n_c != 1 else ''} «Reinvest Shares») pero solo "
            f"**{n_f} distribuci{'ones' if n_f != 1 else 'ón'}** que las paguen "
            f"(fila{'s' if n_f != 1 else ''} «Reinvest Dividend»). "
            f"**{n_h}** de esas compras —${huerfanas['importe']:,.2f} de reinversión— se "
            f"queda{'n' if n_h != 1 else ''} sin la distribución que la{'s' if n_h != 1 else ''} respalda.")
        cuerpo.append(
            "Con eso, el dividendo que el archivo declara no alcanza para cubrir lo que "
            "muestra reinvertido. Dibujarlo diría que reinvertiste más de lo que el fondo "
            "te pagó.")
    # Un bolsillo negativo con el historial entero no es un archivo incompleto: es una
    # posición cuyas ventas ya devolvieron más de lo que costó.
    comprado = _todo_lo_comprado(stats or {})
    if (pocket < 0 and comprado > 0 and not (stats or {}).get("history_incomplete")
            and fallos and all(str(f).startswith("bolsillo negativo") for f in fallos)):
        return {
            "titular": f"{sujeto} no se dibuja: tus ventas ya te devolvieron más de lo que pusiste.",
            "cuerpo": [f"Compraste **${comprado:,.2f}** y las ventas te devolvieron "
                       f"**${comprado - pocket:,.2f}**. El recorrido parte del dinero que tienes "
                       "puesto, y en este fondo ya no queda nada puesto."],
            "accion": "Su resultado sí está en el total de la cuenta, en Portafolios.",
            "nuestro": False,
        }
    if pocket < 0:
        cuerpo.append(
            f"Y el capital aportado sale **negativo (${pocket:,.2f})**: hay ventas sin las "
            "compras que las originaron, así que el archivo empieza después de que compraste.")

    if not cuerpo:
        return {
            "titular": "Las cifras de este recorrido no cuadran entre sí.",
            "cuerpo": ["No se dibuja para no mostrar un gráfico que miente. La causa no es "
                       "una de las conocidas — el detalle técnico está abajo."],
            "accion": "Repórtalo con el detalle de abajo y el nombre del fondo.",
            "nuestro": True,
        }

    historial = ("pide el historial completo desde tu primera compra — en Schwab, "
                 "*History › Transactions* con el rango entero (no solo el último año); "
                 "en IBKR, el *Activity Statement* del período completo.")
    # Solo el bolsillo negativo prueba que al archivo le falta historia (ventas sin sus
    # compras). Una compra huérfana puede ser eso o una fila que la calculadora no reconoce:
    # el historial migrado de TD Ameritrade se leía así hasta el #172, y las huérfanas que
    # quedan en TSLY vienen de «Pr Yr Div Reinvest» con fecha «as of». Ahí no se culpa al
    # export: se dice lo que se ve y se ofrecen las dos salidas.
    if pocket < 0:
        return {
            "titular": f"{sujeto} no se dibuja: al export de tu bróker le faltan filas.",
            "cuerpo": cuerpo,
            "accion": historial[0].upper() + historial[1:],
            "nuestro": False,
        }
    return {
        "titular": f"{sujeto} no se dibuja: hay compras reinvertidas sin la distribución "
                   "que las paga.",
        "cuerpo": cuerpo,
        "accion": f"Si tu export no empieza en tu primera compra, {historial} Si ya es "
                  "completo, repórtalo con el nombre del fondo: puede ser una fila que la "
                  "calculadora todavía no reconoce.",
        "nuestro": False,
    }


def _trg_ancla(historias: dict):
    """El YM de `TRG_YM` con la incepción más antigua entre las historias YA cargadas —
    decisión 4 del traspaso 2026-08-10: el ancla NO se hardcodea (hoy es TSLY; mañana
    puede entrar otro fondo). Devuelve (ticker, Timestamp) o (None, None) si ninguno de
    los 5 cargó.

    Recibe las historias en vez de descargarlas: antes hacía su propia ronda de
    `logic.fetch_market_data` —a la red, en runtime— y después `trg_real_data` volvía a
    bajar los mismos 8 tickers. Hoy ambos leen el mismo dict del caché de precio.
    """
    mejor_tk, mejor_start = None, None
    for tk in TRG_YM:
        history = historias.get(tk)
        if history is None or history.empty:
            continue
        start = history.index.min()
        if mejor_start is None or start < mejor_start:
            mejor_tk, mejor_start = tk, start
    return mejor_tk, mejor_start


def trg_real_data(resultados: dict, tasa_pct: float, pais: str | None = None) -> dict | None:
    """JSON para `ui/componentes/comparacion_real.html` (Total Return Graph · datos
    reales): el índice TRI crudo de los 8 tickers de `TRG_UNIVERSO_REAL` × 3 modos
    fiscales sobre la ventana completa (mapa-datos.md § 5). No incluye los 4 subyacentes
    (`TRG_SUB`) — este componente nunca dibuja esos chips, se aísla a propósito.

    El componente no calcula nada — Python entrega el índice base 100 (normalizado en
    la incepción de cada ticker, o en la del ancla si es posterior) y JS renormaliza
    al fondo base que el usuario elija dentro del iframe, sin rerun (decisión 3 del
    traspaso 2026-08-10: arquitectura Exhibit 2 del paper Morningstar TRI). Por eso las
    series se calculan UNA vez por (ticker, modo), siempre ancladas al YM más antiguo —
    no una por cada posible selección de fondo base.

    **Motor y política fiscal (migración 2026-08-21).** Corre `price_cache.load_history`
    + `backtest.run_backtest` con `_politica_fiscal`, exactamente igual que
    `comparacion_data`. Hasta esa fecha usaba `logic.build_drip_comparison_series`, que
    (a) bajaba de yfinance EN RUNTIME por cada ticker y modo —`fetch_market_data`, la
    última ruta de la UI que tocaba la red— y (b) modelaba el escudo ROC como tasa
    efectiva `tasa × (1 − ROC)` aplicada al cobro, o sea asumiendo que el dinero nunca
    sale del fondo. Hoy retiene la tasa COMPLETA al cobro y el reembolso llega con el
    1042-S, meses después. El modo `bruto` no se movió ni un decimal (ahí no hay nada
    que retener y los dos motores ya coincidían: NVDY 365.54 en ambos); `roc` y `plano`
    sí, y bastante — ver el PR de la migración.

    A diferencia de «Simulación», la tasa NO es el 30% fijo: sale del país declarado por
    el cliente (`ui.estado.perfil_fiscal()` → `tasa_pct`), y por eso viaja como
    `base_rate` hasta `_politica_fiscal`. Sin país declarado, quien llama sustituye por
    `NRA_DEFAULT_RATE` (30%) — el peor caso, nunca 0%.

    Devuelve `None` si el ancla (el YM de incepción más antigua) no está en el caché; para
    cualquier otro ticker, si falla simplemente no aparece en `idx`/`incep`/`col` — el
    componente omite su chip, no inventa una serie. `fuente`/`degradado`/`faltantes`
    declaran de dónde salió cada serie, igual que en `comparacion_data`: un caché vencido
    que se rellenó de la red se dice, no se calla.

    **Límite conocido del eje mensual (auditoría 2026-08-10).** Dentro del mes en que
    arranca el fondo base, el base y sus comparadores NO se anclan en el mismo
    instante: el base entra por su primer dato real (la excepción de primer-mes de
    `_mensualizar_desde`) y los comparadores, que ya existían, por el cierre de fin de
    ese mes.
    Son hasta ~3 semanas de desfase en un solo punto, el de normalización. Medido con
    base MSTY (incepción 22-feb-2024): el componente da SMH +173% donde el cálculo
    diario da +176%; MSTY +23% contra +24%. Es la contrapartida declarada de portar el
    eje mensual del demo (decisión 5 del traspaso) y afecta solo a la comparación
    visual, nunca a una cifra fiscal. Si algún día hace falta paridad exacta con el
    cálculo diario, la vía es interpolar el valor de cada comparador en la fecha real
    de incepción del base, no volver a serie diaria (multiplicaría el JSON por ~20).
    """
    if tasa_pct is None:
        raise ValueError("trg_real_data requiere una tasa: sin país declarado, quien "
                         "llama debe sustituir por NRA_DEFAULT_RATE, nunca por 0")
    historias: dict[str, pd.DataFrame] = {}
    fuente: dict[str, str] = {}
    asof_candidatos: list[str] = []
    for tk in TRG_UNIVERSO_REAL:
        try:
            hr = price_cache.load_history(tk)
        except Exception:
            continue
        if hr.history is None or hr.history.empty:
            continue
        historias[tk] = hr.history.sort_index()
        fuente[tk] = hr.source
        if hr.cache_asof:
            asof_candidatos.append(hr.cache_asof)

    ancla, ancla_start = _trg_ancla(historias)
    if ancla is None:
        return None

    origen = [int(ancla_start.year), int(ancla_start.month) - 1]
    roc19a = logic.load_roc_19a()
    roc_ici = logic.load_roc_ici()
    base_rate = tasa_pct / 100.0

    idx: dict = {modo: {} for modo in TRG_MODOS}
    incep: dict = {}
    grp: dict = {}
    last = 0

    for tk, history in historias.items():
        # La ventana arranca en el ancla: un comparador que ya existía antes no puede
        # aportar retorno de meses en que la lección todavía no había empezado.
        start = max(history.index.min(), ancla_start)
        incep[tk] = (int(start.year) - origen[0]) * 12 + (int(start.month) - 1 - origen[1])
        grp[tk] = "ym" if tk in TRG_YM else "growth"
        for modo in TRG_MODOS:
            pol = _politica_fiscal(tk, modo, roc19a, roc_ici, base_rate=base_rate)
            r = backtest.run_backtest(tk, start_date=start, initial_capital=_INDICE_CAPITAL,
                                      drip=True, nra_rate=pol.rate, history=history,
                                      roc_pct_by_year=pol.roc_pct_by_year)
            if r.daily.empty:
                continue
            valores = _mensualizar_desde(r.daily["total_value"], origen)
            idx[modo][tk] = valores
            if valores:
                last = max(last, max(int(m) for m in valores))

    # Q6: gemelo de Q5 para la vista Real. En modo «roc» el índice es `total_value`, que
    # incluye `roc_receivable` (backtest.py:443): dividir entre `tot[startM]` mete en el
    # denominador la cuenta por cobrar devengada ANTES del inicio elegido. Aquí `baseIncep`
    # es la incepción del fondo base Y NADA MÁS (no el máximo de la pantalla como en la
    # Simulación), así que solo afecta a un comparador MÁS VIEJO que el base — medido sobre
    # el universo real: 10 combinaciones, peor error 2.94 pp, y el signo CAMBIA según el
    # fondo. No se puede cerrar con una fórmula: con DRIP el reembolso compra acciones
    # cuando se cobra (backtest.py:414) y la dinámica del motor es homogénea de grado 1,
    # luego exigiría el receivable POR AÑO y su fecha de reembolso (spec Q6 §3, refutado
    # en Q5 §3 y §14). El arreglo es el mismo que Q5: la corrida limpia —el motor otra vez
    # desde startM con la cuenta por cobrar en cero— precalculada aquí y publicada como
    # `idxDesde[tk][str(t0)]`.
    #
    # Las dos trampas propias de este componente:
    #   - `start` vuelve a clampar al ancla (`history.loc[start:]`, el MISMO corte que el
    #     loop de arriba). Con el filtro de abajo es redundante —en un ticker pre-ancla
    #     (solo llega así con caché vencido: el caché corta todo en `CACHE_START`) la única
    #     clave que cambia es "0", y `t0 <= incep[tk]` la excluye siempre—, pero si ese
    #     filtro se afloja a `<`, sin el clamp la entrada "0" arrancaría a fin de mes y no
    #     el día del ancla. Lo vigila un espía en el test, no una cifra.
    #   - `_politica_fiscal` recibe `base_rate=base_rate`: a diferencia de
    #     `comparacion_data`, aquí la tasa sale del país del usuario y la corrida limpia
    #     debe correr bajo el MISMO régimen fiscal que el índice (mutante M6).
    #
    # Solo modo «roc»: en bruto y plano `roc_receivable` es 0 y la fórmula de siempre ya
    # es exacta — lo vigila `test_q6_bruto_y_plano_no_necesitan_idxdesde`. Solo los t0 que
    # el componente puede pedir: `startM = max(incep[base], incep[tk])`, así que
    # t0 ∈ set(incep.values()). Coste: ~22 corridas extra sobre el universo de hoy.
    idx_desde: dict = {}
    t0_candidatos = sorted(set(incep.values()))
    for tk, history in historias.items():
        start = max(history.index.min(), ancla_start)      # EL MISMO clamp que el loop de arriba
        pol = _politica_fiscal(tk, "roc", roc19a, roc_ici, base_rate=base_rate)
        fecha_de_mes = _fecha_por_mes(history.loc[start:]["Close"], origen)
        for t0 in t0_candidatos:
            # Las claves de `fecha_de_mes` son `str` (mismo juego que `_mensualizar_desde`);
            # comparar con el `int` dejaría `idx_desde` vacío y la vista caería EN SILENCIO
            # a la fórmula mala.
            if t0 <= incep[tk] or str(t0) not in fecha_de_mes:
                continue          # t0 == su propia incepción: la fórmula de hoy ya es exacta
            r = backtest.run_backtest(tk, start_date=fecha_de_mes[str(t0)],
                                      initial_capital=_INDICE_CAPITAL, drip=True,
                                      nra_rate=pol.rate, history=history,
                                      roc_pct_by_year=pol.roc_pct_by_year)
            idx_desde.setdefault(tk, {})[str(t0)] = _mensualizar_desde(
                r.daily["total_value"], origen)

    classify_map = logic.classify_tickers(list(resultados.keys()))
    poseidos = [t for t, m in classify_map.items()
                if m == "mode_a" and t in TRG_YM and _tiene_datos(resultados.get(t))]
    base_defecto = (max(poseidos, key=lambda t: (resultados.get(t) or {}).get("market_value") or 0)
                    if poseidos else ancla)

    return {
        "origen": origen,
        "last": last,
        "base_defecto": base_defecto,
        "tasa_pct": tasa_pct,
        "pais": pais,
        # La fecha que se muestra es la del CACHÉ que se usó, no la de hoy: el copy dice
        # «precios y dividendos de mercado hasta el X», y con el motor viejo —que bajaba
        # en vivo— hoy y el dato coincidían. Leyendo del caché ya no: anunciar la fecha de
        # hoy sobre datos del viernes es exactamente la clase de cifra sin procedencia que
        # el repo persigue. Mismo criterio que `comparacion_data`.
        "asof": max(asof_candidatos) if asof_candidatos else datetime.date.today().isoformat(),
        "incep": incep,
        "grp": grp,
        "col": {tk: TRG_COLORES[tk] for tk in historias if tk in TRG_COLORES},
        "fuente": fuente,
        "degradado": sorted(tk for tk, s in fuente.items() if s != "cache"),
        "faltantes": sorted(t for t in TRG_UNIVERSO_REAL if t not in historias),
        "idx": idx,
        "idxDesde": idx_desde,
    }


# Capital arbitrario para las corridas de `backtest.run_backtest` de las dos vistas de
# «Comparacion»: como ambas entregan RATIOS (cada serie se renormaliza en JS contra su
# propio valor de arranque), la escala no importa — 100 hace que el primer punto de cada
# serie caiga en el mismo numero que un indice base-100 clasico, util para depurar el JSON
# a ojo. Se llamaba `_CMP_CAPITAL` cuando solo lo usaba «Simulacion».
_INDICE_CAPITAL = 100.0

# Retencion NRA plana del modo "Peor caso" — literal del demo (`RATE = 0.30` que tenia
# `comparacion.html` antes de esta fase). Fijo, no depende del pais del usuario: a
# diferencia de "Comparacion Real" (`trg_real_data`, atada al portafolio cargado),
# "Simulacion" es un panel pedagogico independiente del CSV — no hay pais que leer.
_CMP_FLAT_RATE = 0.30


def _tasa_efectiva_neta(ticker: str, modo: str, roc19a: dict) -> float:
    """Tasa NRA **efectiva neta de reembolso** por modo fiscal: lo que el inversor acaba
    pagando una vez cerrado el ciclo fiscal. Es una cifra que la UI **reporta** — no la
    tasa que se aplica en ninguna simulación.

      - 'bruto': 0.0 — sin retención (residente EE. UU.).
      - 'plano': `_CMP_FLAT_RATE` sobre TODA la distribución — peor caso, sin escudo ROC.
      - 'roc':   `_CMP_FLAT_RATE * (1 - weighted_pct/100)` — el 30% retenido menos la
        porción que el aviso 19(a) reclasifica como retorno de capital y devuelve
        (`knowledge/roc_19a.yaml`). Fondos sin avisos 19(a) (ETFs de crecimiento, o un
        YieldMax que aún no publicó ninguno) no tienen nada que reclasificar: caen a la
        tasa plana.

    **Ya no gobierna ninguna corrida del motor** (migración 2026-08-21). Hasta esa fecha
    `comparacion_data` se la pasaba como `nra_rate` y era el último punto del repo donde el
    escudo ROC vivía DENTRO de la tasa. Meterlo ahí asume que el escudo aplica AL COBRO —que
    el dinero nunca sale del fondo y compone todo el tiempo—, y no es lo que ocurre: se
    retiene el 30% completo y el reembolso llega meses después, con el 1042-S. Quien simula
    es `_politica_fiscal`, que separa las dos cosas (tasa al cobro + %ROC por año). Los dos
    modelos no son equivalentes: medido sobre el universo de esta vista, la diferencia va de
    −18.7 pp (TSLY) a +28.0 pp (MSTY) en el retorno total Con DRIP. Ver el docstring de
    `backtest.run_backtest` y `specs/roc-nra-invariants.md` (Regla 2: base Y momento).

    Para 'bruto' y 'plano' es la cifra que se reporta. Para 'roc' **ya no** (2026-11-24): la
    nota al pie de la 3ª gráfica de «La matriz» («la tasa que acabas pagando») lee
    `_tasa_neta_simulada`, que sale de la corrida y por tanto del %ROC por año con el cierre
    anual por delante. Esta versión con el ponderado 19(a) queda como contraste en
    `test_comparacion_data.py`.

    `weighted_pct` es un PROMEDIO PONDERADO sobre una ventana rodante (~52 avisos más
    recientes, ver `logic.load_roc_19a`) — no la historia completa del fondo desde su
    incepción. Como tasa única para todo el horizonte es, por construcción, una
    EXTRAPOLACIÓN. `_roc_pct_by_year` no extrapola: usa el promedio de cada año y deja los
    años anteriores a la ventana sin escudo. Por eso esta tasa y la simulación pueden
    discrepar incluso ignorando el momento, y por eso `comparacion_data` publica la ventana
    en `roc19a` para que la UI declare el alcance en vez de presentarlo como medido.
    """
    if modo == "bruto":
        return 0.0
    if modo == "plano":
        return _CMP_FLAT_RATE
    info = roc19a.get(ticker)
    weighted = info.get("weighted_pct") if info else None
    if weighted is None:
        return _CMP_FLAT_RATE
    try:
        weighted = float(weighted)
    except (TypeError, ValueError):
        return _CMP_FLAT_RATE
    return max(0.0, min(1.0, _CMP_FLAT_RATE * (1.0 - weighted / 100.0)))


def _tasa_neta_simulada(corrida) -> float:
    """Lo que la simulación acaba reteniendo de cada dólar repartido, ya cerrado el ciclo:
    (retenido al cobro − reembolso cobrado − reembolso devengado por cobrar) / bruto.

    Sale de la MISMA corrida que dibuja la curva «ROC», así que hereda su %ROC por año
    (`logic.roc_pct_by_year`: el cierre anual ICI manda sobre el aviso 19(a), Regla 4b).
    `_tasa_efectiva_neta` aplicaba el ponderado 19(a) a todo el horizonte, y la frase «la
    tasa que acabas pagando» describía otra cuenta que la de la gráfica. Se lee de la
    corrida SIN reinversión: con las acciones constantes cada año pesa por lo que repartió.
    Sin distribuciones, la tasa al cobro."""
    bruto = corrida.gross_dividends_total
    if bruto <= 0:
        return float(corrida.nra_rate)
    neto = (corrida.nra_withheld_total - corrida.roc_refund_total
            - corrida.roc_receivable_final)
    return max(0.0, min(1.0, neto / bruto))


def _mensualizar_desde(serie, origen, decimales: int = 4) -> dict:
    """Remuestreo mensual (último cierre de cada mes) con la misma excepción de
    primer-mes que `trg_real_data`: el primer bin suele ser parcial (la incepción real
    casi nunca cae el día 1), y `.resample().last()` ahí devolvería el cierre de FIN de
    ese mes en vez del valor real de arranque — que es justo el punto que cada serie usa
    como su propio 100% (ver `_INDICE_CAPITAL`) o, en `metodo_serie_data`, como el dólar
    exacto que salió del bolsillo el día que se abrió la posición.

    Las claves son índices de mes relativos a `origen` (`[año, mes0]`), en texto, porque
    el destino es JSON y ahí toda clave es texto de todos modos.

    Estaba definida dentro de `comparacion_data` como closure sobre su `origen`. Subió a
    nivel de módulo cuando `metodo_serie_data` necesitó exactamente el mismo remuestreo:
    dos copias de la excepción de primer-mes es justo el tipo de duplicado que después
    diverge en una sola de las dos y nadie lo nota.
    """
    serie = serie.sort_index()
    mensual = serie.resample("ME").last().dropna()
    if len(mensual):
        mensual.iloc[0] = serie.iloc[0]
    out = {}
    for fecha, valor in mensual.items():
        m = (int(fecha.year) - origen[0]) * 12 + (int(fecha.month) - 1 - origen[1])
        out[str(m)] = round(float(valor), decimales)
    return out


def _fecha_por_mes(serie, origen) -> dict:
    """Fecha REAL de trading (no el label de calendario de `.resample("ME")`, que puede caer
    en fin de semana) del último día de cada mes, indexada por el mismo índice de mes que
    `_mensualizar_desde`. El mes de la incepción apunta al primer día, con la misma
    excepción de primer-bin que `_mensualizar_desde`.

    Por construcción recorre el MISMO `mensual.index` que `_mensualizar_desde`, así que los
    dos dicts tienen exactamente las mismas claves (`str`, porque el destino es JSON) — lo
    vigila `test_q5_fecha_por_mes_y_mensualizar_comparten_claves`.

    Estaba inline dentro de `test_q4_rebase_reproduce_el_motor_en_los_tres_modos`. Subió a
    nivel de módulo cuando Q5 necesitó arrancar la corrida limpia en esa misma fecha exacta:
    dos copias de la excepción de primer-bin es justo el duplicado que después diverge en una
    sola de las dos y nadie lo nota (mismo motivo por el que subió `_mensualizar_desde`).
    """
    serie = serie.sort_index()
    mensual = serie.resample("ME").last().dropna()
    validos = serie.dropna()
    out = {}
    for i, etiqueta in enumerate(mensual.index):
        m = (int(etiqueta.year) - origen[0]) * 12 + (int(etiqueta.month) - 1 - origen[1])
        if i == 0:
            out[str(m)] = serie.index.min()
            continue
        del_mes = validos.index[(validos.index.year == etiqueta.year)
                                & (validos.index.month == etiqueta.month)]
        out[str(m)] = del_mes.max()
    return out


def _serie_cosecha(r_sin, tri_destino: pd.Series) -> pd.Series | None:
    """Tercera línea de «Sin DRIP»: en vez de dejar el efectivo cobrado quieto, lo pone a
    comprar `CMP_COSECHA_DESTINO` (DRIP dentro del destino) el mismo día ex-dividendo en que
    se cobra. Algebraicamente idéntico a simular la compra acción por acción, pero se arma
    reutilizando el TRI del destino que `comparacion_data` ya calculó una vez por modo — cero
    corridas nuevas de `run_backtest`.

    `r_sin` es la corrida `drip=False` del fondo base (misma corrida que ya alimenta
    `idxSin`/`precioSin` — Regla 2b: TODAS las columnas salen del mismo mundo). `tri_destino`
    es `run_backtest(CMP_COSECHA_DESTINO, drip=True, ...).daily["total_value"]`, el índice
    total-return del destino en dólares.

    La suma tiene tres piezas:
      - `portfolio_value` de `r_sin` — las acciones del fondo base nunca cambian de número
        sin DRIP. NO se suma `cash_accum`: ese efectivo ya se convirtió en destino, sumarlo
        sería contarlo dos veces.
      - `unidades * tri` — el destino comprado con cada distribución (incluye el reembolso
        ROC cuando se cobra: `cash_ev` suma `roc_refund`), valorado hoy.
      - `roc_receivable` — lo que el 1042-S todavía no ha pagado, igual que en `idxSin`: es
        un activo real, no una promesa.

    Devuelve `None` si `tri_destino` no cubre la ventana completa de `r_sin` (destino sin
    precio en algún día de la vida del fondo base) — nunca se interpola ni se dibuja a
    medias.
    """
    tri = tri_destino.reindex(r_sin.daily.index).ffill()
    if tri.isna().any() or (tri <= 0).any():
        return None
    cash_ev = r_sin.daily["net_dividend"] + r_sin.daily["roc_refund"]
    unidades = (cash_ev / tri).cumsum()
    return r_sin.daily["portfolio_value"] + unidades * tri + r_sin.daily["roc_receivable"]


def _cosecha_usd(r_sin, serie_cosecha: pd.Series) -> dict:
    """Los dos importes de la nota «El efectivo puesto a trabajar», por cada
    `_INDICE_CAPITAL` invertido al arrancar `r_sin`: lo cobrado y dejado quieto, y lo que
    vale hoy eso mismo puesto en el destino. Salen de la MISMA corrida que la línea."""
    cash = float(r_sin.daily["cash_accum"].iloc[-1])
    destino = float(serie_cosecha.iloc[-1] - r_sin.daily["portfolio_value"].iloc[-1]
                    - r_sin.daily["roc_receivable"].iloc[-1])
    return {"cash": round(cash, 2), "destino": round(destino, 2)}


def comparacion_data() -> dict | None:
    """JSON para `ui/componentes/comparacion.html` (Total Return Graph · Simulación).

    Mismo patrón de índice mensual (`origen`/`last`/`idx[modo][tk][m]`) que
    `trg_real_data`, pero con dos diferencias deliberadas (Fase 3.3a del plan de
    remediación — reemplaza las cifras inventadas `F`/`shapeOf`/`targetEnd` que tenía
    `comparacion.html`):

      1. **No depende del portafolio del usuario.** `comparacion.html` es el panel
         pedagógico "y si hubiera invertido en..." — vive fuera del wizard, sin CSV
         cargado (a diferencia de "Comparación · Real", que sí necesita `resultados`).
      2. **La fuente es `price_cache.load_history` + `backtest.run_backtest`**, no
         `logic.build_drip_comparison_series` (retirada el 2026-08-21; en su momento era el
         otro camino posible). Ese motor ya reconcilió al 0.013% contra
         el extracto real de IB (Fase 3.1, `test_backtest.py`) y lee del caché en disco
         (Fase 3.2, `test_price_cache.py`) — cero llamadas a yfinance en este código;
         el único punto que puede tocar red es el fallback YA declarado dentro de
         `price_cache.load_history` (cache ausente/vencido), y ese fallback se
         propaga aquí vía `fuente`/`degradado`, nunca en silencio.

    **Política fiscal: la del objeto único** (`_politica_fiscal`, migración 2026-08-21).
    Los 3 modos de `TRG_MODOS` no son tres tasas: son tres políticas. «bruto» no retiene;
    «plano» retiene el 30% y no devuelve nada; «roc» retiene el 30% COMPLETO al cobro y la
    porción que el aviso 19(a) reclasifica vuelve en efectivo meses después, con el 1042-S
    (`roc_pct_by_year` + `refund_month` de `run_backtest`). Hasta esta migración el modo
    «roc» se simulaba con la tasa efectiva `0.30 × (1 − ROC)` —el escudo dentro de la
    tasa—, que asume que el dinero nunca sale del fondo: la misma app decía «Con NRA · ROC
    19a» en dos secciones con dos modelos distintos. La diferencia no es cosmética: de
    −18.7 pp (TSLY) a +28.0 pp (MSTY) en el retorno total Con DRIP.

    Consecuencia en el JSON: en modo «roc», `idx`/`idxSin` incluyen la cuenta por cobrar al
    fisco (`roc_receivable`, un activo real) además del valor de mercado y el efectivo.
    `precioSin` no — es solo precio, y por eso el área que el componente pinta como
    «efectivo» en modo «roc» contiene también el reembolso pendiente. El copy lo declara.

    Además del índice "Con DRIP" (`idx`, para los 12 tickers de `TRG_UNIVERSO`), calcula
    "Sin DRIP" (`idxSin`/`precioSin`, para TODO el universo — cualquier ticker puede ser
    fondo base, y el toggle "Cómo se reinvirtió" solo aplica al fondo base) separando
    el retorno de precio puro del efectivo acumulado sin componer — la misma separación
    que `seriesSin` dibuja en JS, ahora con datos reales en vez de una rampa lineal
    fabricada sobre un `shapeOf` senoidal.

    Devuelve `None` solo si NINGÚN ticker del universo pudo cargar historia (ni caché ni
    yfinance en vivo) — la vista entera se degrada con un aviso explícito en vez de
    dibujar un gráfico vacío o a medias.

    **Tercera línea de "Sin DRIP": cosecha hacia `CMP_COSECHA_DESTINO`** (SCHB). En vez de
    dejar el efectivo cobrado quieto (lo que ya dibuja `idxSin`), esta serie lo pone a
    comprar el destino el mismo día que se cobra, con DRIP dentro del destino (`idxCosecha`,
    `_serie_cosecha`). Reutiliza el TRI del destino —una corrida `run_backtest` por modo,
    no una por ticker— y NO es un motor nuevo: es la misma corrida `drip=False` que ya
    alimenta `idxSin` (Regla 2b: todas las columnas del mismo mundo), con el efectivo
    convertido en unidades de destino en vez de acumulado sin invertir. Se omite (la clave
    ni aparece) para el propio `CMP_COSECHA_DESTINO`, para tickers sin dividendo
    (`sin_dividendos`), y si el destino no cubre la ventana completa del ticker.

    Cuando la ventana del componente arranca después de la incepción del fondo, esa serie
    no vale rebasada: lleva dentro el destino comprado antes. `idxCosechaDesde[modo][tk][t0]`
    y `cosechaUSDDesde` son la misma cosecha sobre una corrida limpia desde `t0`, en los
    tres modos y para los mismos `t0` que `idxDesde`.
    """
    historias: dict[str, price_cache.HistoryResult] = {}
    for tk in TRG_UNIVERSO:
        try:
            hr = price_cache.load_history(tk)
        except Exception:
            continue
        if hr.history is None or hr.history.empty:
            continue
        historias[tk] = hr

    if not historias:
        return None

    ancla, ancla_start = None, None
    for tk in TRG_YM:
        if tk not in historias:
            continue
        start = historias[tk].history.sort_index().index.min()
        if ancla_start is None or start < ancla_start:
            ancla, ancla_start = tk, start
    if ancla is None:
        return None

    origen = [int(ancla_start.year), int(ancla_start.month) - 1]
    roc19a = logic.load_roc_19a()
    roc_ici = logic.load_roc_ici()

    def _mensualizar(serie) -> dict:
        return _mensualizar_desde(serie, origen)

    # Movido antes del loop principal (antes vivía después): la tercera línea de "Sin DRIP"
    # (cosecha hacia CMP_COSECHA_DESTINO) necesita saber qué tickers no tienen dividendo
    # ANTES de decidir si les calcula la serie, no después.
    sin_dividendos = sorted(
        tk for tk, hr in historias.items()
        if float(hr.history.get("Dividends", pd.Series(dtype=float)).fillna(0).sum()) == 0.0)
    sin_dividendos_set = set(sin_dividendos)

    idx: dict = {modo: {} for modo in TRG_MODOS}
    idx_sin: dict = {modo: {} for modo in TRG_MODOS}
    idx_cosecha: dict = {modo: {} for modo in TRG_MODOS}
    cosecha_usd: dict = {modo: {} for modo in TRG_MODOS}
    precio_sin: dict = {}
    incep: dict = {}
    grp: dict = {}
    last = 0

    def _actualizar_last(valores: dict) -> None:
        nonlocal last
        if valores:
            last = max(last, max(int(k) for k in valores))

    # TRI del destino de cosecha, una corrida por modo (no una por ticker x modo): el
    # divisor de "cuántas unidades de destino compró cada distribución" es el mismo para
    # todos los fondos base en el mismo modo fiscal. Si el destino no cargó historia (caché
    # ausente), `tri_por_modo` queda vacío y la tercera línea simplemente no se calcula para
    # nadie — se degrada, no se dibuja a medias.
    tri_por_modo: dict[str, pd.Series] = {}
    _destino_hr = historias.get(CMP_COSECHA_DESTINO)
    if _destino_hr is not None:
        _destino_history = _destino_hr.history.sort_index()
        _destino_start = _destino_history.index.min()
        for modo in TRG_MODOS:
            _pol_destino = _politica_fiscal(CMP_COSECHA_DESTINO, modo, roc19a, roc_ici)
            _r_destino = backtest.run_backtest(
                CMP_COSECHA_DESTINO, start_date=_destino_start, initial_capital=_INDICE_CAPITAL,
                drip=True, nra_rate=_pol_destino.rate, history=_destino_history,
                roc_pct_by_year=_pol_destino.roc_pct_by_year)
            tri_por_modo[modo] = _r_destino.daily["total_value"]

    for tk, hr in historias.items():
        history = hr.history.sort_index()
        start = history.index.min()
        incep[tk] = (int(start.year) - origen[0]) * 12 + (int(start.month) - 1 - origen[1])
        grp[tk] = "ym" if tk in TRG_YM else ("sub" if tk in TRG_SUB else "growth")

        for modo in TRG_MODOS:
            pol = _politica_fiscal(tk, modo, roc19a, roc_ici)
            r_con = backtest.run_backtest(tk, start_date=start, initial_capital=_INDICE_CAPITAL,
                                          drip=True, nra_rate=pol.rate, history=history,
                                          roc_pct_by_year=pol.roc_pct_by_year)
            valores_con = _mensualizar(r_con.daily["total_value"])
            idx[modo][tk] = valores_con
            _actualizar_last(valores_con)

            # Sin DRIP para TODO el universo: desde que cualquier ticker puede ser
            # fondo base, el toggle «Reinversión» tiene que tener datos para los 12.
            r_sin = backtest.run_backtest(tk, start_date=start, initial_capital=_INDICE_CAPITAL,
                                          drip=False, nra_rate=pol.rate, history=history,
                                          roc_pct_by_year=pol.roc_pct_by_year)
            valores_sin = _mensualizar(r_sin.daily["total_value"])
            idx_sin[modo][tk] = valores_sin
            _actualizar_last(valores_sin)
            if tk not in precio_sin:
                # El componente de precio NO depende de la politica fiscal: sin DRIP las
                # acciones nunca cambian de numero, asi que `portfolio_value` es el mismo
                # en los tres modos (la retencion y el reembolso del 1042-S solo mueven
                # `cash_accum`/`roc_receivable`, nunca el precio de mercado ni las
                # acciones). Basta una corrida por ticker, no una por modo.
                precio_sin[tk] = _mensualizar(r_sin.daily["portfolio_value"])

            # Tercera línea de "Sin DRIP": cosechar el efectivo hacia CMP_COSECHA_DESTINO.
            # No aplica al propio destino (sería la misma línea) ni a un ticker sin
            # dividendo (nada que rotar) ni cuando el destino no tiene TRI para este modo.
            if (tk != CMP_COSECHA_DESTINO and tk not in sin_dividendos_set
                    and modo in tri_por_modo):
                serie_cosecha = _serie_cosecha(r_sin, tri_por_modo[modo])
                if serie_cosecha is not None:
                    valores_cosecha = _mensualizar(serie_cosecha)
                    idx_cosecha[modo][tk] = valores_cosecha
                    _actualizar_last(valores_cosecha)
                    cosecha_usd[modo][tk] = _cosecha_usd(r_sin, serie_cosecha)

    # Q5: «Con DRIP» en modo roc no se puede rebasar con una fórmula. `total_value` incluye
    # `roc_receivable` (backtest.py:443), y con DRIP ese reembolso COMPRA ACCIONES cuando se
    # cobra (backtest.py:414), así que la cuenta de quien compra nuevo en t0 diverge de la
    # vieja durante todo el tramo posterior — no solo en t0. Probado en la spec Q5 §14: la
    # dinámica del motor es homogénea de grado 1 en `(shares, receivable_by_year)`, luego
    # `tot_viejo = tot_limpio + tot_receivable_pre_t0` por superposición, y ese segundo término
    # exige el receivable POR AÑO y su fecha de reembolso. Ninguna fórmula de dos ni de tres
    # términos lo cierra: la única forma exacta es correr el motor otra vez desde t0 con la
    # cuenta limpia.
    #
    # Solo modo «roc»: en bruto y plano `roc_receivable` es 0, `tot[t0] == precio[t0]` y la
    # fórmula de siempre ya es exacta (medido: 0.00 pp en las cuatro combinaciones). El guard
    # `test_q5_bruto_y_plano_no_necesitan_idxdesde` vigila que eso siga siendo cierto.
    #
    # Solo los t0 que el componente puede pedir: `ventanaComun()` devuelve el máximo
    # `incep` de los tickers en pantalla, así que t0 ∈ set(incep.values()) — 5 valores, no 46.
    #
    # Limitación preexistente que esto NO arregla: el índice es mensual, así que cuando t0 es
    # el mes de incepción de OTRO ticker, ese ticker arranca en su día de incepción y los
    # demás en el cierre de mes. Es aproximación de la rejilla mensual, no de Q5.
    idx_desde: dict = {}
    t0_candidatos = sorted(set(incep.values()))
    for tk, hr in historias.items():
        history = hr.history.sort_index()
        pol = _politica_fiscal(tk, "roc", roc19a, roc_ici)
        fecha_de_mes = _fecha_por_mes(history["Close"], origen)
        for t0 in t0_candidatos:
            # Las claves de `fecha_de_mes` son `str` (mismo juego que `_mensualizar_desde`);
            # comparar con el `int` dejaría `idx_desde` vacío y la vista caería en silencio.
            if t0 <= incep[tk] or str(t0) not in fecha_de_mes:
                continue          # t0 == su propia incepción: la fórmula de hoy ya es exacta
            r = backtest.run_backtest(tk, start_date=fecha_de_mes[str(t0)],
                                      initial_capital=_INDICE_CAPITAL, drip=True,
                                      nra_rate=pol.rate, history=history,
                                      roc_pct_by_year=pol.roc_pct_by_year)
            idx_desde.setdefault(tk, {})[str(t0)] = _mensualizar_desde(
                r.daily["total_value"], origen)

    # La línea de cosecha tampoco se rebasa con una fórmula, y en ningún modo. Restar
    # `cosecha[t0]` deja dentro las unidades de destino compradas ANTES de t0: lo que esas
    # unidades suben o bajan después se le apunta a quien compra en t0, que nunca las tuvo
    # (y en «roc», también el reembolso de retenciones anteriores, que compra destino al
    # cobrarse). Como en Q5, lo exacto es correr el motor desde t0 con la cuenta limpia y
    # cosechar esa corrida; aquí en los tres modos, porque el arrastre es de unidades, no
    # solo de la cuenta por cobrar. Mismos t0 que `idx_desde` y misma fecha real de arranque.
    idx_cosecha_desde: dict = {modo: {} for modo in TRG_MODOS}
    cosecha_usd_desde: dict = {modo: {} for modo in TRG_MODOS}
    for tk, hr in historias.items():
        modos_tk = [modo for modo in TRG_MODOS if tk in idx_cosecha[modo]]
        if not modos_tk:
            continue
        history = hr.history.sort_index()
        fecha_de_mes = _fecha_por_mes(history["Close"], origen)
        for t0 in t0_candidatos:
            if t0 <= incep[tk] or str(t0) not in fecha_de_mes:
                continue          # desde su propia incepción la serie de siempre ya es exacta
            for modo in modos_tk:
                pol = _politica_fiscal(tk, modo, roc19a, roc_ici)
                r = backtest.run_backtest(tk, start_date=fecha_de_mes[str(t0)],
                                          initial_capital=_INDICE_CAPITAL, drip=False,
                                          nra_rate=pol.rate, history=history,
                                          roc_pct_by_year=pol.roc_pct_by_year)
                serie = _serie_cosecha(r, tri_por_modo[modo])
                if serie is None:
                    continue
                idx_cosecha_desde[modo].setdefault(tk, {})[str(t0)] = _mensualizar_desde(
                    serie, origen)
                cosecha_usd_desde[modo].setdefault(tk, {})[str(t0)] = _cosecha_usd(r, serie)

    fuente = {tk: hr.source for tk, hr in historias.items()}
    degradado = sorted(tk for tk, s in fuente.items() if s != "cache")
    faltantes = sorted(t for t in TRG_UNIVERSO if t not in historias)

    # Procedencia por ticker y año: qué cifra salió del cierre fiscal y cuál de la
    # estimación 19(a). La UI la necesita para no seguir diciendo «avisos 19(a)» sobre un
    # número que hoy sale del 1099 del fondo.
    roc_fuente = {tk: {str(a): f for a, f in
                       _roc_pct_by_year(tk, roc19a, roc_ici, con_fuente=True)[1].items()}
                  for tk in historias}
    roc_fuente = {tk: v for tk, v in roc_fuente.items() if v}

    roc_ventana: dict = {}
    for tk in TRG_YM:
        info = roc19a.get(tk)
        if not info:
            continue
        fechas = [str(r["date"]) for r in (info.get("per_distribution") or []) if r.get("date")]
        if not fechas:
            continue
        roc_ventana[tk] = {
            "min": min(fechas), "max": max(fechas),
            "weighted_pct": info.get("weighted_pct"), "asof": info.get("asof"),
        }

    asof_candidatos = [hr.cache_asof for hr in historias.values() if hr.cache_asof]
    asof = max(asof_candidatos) if asof_candidatos else datetime.date.today().isoformat()

    return {
        "origen": origen,
        "last": last,
        "base_defecto": "NVDY" if "NVDY" in historias else ancla,
        "tasa_pct": round(_CMP_FLAT_RATE * 100.0),
        "asof": asof,
        "incep": incep,
        "grp": grp,
        "col": {tk: TRG_COLORES[tk] for tk in historias if tk in TRG_COLORES},
        "idx": idx,
        "idxDesde": idx_desde,
        "idxSin": idx_sin,
        "precioSin": precio_sin,
        "fuente": fuente,
        "degradado": degradado,
        "faltantes": faltantes,
        "roc19a": roc_ventana,
        "rocFuente": roc_fuente,
        "par": TRG_PARES,
        "sin_dividendos": sin_dividendos,
        "idxCosecha": idx_cosecha,
        "cosechaUSD": cosecha_usd,
        "idxCosechaDesde": idx_cosecha_desde,
        "cosechaUSDDesde": cosecha_usd_desde,
        "cosechaDestino": CMP_COSECHA_DESTINO,
    }


# Caso de estudio de «Método tradicional · La matriz» (Fase 3.3b) — el portafolio de la
# clase de Greco. Decisión de producto de Daniel: la LECCIÓN queda fija (mismos 5
# tickers, misma fecha de apertura, mismo aporte inicial — la cifra que literalmente
# salió del bolsillo de Greco, con centavos); lo que deja de estar hardcodeado es todo
# lo que un mercado real puede recalcular por su cuenta — dividendos cobrados, valor de
# mercado, último pago. `dr` (RENDI) también queda literal a propósito: el propio
# modal (`modal-tmrend`) explica que es "copiada a mano el día que se armó, y nunca se
# refrescó" — es un dato histórico sobre lo que decía la hoja ese día, no una medición
# en vivo, así que no hay nada que derivar.
MET_CASO = (
    {"t": "CONY", "ini": "9/6/2023", "start": "2023-09-06", "dr": 74.05, "inv": 9004.87},
    {"t": "NVDY", "ini": "6/23/2023", "start": "2023-06-23", "dr": 47.18, "inv": 7670.26},
    {"t": "MSTY", "ini": "7/2/2024", "start": "2024-07-02", "dr": 77.28, "inv": 13599.57},
    {"t": "TSLY", "ini": "5/5/2023", "start": "2023-05-05", "dr": 44.84, "inv": 10020.32},
    {"t": "NFLY", "ini": "12/8/2023", "start": "2023-12-08", "dr": 69.73, "inv": 7991.20},
)


def _payback_contraejemplo(ratios: list[dict]) -> str | None:
    """Elige el ticker que ilustra «cobró y perdió» en el panel Payback ≠ ganancia: el
    de mayor payback bruto (`pb`) entre los que tienen retorno real negativo (`ret`).

    Antes estaba cableado a mano a CONY, literal desde la hoja fechada 5/1/2026. Con
    datos vivos CONY dejó de perder (traspaso 2026-08-17: retorno pasó de -8.6% a
    +18.4%), así que el contraejemplo tiene que salir del dato en cada corrida, no
    quedarse fijo al ticker que lo ilustraba el día que se armó la hoja.

    Devuelve `None` si en la corrida actual ningún ticker perdió capital — el panel no
    puede inventar un contraejemplo que no existe esa semana (Duda 2 del traspaso).
    """
    negativos = [r for r in ratios if r["ret"] < 0]
    if not negativos:
        return None
    return max(negativos, key=lambda r: r["pb"])["t"]


def _tmtot_ejemplo(ratios: list[dict]) -> str | None:
    """Elige el ticker que ilustra la paradoja de `modal-tmtot`: ganó dinero de verdad y
    a la vez arrastra pérdida de capital contra su Total inv. — el de mayor `ret` entre
    los que tienen `perdidaCapital > 0`.

    Estaba cableado a NVDY con dos cifras literales (+244.1% y $11,673.52) copiadas el
    día que se armó la hoja; medidas hoy dan +282.9% y $12,281.41. Peor que desfasadas:
    convivían en el mismo modal con el párrafo de arriba, que sí se alimenta en vivo de
    `TOT` — dos cifras de momentos distintos a dos párrafos de distancia.

    `None` si en esta corrida ningún ticker tiene las dos preguntas apuntando en
    direcciones opuestas. El modal lo declara en vez de inventar un protagonista, mismo
    patrón que `_payback_contraejemplo`.
    """
    candidatos = [r for r in ratios if r["perdidaCapital"] > 0]
    if not candidatos:
        return None
    return max(candidatos, key=lambda r: r["ret"])["t"]


def metodo_data() -> dict | None:
    """JSON para `ui/componentes/metodo.html` (Método tradicional · La matriz, Fase
    3.3b). Reemplaza los `var MATRIZ`/`var ROC_19A` congelados que tenía el componente
    (copiados a mano de la hoja fechada 5/1/2026, ya desfasados del yaml vivo) por
    cifras derivadas de `price_cache.load_history` + `backtest.run_backtest` — el mismo
    motor reconciliado al 0.013% contra el extracto real de IB (Fase 3.1) que ya usa
    `comparacion_data`.

    Por fila de `MET_CASO` (ticker/fecha de apertura/aporte — el caso de estudio fijo,
    ver docstring de `MET_CASO`), con capital inicial = `inv` y DRIP bruto (`nra_rate=0`,
    igual que Greco: reside en EE. UU. y no sufre retención NRA):

      - `div`: total de distribuciones brutas cobradas hasta hoy (`gross_dividends_total`
        de la corrida CON DRIP — el dinero que de verdad entró, incluidas las
        distribuciones que generaron las acciones que el propio DRIP fue comprando).
      - `val`: valor de mercado de la posición hoy (`final_total_value` de la misma
        corrida) — las acciones originales más las que compró el DRIP.
      - `ult`: el último pago individual (`gross_dividend` del evento ex-dividendo más
        reciente), no un promedio.
      - `tot`: `inv + div` — la suma que hace la hoja de la clase y que esta sección
        entera existe para desmentir como "lo que ganaste" (double-counting: esos
        dividendos ya viven dentro de `val`).
      - `max`: techo teórico sin reinversión — acciones originales, ni una más,
        valoradas al precio de hoy (`portfolio_value` final de una segunda corrida SIN
        DRIP). Alimenta las matrices "Con DRIP"/"Sin DRIP" del componente (columna
        «Inversión Hoy»).
      - `divSin`: las distribuciones del contrafáctico — `gross_dividends_total` de la
        corrida SIN DRIP. **Es la única que puede aparecer en la fila «Sin DRIP»**: ahí
        las acciones extra nunca se compraron y por tanto nunca pagaron. Mezclar `div`
        (mundo con DRIP) con `max` (mundo sin DRIP) en la misma fila infló el total
        2.25x e invirtió el veredicto DRIP-vs-efectivo en NVDY y TSLY (auditoría
        2026-08-21). Regla: **una fila contrafáctica saca TODAS sus columnas de la misma
        corrida.**
      - `sinTotReal`: `final_total_value` de esa misma corrida sin DRIP — el total del
        contrafáctico según el motor. Existe para reconciliar contra la suma de columnas
        que hace el JS, que es una fuente independiente.

    `ROC_19A` sale de `logic.load_roc_19a()` (yaml vivo, refrescado semanalmente) en vez
    de la copia congelada — ya no hay drift entre lo que muestra el componente y
    `knowledge/roc_19a.yaml`.

    Devuelve `None` si algún ticker del caso de estudio no cargó historia (ni caché ni
    yfinance en vivo): con solo 5 filas fijas, una faltante deja la lección incompleta —
    a diferencia de `comparacion_data` (8 tickers, degrada individualmente), aquí no hay
    "universo parcial" que tenga sentido mostrar.

    Fase 3.3c (traspaso 2026-08-17) agrega los Bloques 3-5 del componente (Escalera,
    Payback, Tasa), que hasta ahora citaban la hoja congelada fechada 5/1/2026 aparte de
    `matriz`/`tot` — la desincronización entre ambos es justo lo que este traspaso cierra:

      - `escalera`: la anualización EXACTA (XIRR) de los aportes de `MET_CASO` contra
        `tot.val`, más la ventana media ponderada por capital que alimenta el ÷N ingenuo
        que el panel denuncia. `metodologia.html` § 9 «Anualizar bien» LEE estas claves;
        no calcula una segunda vez ni en otra convención.
      - `ratios`: payback bruto y retorno real por fila, derivados de `matriz` (nunca
        de un neto reusado — Regla 2 del contrato). Sin `pbn`: era un neto sintético al
        30% plano sin consumidor en `metodo.html` (podado 2026-08-25 — el homónimo con
        consumidor vive en `metodo_real_data()`, que sí lo etiqueta con cuidado fiscal).
      - `tasaNra`: 0.30, única fuente de la retención NRA simulada (cota superior, no el
        perfil fiscal de nadie — Decisión 4 del traspaso).
      - `tmtotEjemplo`: el ticker que ilustra la paradoja de `modal-tmtot` (ganó y a la
        vez perdió capital contra su Total inv.), o `None` si esta semana ninguno la
        ilustra. Ver `_tmtot_ejemplo`.
    """
    filas = []
    fuente: dict[str, str] = {}
    asof_candidatos = []
    flujos_efectivo: list[tuple] = []
    # Escenarios fiscales SIMULADOS por el motor, uno por modo (Frente B, 2026-08-21).
    # Sustituyen a la reescala post-hoc que hacía el JS: `baseVal(bruto) = bruto*(1-tasa)`
    # aplicado una sola vez sobre el total de hoy. Esa aproximación no cobraba el interés
    # compuesto que el impuesto se lleva por el camino, y en el modo «roc» llegaba a dar
    # un total MAYOR que el escenario sin retención alguna.
    roc19a_yaml = logic.load_roc_19a()
    roc_ici = logic.load_roc_ici()
    escenarios: dict[str, dict] = {m: {} for m in TRG_MODOS}

    for caso in MET_CASO:
        tk = caso["t"]
        try:
            hr = price_cache.load_history(tk)
        except Exception:
            return None
        if hr.history is None or hr.history.empty:
            return None

        r_con = backtest.run_backtest(tk, start_date=caso["start"], initial_capital=caso["inv"],
                                      drip=True, nra_rate=0.0, history=hr.history)
        r_sin = backtest.run_backtest(tk, start_date=caso["start"], initial_capital=caso["inv"],
                                      drip=False, nra_rate=0.0, history=hr.history)
        if r_con.daily.empty or r_sin.daily.empty:
            return None

        div = r_con.gross_dividends_total
        val = r_con.final_total_value
        pagos = r_con.daily[r_con.daily["gross_dividend"] > 0]
        ult = float(pagos["gross_dividend"].iloc[-1]) if len(pagos) else 0.0
        max_sin_drip = float(r_sin.daily["portfolio_value"].iloc[-1])
        # `div` es del mundo CON DRIP y la fila «Sin DRIP» NO puede usarlo: ahí las
        # acciones extra nunca se compraron, así que nunca pagaron esas distribuciones.
        # Medido: $165,780 (con DRIP) contra $67,307 (sin) — 2.46x. El nombre lleva el
        # mundo encima a propósito; el docstring ya declaraba el de `div` y aun así se
        # consumió en la fila equivocada.
        div_sin = r_sin.gross_dividends_total
        # Ancla de reconciliación: el total del contrafáctico según el propio motor, no
        # una suma de columnas rehecha en JS. Con `nra_rate=0` cierra la identidad
        # `portfolio_value + cash_accum`, y `cash_accum == gross_dividends_total`.
        sin_tot_real = r_sin.final_total_value

        # Flujos del contrafáctico «si los dividendos fueran efectivo», para su XIRR. Se
        # toman de `r_sin` (sin DRIP) porque ahí cada distribución SÍ salió del
        # instrumento y entró al bolsillo en su fecha — que es exactamente lo que la
        # fila describe. Fecha a fecha, sin promediar: el momento en que llegó cada peso
        # es la mitad de la respuesta, y un total anual lo borraría.
        pagos_sin = r_sin.daily[r_sin.daily["gross_dividend"] > 0]
        flujos_efectivo.append((caso["start"], -caso["inv"]))
        flujos_efectivo.extend(
            (fecha, float(monto)) for fecha, monto in pagos_sin["gross_dividend"].items()
        )

        filas.append({
            "t": tk, "ini": caso["ini"], "dr": caso["dr"], "inv": caso["inv"],
            "div": round(div, 2), "tot": round(caso["inv"] + div, 2),
            "val": round(val, 2), "ult": round(ult, 2), "max": round(max_sin_drip, 2),
            "divSin": round(div_sin, 2), "sinTotReal": round(sin_tot_real, 2),
        })
        fuente[tk] = hr.source
        if hr.cache_asof:
            asof_candidatos.append(hr.cache_asof)

        # Los 3 escenarios, simulados evento a evento con la MISMA política que usa la 3ª
        # gráfica (`_politica_fiscal`). «bruto» reutiliza las corridas de arriba en vez de
        # repetirlas: es literalmente el mismo caso (`nra_rate=0`, sin reembolso).
        for modo in TRG_MODOS:
            pol = _politica_fiscal(tk, modo, roc19a_yaml, roc_ici)
            if modo == "bruto":
                rc, rs = r_con, r_sin
            else:
                rc = backtest.run_backtest(tk, start_date=caso["start"],
                                           initial_capital=caso["inv"], drip=True,
                                           nra_rate=pol.rate, history=hr.history,
                                           roc_pct_by_year=pol.roc_pct_by_year)
                rs = backtest.run_backtest(tk, start_date=caso["start"],
                                           initial_capital=caso["inv"], drip=False,
                                           nra_rate=pol.rate, history=hr.history,
                                           roc_pct_by_year=pol.roc_pct_by_year)
            pv_con = float(rc.daily["portfolio_value"].iloc[-1])
            pv_sin = float(rs.daily["portfolio_value"].iloc[-1])
            escenarios[modo][tk] = {
                # «Inversión Hoy»: las acciones originales, ni una más, al precio de hoy.
                # Idéntica en los 3 modos —sin reinversión las acciones no se mueven— y
                # por eso es el ancla de la Regla 1: el impuesto no toca el capital.
                "max": round(pv_sin, 2),
                # Con DRIP: lo que volvió al fondo (distribuciones netas + reembolsos ya
                # cobrados, que también compraron acciones) y lo que vale hoy.
                "drip": round(rc.net_dividends_total + rc.roc_refund_total, 2),
                "dripHoy": round(pv_con - pv_sin, 2),
                # «Devuelto» con DRIP es SOLO lo aún por cobrar: lo ya reembolsado compró
                # acciones y vive dentro de «DRIP Hoy». Sumar ambos sería doble conteo.
                "devueltoCon": round(rc.roc_receivable_final, 2),
                "conTot": round(rc.final_total_value, 2),
                # Sin DRIP: el efectivo no compró nada, así que el reembolso cobrado sigue
                # siendo efectivo y se suma junto a lo pendiente.
                "divSin": round(rs.net_dividends_total, 2),
                "devueltoSin": round(rs.roc_refund_total + rs.roc_receivable_final, 2),
                "sinTot": round(rs.final_total_value, 2),
                # Impuesto NETO que acaba pagando el escenario, en el mundo con DRIP:
                # retenido menos lo que el ROC devuelve (cobrado o por cobrar). Única
                # fuente del contraste «ROC paga X en vez de Y» del copy — antes el JS lo
                # recalculaba con su propia aritmética post-hoc.
                "impuestoCon": round(rc.nra_withheld_total - rc.roc_refund_total
                                     - rc.roc_receivable_final, 2),
            }

    tot = {
        "inv": round(sum(f["inv"] for f in filas), 2),
        "div": round(sum(f["div"] for f in filas), 2),
        "val": round(sum(f["val"] for f in filas), 2),
        "ult": round(sum(f["ult"] for f in filas), 2),
        "divSin": round(sum(f["divSin"] for f in filas), 2),
        "sinTotReal": round(sum(f["sinTotReal"] for f in filas), 2),
    }
    tot["tot"] = round(tot["inv"] + tot["div"], 2)
    tot["totHoja"] = round(tot["tot"])

    # Panel 5 → renombrado a "quien retiene": única fuente de verdad de la retención
    # NRA simulada (Decisión 3 del traspaso 2026-08-17). El valor no cambia (0.30, la
    # cota superior de siempre) — solo deja de estar escrito una segunda vez en el JS.
    tasa_nra = 0.30

    # ---- Bloque 3 · la escalera del rendimiento ----
    # Anualización EXACTA por XIRR (decisión de Daniel, 2026-08-17: «prefiero que sea
    # exacto»). No hay N que elegir: `logic.xirr` resuelve la tasa que descuenta cada
    # aporte desde su propia fecha. El N=3 que vivía aquí no era medido sino redondeado a
    # mano, y sobre este mismo caso se desviaba 1.39 pp del exacto (+16.93%/año contra
    # +18.32%) — suficiente para mover el múltiplo con el que se contrasta el anuncio.
    #
    # Pero el N no desaparece de la pantalla, porque la lección del panel es justamente
    # «÷N no es anualizar»: para que el error sea concreto hace falta un N visible. El que
    # se muestra —y el que alimenta el ÷N ingenuo— es la ventana media ponderada por
    # capital aportado, medida, no inventada.
    asof = max(asof_candidatos) if asof_candidatos else datetime.date.today().isoformat()
    asof_ts = pd.Timestamp(asof)
    max_tot = round(sum(f["max"] for f in filas), 2)
    real_pct = (tot["val"] - tot["inv"]) / tot["inv"] * 100.0
    real_d = tot["val"] - tot["inv"]

    ventana_por_caso = [
        (caso["inv"], (asof_ts - pd.Timestamp(caso["start"])).days / 365.25)
        for caso in MET_CASO
    ]
    peso_total = sum(inv for inv, _ in ventana_por_caso)
    # Se redondea ANTES de dividir, no después: la ventana es un número que el panel
    # imprime («÷ 2.77 años») y el ÷N que muestra al lado tiene que ser esa división
    # exacta. Redondear al final dejaría en pantalla una cuenta que no cierra si el
    # lector la rehace a mano — el mismo tipo de descuadre que este panel denuncia.
    ventana_pond = round(sum(inv * anios for inv, anios in ventana_por_caso) / peso_total, 2)

    # El XIRR del portafolio con DRIP: cada aporte sale en su fecha, y el valor de mercado
    # de hoy entra como único flujo positivo. Los dividendos NO son flujo aquí — se
    # reinvirtieron, nunca tocaron el bolsillo, y su efecto ya vive dentro de `tot["val"]`.
    xirr_dec = logic.xirr(
        [(caso["start"], -caso["inv"]) for caso in MET_CASO] + [(asof, tot["val"])]
    )
    xirr_pct = None if xirr_dec is None else xirr_dec * 100.0

    naive_pct = real_pct / ventana_pond

    # El contrafáctico del efectivo se mide con SUS propias distribuciones (`divSin`),
    # no con las del mundo que reinvirtió. Usar `tot["div"]` aquí daba +267.2% donde el
    # real es +63.2% — y dejaba este total ($177,290) peleado con el que suman los flujos
    # del `efectivo_xirr` de tres líneas abajo ($78,817), que siempre salió de `r_sin`.
    efectivo_d = max_tot + tot["divSin"] - tot["inv"]
    efectivo_pct = efectivo_d / tot["inv"] * 100.0
    # El contrafáctico sí tiene flujos intermedios: cada distribución entró al bolsillo el
    # día que se pagó (`flujos_efectivo`, recolectado arriba de `r_sin`), y el valor final
    # es el de la posición que nunca reinvirtió.
    efectivo_xirr_dec = logic.xirr(flujos_efectivo + [(asof, max_tot)])
    efectivo_xirr_pct = None if efectivo_xirr_dec is None else efectivo_xirr_dec * 100.0

    anuncio_total, anuncio_anual = 1499.0, 499.0

    escalera = {
        "anuncioTotal": anuncio_total, "anuncioAnual": anuncio_anual,
        "realPct": round(real_pct, 2), "realD": round(real_d, 2),
        "xirrPct": round(xirr_pct, 2) if xirr_pct is not None else None,
        "ventanaPondAnos": ventana_pond,
        "naivePct": round(naive_pct, 2),
        "efectivoPct": round(efectivo_pct, 2), "efectivoD": round(efectivo_d, 2),
        "efectivoXirrPct": round(efectivo_xirr_pct, 2) if efectivo_xirr_pct is not None else None,
        "maxTot": max_tot,
        "multTot": round(anuncio_total / real_pct, 1) if real_pct > 0 else None,
        "multAnual": round(anuncio_anual / xirr_pct, 1) if xirr_pct and xirr_pct > 0 else None,
    }

    # ---- Bloque 4 · payback ≠ ganancia ----
    # `pbn` es cota superior sintética al 30% plano (Decisión 4): NO se conecta al
    # perfil fiscal del usuario, es la simulación de un NRA sobre la cartera de un
    # residente de EE. UU. Deriva de los BRUTOS de cada fila, nunca de un neto reusado
    # (Regla 2 del contrato: no mezclar bases).
    ratios = []
    for f in filas:
        pb = f["div"] / f["inv"]
        ret = (f["val"] - f["inv"]) / f["inv"] * 100.0
        ratios.append({
            "t": f["t"],
            "pb": round(pb, 4),
            "ret": round(ret, 2),
            "retD": round(f["val"] - f["inv"], 2),
            # Versión por fila del agregado que ya usa `modal-tmtot` arriba
            # (`mTmtotPerdida`): Total inv. − Valor mer. La base es **Total inv.**
            # (aportado + dividendos reinvertidos ≈ base de costo ajustada), NUNCA el
            # aportado a secas — mezclar las dos bases en la misma frase es la Regla 2
            # del contrato, y es lo que hace que esta cifra signifique algo fiscal.
            # Positiva = pérdida de capital no realizada; negativa = está por encima.
            "perdidaCapital": round((f["inv"] + f["div"]) - f["val"], 2),
        })

    tmtot_ejemplo = _tmtot_ejemplo(ratios)

    roc19a_raw = logic.load_roc_19a()
    roc19a = {}
    roc19a_asof = []
    for caso in MET_CASO:
        tk = caso["t"]
        info = roc19a_raw.get(tk)
        weighted = info.get("weighted_pct") if info else None
        try:
            roc19a[tk] = max(0.0, min(1.0, float(weighted) / 100.0)) if weighted is not None else 0.0
        except (TypeError, ValueError):
            roc19a[tk] = 0.0
        if info and info.get("asof"):
            roc19a_asof.append(str(info["asof"]))

    degradado = sorted(tk for tk, s in fuente.items() if s != "cache")

    # Totales de cartera por escenario: la suma de las 5 filas YA redondeadas, nunca un
    # agregado aparte (hallazgo L1 del traspaso 2026-08-03 — si no, la columna no cuadra
    # cuando el lector la suma a mano).
    escenarios_tot = {
        modo: {
            k: round(sum(v[k] for v in filas_modo.values()), 2)
            for k in ("max", "drip", "dripHoy", "devueltoCon", "conTot",
                      "divSin", "devueltoSin", "sinTot", "impuestoCon")
        }
        for modo, filas_modo in escenarios.items()
    }

    return {
        "matriz": filas,
        "tot": tot,
        "escenarios": escenarios,
        "escenariosTot": escenarios_tot,
        "roc19a": roc19a,
        "roc19aAsof": max(roc19a_asof) if roc19a_asof else None,
        "asof": asof,
        "fuente": fuente,
        "degradado": degradado,
        "tasaNra": tasa_nra,
        "escalera": escalera,
        "ratios": ratios,
        "tmtotEjemplo": tmtot_ejemplo,
    }


# Combinaciones de la gráfica de escenarios: los 3 modos fiscales de `TRG_MODOS` cruzados
# con reinvertir o no. Seis series, no seis fórmulas — ver `metodo_serie_data`.
MET_SERIE_DRIP = ("con", "sin")


def _roc_pct_by_year(ticker: str, roc19a: dict, roc_ici: dict, con_fuente: bool = False):
    """%ROC (0-100) por año calendario para el reembolso 1042-S de `backtest.run_backtest`.

    Delegación pura a `logic.roc_pct_by_year`, el objeto único del eje «%ROC por año fiscal»
    (cierre fiscal ICI por delante de la estimación 19(a), año por año). Vivía aquí, y por
    eso la precedencia del cierre solo llegaba a las simulaciones: el objeto fiscal de la
    cartera real (`logic.estimate_roc_refund_by_year`) no podía importarla desde la capa de
    UI y calculaba su propio promedio sin ICI (auditoría R1, 2026-09-18). La regla, sus
    casos borde y su porqué están documentados allí.
    """
    return logic.roc_pct_by_year(ticker, roc19a, roc_ici, con_fuente=con_fuente)


class _PoliticaFiscal(typing.NamedTuple):
    """Cómo se grava un escenario. `rate` es la retención AL COBRO; `roc_pct_by_year` es
    el escudo que vuelve DESPUÉS, vía 1042-S. Los dos juntos definen base Y momento
    (Regla 2 del contrato) — por eso viajan como una sola cosa y no como dos parámetros
    sueltos que alguien pueda combinar mal."""
    rate: float
    roc_pct_by_year: dict


def _politica_fiscal(ticker: str, modo: str, roc19a: dict, roc_ici: dict,
                     base_rate: float = _CMP_FLAT_RATE) -> _PoliticaFiscal:
    """Política fiscal de un escenario simulado, por modo. **Fuente única de los 3
    escenarios en las CUATRO vistas que los dibujan**: las tablas de «La matriz»
    (`metodo_data`), su 3ª gráfica (`metodo_serie_data`), «Comparación · Simulación»
    (`comparacion_data`) y «Comparación · Real» (`trg_real_data`). Una sola política, un
    solo modelo — Regla 3 del contrato (objeto fiscal único) aplicada al escudo ROC.

    `base_rate` es la retención al cobro antes del escudo. Por defecto el 30% de los
    paneles pedagógicos; «Comparación · Real» pasa la del país declarado por el cliente
    (`ui.estado.perfil_fiscal()`), que con tratado puede ser 10%. El ROC no depende de la
    tasa —es una propiedad de la distribución, no del inversor—, así que solo entra
    `rate`: por eso el parámetro se agregó aquí y no en `_roc_pct_by_year`.

    Se llamaba `_met_politica` mientras solo servía a «La matriz»; el prefijo se cayó al
    migrar «Comparación · Simulación», y «Comparación · Real» entró el mismo día
    (2026-08-21). Con eso ya no queda en el repo ninguna vista que meta el escudo DENTRO
    de la tasa (`_tasa_efectiva_neta`, hoy solo cifra reportada).
    Meter el escudo en la tasa asume que aplica al cobro —el dinero nunca sale del fondo—;
    aquí «roc» retiene el 30% completo al cobro y devuelve el ROC más tarde, que es lo que
    de verdad ocurre. No son equivalentes: +6.3% en la cartera del caso de estudio con DRIP
    y con el signo cambiando por fondo (MSTY +28.9%, NFLY −1.8%); en el universo de
    «Comparación», de −18.7 pp (TSLY) a +28.0 pp (MSTY). Ver `backtest.run_backtest`.

    **Alcance: completo.** Las cuatro vistas que dibujan escenarios fiscales pasan por
    aquí. El otro motor —`logic.build_drip_comparison_series` /
    `build_roc_aware_withholding` / `build_total_return_series`, que metía el escudo dentro
    de la tasa— se quedó sin consumidor vivo el 2026-08-21 y se borró el mismo día. El guard
    que impide reintroducirlo sigue puesto (`test_un_solo_motor_fiscal.py`).
    """
    if modo == "bruto":
        return _PoliticaFiscal(0.0, {})
    if modo == "plano":
        return _PoliticaFiscal(base_rate, {})
    return _PoliticaFiscal(base_rate, _roc_pct_by_year(ticker, roc19a, roc_ici))


def metodo_serie_data() -> dict | None:
    """JSON para la tercera matriz de «Método tradicional · La matriz»: las 6 curvas de
    la cartera del caso de estudio en el tiempo (eje X = mes, eje Y = dólares).

    Seis = los 3 escenarios fiscales de `TRG_MODOS` («Sin NRA» / «Con NRA · ROC» /
    «Con NRA · 30%») cruzados con reinvertir las distribuciones o cobrarlas en efectivo.
    Cada curva es la SUMA de las 5 posiciones de `MET_CASO` valoradas al cierre de cada
    mes; cada posición sale de `backtest.run_backtest(..., history=...)` sobre el caché
    de precio — ninguna llamada a yfinance en runtime, mismo motor reconciliado al 0.013%
    contra el extracto real de IB que ya alimentan `metodo_data` y `comparacion_data`.

    **Decisión metodológica.** Los 3 escenarios se SIMULAN evento a evento con
    `_politica_fiscal` —el objeto fiscal único, compartido con las tablas y con
    «Comparación · Simulación»— y el motor la aplica al cobrar cada distribución. Con DRIP
    eso significa que un escenario retenido reinvierte MENOS dinero, compra MENOS acciones
    y por lo tanto COMPONE distinto: el efecto fiscal es multiplicativo en el tiempo, no un
    descuento al final.

    Las tablas de la Matriz 2 leen esa MISMA simulación desde el PR #59. Hasta entonces
    reescalaban en JS el total bruto por `(1 - tasaNra)` una sola vez, al final (`baseVal`),
    y la misma pantalla llegó a mostrar $177,289 y $78,816 para la misma cifra. Hoy las seis
    celdas cuadran con las seis curvas, y hay un test cruzado que lo exige
    (`test_contrafactico_sin_drip.py::TestReconciliacionVistas`) — no una nota al pie que
    declare la divergencia.

    **Base y momento de cada serie** (Regla 2, otra vez): «Sin NRA» es BRUTA (nadie
    retiene); «Con NRA · ROC» y «Con NRA · 30%» son NETAS con el 30% completo tomado
    AL COBRO de cada distribución. En «ROC» la porción que el cierre fiscal (o, mientras
    el año sigue abierto, el aviso 19(a)) reclasifica
    vuelve DESPUÉS, en efectivo, cuando llega el 1042-S (`roc_pct_by_year` +
    `refund_month` en `run_backtest`): se devenga como cuenta por cobrar en el momento del
    cobro y se paga en marzo del año siguiente. Por eso las curvas «ROC» no son las de
    «30%» desplazadas por un factor — el dinero estuvo fuera del mercado meses, y en un
    fondo que cae, estar fuera a veces protege.

    **Capital aportado** (Regla 1): `capital` es UNA sola serie, idéntica en los 6
    escenarios — la retención mueve el bucket impuesto, jamás lo que salió del bolsillo.
    Es escalonada, no plana, porque las 5 posiciones del caso de estudio se abrieron en
    fechas distintas (14 meses entre la primera y la última): cada escalón es un aporte
    nuevo entrando, no rendimiento. Sin esa referencia, el salto de $13,599 del día que
    entra MSTY se leería como una ganancia.

    Devuelve `None` con el mismo criterio que `metodo_data`: si alguno de los 5 tickers
    no cargó historia, la lección queda coja y no hay «cartera parcial» que dibujar.
    """
    historias: dict[str, pd.DataFrame] = {}
    fuente: dict[str, str] = {}
    asof_candidatos: list[str] = []
    for caso in MET_CASO:
        tk = caso["t"]
        try:
            hr = price_cache.load_history(tk)
        except Exception:
            return None
        if hr.history is None or hr.history.empty:
            return None
        historias[tk] = hr.history.sort_index()
        fuente[tk] = hr.source
        if hr.cache_asof:
            asof_candidatos.append(hr.cache_asof)

    # El origen del eje X es la apertura MÁS TEMPRANA del caso de estudio, no la más
    # tardía: a diferencia de `comparacion_data` —que renormaliza cada serie contra su
    # propia incepción y necesita una ventana común para que los porcentajes sean
    # comparables— aquí el eje son dólares de UNA cartera, y recortar el arranque
    # borraría 14 meses de historia que sí ocurrieron.
    inicios = {c["t"]: pd.Timestamp(c["start"]) for c in MET_CASO}
    primero = min(inicios.values())
    origen = [int(primero.year), int(primero.month) - 1]

    def _mes_de(ts) -> int:
        return (int(ts.year) - origen[0]) * 12 + (int(ts.month) - 1 - origen[1])

    incep = {tk: _mes_de(ts) for tk, ts in inicios.items()}
    roc19a = logic.load_roc_19a()
    roc_ici = logic.load_roc_ici()

    # Una corrida por (ticker, modo, drip) = 5 x 3 x 2 = 30. Se guardan por ticker y
    # después se suman: sumar carteras exige alinear en el MISMO mes, y cada ticker
    # arranca en el suyo.
    porticker: dict = {modo: {d: {} for d in MET_SERIE_DRIP} for modo in TRG_MODOS}
    tasa_efectiva: dict = {modo: {} for modo in TRG_MODOS}
    last = 0
    for caso in MET_CASO:
        tk, history = caso["t"], historias[caso["t"]]
        for modo in TRG_MODOS:
            pol = _politica_fiscal(tk, modo, roc19a, roc_ici)
            # La tasa que se REPORTA es la neta de reembolso —lo que el inversor acaba
            # pagando— aunque el motor retenga el 30% y devuelva después. En «roc» se lee
            # de la corrida sin reinversión, más abajo: es la que usa el cierre anual.
            tasa_efectiva[modo][tk] = round(_tasa_efectiva_neta(tk, modo, roc19a) * 100.0, 2)
            for drip in MET_SERIE_DRIP:
                r = backtest.run_backtest(tk, start_date=caso["start"],
                                          initial_capital=caso["inv"], drip=(drip == "con"),
                                          nra_rate=pol.rate, history=history,
                                          roc_pct_by_year=pol.roc_pct_by_year)
                if r.daily.empty:
                    return None
                if modo == "roc" and drip == "sin":
                    tasa_efectiva[modo][tk] = round(_tasa_neta_simulada(r) * 100.0, 2)
                # `total_value` = valor de mercado de las acciones + efectivo acumulado.
                # Es la única columna que se puede sumar entre escenarios sin doble
                # conteo: con DRIP el dividendo reinvertido YA vive dentro de las
                # acciones, y sin DRIP vive en el efectivo — nunca en las dos a la vez.
                valores = _mensualizar_desde(r.daily["total_value"], origen, decimales=2)
                porticker[modo][drip][tk] = valores
                if valores:
                    last = max(last, max(int(m) for m in valores))

    def _cartera(por_tk: dict) -> dict:
        """Suma las 5 posiciones mes a mes. Antes de su apertura una posición aporta 0
        (todavía no existe); después, si a un mes le falta cierre, arrastra el último
        conocido en vez de desaparecer y hundir el total de la cartera un mes."""
        out, previo = {}, {tk: None for tk in por_tk}
        for m in range(0, last + 1):
            total, vivos = 0.0, 0
            for tk, valores in por_tk.items():
                if m < incep[tk]:
                    continue
                v = valores.get(str(m))
                if v is None:
                    v = previo[tk]
                if v is None:
                    continue
                previo[tk] = v
                total += v
                vivos += 1
            if vivos:
                out[str(m)] = round(total, 2)
        return out

    serie = {modo: {d: _cartera(porticker[modo][d]) for d in MET_SERIE_DRIP}
             for modo in TRG_MODOS}

    # Regla 1 del contrato fiscal: el capital aportado es invariante. UNA serie para los
    # 6 escenarios, sin `modo` ni `drip` de por medio — si algún día aparece un `capital`
    # por escenario, es un bug por definición.
    capital = {}
    for m in range(0, last + 1):
        acum = sum(c["inv"] for c in MET_CASO if incep[c["t"]] <= m)
        if acum:
            capital[str(m)] = round(acum, 2)

    asof = max(asof_candidatos) if asof_candidatos else datetime.date.today().isoformat()
    return {
        "origen": origen,
        "last": last,
        "incep": incep,
        "serie": serie,
        "capital": capital,
        "invTotal": round(sum(c["inv"] for c in MET_CASO), 2),
        "tasaPlanaPct": round(_CMP_FLAT_RATE * 100.0),
        "tasaEfectivaPct": tasa_efectiva,
        "asof": asof,
        "fuente": fuente,
        "degradado": sorted(tk for tk, s in fuente.items() if s != "cache"),
    }


def _xirr_cartera(resultados: dict, tickers: list) -> float | None:
    """Retorno anual EXACTO de las posiciones incluidas, como una sola cartera.

    Decisión de Daniel (2026-08-17): «prefiero que sea exacto». No hay un N que elegir —
    `logic.xirr` resuelve la tasa que descuenta los flujos reales en sus fechas reales.
    Sobre el caso de estudio, elegir N movía la respuesta 1.39 pp (N=3 daba +16.93%/año
    contra el exacto +18.32%), y con un CSV real —compras repartidas en decenas de
    fechas— la arbitrariedad solo crece.

    Los flujos salen de `stats["cash_flows_dated"]`, que `analyze_portfolio` construye
    fila por fila. **No se reclasifican aquí**: separar aporte propio de compra por DRIP
    mirando `Action` es imposible sin decidir por bróker (IB rotula las dos `Buy`,
    Schwab usa `Reinvest Shares`), y decidir por bróker es lo que ya duplicó una
    retención antes. Se suma el valor de mercado de hoy como flujo final positivo, igual
    que hace `analyze_portfolio` para `irr_anual`.

    `None` si ninguna posición aporta flujos utilizables — la escalera se dibuja sin el
    peldaño anualizado antes que con un número inventado.
    """
    flujos = []
    hoy = pd.Timestamp(datetime.date.today())
    for tk in tickers:
        stats = (resultados or {}).get(tk) or {}
        flujos.extend(stats.get("cash_flows_dated") or [])
        valor = _f(stats.get("market_value"))
        # `if valor:` no basta: NaN es truthy. Colar un NaN aquí sería peor que omitirlo
        # —`logic.xirr` lo descarta al limpiar, y el resultado sería la TIR de los aportes
        # SIN valor final, o sea un −99% que parece medido.
        if math.isfinite(valor) and valor:
            flujos.append((hoy, valor))
    tasa = logic.xirr(flujos)
    return None if tasa is None else tasa * 100.0


def metodo_real_data(resultados: dict, df, tasa_pct, pais: str | None = None) -> dict | None:
    """JSON para `ui/componentes/metodo_real.html` («Matriz 2» · las cuatro lecciones de
    «La matriz» aplicadas al portafolio REAL del CSV cargado — traspaso 2026-08-17).

    No calcula nada fiscal ni de mercado por su cuenta (Regla 3, `specs/
    roc-nra-invariants.md`): cada fila reusa por IDENTIDAD `cashflow_data`/
    `verificar_identidades`, exactamente lo que ya usan Cash flow y Hoja Excel para el
    ticker de la ruta — aquí solo se itera sobre TODOS los tickers del portafolio.

    **La trampa del traspaso.** En «La matriz» el DRIP fue TOTAL, así que
    `Valor mer. − Inversión` ya es el retorno real. Aquí el DRIP es PARCIAL — parte de
    las distribuciones se cobró en efectivo y nunca volvió a comprar acciones —, así que
    la única fórmula válida es `Retorno total real = Valor de mercado + efectivo cobrado
    − Capital aportado`. `cashflow_data` ya la implementa así en su campo `RESULTADO`
    (`CAPITAL_ACTUAL − POCKET`, con `CAPITAL_ACTUAL = VALOR_HOY + CASH`, y `CASH` derivado
    de `NETO − DRIP` — nunca de `dividends_collected_cash` crudo, que no está en la misma
    base en los dos brokers, logic.py:1490-1500). Reusarlo aquí es lo que impide que el
    atajo de «La matriz» se cuele.

    `tasa_pct`/`pais` llegan de `ui.estado.tasa_y_pais()` — `tasa_pct ==
    logic.RATE_UNDECLARED` cuando el cliente no declaró residencia (Decisión 4 del
    traspaso: «sin declarar» no es 0%, no se estima devolución ni se muestra payback
    neto). `tax_summaries` se re-deriva con esa tasa vía `logic.build_tax_summaries` —
    mismo patrón que `ui.vistas._tax_summary`, sin recalcular el concepto.

    Un ticker se EXCLUYE de la matriz (no se calla en silencio: va a `excluidos`) si
    `verificar_identidades` no reconcilia — las mismas cifras que Cash flow/Hoja Excel ya
    rechazan mostrar por ticker individual, aquí no pueden colarse solo porque la vista
    agrega varios a la vez.

    Devuelve `None` si ningún ticker del portafolio tiene datos analizables
    (`_tiene_datos`) — sin al menos una fila la sección no tiene qué mostrar.
    """
    tax_summaries = logic.build_tax_summaries(resultados, base_rate_pct=tasa_pct, country=pais)
    pais_declarado = tasa_pct != logic.RATE_UNDECLARED
    instrumentos = logic.load_instruments()

    filas, ratios, excluidos = [], [], []
    con_ficha, sin_ficha = [], []
    ym_medido: dict[str, dict] = {}
    tot_inv = tot_div = tot_val = tot_retD = tot_impuesto = tot_neto_decl = 0.0
    tot_comprado = tot_ventas = 0.0

    for tk, stats in sorted((resultados or {}).items()):
        if not _tiene_datos(stats):
            continue
        tax = tax_summaries.get(tk) or {}
        try:
            cf = cashflow_data(stats, tk, tax_summary=tax)
        except DatosIncompletos:
            continue
        fallos = verificar_identidades(cf, stats)
        if fallos:
            excluidos.append({"t": tk, "motivo": fallos[0]})
            continue

        pocket, bruto, valor_hoy = cf["POCKET"], cf["BRUTO"], cf["VALOR_HOY"]
        comprado, ventas = cf["COMPRADO"], cf["VENTAS"]
        ret_d = cf["RESULTADO"]

        # Una cifra no finita NO puede llegar a un total. Si el precio de hoy no se pudo
        # obtener (yfinance degradado devuelve filas con `Close` = NaN, visto el
        # 2026-08-18), `market_value` sale NaN y contamina por aritmética TODOS los
        # agregados: NaN + x = NaN, y como toda comparación con NaN es falsa, la posición
        # tampoco aparecería como perdedora ni ganadora — se volvería invisible sin que
        # nadie lo note. Se excluye declarándolo, que es la misma regla que aplica
        # `verificar_identidades`: antes de mostrar algo que miente, no mostrarlo.
        if not all(math.isfinite(_f(v)) for v in (pocket, bruto, valor_hoy, ret_d)):
            excluidos.append({
                "t": tk,
                "motivo": "sin precio de mercado utilizable hoy — no se puede valorar la posición",
            })
            continue

        primera = None
        if df is not None and "Ticker" in df.columns:
            serie = df.loc[df["Ticker"] == tk, "Date"]
            primera = serie.min() if len(serie) else None
        inicio = "" if primera is None or primera != primera else primera.strftime("%Y-%m-%d")

        filas.append({
            "t": tk, "ini": inicio,
            "inv": pocket, "div": bruto, "tot": round(pocket + bruto, 2), "val": valor_hoy,
            "comprado": comprado, "ventas": ventas,
            "convencion": stats.get("dividend_base_convention"),
        })
        tot_inv += pocket; tot_div += bruto; tot_val += valor_hoy; tot_retD += ret_d
        tot_comprado += comprado; tot_ventas += ventas
        tot_impuesto += cf["IMPUESTO"]

        # Los ratios se miden sobre todo lo comprado. Lo que queda puesto (`inv`) se encoge
        # con cada venta: dividir por ello inflaba el payback y el retorno de quien vendió.
        pb = (bruto / comprado) if comprado > 0 else 0.0
        ret_pct = (ret_d / comprado * 100.0) if comprado > 0 else 0.0
        fila_ratio = {"t": tk, "pb": round(pb, 4), "ret": round(ret_pct, 2), "retD": round(ret_d, 2)}
        if pais_declarado and comprado > 0:
            # `net_estimated` = lo que en definitiva se queda el fisco tras la
            # reclasificación ROC, YA calculado a la tasa del perfil del usuario
            # (`logic.build_tax_summary`, Regla 4: usa el ROC% como palanca fiscal, no
            # como medida de daño al NAV) — nunca el 30% plano de «La matriz».
            neto_decl = bruto - _f(tax.get("net_estimated"), cf["IMPUESTO"])
            fila_ratio["pbn"] = round(neto_decl / comprado, 4)
            tot_neto_decl += neto_decl
        ratios.append(fila_ratio)

        info = instrumentos.get(str(tk).upper())
        (con_ficha if info else sin_ficha).append(tk)
        # `price_cagr_recent` (ventana reciente) sobre `price_cagr` (histórico completo)
        # cuando ambos existen — mismo criterio que `salud_nav_data`. `None` explícito
        # (no 0) cuando `analyze_portfolio` no pudo calcular ninguno de los dos.
        cagr_recent = stats.get("price_cagr_recent")
        precio_cagr = cagr_recent if cagr_recent is not None else stats.get("price_cagr")
        ym_medido[tk] = {
            "yieldRealizadoPct": round(pb * 100.0, 2),
            "precioCagrPct": round(precio_cagr, 2) if precio_cagr is not None else None,
            "conFicha": bool(info),
        }

    if not filas:
        return None

    tot = {"inv": round(tot_inv, 2), "div": round(tot_div, 2),
           "tot": round(tot_inv + tot_div, 2), "val": round(tot_val, 2),
           "comprado": round(tot_comprado, 2), "ventas": round(tot_ventas, 2)}
    ret_tot_pct = (tot_retD / tot_comprado * 100.0) if tot_comprado > 0 else 0.0
    ratios_tot = {"pb": round(tot_div / tot_comprado, 4) if tot_comprado > 0 else 0.0,
                  "ret": round(ret_tot_pct, 2), "retD": round(tot_retD, 2)}
    if pais_declarado and tot_comprado > 0:
        ratios_tot["pbn"] = round(tot_neto_decl / tot_comprado, 4)

    payback_contraejemplo = _payback_contraejemplo(ratios)

    xirr_pct = _xirr_cartera(resultados, [f["t"] for f in filas])
    escalera = None
    if tot_comprado > 0:
        hoja_pct = tot_div / tot_comprado * 100.0
        escalera = {
            "hojaPct": round(hoja_pct, 2),
            "realPct": round(ret_tot_pct, 2), "realD": round(tot_retD, 2),
            # El número correcto, sin plazo inventado. `None` cuando no se pudo
            # resolver: la vista omite el peldaño anualizado en vez de rellenarlo.
            "xirrPct": round(xirr_pct, 2) if xirr_pct is not None else None,
            # Peldaño 3 de la lección («si los dividendos fueran efectivo» — el
            # contrafáctico sin reinvertir) necesita el valor de mercado de SOLO las
            # acciones compradas con capital propio, valoradas hoy. En «La matriz» sale
            # de una segunda corrida de `backtest.run_backtest(drip=False)` porque el
            # caso de estudio es una compra única en una fecha única; el CSV real tiene
            # compras fraccionadas en N fechas por ticker y ni `analyze_portfolio` ni
            # `cashflow_data` guardan «valor hoy de las acciones NO-DRIP» por separado —
            # aislarlo exigiría un motor de simulación nuevo por posición, que el
            # traspaso prohíbe explícitamente («Ni un cálculo nuevo»). Se deja declarado
            # como no disponible en vez de inventarlo o aproximarlo — ver «Traspaso de
            # vuelta».
            "efectivoDisponible": False,
        }

    nra = {
        "divBruto": round(tot_div, 2),
        "retenidoReal": round(tot_impuesto, 2),
        "paisDeclarado": pais_declarado,
        "pais": pais,
        "tasaPct": tasa_pct if pais_declarado else None,
        "netoDeclarado": round(tot_neto_decl, 2) if pais_declarado else None,
    }

    return {
        "matriz": filas,
        "tot": tot,
        "ratios": ratios,
        "ratiosTot": ratios_tot,
        "paybackContraejemplo": payback_contraejemplo,
        "escalera": escalera,
        "nra": nra,
        "ymMedido": ym_medido,
        "conFicha": con_ficha,
        "sinFicha": sin_ficha,
        "excluidos": excluidos,
        "paisDeclarado": pais_declarado,
        "asof": datetime.date.today().isoformat(),
    }


# ── Portafolios v3 (vista «Portafolios», componente `ui/componentes/portafolios.html`) ──
#
# Toda cifra y toda regla se calculan aquí (Python); el componente solo dibuja. Los
# agregados por grupo salen de `ui.heredadas._agregados` — el mismo objeto fiscal que ya
# resuelve la convención bruto/neto por fila (`dividends_net_total`) — y no de
# `dividends_collected_cash`, que mezclaría bases (Regla 2 del contrato).

def _veredicto_portafolio(precio: float, dividendos: float, retorno: float,
                          invertido: float, costo: float | None = None) -> str | None:
    """La frase de una línea de cada tarjeta de grupo. `None` = sin frase (el componente
    deja el párrafo vacío). Ramas, en orden:

    - `invertido <= 0`: sin base sobre la que hablar.
    - `precio >= 0` y `retorno == 0`: nada que explicar (y evitaría dividir por cero).
    - `precio >= 0`: qué parte del resultado explica el precio (≥70% = «el precio manda»).
    - `precio < 0`: si los dividendos cubren la caída, y con cuánto margen
      (`retorno / invertido < 0.10` = «con poco margen»).

    `costo` es lo que costaron TODAS las acciones (`mv − precio`: el bolsillo más lo
    reinvertido por DRIP). La caída se mide contra eso y no contra `invertido`: desde que
    `precio` incluye las acciones del DRIP, dividir por el bolsillo daba caídas de más del
    100% («El precio cayó 108%»).
    """
    if invertido <= 0:
        return None
    if precio >= 0 and retorno == 0:
        return None
    if precio >= 0:
        share = round(precio / retorno * 100)
        if share >= 70:
            return (f"El {share}% del resultado viene del precio. "
                    "Los dividendos son un extra.")
        return f"El precio aporta el {share}% del resultado; los dividendos, el resto."
    base = costo if costo and costo > 0 else invertido
    caida = round(-precio / base * 100)
    if dividendos >= -precio:
        margen = ", con poco margen" if retorno / invertido < 0.10 else ""
        return f"El precio cayó {caida}%. Los dividendos cubren esa caída{margen}."
    return f"El precio cayó {caida}% y los dividendos no alcanzan a cubrirlo."


def total_cuenta_data(resultados: dict) -> dict | None:
    """A1 — la cuenta entera en tres cifras: lo que pusiste, lo que tienes hoy y la
    diferencia. `None` si no hay ningún fondo con datos (la línea no se dibuja).

    **Base y momento** (Regla 2 del contrato). Las tres salen de los mismos campos que ya
    publica `analyze_portfolio` por ticker, sumados sobre los fondos con datos que no están
    en «unreliable» (esos van en `sin_contar`: su resultado cuenta como ganancia lo que
    entró sin costo, o como pérdida lo que salió por transferencia):

    - `pusiste` = `capital_comprado`, todo lo comprado. Una venta no lo baja, y el ROC
      tampoco (Regla 1).
    - `tienes_hoy` = `market_value` + `dividends_cash_net` + `misc_cash_total` + lo cobrado
      por ventas. Es la caja de `logic.py` (`gross_value`), que allí no se publica: el valor
      de las acciones de hoy, más el efectivo de dividendos que de verdad entró —NETO de
      retención, resuelto por convención de fila— más el efectivo que no es dividendo (Cash
      In Lieu y compañía), que va como sumando propio desde el 2026-09-24. Lo cobrado por
      ventas (`cobrado_ventas`) es `capital_comprado − pocket_investment`.
    - `retorno` = `net_profit`, que en `logic.py` es esa misma resta.
    - `pct` = `retorno` / `pusiste`.

    **Lo que NO se usa, y por qué:** `dividends_net_total` (el objeto fiscal de
    `build_dividend_tax_totals`) incluye los dividendos REINVERTIDOS, que ya están dentro
    de `market_value` en forma de acciones. Sumarlo aquí contaría el mismo dólar dos veces
    —el error que la propia app explica en «La matriz»—. Medido el 18-nov sobre los casos
    reales: +$6.211,39 y +$269,92 de más en los dos de Schwab, 0 en IB, que no tiene DRIP
    en ese caso.
    """
    con_datos = {t: s for t, s in resultados.items() if _tiene_datos(s)}
    if not con_datos:
        return None
    sin_contar = _poco_fiables(con_datos)
    filas = [s for t, s in con_datos.items() if t not in sin_contar]
    pusiste = sum(_todo_lo_comprado(s) for s in filas)
    cobrado_ventas = sum(_todo_lo_comprado(s) - s["pocket_investment"] for s in filas)
    tienes = cobrado_ventas + sum(s["market_value"] + (s.get("dividends_cash_net") or 0)
                                  + (s.get("misc_cash_total") or 0) for s in filas)
    retorno = sum(s["net_profit"] for s in filas)
    # En pantalla las tres van sin centavos, y redondear cada una por su cuenta descuadra
    # la resta que el cliente puede hacer de cabeza: medido, $8,066 + $3,207 contra un
    # «tienes hoy» de $11,274. Así que lo que se muestra se deriva de las dos primeras ya
    # redondeadas y cierra siempre; el porcentaje sigue saliendo de las cifras exactas.
    pusiste_r, tienes_r = round(pusiste), round(tienes)
    return {
        "pusiste": pusiste,
        "tienes_hoy": tienes,
        "retorno": retorno,
        "pct": (retorno / pusiste * 100) if pusiste > 0 else 0.0,
        "fondos": len(filas),
        "sin_contar": sin_contar,
        "sin_precios": sorted(t for t, s in resultados.items()
                              if isinstance(s, dict) and "error" in s and not s.get("skipped")),
        "cobrado_ventas": cobrado_ventas,
        "pusiste_vista": pusiste_r,
        "tienes_hoy_vista": tienes_r,
        "retorno_vista": tienes_r - pusiste_r,
    }


def portafolios_data(resultados: dict, classify_map: dict) -> dict | None:
    """Datos de la vista Portafolios v3: dona agrupada + cascada por grupo.

    Grupos en orden `crec` (mode_b, Crecimiento) y `div` (mode_a, Dividendos); solo los
    que tengan tickers con datos analizables (`_tiene_datos`). Ninguno → `None` (el
    componente se oculta). Por grupo, los agregados salen de `_agregados` (import local
    desde `ui.heredadas` para no crear ciclo) y `precio = retorno − dividendos`. Los fondos
    «unreliable» van en `sin_contar`: pesan en el reparto y no en el resultado; si el grupo
    no tiene ninguno medible, `medible` es falso y la tarjeta no pinta cifra. Por fondo,
    `market_value or 0`; se excluyen los `<= 0`; orden por `mv` descendente. `pct` de
    grupo y de fondo sobre `total_mv`, sin redondear — el JS redondea al dibujar.
    """
    from ui.heredadas import _agregados

    grupos = []
    for clave, nombre, modo in (("crec", "Crecimiento", "mode_b"),
                                ("div", "Dividendos", "mode_a")):
        tickers = sorted(t for t, m in classify_map.items()
                         if m == modo and _tiene_datos(resultados.get(t)))
        if not tickers:
            continue
        inv, mv, div, tr, pct = _agregados(resultados, tickers)
        # `mv − inv` contaría dos veces lo reinvertido por DRIP: esas acciones ya están en
        # `mv` y su dividendo también está en `div`. Así la cascada cierra por construcción.
        precio = tr - div
        # Lo que costaron las acciones de los fondos que sí entran en el resultado: su valor
        # de hoy menos lo que aportó el precio, más lo cobrado por las que ya se vendieron.
        sin_contar = _poco_fiables(resultados, tickers)
        medidos = [resultados[t] for t in tickers if t not in sin_contar]
        costo = (sum(_f(s.get("market_value")) for s in medidos) - precio
                 + sum(_todo_lo_comprado(s) - _f(s.get("pocket_investment")) for s in medidos))
        fondos = [{"ticker": t, "mv": resultados[t].get("market_value") or 0}
                  for t in tickers]
        fondos = [f for f in fondos if f["mv"] > 0]
        fondos.sort(key=lambda f: f["mv"], reverse=True)
        grupos.append({
            "clave": clave, "nombre": nombre,
            "invertido": inv, "mv": mv, "dividendos": div, "precio": precio,
            "retorno": tr, "retorno_pct": pct, "pct": 0.0,
            "veredicto": (_veredicto_portafolio(precio, div, tr, inv, costo=costo) if medidos
                          else "El historial de estos fondos no deja medir su resultado."),
            "sin_contar": sin_contar,
            "ventas": sum(max(_todo_lo_comprado(s) - _f(s.get("pocket_investment")), 0.0)
                          for s in medidos),
            "medible": bool(medidos),
            "fondos": fondos,
        })
    if not grupos:
        return None
    total_mv = sum(g["mv"] for g in grupos)
    for g in grupos:
        g["pct"] = g["mv"] / total_mv * 100 if total_mv else 0.0
        for f in g["fondos"]:
            f["pct"] = f["mv"] / total_mv * 100 if total_mv else 0.0
    return {"total_mv": total_mv, "grupos": grupos}


def _mv_grupo(resultados: dict, classify_map: dict, modo: str) -> dict:
    """{ticker: valor de mercado} de los fondos del grupo con datos analizables y valor > 0."""
    mv = {}
    for t, m in classify_map.items():
        stats = resultados.get(t)
        if m != modo or not _tiene_datos(stats):
            continue
        valor = _f(stats.get("market_value"))
        if valor > 0:
            mv[t] = valor
    return mv


def riesgo_mezcla_data(resultados: dict, classify_map: dict, historias: dict,
                       receta: dict | None, sin_historia=(), estres=None,
                       estres_modal: dict | None = None) -> dict | None:
    """Datos de la sección «Riesgo de la mezcla» (vista Portafolios). Pesos = valor de mercado
    de hoy; Dividendos = mode_a, Crecimiento = mode_b. `historias` {ticker: ['Close',
    'Dividends']} y `receta` (secreto `receta_referencia`, o None) los trae el llamador. El
    cálculo vive en `riesgo_mezcla`; `None` = no se dibuja nada. `estres` / `estres_modal`:
    la simulación de 2022 de cada modo y las filas de su modal (ver `estres_2022`)."""
    div_mv = _mv_grupo(resultados, classify_map, "mode_a")
    crec_mv = _mv_grupo(resultados, classify_map, "mode_b")
    compra = riesgo_mezcla.primera_compra({t: resultados[t] for t in (*div_mv, *crec_mv)})
    datos = riesgo_mezcla.datos_seccion(div_mv, crec_mv, historias, receta, compra, sin_historia, estres)
    if datos is not None and estres_modal and any(m.get("estres") for m in datos["modos"]):
        datos["estres_modal"] = estres_modal
    return datos


# ── «Lo que toca vigilar» (vista Portafolios, componente `ui/componentes/vigilar.html`) ──
#
# Resumen de los fondos de dividendos: qué fondo está en alerta, hasta 4 puntos por fondo
# con su cifra y una explicación corta, y la ruta de la calculadora donde se estudia cada
# uno. Toda cifra, regla y texto sale de aquí; el componente solo dibuja. La descomposición
# es la de `portafolios_data`: caída del precio = retorno − dividendos, así que la cascada
# del modal y la tarjeta de grupo de arriba no pueden contradecirse.
# Diseño: `Obsidian/APPs/Dividend-Analyzer/demos/portafolios-v4-detalle.html`.

# Solo vistas alcanzables desde el menú (`ui.chrome._orden`): Salud NAV y Hoja Excel salieron
# de la navegación de Dividendos el 2026-09-08 (#116) y no se enlazan. Las etiquetas son las
# que el usuario ve en la ruta (con una sola vista, el segmento de vista no se dibuja).
VIG_RUTAS = {
    "viaje": {"cat": "dividendos", "vista": "viaje", "con_etf": True,
              "etiqueta": "Dividendos",
              "que": "El recorrido de cada dólar: tu bolsillo, el impuesto, el DRIP y el efectivo."},
    "real": {"cat": "comparacion", "vista": "real", "con_etf": False,
             "etiqueta": "Comparación › Real",
             "que": "Tu fondo contra ETFs de crecimiento, con dividendos reinvertidos y datos reales."},
    "impuestos": {"cat": "impuestos", "vista": "impuestos", "con_etf": False,
                  "etiqueta": "Impuestos",
                  "que": "Qué parte del pago es ROC, cuánto te retienen y qué puede volver."},
    "metodo": {"cat": "metodo", "vista": "matriz", "con_etf": False,
               "etiqueta": "Método tradicional › La matriz",
               "que": "Por qué la hoja de «yield por inversión» cuenta dos veces los dividendos."},
}
VIG_ORDEN_RUTAS = ("viaje", "real", "impuestos", "metodo")

_VIG_CHIP = {
    "destructive": ("Encogiéndose", "loss"),
    "mixed": ("Señales mezcladas", "warn"),
    "accounting": ("NAV sano", "cash"),
}


def _vig_dinero(v: float, signo: bool = False, dec: int = 2) -> str:
    """`−$250.00` / `$400.00` / `+$400.00`. El signo va delante del `$` y es el menos
    tipográfico (U+2212), no el guion: la vista vieja mostraba `$-138.86`."""
    r = round(v, dec)
    txt = f"${abs(r):,.{dec}f}"
    if r < 0:
        return "−" + txt
    return "+" + txt if (signo and r > 0) else txt


def _vig_pct(v: float, dec: int = 0) -> str:
    """`−77%` / `+12%` / `0%`, con el mismo menos tipográfico."""
    r = round(v, dec)
    txt = f"{abs(r):.{dec}f}%"
    if r < 0:
        return "−" + txt
    return "+" + txt if r > 0 else txt


def _vig_ritmo(stats: dict) -> float | None:
    """Promedio de los últimos 3 meses con pago: el mismo que la ficha vieja rotulaba
    «Próx. mes (est.)». NO el promedio de todo el historial, que la ficha llamaba
    «tasa actual» sin serlo."""
    m = stats.get("monthly_income")
    if m is None or getattr(m, "empty", True):
        return None
    reciente = m[m > 0].tail(3)
    if len(reciente) == 0:
        return None
    ritmo = float(reciente.mean())
    return ritmo if ritmo > 0 else None


def _vig_ruta_etiqueta(clave: str, ticker: str, etfs: tuple) -> tuple[str | None, str | None]:
    """Etiqueta de la ruta y ETF de contexto. Cash flow necesita el ETF, y solo existe para
    los fondos del menú de Dividendos (`fondos_por_categoria`): para cualquier otro no hay
    vista a la que mandar, y la ruta queda en `None` en vez de abrir el Cash flow de otro
    fondo."""
    r = VIG_RUTAS[clave]
    if r["con_etf"]:
        if ticker in etfs:
            return f"{r['etiqueta']} › {ticker}", ticker
        return None, None
    return r["etiqueta"], None


def _vig_flags(ticker: str, stats: dict, salud: dict, tr: float, div: float,
               capital: float, etfs: tuple) -> list[dict]:
    """Los puntos a vigilar de un fondo, ALTO antes que MEDIO. Reglas aprobadas por Daniel
    (2026-09-28):
    - precio: veredicto de Salud NAV `destructive` = ALTO, `mixed` = MEDIO.
    - cubre: retorno < 0 y caída del precio < 0 = ALTO.
    - roc: hay ROC > 0 y además el precio da alerta (el ROC solo no es malo) = MEDIO.
    - yield: yield cobrado > 0 con retorno < 0 = MEDIO.
    """
    flags = []
    verdict = salud.get("verdict")
    nav_cagr = salud.get("nav_cagr")
    alerta_precio = verdict in ("destructive", "mixed")

    def _flag(clave, gravedad, titulo, cifra, cifra_tono, lede, eq, filas, nota, ruta, corto):
        etiqueta, _ = _vig_ruta_etiqueta(ruta, ticker, etfs)
        return {"clave": clave, "gravedad": gravedad, "titulo": titulo, "cifra": cifra,
                "cifra_tono": cifra_tono, "corto": corto, "ruta": ruta if etiqueta else None,
                "tip": {"eyebrow": f"Qué pasa · {ticker}", "titulo": titulo, "lede": lede,
                        "eq": eq, "filas": filas, "nota": nota, "ruta": etiqueta}}

    if alerta_precio:
        destructivo = verdict == "destructive"
        filas = []
        u_tk = stats.get("underlying_ticker")
        u_cagr = stats.get("underlying_cagr_recent")
        if u_tk and u_cagr is not None:
            filas.append([f"{u_tk}, el subyacente", _vig_pct(u_cagr), ""])
        if nav_cagr is not None:
            filas.append([f"{ticker}, tu fondo", _vig_pct(nav_cagr), "loss" if nav_cagr < 0 else ""])
        if u_tk and u_cagr is not None and nav_cagr is not None:
            dif = nav_cagr - u_cagr
            filas.append([f"{ticker} contra {u_tk}", _vig_pct(dif)[:-1] + " pts",
                          "loss" if round(dif) < 0 else ""])
        flags.append(_flag(
            "precio", "alto" if destructivo else "medio",
            "El precio se está encogiendo" if destructivo else "El precio da señales mezcladas",
            f"{_vig_pct(nav_cagr)} al año" if nav_cagr is not None else None,
            "neg" if (nav_cagr is not None and nav_cagr < 0) else "",
            (f"El precio de {ticker} baja con el tiempo y parte del pago sale de tu propio "
             "capital. El cheque se ve bien, pero tu inversión vale menos cada mes.")
            if destructivo else
            (f"El precio de {ticker} baja, pero no está claro que el pago salga de tu "
             "capital. Conviene vigilar la tendencia."),
            "Ritmo anual del precio", filas,
            "Si el precio sigue cayendo, el pago futuro también baja.", "real",
            f"Precio {_vig_pct(nav_cagr)} al año" if nav_cagr is not None
            else ("Precio a la baja" if destructivo else "Precio con señales mezcladas")))

    if tr < 0 and capital < 0:
        ritmo = _vig_ritmo(stats)
        if ritmo:
            nota = (f"Al ritmo de los últimos 3 meses ({_vig_dinero(ritmo)}/mes) faltan unos "
                    f"{math.ceil(-tr / ritmo)} meses para empatar, si el precio no baja más.")
        else:
            nota = "Sin pagos recientes suficientes para estimar cuánto falta."
        flags.append(_flag(
            "cubre", "alto", "Los dividendos aún no cubren la caída",
            f"faltan {_vig_dinero(-tr)}", "neg",
            ("Cobraste dividendos, pero el precio de tus acciones cayó más. Mientras la "
             "caída pese más, tu resultado sigue en rojo."),
            "Caída del precio + dividendos = retorno total",
            [["Caída del precio", _vig_dinero(capital), "loss"],
             ["Dividendos cobrados", _vig_dinero(div, signo=True), "cash"],
             ["Retorno total", _vig_dinero(tr), "loss"]],
            nota, "viaje", f"Faltan {_vig_dinero(-tr)}"))

    roc = stats.get("roc_accumulated")
    if alerta_precio and roc is not None and roc > 0:
        flags.append(_flag(
            "roc", "medio", "Parte del pago es tu propio dinero de vuelta",
            f"ROC ~{_vig_dinero(roc, dec=0)}", "",
            ("El ROC (return of capital) es la parte del pago que no sale de ganancias: te "
             "devuelven tu propio dinero. Por sí solo no es malo; preocupa cuando además el "
             "precio cae."),
            "Parte de lo cobrado que es devolución de capital",
            [["ROC en tu período", f"~{_vig_dinero(roc, dec=0)}", ""]],
            "El ROC baja tu base de costo y cambia cuánto impuesto te retienen.", "impuestos",
            f"ROC ~{_vig_dinero(roc, dec=0)}"))

    ry = stats.get("realized_yield")
    if ry is not None and ry > 0 and tr < 0:
        filas = []
        fy = stats.get("forward_yield")
        if fy is not None:
            filas.append(["Yield anunciado", f"{fy:.1f}%", ""])
        filas.append(["Yield cobrado, 12 meses", f"{ry:.1f}%", ""])
        inv = _todo_lo_comprado(stats)
        if inv > 0:
            filas.append(["Tu retorno total", _vig_pct(tr / inv * 100, dec=2), "loss"])
        flags.append(_flag(
            "yield", "medio", "El yield alto no es tu ganancia", f"{ry:.1f}% cobrado", "",
            ("El yield mide cuánto pagó el fondo, no cuánto ganaste. Con el precio cayendo, "
             "un yield alto convive con una pérdida."),
            "Lo que paga no es lo que ganas", filas,
            ("El yield anunciado se calcula sobre el valor de hoy: si el precio cae, sube "
             "aunque el pago no crezca."), "metodo", f"Yield {ry:.1f}% cobrado"))

    return sorted(flags, key=lambda f: 0 if f["gravedad"] == "alto" else 1)


PREGUNTAS_CLAVE = (
    # (clave, pregunta, campo, momento, destino)
    ("pagado", "¿Cuánto te pagaron en total?", "dividends_gross_total",
     "al_cobro", ("dividendos", "viaje", True)),
    ("retenido", "¿Cuánto se quedó el impuesto?", "withheld_tax_total",
     "al_cobro_menos_lo_devuelto", ("impuestos", "impuestos", False)),
    ("roc", "¿Cuánto era tu propio dinero de vuelta?", "roc_accumulated",
     "tras_reclasificacion_anual", ("impuestos", "impuestos", False)),
    ("efectivo", "¿Cuánto quedó en efectivo, sin reinvertir?", "dividends_cash_net",
     "al_cobro", ("dividendos", "viaje", True)),
)


def preguntas_clave_data(resultados: dict) -> dict | None:
    """A2 — las cuatro preguntas de la cuenta, cada una con la cifra que la responde.

    `None` cuando no hay nada que responder (ningún fondo con datos, o una cartera que no
    cobró un solo dividendo: las cuatro cifras serían cero y el bloque sobraría).

    **Cada cifra lleva su momento**, porque no todas son del mismo (Regla 2 del contrato):
    lo pagado y el efectivo son `al cobro`; lo retenido es `al_cobro_menos_lo_devuelto`
    (`withheld_tax_total` ya descuenta lo que el bróker devolvió); el ROC es
    `tras_reclasificacion_anual`. Por eso el bloque los muestra en líneas separadas y
    **no resta el ROC de lo pagado** — serían dos momentos distintos en la misma cuenta.

    La identidad que sí se cumple, y que vigila un guard: pagado − retenido == el neto del
    objeto fiscal (`dividends_net_total`). Medido en el caso real de Daniel: $422 − $127 =
    $295, exacto.
    """
    filas = [s for s in resultados.values() if _tiene_datos(s)]
    if not filas:
        return None
    cifras = {clave: sum((s.get(campo) or 0) for s in filas)
              for clave, _p, campo, _m, _d in PREGUNTAS_CLAVE}
    if round(cifras["pagado"], 2) <= 0:
        return None
    etf = next((t for t, s in resultados.items() if _tiene_datos(s)
                and (s.get("dividends_gross_total") or 0) > 0), None)
    preguntas = []
    for clave, texto, _campo, momento, (cat, vista, con_etf) in PREGUNTAS_CLAVE:
        preguntas.append({
            "clave": clave, "pregunta": texto, "valor": cifras[clave], "momento": momento,
            "negativa": clave == "retenido",
            "cat": cat, "vista": vista, "etf": etf if con_etf else None,
        })
    return {"preguntas": preguntas, "neto": sum((s.get("dividends_net_total") or 0)
                                                for s in filas)}


_VIG_SIN_RESULTADO = ("precio", "roc")   # alertas que no dependen del resultado del fondo


def vigilar_data(resultados: dict, salud_por_ticker: dict) -> dict | None:
    """Datos del componente «Lo que toca vigilar».

    `salud_por_ticker` = `{ticker: salud_nav_data(ticker, stats)}` en el orden en que se
    dibujan: lo calcula UNA vez `ui.heredadas._portafolio_dividendos` y lo comparten el ROC
    y este adapter (no se recalcula `classify_roc_health` aquí). Tickers sin datos
    analizables (`_tiene_datos`) quedan fuera. Un fondo sin ningún punto va a `sanos`, en
    una sola línea. `None` si no queda ningún fondo.

    Cifras: `retorno` = `net_profit`; `dividendos` = `dividends_net_total` (neto, al cobro)
    con el mismo respaldo que `ui.heredadas._agregados`; caída del precio = retorno −
    dividendos.

    Orden (P6, 2026-10-30): el fondo que más dinero pierde va arriba; antes iban en el orden
    de `salud_por_ticker` (alfabético) y el que más costaba podía quedar tercero. Cada punto
    lleva `corto`, la etiqueta de la fila compacta; el popup sigue saliendo de `tip`."""
    etfs = fondos_por_categoria(resultados).get("dividendos", ())
    pares, sanos, sin_contar = [], [], []
    # Un fondo cuyo historial no deja medir su resultado conserva las alertas que no salen
    # de ese resultado (el precio y el ROC) y pierde las que sí (cubre, yield): su
    # `net_profit` cuenta como ganancia o pérdida lo que el archivo no documenta.
    poco_fiables = set(_poco_fiables(resultados, list(salud_por_ticker)))
    for ticker, salud in salud_por_ticker.items():
        stats = resultados.get(ticker)
        if not _tiene_datos(stats):
            continue
        sin_resultado = ticker in poco_fiables
        inv = _todo_lo_comprado(stats)
        tr = stats["net_profit"]
        div = (stats.get("dividends_net_total") if stats.get("dividends_net_total") is not None
               else stats.get("dividends_collected_cash", 0))
        capital = tr - div
        flags = _vig_flags(ticker, stats, salud or {}, tr, div, capital, etfs)
        if sin_resultado:
            flags = [f for f in flags if f["clave"] in _VIG_SIN_RESULTADO]
        if not flags:
            (sin_contar if sin_resultado else sanos).append(ticker)
            continue
        texto, tono = _VIG_CHIP.get((salud or {}).get("verdict"), ("Sin veredicto", "mut"))
        pares.append((0.0 if sin_resultado else round(tr, 2), {
            "ticker": ticker, "chip_texto": texto, "chip_tono": tono,
            "retorno": "sin medir" if sin_resultado else _vig_dinero(tr),
            "retorno_pct": (_vig_pct(tr / inv * 100, dec=2)
                            if inv > 0 and not sin_resultado else None),
            "tono": "" if sin_resultado else ("neg" if round(tr, 2) < 0 else "pos"),
            "sin_resultado": sin_resultado,
            "flags": flags,
        }))
    fondos = [fo for _, fo in sorted(pares, key=lambda par: (par[0], par[1]["ticker"]))]

    if not fondos and not sanos and not sin_contar:
        return None

    rutas = []
    for clave in VIG_ORDEN_RUTAS:
        con_flag = [fo["ticker"] for fo in fondos if any(f["ruta"] == clave for f in fo["flags"])]
        if not con_flag:
            continue
        etiqueta, etf = _vig_ruta_etiqueta(clave, con_flag[0], etfs)
        r = VIG_RUTAS[clave]
        rutas.append({"clave": clave, "etiqueta": etiqueta, "que": r["que"],
                      "cat": r["cat"], "vista": r["vista"], "etf": etf})

    n = len(fondos) + len(sanos) + len(sin_contar)
    orden = " · el que más te cuesta, arriba" if len(fondos) > 1 else ""
    return {
        "eyebrow": f"Portafolio Dividendos · {n} fondo{'' if n == 1 else 's'}{orden}",
        "fondos": fondos,
        "sanos": f"{', '.join(sanos)}: sin alertas." if sanos else None,
        "sin_contar": sin_contar,
        "sin_medir": (f"{', '.join(sin_contar)}: sin alertas de precio; su historial no deja medir su resultado."
                      if sin_contar else None),
        "rutas": rutas,
    }


# ── U4 · Cobertura integrada — la dona de 5 segmentos del flujo de carga ──────────────
#
# Textos «qué falta» / «cómo se resuelve» por segmento. Los cuatro primeros salen de la
# referencia visual congelada (`referencia-carga-cobertura-integrada-v2.html`, covMissing
# y notas); «Excluidos» no existe en el prototipo (su hueco lo ocupaba «Periodo», que se
# cayó por falta de productor — spec U4 §4.1) y su redacción reuse la acción que ya
# publica `logic.assess_ticker_quality` para `held_less_than_14_days`.
# Redacción literal de falta/como aprobada por Daniel el 23-sep.
_COBERTURA_TEXTOS = {
    "movimientos": (
        "El archivo aún no se ha interpretado ni contrastado.",
        "Seleccionar un archivo no confirma que todas sus filas sean válidas.",
    ),
    "posiciones": (
        "Las cantidades aún requieren confirmación.",
        "Puedes revisar la captura o utilizar el ingreso manual.",
    ),
    # Segunda causa del MISMO segmento: las posiciones YA se confirmaron y aun así queda
    # pendiente, porque algún ticker viene `reconciled`/`partial` — la cabecera es buena
    # pero el historial del CSV no cubre toda la vida de la posición
    # (`logic.assess_ticker_quality`). Con el texto de arriba el pop-out pedía confirmar lo
    # que el cliente acababa de confirmar, y su título choca con el chip «✓ POSICIONES
    # CONFIRMADAS» del propio flujo: dos señales opuestas con el mismo nombre. Se cambia
    # también el NOMBRE en este caso, porque lo que falta no son las posiciones sino su
    # historial (medido 2026-09-24 en el check visual de la dona).
    "posiciones_historial": (
        "Las cantidades que confirmaste están bien, pero el archivo no cubre toda la "
        "vida de estas posiciones.",
        "El costo sale de tu captura, no del historial. Exporta el movimiento del ticker "
        "desde que abriste la posición y vuelve a subirlo.",
    ),
    "fiscal": (
        "Falta revisar las fuentes fiscales aplicables a tu caso.",
        "Añade solo lo que corresponda: no todos los documentos aplican a todos los "
        "clientes.",
    ),
    # Dos causas concretas del MISMO segmento, con el dato a la vista (aprobadas por
    # Daniel el 2-oct): antes el pop-out decía «Añade solo lo que corresponda» aunque el
    # 1042-S ya estuviera subido. `{pais}`, `{dif}` y `{anio}` los rellena `cobertura_data`.
    "fiscal_residencia": (
        "Confirma tu residencia: tu 1042-S dice {pais}.",
        "Pulsa «Usar {pais}» en el paso 3 o elígela en el selector de residencia.",
    ),
    "fiscal_1042s": (
        "Tu 1042-S y tu archivo difieren en ${dif} en {anio}.",
        "Revisa que el archivo cubra el año completo y una sola cuenta.",
    ),
    "fiscal_1042s_sin_comparar": (
        "Tu 1042-S no se pudo comparar con tu archivo.",
        "Revisa que tu archivo de transacciones traiga los dividendos del año del "
        "formulario.",
    ),
    "fiscal_ingresos_sin_cruce": (
        "Tu reporte de ingresos no se pudo cruzar con ninguna posición.",
        "Revisa que el reporte sea de la misma cuenta y de las mismas fechas que tu "
        "archivo.",
    ),
    "valoracion_sin_precios": (
        "{cuantas}: no se pudo revisar.",
        "Este control depende de la fuente de precios; vuelve a intentarlo más tarde.",
    ),
    "valoracion": (
        "Falta verificar los precios para la fecha de valoración.",
        "Este control depende de la fuente de precios; no exige otro documento al "
        "cliente.",
    ),
    "excluidos": (
        "Hay posiciones tuyas excluidas del análisis por datos insuficientes.",
        "Exporta el historial completo del ticker desde la apertura de la posición y "
        "vuelve a subir el archivo.",
    ),
}

# Orden y nombre de los 5 segmentos — cerrado en spec U4 §4.1 («Periodo» se cae: no tiene
# productor en el repo; su hueco lo ocupa «Excluidos»). La dona dibuja en este orden.
# Nombre visible alternativo por variante de texto (ver `_segmento`). La clave del
# segmento NO cambia; solo el título del pop-out y el `aria-label`.
_COBERTURA_NOMBRE_ALT = {
    "posiciones_historial": "Historial de posiciones",
}

COBERTURA_SEGMENTOS = (
    ("movimientos", "Movimientos"),
    ("posiciones", "Posiciones"),
    ("fiscal", "Información fiscal"),
    ("valoracion", "Valoración"),
    ("excluidos", "Excluidos"),
)


def cobertura_data(resultados: dict) -> dict:
    """Única fuente de los 5 estados de la dona de cobertura (spec U4 §4.1).

    Devuelve `{"segmentos": [{clave, nombre, estado, falta, como}], "verificados": 0-5}`.
    `estado` es `"ok"` | `"pendiente"`; el componente (`ui/componentes/cobertura.html`)
    solo dibuja lo que recibe aquí — ninguna cifra ni estado se calcula en JS. No se
    publican porcentajes ni cifras del portafolio: la dona mide verificación, no dinero.

    Sin resultados (`analyze_portfolio` no ha corrido — es el estado natural mientras el
    cliente llena el paso 2, ver spec U4 §4.3) los 5 segmentos van pendientes: decisión
    de Daniel del 18-sep. Esta función NUNCA dispara `analyze_portfolio` por su cuenta.

    Señal por segmento (tabla de §4.1, productores medidos por Opus sobre `a61e77f`):

    1. Movimientos  — ningún ticker en `level == "unreliable"`
                      (`logic.assess_data_quality` sobre `logic.classify_tickers`, igual
                      que `ui/validacion.py:268-271`).
    2. Posiciones   — `_wizard_pos_confirmed` es `True` Y ningún ticker en `level`
                      ∉ ("ok", "unreliable"). OJO: `unreliable` no pone rojo ESTE
                      segmento (lo cubre Movimientos); `reconciled`/`partial` sí.
                      Las DOS causas de este pendiente se leen distinto: sin confirmar
                      va el texto de `"posiciones"`; ya confirmado y con `parcial` va la
                      variante `"posiciones_historial"`, que además se titula «Historial
                      de posiciones» — si no, el pop-out pide confirmar lo que el cliente
                      acaba de confirmar y su título contradice al chip «✓ POSICIONES
                      CONFIRMADAS» del flujo.
    3. Información fiscal — residencia declarada (`ui.estado.perfil_fiscal`) Y, si hay
                      1042-S, `build_1042s_validation` sin `portfolio_higher`/
                      `form_higher` Y, si hay income, `reconcile_income` sin
                      `badge == "warn"`.
    4. Valoración   — hay resultados, TODOS los tickers analizados publican
                      `valuation_date` no nulo y todos la misma, y ninguno trae
                      `current_price` nulo (`logic.py:2250`, F5).
    5. Excluidos    — `_separar_excluidos(resultados)[0]` (`tuyos`) vacío. El `ruido`
                      (segundo elemento) NO pone en rojo nada: son tickers que nunca
                      fueron del portafolio; confundirlos con `tuyos` pintaría 4/5 en
                      carteras sanas.

    Regla 3b (spec U4 §4.2): estos estados y la etiqueta Alta/Media/Baja de
    `ui/validacion.py::_puntuacion_acertividad` leen las mismas señales y no pueden
    contradecirse — lo pina `test_carga_cobertura.py`.

    Lo que quedó sin comparar (`ui.validacion.fuentes_sin_comparar`) también deja su
    segmento pendiente: un 1042-S o un reporte de ingresos sin nada que cruzar, en
    Información fiscal; un fondo sin precios, en Valoración. Es lo que la etiqueta llama
    «Sin contrastar».
    """
    # Importación DENTRO de la función: `ui.adapters` no importa streamlit a nivel de
    # módulo (lo importan decenas de tests puros), y `ui.validacion` vive detrás del
    # import diferido por el mismo patrón de ciclo que `ui.heredadas` en
    # `portafolios_data` (spec U4 §4.3 / §7.9).
    import streamlit as st

    from ui import estado, texto
    from ui.validacion import (excluidos_pendientes_de_sesion, fuentes_sin_comparar,
                               validacion_1042s)

    def _segmento(clave: str, nombre: str, ok: bool,
                  variante: str | None = None, datos: dict | None = None) -> dict:
        """`variante` elige otro texto (y otro nombre visible) para la MISMA clave cuando
        el segmento está pendiente por una causa distinta. `clave` no cambia: es la
        identidad del segmento para el componente y para los tests. `datos` rellena los
        huecos del texto de la variante."""
        falta, como = _COBERTURA_TEXTOS[variante or clave]
        if datos:
            falta, como = falta.format(**datos), como.format(**datos)
        if variante:
            nombre = _COBERTURA_NOMBRE_ALT.get(variante, nombre)
        return {"clave": clave, "nombre": nombre,
                "estado": "ok" if ok else "pendiente",
                "falta": falta, "como": como}

    if not resultados:
        # Decisión de Daniel (18-sep, spec U4 §4.3): sin resultados, TODO pendiente.
        # `evaluado: False` (P5, 30-oct): todavía no se revisó nada, y la dona lo dice así
        # en vez de mostrar «0/5», que se leía como si todo hubiera fallado.
        return {"segmentos": [_segmento(c, n, False) for c, n in COBERTURA_SEGMENTOS],
                "verificados": 0, "evaluado": False}

    # Señales de calidad — mismo motor que `ui/validacion.py:268-271`.
    classify_map = logic.classify_tickers(list(resultados.keys()))
    dq = logic.assess_data_quality(resultados, classify_map)
    unreliable = {t for t, q in dq.items() if q["level"] == "unreliable"}
    parcial = {t for t, q in dq.items() if q["level"] not in ("ok", "unreliable")}

    mov_ok = not unreliable

    pos_confirmadas = st.session_state.get("_wizard_pos_confirmed") is True
    pos_ok = pos_confirmadas and not parcial

    variantes, datos_variante = {}, {}
    fiscal_ok = bool(estado.perfil_fiscal()["rate_declared"])
    if not fiscal_ok:
        codigo = (st.session_state.get("_wizard_1042s") or {}).get("recipient_country_code")
        pais = logic.pais_desde_codigo_1042s(codigo) if codigo else None
        if pais:
            variantes["fiscal"] = "fiscal_residencia"
            datos_variante["fiscal"] = {"pais": pais}
    if fiscal_ok:
        v1042s = validacion_1042s(resultados)
        if v1042s and v1042s["status"] in ("portfolio_higher", "form_higher"):
            fiscal_ok = False
            variantes["fiscal"] = "fiscal_1042s"
            datos_variante["fiscal"] = {"dif": f"{abs(v1042s['delta']):,.2f}",
                                        "anio": v1042s["tax_year"]}
    if fiscal_ok:
        ingreso = st.session_state.get("_wizard_income_summary")
        if ingreso and ingreso.get("tickers"):
            recon = logic.reconcile_income(resultados, ingreso)
            if any(r["badge"] == "warn" for r in recon.values()):
                fiscal_ok = False
    sin_comparar = fuentes_sin_comparar(resultados)
    if fiscal_ok and "1042s" in sin_comparar:
        fiscal_ok = False
        variantes["fiscal"] = "fiscal_1042s_sin_comparar"
    elif fiscal_ok and "ingresos" in sin_comparar:
        fiscal_ok = False
        variantes["fiscal"] = "fiscal_ingresos_sin_cruce"

    # Valoración: los tickers ANALIZADOS (mismo filtro que `assess_data_quality`:
    # fuera `skipped` y `error`). Trampa 4 de la spec: `in` + no nulo para
    # `valuation_date` — «la clave falta» y «la clave vale None» son casos distintos
    # y los dos van pendientes; `current_price` nulo (o ausente) también.
    analizados = [s for s in resultados.values()
                  if isinstance(s, dict) and not s.get("skipped") and "error" not in s]
    fechas = set()
    val_ok = bool(analizados)
    for stats in analizados:
        if "valuation_date" not in stats or stats["valuation_date"] is None:
            val_ok = False
            break
        if stats.get("current_price") is None:
            val_ok = False
            break
        fechas.add(stats["valuation_date"])
    if val_ok and len(fechas) != 1:
        val_ok = False
    if val_ok and "sin_precios" in sin_comparar:
        val_ok = False
        variantes["valoracion"] = "valoracion_sin_precios"
        datos_variante["valoracion"] = {"cuantas": texto.plural(
            sin_comparar["sin_precios"], "posición no tiene precios",
            "posiciones no tienen precios")}

    excl_ok = not excluidos_pendientes_de_sesion(resultados)

    estados = {"movimientos": mov_ok, "posiciones": pos_ok, "fiscal": fiscal_ok,
               "valoracion": val_ok, "excluidos": excl_ok}
    # La variante solo aplica cuando la causa es el historial y NO la falta de
    # confirmación: si el cliente todavía no confirmó, el texto original es el correcto.
    if pos_confirmadas and parcial:
        variantes["posiciones"] = "posiciones_historial"
    segmentos = [_segmento(c, n, estados[c], variantes.get(c), datos_variante.get(c))
                 for c, n in COBERTURA_SEGMENTOS]
    return {"segmentos": segmentos,
            "verificados": sum(1 for s in segmentos if s["estado"] == "ok"),
            "evaluado": True}


ROC_ESTADOS = ("vigilante", "calculando", "tranquilo", "alerta", "confundido", "impuestos")

ROC_POR_VEREDICTO = {
    "destructive": "alerta",
    "accounting": "tranquilo",
    "mixed": "vigilante",
    "insufficient": "confundido",
}

ROC_FRASE_CARGA = "Leyendo tu portafolio…"
ROC_FRASE_IMPUESTOS = "Casilla por casilla."


def roc_salud_data(datos_salud: dict) -> dict:
    """Estado y frase de ROC para la vista Salud NAV.

    Lee el MISMO objeto que ya pinta la vista (`salud_nav_data`): no recalcula el veredicto
    ni el NAV. La cifra de la frase usa el mismo formato que el detalle técnico de
    `ui/vistas.py::render_salud_nav` (`f"NAV {nav:+.0f}%/año"`), así mascota y tabla no
    pueden decir números distintos. Sin NAV medido, ROC calla (frase None). Un veredicto que
    este mapa no conoce no rompe la vista: ROC queda vigilante y callado.
    """
    estado = ROC_POR_VEREDICTO.get(datos_salud.get("verdict"))
    if estado is None:
        return {"estado": "vigilante", "frase": None}
    nav = datos_salud.get("nav_cagr")
    if nav is None or estado == "confundido":
        return {"estado": estado, "frase": None}
    cifra = f"NAV {nav:+.0f}%/año"
    frases = {
        "alerta": f"Ojo: {cifra}.",
        "tranquilo": f"{cifra}: ROC contable, no destructivo.",
        "vigilante": f"{cifra}. Señales mezcladas: lo vigilo.",
    }
    return {"estado": estado, "frase": frases[estado]}


def roc_cartera_data(lista_salud: list) -> dict:
    """Estado y frase del ROC que encabeza «La erosión del precio (NAV), fondo por fondo»
    (`ui/heredadas.py::_portafolio_dividendos`).

    Resume la MISMA lista de `salud_nav_data` que la sección pinta debajo: solo cuenta
    veredictos, no recalcula ninguno. Manda el peor veredicto presente: si un fondo está
    destructivo, ROC está en alerta aunque el resto esté sano. `insufficient` y los
    veredictos que el mapa no conoce cuentan en el total pero no deciden la cara; si solo
    hay de esos, ROC queda confundido y callado.
    """
    total = len(lista_salud)
    if not total:
        return {"estado": "vigilante", "frase": None}
    cuenta = {v: sum(1 for d in lista_salud if d.get("verdict") == v)
              for v in ("destructive", "mixed", "accounting")}
    if cuenta["destructive"]:
        return {"estado": "alerta",
                "frase": f"Ojo: {cuenta['destructive']} de {total} fondos con el NAV encogiéndose."}
    if cuenta["mixed"]:
        return {"estado": "vigilante",
                "frase": f"{cuenta['mixed']} de {total} fondos con señales mezcladas: los vigilo."}
    if cuenta["accounting"]:
        return {"estado": "tranquilo",
                "frase": f"{cuenta['accounting']} de {total} fondos con el NAV sano."}
    return {"estado": "confundido", "frase": None}


# ── ROC fase 2: reacciones ──────────────────────────────────────────────────────────────
# Cada reacción solo vale con UN estado; `render_roc` rechaza cualquier otra combinación y
# el JS de `roc.html` la ignora igual.
ROC_REACCIONES = {
    "asiente": "vigilante",
    "arrastre": "vigilante",
    "ojo": "impuestos",
    "favicon": "calculando",
}

ROC_FRASE_ARRASTRE = "Suéltalo."


def roc_csv_frase(etiqueta_broker: str, n_tickers: int) -> str:
    """Frase de ROC al validar el CSV (bloque 1 de la carga).

    Recibe las MISMAS dos cosas que pinta el resumen «CSV cargado» de
    `ui/carga.py::render_bloque_transacciones` (la etiqueta de `BROKER_LABEL` y
    `len(tickers)`), así mascota y resumen no pueden decir cifras distintas. No cuenta
    «pagos»: filas ≠ pagos (en IB la retención va en fila aparte) y esa cifra no está en
    pantalla.
    """
    unidad = "ticker leído" if n_tickers == 1 else "tickers leídos"
    return f"{etiqueta_broker}: {n_tickers} {unidad}."


def roc_impuestos_data(datos: dict) -> dict:
    """Frase y reacción de ROC en Impuestos, leídas del MISMO `impuestos_data` que pinta
    la escalera.

    Ojo entrecerrado solo cuando el peldaño 4 está en `parcial`: el cliente declaró país y
    en ≥1 fondo la retención al cobro no reconcilia, que es exactamente lo que el titular
    ya dice («En N fondos no podemos decir cuánto sobra»). N es `len(fondos_sin_desglose)`,
    la misma lista que lee el titular. En cualquier otro caso, la frase de siempre.
    """
    retenido = ((datos or {}).get("peldanos") or {}).get("retenido") or {}
    n = len(retenido.get("fondos_sin_desglose") or [])
    if retenido.get("estado") == "parcial" and n:
        donde = "En 1 fondo" if n == 1 else f"En {n} fondos"
        return {"frase": f"{donde} la retención no cuadra.", "reaccion": {"tipo": "ojo"}}
    return {"frase": ROC_FRASE_IMPUESTOS, "reaccion": None}
