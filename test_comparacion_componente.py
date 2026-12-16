"""El componente de «Comparación» (`ui/componentes/comparacion.html`) hace lo que dice.

El `<script>` entero corre en Node contra un documento de juguete, con un dato inventado en el
que **cada combinación vale un número distinto**: si la pantalla leyera la corrida de otro
impuesto, otro porcentaje u otro día de inicio, saldría otra cifra. Lo que depende del
navegador (ancho, alto, que nada se mueva) va aparte con Playwright y se salta sin él.
"""
import json
import os
import re
import shutil
import subprocess

import pytest

from ui import componentes

_RUTA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui", "componentes",
                     "comparacion.html")
_node = pytest.mark.skipif(shutil.which("node") is None, reason="sin node no corre el componente")

PCTS = (0, 25, 60, 90, 100)
FONDOS = {"SMH": "etf", "MSTY": "ym", "NVDY": "ym", "CHPY": "ym", "MSTR": "acc"}
INICIO = {"SMH": "2024-01-10", "MSTY": "2024-02-22", "NVDY": "2024-01-10", "CHPY": "2025-04-03",
          "MSTR": "2024-01-10"}
PAISES = [["Estados Unidos", "EE. UU.", 0, False], ["México", "México", 10, True],
          ["Chile", "Chile", 15, True], ["Colombia", "Colombia", 30, False],
          ["Otros LATAM", "otro país de Latinoamérica", 30, False]]


def _importes(dia, tk, tasa, modo, pct):
    """Invertido, efectivo y por devolver inventados: no se repiten entre combinaciones."""
    if tk == "MSTR":
        return [150.0, 0.0, 0.0]
    d, t = sorted(set(INICIO.values())).index(dia), list(FONDOS).index(tk)
    return [round(40 + 30 * t + 3 * d + tasa / 10 + pct / 100, 2),
            0.0 if pct == 100 else round(20 + t + d + tasa / 100 + (100 - pct) / 10, 2),
            round(5 + t + tasa / 100, 2) if modo == "dev" and tk in ("MSTY", "NVDY") else 0.0]


def _datos(cliente=None, **mas):
    u, s = [[100.0, 100.0], [0.0, 0.0]], {}
    for dia in sorted(set(INICIO.values())):
        s[dia] = {}
        for tk in FONDOS:
            if INICIO[tk] > dia:
                continue
            s[dia][tk] = {}
            for tasa in (0, 10, 15, 30):
                for modo in (("dev", "sin") if tasa else ("sin",)):
                    for pct in PCTS:
                        e = _importes(dia, tk, tasa, modo, pct)
                        u.append([100.0, e[0]]); u.append([0.0, e[1]]); u.append([100.0, round(sum(e), 1)])
                        s[dia][tk][f"{tasa}{modo}{pct}"] = [len(u) - 3, len(u) - 2, len(u) - 1] + e
    return {"fin": "2026-12-11", "inicio": dict(INICIO), "orden": list(FONDOS), "grupo": dict(FONDOS),
            "col": {t: "#777777" for t in FONDOS}, "sin_dividendos": ["MSTR"], "degradado": [],
            "faltantes": [], "u": u, "s": s, "general": 30, "paises": PAISES,
            "roc": {"MSTY": {"ano": 2026, "pct": 60.0, "cierre": False, "anos": {"2025": 100.0, "2026": 60.0}},
                    "NVDY": {"ano": 2025, "pct": 45.0, "cierre": True, "anos": {"2025": 45.0}}},
            "ejemplo": {"base": "MSTY", "cmp": ["SMH"]}, "cliente": cliente, **mas}


def _cliente(**mas):
    return {"mios": ["NVDY", "MSTY", "SMH"], "fuera": ["YMAX"], "caidos": [], "base": "NVDY",
            "pct": {"NVDY": 90, "MSTY": 25}, "pct_cuenta": 60, "pais": "México", "derecho": 10,
            "tasa": 10, **mas}


_MUNDO = r"""
const DE_JUGUETE = {}, oye = {};
function nodo(id) {
  const c = new Set();
  return { id, innerHTML: "", textContent: "", value: "", className: "", clientWidth: 560, scrollTop: 0,
    offsetHeight: 100, isConnected: true, dataset: {},
    style: { setProperty() {} }, focus() {}, setAttribute() {},
    classList: { add: x => c.add(x), remove: x => c.delete(x), contains: x => c.has(x),
                 toggle: (x, v) => v ? c.add(x) : c.delete(x) },
    addEventListener(n, f) { this["on" + n] = f; }, querySelector: () => nodo("x"),
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 560, height: 300 }) };
}
const $n = id => DE_JUGUETE[id] || (DE_JUGUETE[id] = nodo(id));
global.document = { getElementById: $n, querySelector: () => null, activeElement: null,
  addEventListener: (n, f) => { oye[n] = f; } };
global.window = { addEventListener() {}, frameElement: null, innerHeight: 900 };
global.setTimeout = () => 0;
const GUARDADO = __GUARDADO__;
global.sessionStorage = { getItem(k) { if (GUARDADO === "falla") throw new Error("privada"); return GUARDADO[k] ?? null; },
                          setItem(k, v) { GUARDADO[k] = v; } };
function toca(d, en) {
  const b = { dataset: d, id: d.id || "", classList: { contains: x => x === d.clase },
              closest: s => s === "button" ? b : s === "#" + en ? $n(en) : null, focus() {}, isConnected: true };
  oye.click({ target: b });
}
function foto() {
  const o = { narra: $n("cols").classList.contains("nar"), abierta: $n("mod").classList.contains("on") };
  for (const k in DE_JUGUETE) o[k] = DE_JUGUETE[k].innerHTML || DE_JUGUETE[k].textContent;
  o.pais_v = $n("pais").value; o.acc_ver = $n("acc").style.display; o.mod = $n("caja").innerHTML;
  return o;
}
"""


def _correr(datos, pasos=(), guardado=None):
    """Monta el componente, da los `pasos` y devuelve una foto tras cada uno (la 0, al abrir).
    Un paso es `("tax"|"re"|"base"|"cmp"|"mod", valor)`, `("pais", país)` o `("acc", "")`."""
    html = open(_RUTA, encoding="utf-8").read()
    guion = html[html.index("<script>") + 8:html.index("</script>")]
    assert guion.count("{{DATA_JSON}}") == 1
    guion = guion.replace("{{DATA_JSON}}", componentes._json(datos, ensure_ascii=False))
    js = {"tax": lambda v: f'toca({{x:{json.dumps(v)}}}, "tax")', "re": lambda v: f'toca({{r:{json.dumps(v)}}}, "re")',
          "base": lambda v: f'toca({{t:{json.dumps(v)}}}, "base")', "cmp": lambda v: f'toca({{t:{json.dumps(v)}}}, "cmp")',
          "acc": lambda v: 'toca({id:"acc"}, "")',
          "mod": lambda v: f'toca({json.dumps({"m": v[0], "k": v[1]})}, "")',
          "pais": lambda v: f'$n("pais").value = {json.dumps(v)}; $n("pais").onchange()'}
    prog = (_MUNDO.replace("__GUARDADO__", json.dumps(guardado or {})) + guion + "\nconst F = [foto()];\n"
            + "".join(f"{js[q](v)}; F.push(foto());\n" for q, v in pasos)
            + "console.log(JSON.stringify({F, GUARDADO}));")
    r = subprocess.run(["node", "-"], input=prog, capture_output=True, text=True)
    assert r.returncode == 0, f"el componente reventó:\n{r.stderr[-1500:]}"
    return json.loads(r.stdout)


def _fotos(datos, *pasos):
    return _correr(datos, pasos)["F"]


def _limpio(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


def _usd(v):
    return ("−$" if v < 0 else "$") + f"{abs(v):,.2f}"


def _espera(foto, base, rival, dia, clave):
    """La tarjeta de arriba lee la corrida `clave` desde `dia` para los dos, y la resta es esa."""
    m = re.fullmatch(r"(\d+)(dev|sin)(\d+)", clave)
    b, r = (_importes(dia, t, int(m[1]), m[2], int(m[3])) for t in (base, rival))
    ver = _limpio(foto["ver"])
    dif = round(sum(b), 2) - round(sum(r), 2)
    assert f"{base} frente a {rival}" in ver, ver
    assert ("" if dif < 0 else "+") + _usd(dif) in ver, (clave, dif, ver)
    assert _usd(sum(b)) in ver and _usd(sum(r)) in ver, (clave, ver)
    assert f"{_usd(b[0])} invertidos" in ver, ver
    if b[1]:
        assert f"{_usd(b[1])} en efectivo" in ver, ver
    if b[2]:
        assert f"{_usd(b[2])} por devolver" in ver, ver


# ── Con qué caso abre ─────────────────────────────────────────────────────────────────

@_node
def test_sin_archivo_abre_en_el_ejemplo():
    f, = _fotos(_datos())
    assert f["tag"] == "Caso de ejemplo" and f["acc_ver"] == "none"
    _espera(f, "MSTY", "SMH", "2024-02-22", "30dev100")
    assert "Carga tu archivo" in f["que"]
    assert "Como tú: carga tu archivo" in f["re"] and "disabled" in f["re"]


@_node
def test_con_archivo_abre_con_sus_fondos_su_retencion_y_su_reinversion():
    f, = _fotos(_datos(_cliente()))
    assert f["tag"] == "Tu caso" and f["acc"] == "Ver ejemplo"
    _espera(f, "NVDY", "MSTY", "2024-02-22", "10dev90")
    assert "Como tú: 90%" in f["re"]
    assert f["why"] == ("Pagas impuestos en México: por el tratado te retienen 10%. Como NVDY paga ROC, "
                        "una parte vuelve.")
    assert f["whyre"] == ("De lo que te llega, 90% compra más NVDY y 10% te queda en efectivo. Es tu "
                          "promedio, no tus fechas exactas.")


@_node
def test_si_le_aplican_mas_de_lo_que_le_toca_usa_lo_que_le_aplican_y_lo_dice():
    f, g = _fotos(_datos(_cliente(tasa=30)), ("pais", "México"))
    _espera(f, "NVDY", "MSTY", "2024-02-22", "30dev90")
    assert f["why"] == ("Te están reteniendo 30%. Por el tratado de México te corresponde 10%. "
                        "Mostramos lo que te aplican hoy.")
    assert ">México · 10%<" in f["pais"], "tiene que poder ver cómo le iría con su tratado"
    _espera(g, "NVDY", "MSTY", "2024-02-22", "10dev90")


@_node
def test_sin_pais_usa_la_tasa_general_y_lo_dice():
    f, = _fotos(_datos(_cliente(pais=None, derecho=None, tasa=30)))
    assert f["tag"] == "Tu caso, falta tu país"
    assert f["why"].startswith("Usamos 30%, la tasa general.")
    _espera(f, "NVDY", "MSTY", "2024-02-22", "30dev90")


@_node
def test_quien_paga_en_estados_unidos_no_tiene_nra_que_elegir():
    f, g = _fotos(_datos(_cliente(pais="Estados Unidos", derecho=0, tasa=0)), ("pais", "Colombia"))
    _espera(f, "NVDY", "MSTY", "2024-02-22", "0sin90")
    assert f["tax"].count("disabled") == 2 and f["tax"].count("no aplica") >= 2
    _espera(g, "NVDY", "MSTY", "2024-02-22", "30dev90")
    assert "disabled" not in g["tax"]


@_node
def test_si_ninguno_de_sus_fondos_esta_conserva_sus_condiciones():
    f, = _fotos(_datos(_cliente(mios=[], base=None, pct={}, pct_cuenta=60, fuera=["YMAX"])))
    assert f["tag"] == "Con tus condiciones"
    _espera(f, "MSTY", "SMH", "2024-02-22", "10dev60")


@_node
def test_si_nunca_ha_cobrado_dividendos_no_se_inventa_su_porcentaje():
    f, = _fotos(_datos(_cliente(pct={}, pct_cuenta=None)))
    assert "Como tú: aún sin dividendos" in f["re"] and "disabled" in f["re"]
    _espera(f, "NVDY", "MSTY", "2024-02-22", "10dev100")


# ── Al elegir, cada cifra sale de la corrida que toca ─────────────────────────────────

@_node
def test_cada_impuesto_y_cada_reinversion_leen_su_corrida():
    pasos, claves = [], []
    for pais, tasa in (("Colombia", 30), ("Chile", 15)):
        pasos.append(("pais", pais)); claves.append(None)
        for x in ("dev", "sin", "libre"):
            pasos.append(("tax", x)); claves.append(None)
            for r, pct in (("todo", 100), ("parte", 90), ("nada", 0)):
                pasos.append(("re", r))
                claves.append((f"0sin{pct}" if x == "libre" else f"{tasa}{x}{pct}"))
    fotos = _fotos(_datos(_cliente()), *pasos)[1:]
    vistas = set()
    for foto, clave in zip(fotos, claves):
        if clave:
            _espera(foto, "NVDY", "MSTY", "2024-02-22", clave)
            assert foto["tag"] == "Explorando", clave
            vistas.add(clave)
    assert len(vistas) == 15


@_node
def test_un_comparador_mas_nuevo_mueve_el_inicio_de_todos():
    antes, con, sin = _fotos(_datos(_cliente()), ("cmp", "CHPY"), ("cmp", "CHPY"))
    assert antes["grat"] == "$100 desde feb 2024, cuando nació MSTY"
    assert con["grat"] == "$100 desde abr 2025, cuando nació CHPY"
    _espera(con, "NVDY", "CHPY", "2025-04-03", "10dev90")
    assert "el mejor de los que comparas" in con["ver"]
    _espera(sin, "NVDY", "MSTY", "2024-02-22", "10dev90")


@_node
def test_el_titulo_no_atribuye_el_inicio_a_un_fondo_cuando_es_el_suyo():
    f, = _fotos(_datos())
    assert f["grat"] == "$100 desde feb 2024"


@_node
def test_al_mirar_otro_fondo_suyo_cambia_su_porcentaje():
    _, f = _fotos(_datos(_cliente()), ("base", "MSTY"))
    _espera(f, "MSTY", "NVDY", "2024-02-22", "10dev25")
    assert "Como tú: 25%" in f["re"] and f["tag"] == "Tu caso"


@_node
def test_con_un_fondo_que_no_tiene_usa_el_promedio_de_su_cuenta_y_lo_dice():
    _, f = _fotos(_datos(_cliente()), ("base", "CHPY"))
    _espera(f, "CHPY", "MSTY", "2025-04-03", "10dev60")
    assert f["whyre"].endswith("Es el promedio de tu cuenta: no tienes CHPY.")
    assert f["tag"] == "Explorando"


@_node
def test_ver_ejemplo_no_usa_nada_de_su_archivo_y_volver_lo_recupera():
    _, ej, mio = _fotos(_datos(_cliente()), ("acc", ""), ("acc", ""))
    _espera(ej, "MSTY", "SMH", "2024-02-22", "30dev100")
    assert (ej["tag"], ej["acc"]) == ("Caso de ejemplo", "Volver a mi caso")
    assert "YMAX" not in ej["base"] + ej["cmp"]
    _espera(mio, "NVDY", "MSTY", "2024-02-22", "10dev90")
    assert mio["tag"] == "Tu caso"


@_node
def test_si_estaba_explorando_el_boton_lo_devuelve_a_su_caso():
    _, ex, mio = _fotos(_datos(_cliente()), ("tax", "sin"), ("acc", ""))
    assert ex["acc"] == "Volver a mi caso" and mio["tag"] == "Tu caso"
    _espera(mio, "NVDY", "MSTY", "2024-02-22", "10dev90")


@_node
def test_mirar_otro_pais_avisa_que_no_cambia_el_suyo():
    _, f = _fotos(_datos(_cliente()), ("pais", "Colombia"))
    assert f["why"] == ("Así le iría a quien paga impuestos en Colombia: le retienen 30%. Tu país no "
                        "cambia en la app.")


@_node
def test_sin_comparador_no_se_inventa_una_resta():
    _, _, f = _fotos(_datos(_cliente()), ("cmp", "MSTY"), ("cmp", "SMH"))
    ver = _limpio(f["ver"])
    assert "Enciende un fondo en «Comparar con»." in ver and "frente a" not in ver


# ── La frase y el dólar ───────────────────────────────────────────────────────────────

@_node
def test_la_frase_dice_que_cambio_capital_por_efectivo_solo_si_quedo_menos_de_100():
    """MSTY queda con menos de $100 invertidos; CHPY, con más."""
    _, menos, mas, nada = _fotos(_datos(_cliente()), ("base", "MSTY"), ("base", "CHPY"), ("re", "todo"))
    assert "cambiaste capital por efectivo" in menos["ver"]
    assert "cambiaste capital" not in mas["ver"] and "en efectivo." in mas["ver"]
    assert "hoy valen" in nada["ver"] and "en efectivo" not in nada["ver"]


def _centavos(foto):
    return [round(float(x) * 100) for x in re.findall(r"<b>\$([\d.]+)</b>", foto["unol"])]


@_node
def test_las_cuatro_partes_del_dolar_son_las_de_la_cuenta_a_mano():
    """MSTY al 30 % con 60 % de ROC: 0,70 llegan; vuelven 0,18; 0,12 se quedan. Al 10 % con
    NVDY (45 % ROC) y reinvirtiendo 90 %: 0,81 + 0,09 llegan; 4,5 y 5,5 se reparten 0,10."""
    ej, sin, libre = _fotos(_datos(), ("tax", "sin"), ("tax", "libre"))
    assert _centavos(ej) == [70, 0, 18, 12]
    assert _centavos(sin) == [70, 0, 0, 30]
    assert _centavos(libre) == [100, 0, 0, 0]
    mio, = _fotos(_datos(_cliente()))
    c = _centavos(mio)
    assert c[:2] == [81, 9] and sorted(c[2:]) in ([4, 6], [5, 5]) and sum(c) == 100


@_node
def test_las_cuatro_partes_suman_un_dolar_en_todos_los_casos():
    pasos = [(q, v) for p in ("México", "Chile", "Colombia") for x in ("dev", "sin", "libre")
             for r in ("todo", "parte", "nada") for q, v in (("pais", p), ("tax", x), ("re", r))]
    for base in ("NVDY", "MSTY", "SMH"):
        for f in _fotos(_datos(_cliente(tasa=30)), ("base", base), *pasos)[1:]:
            assert sum(_centavos(f)) == 100, (base, f["unol"])


@_node
def test_un_fondo_sin_dividendos_lo_dice_en_vez_de_repartir_un_dolar():
    f, = _fotos(_datos(_cliente(mios=["MSTR", "SMH"], base="MSTR", pct={}, pct_cuenta=60)))
    assert f["unot"] == "MSTR no paga dividendos" and sum(_centavos(f)) == 0
    assert "aquí no hay nada que retener" in f["why"]
    assert "reinvertir o cobrar le da lo mismo" in f["whyre"]


@_node
def test_el_roc_dice_si_es_el_cierre_del_ano_o_una_estimacion():
    _, msty = _fotos(_datos(_cliente()), ("base", "MSTY"))
    assert "Con el ROC de MSTY en 2026: 60%, estimado porque el año sigue abierto" in msty["unor"]
    nvdy, = _fotos(_datos(_cliente()))
    assert "Con el ROC de NVDY en 2025: 45%, del cierre del año" in nvdy["unor"]


# ── Lo que no se puede comparar ───────────────────────────────────────────────────────

HOSTIL = '<img src=x onerror="alert(1)">&\''


@_node
def test_el_fondo_que_la_vista_no_maneja_sale_apagado_y_dice_por_que():
    _, f = _fotos(_datos(_cliente()), ("mod", ["nova", "YMAX"]))
    assert 'class="ch off"' in f["base"] and "YMAX" in f["base"] and "YMAX" in f["cmp"]
    assert 'data-t="YMAX"' not in f["base"] + f["cmp"], "no se puede elegir: no hay corrida"
    assert f["abierta"] and "YMAX todavía no se puede comparar" in f["mod"]
    assert "historial de 5 fondos y acciones" in f["mod"]


@_node
def test_muchos_fondos_fuera_se_resumen():
    _, f = _fotos(_datos(_cliente(fuera=[f"F{i}" for i in range(12)])), ("mod", ["novas", "+6"]))
    assert f["base"].count('class="ch off"') == 7 and "+6" in f["base"]
    assert "F11" not in f["base"] and "F11" in f["mod"]


@_node
def test_un_simbolo_del_archivo_se_pinta_como_texto():
    datos = _datos(_cliente(fuera=[HOSTIL]))
    fotos = _fotos(datos, ("mod", ["nova", HOSTIL]), ("mod", ["novas", ""]))
    for f in fotos:
        for clave in ("base", "cmp", "mod"):
            assert "<img" not in f[clave], clave
            assert 'onerror="' not in f[clave], clave
    assert "&#60;img" in fotos[0]["base"] and "&#60;img" in fotos[1]["mod"]


@_node
def test_un_fondo_suyo_que_no_cargo_se_dice_con_los_suyos():
    datos = _datos(_cliente(mios=["NVDY", "MSTY"], caidos=["SMH"]), faltantes=["SMH", "XLK"],
                   degradado=["NVDY"])
    datos["orden"].remove("SMH")
    f, g = _fotos(datos, ("mod", ["falta", "SMH"]))
    tuyos, otros = f["cmp"].split("<span>Otros</span>")
    assert "SMH" in tuyos and "XLK" in otros and "XLK" not in tuyos
    assert "SMH no cargó hoy" in g["mod"]
    assert f["avisos"].startswith("Los precios de NVDY se leyeron de la fuente de respaldo")


@_node
@pytest.mark.parametrize("cliente", [None, _cliente(), _cliente(tasa=30), _cliente(pct={}, pct_cuenta=None),
                                     _cliente(pais=None, derecho=None, tasa=30), _cliente(mios=[], base=None)])
def test_todas_las_explicaciones_se_escriben_sin_huecos(cliente):
    mods = [("mod", [m, "YMAX"]) for m in ("imp", "libre", "dev", "sin", "re", "rtodo", "rparte", "rnada",
                                           "uno", "calc", "nova", "novas", "falta")]
    pasos = mods + [("tax", "sin"), ("re", "nada")] + mods + [("base", "CHPY"), ("tax", "libre")] + mods
    for paso, f in zip(pasos, _fotos(_datos(cliente), *pasos)[1:]):
        todo = " ".join(str(v) for v in f.values())
        assert not re.search(r"NaN|undefined|Infinity|\[object|>null", todo), (paso, todo[:400])
        if paso[0] == "mod":
            assert f["abierta"] and len(_limpio(f["mod"])) > 60, paso


@_node
def test_la_tabla_por_pais_cuadra_retienen_menos_vuelve_igual_a_pagas():
    _, f = _fotos(_datos(_cliente()), ("mod", ["dev", ""]))
    filas = re.findall(r"<td>\$([\d.]+)</td><td>\$([\d.]+)</td><td>\$([\d.]+)</td>", f["mod"])
    assert len(filas) == 4
    for retienen, vuelve, pagas in filas:
        assert round(float(retienen) - float(vuelve), 2) == float(pagas)


@_node
@pytest.mark.parametrize("mod", ["re", "rtodo", "rparte", "rnada"])
def test_la_tabla_de_reinversion_trae_las_tres_corridas_no_la_elegida(mod):
    _, _, f = _fotos(_datos(_cliente()), ("tax", "sin"), ("mod", [mod, ""]))
    filas = re.findall(r"<tr><td>([^<$]+)</td><td>([^<]+)</td><td>([^<]+)</td><td>([^<]+)</td></tr>", f["mod"])
    esperadas = [(n, *(_usd(v) for v in (i, c, i + c))) for n, (i, c, _) in (
        (n, _importes("2024-02-22", "NVDY", 10, "sin", p))
        for n, p in (("Reinvirtiendo todo", 100), ("Como tú: 90%", 90), ("Cobrando todo", 0)))]
    assert filas == esperadas


# ── La entrada ────────────────────────────────────────────────────────────────────────

@_node
def test_se_anima_una_vez_por_caso():
    primera = _correr(_datos(_cliente()), [("tax", "sin")])
    assert primera["F"][0]["narra"] is True
    assert primera["F"][1]["narra"] is False, "al elegir una opción no se anima otra vez"
    assert _correr(_datos(_cliente()), guardado=primera["GUARDADO"])["F"][0]["narra"] is False
    otro = _correr(_datos(_cliente(tasa=30)), guardado=primera["GUARDADO"])
    assert otro["F"][0]["narra"] is True, "declaró su país: es otro caso"


@_node
def test_en_ventana_privada_sale_ya_puesta_y_no_revienta():
    assert _correr(_datos(), guardado="falla")["F"][0]["narra"] is False


def test_la_grafica_no_se_dibuja_avanzando_y_respeta_el_movimiento_reducido():
    """La guía: una línea que se traza se lee como el dinero avanzando, y aquí ya está completa."""
    html = open(_RUTA, encoding="utf-8").read()
    css = html[:html.index("<script>")]
    assert "dashoffset" not in css and not re.search(r"\.nar[^{]*(svg|#svg|\.gra)", css)
    reducido = re.search(r"@media \(prefers-reduced-motion:\s*reduce\)\s*\{(.*?\})\}", css, re.S)
    assert reducido and ".nar *" in reducido[1] and "animation:none!important" in reducido[1]


# ── En un navegador: cabe y no se mueve ───────────────────────────────────────────────

_MEDIR = """async () => {
  const $ = i => document.getElementById(i), q = s => [...document.querySelectorAll(s)];
  const alto = {}, out = { ancho: 0, rotulos: [], n: 0, alto: 0 };
  const mira = d => { out.n++;
    out.ancho = Math.max(out.ancho, document.documentElement.scrollWidth - innerWidth);
    out.alto = Math.max(out.alto, document.body.scrollHeight);
    for (const t of q('#svg text')) { const b = t.getBBox();
      if (b.x < -.5 || b.x + b.width > $('svg').clientWidth + .5) out.rotulos.push([d, t.textContent]); }
    for (const i of ['ver', 'why', 'whyre', 'unor', 'tax', 're']) {
      (alto[i] = alto[i] || new Set()).add(Math.round($(i).getBoundingClientRect().height)); } };
  const clic = s => { const e = document.querySelector(s); if (e && !e.disabled) { e.click(); return true; } };
  mira('inicio');
  for (const b of q('#base [data-t]').map(e => e.dataset.t)) { clic(`#base [data-t="${b}"]`);
    for (const p of q('#pais option').map(o => o.value)) {
      $('pais').value = p; $('pais').dispatchEvent(new Event('change'));
      for (const x of ['libre', 'dev', 'sin']) if (clic(`#tax [data-x="${x}"]`))
        for (const r of ['todo', 'parte', 'nada']) if (clic(`#re [data-r="${r}"]`)) mira([b, p, x, r].join('/')); } }
  out.alturas = Object.fromEntries(Object.entries(alto).map(([k, v]) => [k, [...v]]));
  return out; }"""


@pytest.fixture(scope="module")
def navegador():
    sync_api = pytest.importorskip("playwright.sync_api")
    try:
        pw = sync_api.sync_playwright().start()
        nav = pw.chromium.launch()
    except Exception as error:
        pytest.skip(f"Chromium no disponible: {error}")
    yield nav
    nav.close()
    pw.stop()


def _pagina(navegador, ancho, cliente):
    html = componentes._con_tema(componentes._plantilla("comparacion.html"), "Claro")
    html = html.replace("{{DATA_JSON}}", componentes._json(_datos(cliente), ensure_ascii=False))
    p = navegador.new_page(viewport={"width": ancho, "height": 1000}, reduced_motion="reduce")
    errores = []
    p.on("pageerror", lambda e: errores.append(str(e)))
    p.set_content(html)
    p.wait_for_timeout(200)
    return p, errores


@pytest.mark.parametrize("ancho", [860, 343, 288])
def test_nada_se_sale_ni_se_mueve_al_cambiar_de_opcion(navegador, ancho):
    p, errores = _pagina(navegador, ancho, _cliente(tasa=30))
    m = p.evaluate(_MEDIR)
    p.close()
    assert errores == [] and m["n"] > 150
    assert m["ancho"] <= 0, f"se sale {m['ancho']}px por el lado"
    assert m["rotulos"] == []
    assert m["alto"] <= componentes.ALTO_COMPARACION, "no cabe en el alto de respaldo"
    if ancho >= 343:
        movidos = {k: v for k, v in m["alturas"].items() if len(v) > 1}
        assert movidos == {}, f"cambian de alto entre opciones: {movidos}"


def test_en_escritorio_van_dos_columnas_y_en_el_telefono_una(navegador):
    """El iframe de escritorio mide 860 px; con el quiebre ahí mismo, se quedaba en una."""
    for ancho, columnas in ((860, 2), (343, 1)):
        p, _ = _pagina(navegador, ancho, None)
        n = p.evaluate("() => getComputedStyle(document.getElementById('cols')).gridTemplateColumns.split(' ').length")
        p.close()
        assert n == columnas, (ancho, n)


def test_la_explicacion_se_cierra_con_escape_y_devuelve_el_foco(navegador):
    p, errores = _pagina(navegador, 860, _cliente())
    p.click('[data-m="dev"]')
    assert p.evaluate("() => document.getElementById('mod').classList.contains('on')")
    p.keyboard.press("Escape")
    assert p.evaluate("() => [document.getElementById('mod').classList.contains('on'), "
                      "document.activeElement.dataset.m]") == [False, "dev"]
    p.close()
    assert errores == []
