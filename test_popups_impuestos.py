"""Las ventanitas ⓘ de Impuestos se abren donde se ven (2026-12-30).

El componente vive en un iframe tan alto como su contenido, y ahí un `position: fixed` centrado
se centra en TODO el iframe, no en la pantalla. Medido en la app con el código anterior, tocando
los 9 ⓘ con la página arriba, en medio y abajo y un solo desplegable abierto: 18 de 27 salían
cortadas o fuera de la vista en el teléfono (375×812) y 15 de 27 en el escritorio (1280×800).

Dos capas: Node con un DOM de juguete que coloca la caja como lo haría el CSS (es la que corre en
el CI, donde no hay Chromium) y el componente de verdad en Chromium, si está instalado.
"""
import json

import pytest

from test_vista_impuestos_render import _D, _corre_node, _node, _primer_script
from ui import componentes

# Los nueve ⓘ que pinta `_D`, que recorre todas las ramas de la vista.
_CUANTOS = 9

_HARNESS = r"""
var CASO = __CASO__, store = {}, gatillos = {}, delDocumento = {}, foco = null;
function _el(id) {
  var e = { id: id, innerHTML: "", _attrs: {}, _clases: [], _oye: {}, style: {}, scrollTop: 0,
    setAttribute: function (k, v) { e._attrs[k] = String(v); },
    getAttribute: function (k) { return (k in e._attrs) ? e._attrs[k] : null; },
    removeAttribute: function (k) { delete e._attrs[k]; },
    hasAttribute: function (k) { return k in e._attrs; },
    addEventListener: function (t, f) { (e._oye[t] = e._oye[t] || []).push(f); },
    focus: function (o) { foco = { id: id, preventScroll: !!(o && o.preventScroll) }; },
    closest: function (s) { return s === "[data-tip]" && "data-tip" in e._attrs ? e : null; },
    remove: function () {} };
  e.classList = {
    add: function (c) { if (e._clases.indexOf(c) < 0) e._clases.push(c); },
    remove: function (c) { e._clases = e._clases.filter(function (x) { return x !== c; }); },
    contains: function (c) { return e._clases.indexOf(c) >= 0; },
    toggle: function (c, si) { if (si === undefined) si = !e.classList.contains(c);
      if (si) e.classList.add(c); else e.classList.remove(c); } };
  return e;
}
function marcado() { return Object.keys(store).map(function (k) { return store[k].innerHTML; }).join(""); }
function dame(id) { if (!store[id]) store[id] = _el(id); return store[id]; }
function ventanita(id) {
  if (marcado().indexOf('id="' + id + '"') < 0) return null;
  var m = dame(id);
  if (!m._caja && !/-close$/.test(id)) {
    m._caja = _el(id + "-caja");
    Object.defineProperty(m._caja, "offsetHeight", { get: function () {
      if (!m.classList.contains("open")) return 0;
      var tope = m._caja.style.maxHeight ? parseFloat(m._caja.style.maxHeight) : 0.88 * CASO.iframe;
      return Math.min(CASO.natural, tope); } });
    m.querySelector = function (s) {
      return s === ".imp-modal-box" ? m._caja : s === ".imp-modal-close" ? ventanita(id + "-close") : null; };
  }
  return m;
}
function gatillo(tip) { var g = _el("tip-" + tip); g.setAttribute("data-tip", tip); return g; }
globalThis.document = {
  getElementById: function (id) { return /^modal-/.test(id) ? ventanita(id) : dame(id); },
  addEventListener: function (t, f) { (delDocumento[t] = delDocumento[t] || []).push(f); },
  querySelectorAll: function (s) {
    var tip = (/^\[data-tip="([\w-]+)"\]$/.exec(s) || [])[1];
    if (!tip || marcado().indexOf('data-tip="' + tip + '"') < 0) return [];
    return [gatillos[tip] = gatillos[tip] || gatillo(tip)]; },
  createElement: function () { return _el("el"); },
  createElementNS: function (n, t) { return _el("svg-" + t); } };
globalThis.window = { innerHeight: CASO.iframe };
Object.defineProperty(window, "frameElement", { get: function () {
  if (CASO.ajeno) throw new Error("cross-origin");
  return { getBoundingClientRect: function () { return { top: CASO.empieza, bottom: CASO.empieza + CASO.iframe }; },
           ownerDocument: { defaultView: { innerHeight: CASO.ventana } } }; } });
__SCRIPT__
function avisa(e, tipo, extra) {
  var parado = false, ev = Object.assign({ target: e, stopPropagation: function () { parado = true; },
                                           preventDefault: function () {} }, extra);
  if (e) (e._oye[tipo] || []).slice().forEach(function (f) { f(ev); });
  if (!parado) (delDocumento[tipo] || []).slice().forEach(function (f) { f(ev); });
}
function abiertas() { return Object.keys(store).filter(function (k) {
  return /^modal-/.test(k) && store[k].classList.contains("open"); }); }
/* `.imp-modal`: fija, de lado a lado del iframe, 20 px de margen y la caja centrada en flex. */
function caja(m) {
  var alto = m._caja.offsetHeight, margen = m.style.paddingTop ? parseFloat(m.style.paddingTop) : 20;
  var y = m.style.alignItems === "flex-start" ? margen : margen + (CASO.iframe - margen - 20 - alto) / 2;
  return { alto: alto, y: y, arriba: CASO.empieza + y, abajo: CASO.empieza + y + alto };
}
var tips = [], re = /data-tip="([\w-]+)"/g, x, html = marcado();
while ((x = re.exec(html))) if (tips.indexOf(x[1]) < 0) tips.push(x[1]);
var out = { tips: tips, ventanitas: (html.match(/class="imp-modal"/g) || []).length, filas: [] };
tips.forEach(function (tip) {
  ["directo", "repintado"].forEach(function (via) {
    var m = ventanita("modal-" + tip);
    if (!m) { out.filas.push({ tip: tip, via: via, abiertas: [] }); return; }
    foco = null; m.style = {}; m._caja.style = {}; m._caja.scrollTop = 300;
    avisa(via === "directo" ? gatillos[tip] : gatillo(tip), "click");
    var f = { tip: tip, via: via, abiertas: abiertas(), foco: foco, scroll: m._caja.scrollTop, caja: caja(m) };
    if (via === "directo") avisa(ventanita("modal-" + tip + "-close"), "click");
    else avisa(null, "keydown", { key: "Escape" });
    f.trasCerrar = abiertas();
    out.filas.push(f);
  });
});
console.log(JSON.stringify(out));
"""

# Dónde empieza el iframe respecto a la ventana (negativo: ya se bajó), cuánto mide, cuánto mide
# la ventana y el alto de la ventanita sin límites. Alturas medidas en la app el 30-dic.
_CASOS = {
    "teléfono, sin bajar": dict(empieza=246, iframe=1984, ventana=812, natural=297),
    "teléfono, sin bajar y más alta que lo que queda encima": dict(empieza=246, iframe=1984, ventana=812, natural=465),
    "teléfono, a media página": dict(empieza=-1500, iframe=6144, ventana=812, natural=373),
    "teléfono, la más alta (no cabe entera)": dict(empieza=-2600, iframe=6144, ventana=812, natural=895),
    "teléfono, al final de la página": dict(empieza=600 - 6144, iframe=6144, ventana=812, natural=465),
    "teléfono apaisado": dict(empieza=-900, iframe=2600, ventana=375, natural=465),
    "escritorio": dict(empieza=-700, iframe=3000, ventana=800, natural=338),
    "ventana más alta que el iframe": dict(empieza=180, iframe=900, ventana=1300, natural=895),
}


def _abrir_todas(caso, d=None):
    js = _primer_script().replace("{{DATA_JSON}}", json.dumps(_D if d is None else d, ensure_ascii=False))
    r = _corre_node(_HARNESS.replace("__CASO__", json.dumps(caso)).replace("__SCRIPT__", js))
    assert r.returncode == 0, f"el <script> de Impuestos reventó:\n{r.stderr}"
    return json.loads(r.stdout.strip().splitlines()[-1])


def _exigir_las_nueve(tips, ventanitas):
    assert len(tips) == ventanitas == _CUANTOS, (
        f"{len(tips)} ⓘ y {ventanitas} ventanitas; se esperaban {_CUANTOS}: si añadiste o quitaste "
        "una a propósito, actualiza el número")


@_node
@pytest.mark.parametrize("nombre", list(_CASOS))
def test_cada_ventanita_cabe_en_lo_que_se_ve(nombre):
    """`repintado` es un ⓘ redibujado después de cablear: solo lo oye el manejador del documento."""
    caso = _CASOS[nombre]
    out = _abrir_todas(caso)
    _exigir_las_nueve(out["tips"], out["ventanitas"])
    assert len(out["filas"]) == 2 * _CUANTOS
    for f in out["filas"]:
        quien = f"{nombre} · {f['tip']} ({f['via']})"
        assert f["abiertas"] == [f"modal-{f['tip']}"], f"{quien}: abre {f['abiertas']}"
        c = f["caja"]
        assert c["alto"] >= min(caso["natural"], 300), f"{quien}: caja de {c['alto']} px, no se lee"
        assert 0 <= c["arriba"] and c["abajo"] <= caso["ventana"], (
            f"{quien}: sale en {c['arriba']:.0f}..{c['abajo']:.0f} de una ventana de {caso['ventana']}")
        assert 0 <= c["y"] and c["y"] + c["alto"] <= caso["iframe"], f"{quien}: el iframe la recorta"
        if caso["empieza"] <= 0 and caso["empieza"] + caso["iframe"] >= caso["ventana"]:
            assert abs(c["arriba"] + c["abajo"] - caso["ventana"]) <= 1, f"{quien}: no queda centrada"


@_node
def test_al_abrir_va_el_foco_a_la_equis_sin_mover_la_pagina_y_se_puede_cerrar():
    out = _abrir_todas(_CASOS["teléfono, a media página"])
    _exigir_las_nueve(out["tips"], out["ventanitas"])
    for f in out["filas"]:
        assert f["foco"] == {"id": f"modal-{f['tip']}-close", "preventScroll": True}, f
        assert f["scroll"] == 0, f"{f['tip']}: al reabrirla sale por donde se dejó de leer"
        assert f["trasCerrar"] == [], f"{f['tip']} ({f['via']}): no se cierra"


@_node
def test_sin_acceso_al_iframe_la_ventanita_se_abre_igual():
    """Abierto suelto o desde otro dominio, `frameElement` lanza: se queda el centrado del CSS."""
    out = _abrir_todas(dict(_CASOS["escritorio"], ajeno=True))
    _exigir_las_nueve(out["tips"], out["ventanitas"])
    assert all(f["abiertas"] == [f"modal-{f['tip']}"] and f["foco"] for f in out["filas"])


# ── La misma pregunta, en Chromium y con el componente entero ───────────────────────────────

# Como en la app: la cabecera encima, el pie debajo, y se desplaza el contenedor, no el documento.
_PAGINA = """<!doctype html><html><body style="margin:0">
<div id="sc" style="height:100vh;overflow-y:auto"><div style="height:246px"></div>
<div style="display:flex;padding:0 16px"><iframe id="fe" style="border:0;width:100%"></iframe></div>
<div style="height:391px"></div></div></body></html>"""

_RECORRER = """async (doc) => {
  const espera = ms => new Promise(r => setTimeout(r, ms));
  const fe = document.getElementById('fe'), sc = document.getElementById('sc');
  await new Promise(r => { fe.onload = r; fe.srcdoc = doc; });
  await espera(100);
  const d = fe.contentDocument, w = fe.contentWindow, tips = [], mal = [];
  let n = 0;
  for (const todos of [false, true]) for (const t of d.querySelectorAll('[data-tip]')) {
    const tip = t.dataset.tip;
    if (!todos) tips.push(tip);
    d.querySelectorAll('details').forEach(x => { x.open = todos || x.contains(t); });
    w.__vdAjustarAlto(); await espera(10); w.__vdAjustarAlto();
    sc.scrollTop = 0;
    const g = t.getBoundingClientRect(), y0 = fe.getBoundingClientRect().top + g.top;
    const desde = Math.max(0, Math.ceil(y0 + g.height - innerHeight));
    const hasta = Math.min(sc.scrollHeight - sc.clientHeight, Math.floor(y0));
    for (let i = 0; i <= 4; i++) {
      sc.scrollTop = desde + (hasta - desde) * i / 4;
      const antes = sc.scrollTop;
      t.click(); n++;
      const abiertas = [...d.querySelectorAll('.imp-modal')].filter(m => w.getComputedStyle(m).display !== 'none');
      const m = abiertas[0], b = m && m.querySelector('.imp-modal-box').getBoundingClientRect();
      const r = fe.getBoundingClientRect(), a = m ? r.top + b.top : NaN, z = m ? r.top + b.bottom : NaN;
      if (!(abiertas.length === 1 && m.id === 'modal-' + tip && a >= -0.5 && z <= innerHeight + 0.5
            && b.top >= -0.5 && b.bottom <= w.innerHeight + 0.5 && b.height > 100 && sc.scrollTop === antes))
        mal.push(tip + (todos ? ' (todo abierto)' : '') + ' ' + Math.round(a) + '..' + Math.round(z));
      abiertas.forEach(x => x.querySelector('.imp-modal-close').click());
    }
  }
  return { tips, n, mal, ventanitas: d.querySelectorAll('.imp-modal').length };
}"""


@pytest.fixture(scope="module")
def en_chromium():
    sync_api = pytest.importorskip("playwright.sync_api")
    capturado = []
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(componentes.st, "iframe", lambda doc, height=None: capturado.append(doc))
        componentes.render_impuestos(_D, "Oscuro")
    with sync_api.sync_playwright() as pw:
        try:
            nav = pw.chromium.launch()
        except Exception as error:  # sin Chromium instalado (CI)
            pytest.skip(f"Chromium no disponible: {error}")
        out = {}
        for ancho, alto in ((375, 812), (812, 375), (1280, 800)):
            pagina = nav.new_page(viewport={"width": ancho, "height": alto})
            pagina.set_content(_PAGINA)
            out[ancho] = pagina.evaluate(_RECORRER, capturado[0])
            pagina.close()
        nav.close()
    return out


@pytest.mark.parametrize("ancho", [375, 812, 1280])
def test_en_el_navegador_se_ven_enteras_desde_cualquier_posicion(en_chromium, ancho):
    r = en_chromium[ancho]
    _exigir_las_nueve(r["tips"], r["ventanitas"])
    assert r["n"] == 2 * 5 * _CUANTOS
    assert r["mal"] == [], f"a {ancho} px, {len(r['mal'])} de {r['n']} no se ven enteras: {r['mal'][:6]}"
