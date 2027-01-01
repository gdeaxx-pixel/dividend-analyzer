"""Despacho de vistas: qué se dibuja para cada punto de la ruta.

Las vistas ya portadas se renderizan; el resto muestra una superficie honesta hasta que
llegue su fase. Aquí no hay cálculo: se pide a `logic.py` y se pasa por `ui.adapters`.
"""

from __future__ import annotations

import html
import time

import streamlit as st

import logic
from ui import estado, heredadas, impuestos, nav, riesgo
from ui.adapters import (ROC_FRASE_CARGA, DatosIncompletos, _tiene_datos, cashflow_data,
                         comparacion_cliente, comparacion_data, comparacion_pcts,
                         comparacion_series, diagnosticar_bloqueo, hoja_data, metodo_data,
                         metodo_real_data, metodo_serie_data, por_que_data, roc_salud_data,
                         salud_nav_data, verificar_identidades)
from ui.chrome import Ruta, render_placeholder
from ui.componentes import (render_cashflow, render_comparacion, render_hoja,
                            render_metodo, render_metodo_real,
                            render_metodologia, render_rail, render_roc,
                            HUECO_ROC_VISTA, TAM_ROC_ENCABEZADO, roc_de_vista)
from ui.validacion import render_validacion_datos


def obtener_resultados() -> dict:
    """Acceso público al cache de `_resultados()`, para el pie (`ui/pie.py`) — que no
    puede importar este módulo por el ciclo que crearía con `ui.componentes`."""
    return _resultados()


_REINTENTO_PRECIOS = "_vd_reintento_precios"
_ESPERAS_REINTENTO_S = (120, 480, 1800)


def _ahora() -> float:
    return time.monotonic()


def _toca_reintentar_precios() -> bool:
    """Si algún fondo quedó sin precios, se vuelve a pedir pasada la espera.

    Sin esto el fallo de un instante se quedaba en la sesión hasta volver a subir el CSV.
    Las esperas crecen y se acaban: un símbolo que Yahoo no conoce no va a llegar nunca, y
    reintentar sin fin repetiría la descarga de toda la cartera cada pocos minutos.
    """
    pendiente = st.session_state.get(_REINTENTO_PRECIOS)
    return pendiente is not None and _ahora() >= pendiente["desde"]


def _resultados() -> dict:
    """`analyze_portfolio` cacheado en la sesión.

    Baja precios de mercado, así que recalcularlo en cada rerun —y el rail provoca uno
    por paso— haría la vista inusable. Se invalida al editar la carga, porque esos
    handlers borran `_wizard_df_clean`, y al confirmar posiciones (ver abajo).

    ── Por qué entra `position_overrides` y NO `ib_cost_basis_map` ────────────────────
    Son dos entradas distintas y solo una es legítima aquí.

    `position_overrides` es la captura de posiciones del cliente. La necesita
    `build_capital_gains`: cuando el CSV no llega hasta la compra original, esa captura es
    la ÚNICA fuente de la base de costo, y sin ella el peldaño 5 declara indeterminadas
    posiciones cuyo costo el cliente ya nos dio. Medido en `?demo=schwab`: mueve 6 cifras,
    todas del eje de ganancias de capital, y suma $2,918.94 de ganancia latente que hoy la
    app no puede medir.

    `ib_cost_basis_map` NO entra, y esto es el punto. Alimenta la ruta 'broker' del ROC
    —`(aportado + reinvertido) − costo del bróker`—, que el contrato descarta como método
    (M1 §4: «ROC = casilla 3 del 19a, no la resta»). Pasarlo mete a SMH en la cobertura del
    peldaño 2 con un ROC del 0% derivado de ruido de comisiones, y la escalera pasaría a
    decir «cubre 4 de 8 fondos» sin que el monto gravable se mueva un centavo: cobertura
    sobre-declarada. Medido: con él, `cubiertos` 3→4; sin él, 3.

    El invariante que protege `test_casilla9_converge_con_y_sin_captura` se conserva en las
    dos formas: la casilla 9 no se mueve. Subir la foto sigue sin cambiar cuánto impuesto te
    devuelven — solo cuánta base de costo podemos medir, que es justo lo que la foto sabe.
    """
    if st.session_state.get("_vd_resultados") is None or _toca_reintentar_precios():
        df = st.session_state.get("_wizard_df_clean")
        if df is None:
            return {}
        # Solo la captura CONFIRMADA por el cliente. Lo que sale del OCR sin confirmar no
        # puede ser base fiscal: el paso 2 existe para que él corrija lo que la foto leyó mal.
        capturas = None
        if st.session_state.get("_wizard_pos_confirmed"):
            capturas = st.session_state.get("_wizard_positions") or None
        tema = st.session_state.get("vd_tema", "Claro")
        # Un solo búho: si hay encabezado, el que gira es el suyo (se usa `get`, no `pop`:
        # la vista lo vuelve a llenar después) y aquí abajo queda solo la frase.
        hueco_enc = st.session_state.get(HUECO_ROC_VISTA)
        hueco_roc = st.empty()
        with hueco_roc.container():
            if hueco_enc is None:
                render_roc("calculando", tema, ROC_FRASE_CARGA, tam=64,
                           reaccion={"tipo": "favicon"})
            else:
                render_roc("calculando", tema, ROC_FRASE_CARGA, buho=False)
        if hueco_enc is not None:
            with hueco_enc.container():
                render_roc("calculando", tema, None, tam=TAM_ROC_ENCABEZADO,
                           reaccion={"tipo": "favicon"})
        # `finally`: si el cálculo lanza, ROC «calculando» se retira igual. Sin eso el iframe
        # se queda y, con él, el favicon girando en la pestaña para siempre.
        # El spinner va sin texto: la frase de ROC (`ROC_FRASE_CARGA`) ya dice lo mismo
        # justo encima, y se leían dos mensajes casi iguales (A4, 30-oct).
        previo = st.session_state.get("_vd_resultados")
        hechos = (st.session_state.get(_REINTENTO_PRECIOS) or {}).get("n", 0) if previo is not None else 0
        try:
            with st.spinner(""):
                nuevo = logic.analyze_portfolio(df, position_overrides=capturas)
        except Exception:
            # Un reintento que revienta no debe quitarle al cliente lo que ya veía.
            if previo is None:
                raise
            nuevo = previo
        finally:
            hueco_roc.empty()
            if hueco_enc is not None:
                hueco_enc.empty()
        st.session_state["_vd_resultados"] = nuevo
        st.session_state[_REINTENTO_PRECIOS] = (
            {"desde": _ahora() + _ESPERAS_REINTENTO_S[hechos], "n": hechos + 1}
            if logic.tiene_fallo_de_mercado(nuevo) and hechos < len(_ESPERAS_REINTENTO_S) else None)
    return st.session_state["_vd_resultados"] or {}


def _stats_o_aviso(ruta: Ruta) -> dict | None:
    """Stats del ETF de contexto, o `None` tras dibujar el aviso «sin datos».

    Compartido por Cash flow, Salud NAV y Hoja Excel: las tres secciones dependen del
    mismo ETF de la ruta (`ui/chrome.py` lo resuelve aunque el breadcrumb solo lo
    muestre en Cash flow — mapa-datos.md § 3).
    """
    stats = _resultados().get(ruta.etf)
    etf = html.escape(str(ruta.etf))
    if isinstance(stats, dict) and not stats.get("skipped") and not _tiene_datos(stats):
        st.markdown('<span class="vd-badge">Sin precios</span>', unsafe_allow_html=True)
        st.markdown(f'<h2 class="vd-title">No pudimos traer los precios de {etf}</h2>',
                    unsafe_allow_html=True)
        st.markdown(
            '<p class="vd-lede">Vuelve a intentarlo en unos minutos. Mientras tanto, elige '
            'otro ETF en la ruta de arriba.</p>', unsafe_allow_html=True)
        return None
    if not stats or stats.get("skipped"):
        st.markdown('<span class="vd-badge">Sin datos</span>', unsafe_allow_html=True)
        st.markdown(f'<h2 class="vd-title">{etf} no está en tu archivo</h2>',
                    unsafe_allow_html=True)
        st.markdown(
            '<p class="vd-lede">Elige otro ETF en la ruta de arriba, o vuelve a la carga '
            'si falta un archivo.</p>', unsafe_allow_html=True)
        return None
    return stats


def _tax_summary(ticker: str) -> dict | None:
    """Objeto fiscal del ticker re-derivado por la residencia declarada (capa 2, Regla 3).

    `analyze_portfolio` cachea la capa 1 SIN DECLARAR porque está bajo `@st.cache_data` y no
    puede ver `session_state`. Aquí sí: se re-deriva una vez por render con el perfil vigente
    y se le entrega a la vista, que solo lo RENDERIZA. Sin país declarado devuelve el mismo
    objeto sin devolución estimada — no una versión con 30% asumido.
    """
    resultados = _resultados()
    if not resultados:
        return None
    tasa, pais = estado.tasa_y_pais()
    return logic.build_tax_summaries(resultados, base_rate_pct=tasa, country=pais).get(ticker)


def render_aviso_retencion(stats: dict, ticker: str) -> None:
    """Contrasta la tasa que le APLICARON contra la que le corresponde por su país.

    El país da el derecho; los números dicen qué pasó. Que no coincidan es la señal de que
    el W-8BEN no está presentado o venció — y eso es dinero que no vuelve solo, a diferencia
    de la sobre-retención por ROC. Por eso los dos buckets se muestran SEPARADOS: tienen
    causas, tiempos y acciones distintas, y sumarlos sería repetir el bug de las dos verdades
    del mismo dólar.
    """
    tasa, pais = estado.tasa_y_pais()
    diag = logic.build_withholding_diagnosis(
        stats, ticker, entitled_pct=None if tasa == logic.RATE_UNDECLARED else tasa,
        country=pais)

    if diag["verdict"] == "tratado_no_aplicado":
        st.warning(f"**Revisa tu W-8BEN.** {diag['label']}")
        if diag["gap_w8ben"] > 0.01 or diag["refund_roc"] > 0.01:
            c1, c2 = st.columns(2)
            c1.metric("Puede volver solo (ROC)", f"${diag['refund_roc']:,.2f}",
                      help="Tu bróker puede devolverlo hasta mediados de marzo del año "
                           "siguiente. Si no te llegó, te toca reclamarlo al IRS con el "
                           "1040-NR.")
            c2.metric("No vuelve solo (W-8BEN)", f"${diag['gap_w8ben']:,.2f}",
                      help="Retención por encima de tu tratado. Hay que presentar el "
                           "W-8BEN y reclamar lo cobrado de más con el 1040-NR.")
    elif diag["verdict"] in ("menor_de_lo_esperado", "indeterminado"):
        st.info(diag["label"])


def render_bloqueo(datos: dict, stats: dict, fallos: list,
                   sujeto: str = "Este recorrido") -> None:
    """Aviso cuando el guard impide dibujar. Dice QUÉ falta y QUÉ hacer.

    Antes decía solo «las cifras no cuadran entre sí» y escondía las identidades en un
    expander: cierto, y sin embargo inútil — el cliente no puede distinguir «el archivo
    que subiste está incompleto» de «la calculadora está rota», que es justo lo que
    necesita saber. `diagnosticar_bloqueo` lo nombra con cifras de su propio CSV; las
    identidades siguen abajo, que son las que sirven para reportar un fallo.
    """
    dx = diagnosticar_bloqueo(datos, stats, fallos, sujeto=sujeto)
    st.error(f"**{dx['titular']}**")
    for parrafo in dx["cuerpo"]:
        st.markdown(parrafo)
    st.info(dx["accion"])
    with st.expander("Detalle técnico"):
        for fallo in fallos:
            st.write(f"· {fallo}")


def render_cash_flow(ruta: Ruta) -> None:
    """El recorrido del dinero para el ETF seleccionado."""
    stats = _stats_o_aviso(ruta)
    if stats is None:
        return

    render_aviso_retencion(stats, ruta.etf)

    try:
        datos = cashflow_data(stats, ruta.etf, tax_summary=_tax_summary(ruta.etf))
    except DatosIncompletos as error:
        st.warning(str(error))
        return

    # Las identidades del waterfall se comprueban ANTES de dibujar: si no cuadran, las
    # barras mienten aunque cada cifra suelta sea correcta. Se avisa en vez de callar.
    # Se pasa `stats` para que el guard reconcilie contra una relectura independiente del
    # CSV, no solo contra las identidades definitorias de `cashflow_data`.
    fallos = verificar_identidades(datos, stats)
    if fallos:
        render_bloqueo(datos, stats, fallos)
        return

    paso = render_rail(datos["STEP_LABELS"], activo=len(datos["STEP_LABELS"]) - 1)
    render_cashflow(dict(datos, POR_QUE=por_que_data(ruta.etf)), paso, ruta.tema)


def render_hoja_excel(ruta: Ruta) -> None:
    """La hoja de cálculo de toda la vida, con y sin el error de doble conteo."""
    stats = _stats_o_aviso(ruta)
    if stats is None:
        return

    df = st.session_state.get("_wizard_df_clean")
    try:
        datos = hoja_data(stats, ruta.etf, df, tax_summary=_tax_summary(ruta.etf))
    except DatosIncompletos as error:
        st.warning(str(error))
        return

    fallos = verificar_identidades(datos, stats)
    if fallos:
        render_bloqueo(datos, stats, fallos, sujeto="Esta hoja")
        return

    render_hoja(datos, ruta.tema)


def render_salud_nav(ruta: Ruta) -> None:
    """Veredicto de salud del NAV: destrucción de capital o solo caída del subyacente.

    Sin diseño del artifact que portar (`panel-salud` es un placeholder — mapa-datos.md
    § 3): se dibuja con widgets nativos y el mismo lenguaje visual (`vd-badge`/`vd-title`/
    `vd-lede`) que el resto de la ruta.
    """
    stats = _stats_o_aviso(ruta)
    if stats is None:
        return

    datos = salud_nav_data(ruta.etf, stats)

    roc = roc_salud_data(datos)
    roc_de_vista(roc["estado"], ruta.tema, roc["frase"], tam=72)

    st.markdown('<span class="vd-badge">Salud del NAV</span>', unsafe_allow_html=True)
    st.markdown(
        f'<h2 class="vd-title" style="color:{datos["color"]}">{datos["headline"]}</h2>',
        unsafe_allow_html=True)
    st.markdown(f'<p class="vd-lede">{datos["plain"]}</p>', unsafe_allow_html=True)

    nums = []
    if datos["nav_cagr"] is not None:
        nums.append(f"NAV {datos['nav_cagr']:+.0f}%/año")
    if datos["roc_pct"] is not None:
        nums.append(f"ROC {datos['roc_pct']:.0f}%")
    if datos["total_return_pct"] is not None:
        nums.append(f"retorno total {datos['total_return_pct']:+.0f}%")
    with st.expander("Ver detalle técnico"):
        if nums:
            st.caption(" · ".join(nums))
        st.write(datos["reason"])

    info = logic.load_instruments().get(str(ruta.etf).upper(), {}) or {}
    why = []
    if info.get("nav_erosion"):
        why.append(f"**Erosión del NAV:** {info['nav_erosion']}")
    if info.get("sustainability"):
        why.append(f"**Sostenibilidad de la distribución:** {info['sustainability']}")
    if why:
        with st.expander(f"¿Por qué pasa esto en {ruta.etf}?"):
            for parrafo in why:
                st.markdown(parrafo)


_CLAVE_PAIS_COMPARACION = "vd_cmp_pais"
_PAIS_SIN_ELEGIR = "Elige tu país"
# Cada cuánto se vuelve a pedir la historia de un fondo que no cargó.
_ESPERA_COMPARACION = 300


def _comparacion_series(pcts: tuple) -> dict | None:
    """Las corridas de «Comparación», una vez por sesión y por juego de porcentajes: son del
    mercado, no del cliente, y cuestan segundos. Si faltó algún fondo se reintenta pasados
    unos minutos, que es lo que la vista le dice al cliente."""
    guardado = st.session_state.get("_vd_comparacion")
    if guardado and guardado["pcts"] == pcts:
        completo = guardado["series"] is not None and not guardado["series"]["faltantes"]
        if completo or _ahora() < guardado["hasta"]:
            return guardado["series"]
    with st.spinner("Preparando la comparación…"):
        series = comparacion_series(pcts)
    st.session_state["_vd_comparacion"] = {
        "pcts": pcts, "series": series, "hasta": _ahora() + _ESPERA_COMPARACION}
    return series


def _pedir_pais_comparacion() -> None:
    """Sin país declarado la vista no sabe qué retención le toca al cliente. Va fuera del
    componente: un clic dentro del iframe no puede declarar nada en la sesión."""
    from ui.carga import _sugerir_pais

    perfil = estado.perfil_fiscal()
    if perfil["rate_declared"]:
        return
    opciones = [_PAIS_SIN_ELEGIR] + list(logic.NRA_COUNTRY_RATES)
    estado.reflejar_en_selector(_CLAVE_PAIS_COMPARACION, opciones, _PAIS_SIN_ELEGIR)
    nota, selector = st.columns([1.5, 1], vertical_alignment="center")
    with nota:
        st.markdown(
            '<p class="vd-nota"><b>¿En qué país pagas impuestos?</b> Dínoslo y verás tu caso. '
            f"Mientras tanto usamos {logic.NRA_DEFAULT_RATE:.0f}%, la tasa general.</p>",
            unsafe_allow_html=True)
    with selector:
        st.selectbox("Tu país", opciones, key=_CLAVE_PAIS_COMPARACION,
                     on_change=estado.declarar_desde_selector,
                     args=(_CLAVE_PAIS_COMPARACION, _PAIS_SIN_ELEGIR),
                     label_visibility="collapsed")
        _sugerir_pais(perfil)


def render_vista_comparacion(ruta: Ruta) -> None:
    """«Comparación», la vista única: $100 en tu fondo contra $100 en otros. Con archivo abre
    en el caso del cliente (sus fondos, su retención, cuánto reinvierte); sin archivo, en el
    de ejemplo. Todo lo demás se elige dentro del componente, que ya trae cada corrida."""
    cliente = comparacion_cliente(_resultados(), estado.perfil_fiscal())
    if cliente is not None:
        _pedir_pais_comparacion()
    datos = comparacion_data(_comparacion_series(comparacion_pcts(cliente)), cliente)
    if datos is None:
        st.warning("No pudimos cargar los precios de los fondos. "
                   "Inténtalo de nuevo en unos minutos.")
        return
    render_comparacion(datos, ruta.tema)


def render_metodo_tradicional(ruta: Ruta) -> None:
    """«Método tradicional» (las 5 sub-vistas de `nav.MET_ORDER`). Como
    las corridas de «Comparación», no depende del portafolio del usuario — es el caso de
    estudio fijo de la clase de Greco — así que `metodo_data()` (que sí baja historia, del
    caché casi siempre) se cachea en la sesión.
    """
    if st.session_state.get("_vd_metodo_data") is None:
        st.session_state["_vd_metodo_data"] = metodo_data()
    datos = st.session_state["_vd_metodo_data"]
    if datos is None:
        st.warning("No se pudo cargar la historia de precios del caso de estudio (ni "
                  "caché ni yfinance en vivo) — inténtalo de nuevo en unos minutos.")
        return
    # La serie mensual de los 6 escenarios (3ª matriz) se cachea aparte y con la misma
    # regla: mismo caso de estudio fijo, así que una vez por sesión basta. Clave propia y
    # no dentro de `_vd_metodo_data` porque son dos metodologías distintas (ver
    # `ui.adapters.metodo_serie_data`) y conviene que se vea que no comparten objeto.
    if st.session_state.get("_vd_metodo_serie") is None:
        st.session_state["_vd_metodo_serie"] = metodo_serie_data()
    render_metodo(ruta.vista, ruta.tema, datos, st.session_state["_vd_metodo_serie"])


def render_matriz2(ruta: Ruta) -> None:
    """«Matriz 2» — las cuatro lecciones de «La matriz» sobre el portafolio real del
    CSV cargado (traspaso 2026-08-17). Nombrada distinto a `ui.componentes.
    render_metodo_real` a propósito: dos módulos no pueden compartir nombre de función sin
    que el import de uno choque con la definición del otro.

    Sin CSV cargado, la vista no se dibuja (Decisión 5 del traspaso).
    """
    resultados = _resultados()
    if not resultados:
        st.info("Carga tu CSV para ver esta sección con datos reales.")
        return

    df = st.session_state.get("_wizard_df_clean")
    tasa_pct, pais = estado.tasa_y_pais()
    datos = metodo_real_data(resultados, df, tasa_pct, pais)
    if datos is None:
        st.warning("Ninguna posición de tu portafolio tiene datos suficientes para "
                  "esta matriz todavía.")
        return

    render_metodo_real(datos, ruta.tema)


def render_vista(ruta: Ruta) -> None:
    """Punto único de entrada: decide qué vista toca según la ruta.

    Metodología y Validación datos se activan desde el menú de 3
    puntos de la ruta (`vd_panel` en `st.session_state`, valores
    `"metodologia"`/`"validacion"`/`None`). «Otras calculadoras» vive ahora como §12 de
    Metodología (2026-08-24) — su panel propio y su botón en el menú se retiraron. Se sale
    de cualquiera de los dos paneles con el botón nativo «← Volver al análisis» o con
    cualquier otra selección
    de la ruta (`ui/chrome.py` limpia `vd_panel` al elegir) — solo un panel a la vez,
    mismo patrón que Metodología antes de que existiera el menú.
    """
    panel = st.session_state.get("vd_panel")
    if panel in ("metodologia", "validacion"):
        if st.button("← Volver al análisis", key="vd_panel_volver"):
            st.session_state["vd_panel"] = None
            st.rerun()
        if panel == "metodologia":
            # Mismo caché de sesión que `render_metodo_tradicional` (`_vd_metodo_data`):
            # § 9 «Anualizar bien» cita el mismo caso de estudio que «Método tradicional»,
            # así que reutiliza la corrida en vez de bajar la historia dos veces. `None`
            # (sin caché ni yfinance en vivo) degrada con gracia dentro del componente —
            # no hay banner aquí porque Metodología no depende de que esto cargue.
            if st.session_state.get("_vd_metodo_data") is None:
                st.session_state["_vd_metodo_data"] = metodo_data()
            render_metodologia(ruta.tema, anchor=st.session_state.get("vd_metodologia_anchor"),
                                datos=st.session_state["_vd_metodo_data"])
        elif panel == "validacion":
            render_validacion_datos(_resultados())
        return
    # Sin archivo (entrada «¿Sin archivo?» de la carga) la ruta no tiene otra vuelta a la
    # hoja de carga; Riesgo dibuja el botón él mismo, debajo de su línea.
    if ruta.categoria != riesgo.CAT_CLAVE and riesgo.sin_archivo():
        riesgo.boton_subir_archivo()
    if ruta.categoria in nav.CATS and ruta.etf:
        if ruta.vista == nav.VISTA_CON_ETF:
            render_cash_flow(ruta)
            return
        if ruta.vista == "hoja":
            render_hoja_excel(ruta)
            return
        if ruta.vista == "salud":
            render_salud_nav(ruta)
            return
    if ruta.categoria == "comparacion":
        render_vista_comparacion(ruta)
        return
    if ruta.categoria == "metodo" and ruta.vista == "matriz2":
        render_matriz2(ruta)
        return
    if ruta.categoria == "metodo" and ruta.vista in nav.MET_ORDER:
        render_metodo_tradicional(ruta)
        return
    if ruta.categoria == heredadas.CAT_CLAVE:
        heredadas.render_vista(ruta.vista, ruta)
        return
    if ruta.categoria == riesgo.CAT_CLAVE:
        riesgo.render_vista(ruta.vista, ruta)
        return
    if ruta.categoria == impuestos.CAT_CLAVE:
        impuestos.render_vista(ruta.vista, ruta)
        return
    render_placeholder(ruta)
