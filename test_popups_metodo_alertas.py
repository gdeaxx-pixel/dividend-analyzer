"""Las ventanitas de «La matriz» y de las alertas de Portafolios se abren donde se ven (2026-12-30).

El componente vive en un iframe tan alto como su contenido, y ahí un `position: fixed` centrado se
centra en TODO el iframe, no en la pantalla. Medido en la app con el código anterior, en el motor
del iPhone a 375×812 y con la página en tres posiciones: 43 de 48 aperturas de «La matriz» salían
cortadas, y en 20 de 24 de las alertas la página saltaba o la ventanita salía cortada o apretada.

El iframe de las alertas es más bajo que su ventanita, así que no bastan los topes de Impuestos:
mientras está abierta, el iframe se alarga hasta los bordes de la pantalla. Por eso aquí se mira
también que nada se mueva, que al cerrar todo quede como estaba y que aguante girar el teléfono.

Dos capas con el mismo criterio (`_REVISAR`): Node con un DOM de juguete, que es la que corre en el
CI, y los componentes de verdad en Chromium, si está instalado.
"""
import json
import re

import pytest

from test_vigilar_data import RES, SALUD
from test_vista_impuestos_render import _SCRIPT_RE, _corre_node, _node
from ui import componentes
from ui.adapters import metodo_data, metodo_serie_data, vigilar_data

_BLOQUE = re.compile(r"  var abierta = null;\n  function alargarMarco\(.*?"
                     r"  window\.addEventListener\(\"resize\"[^\n]*\n", re.S)

# Lo que se toca en cada componente y cuántas ventanitas distintas abre.
_VISTAS = {"metodo.html": ("[data-tip], .he-bridge-hit, #tmSerieInfo", 18), "vigilar.html": (".flag", 1)}
# Encabezados que llevan `data-tip` y no explican nada: «Acción» e «Inicio».
_SIN_VENTANITA = {"tm-accion", "tm-inicio", "tm-c-accion", "tm-s-accion"}


def _bloque(nombre):
    hallados = _BLOQUE.findall(componentes._plantilla(nombre))
    assert len(hallados) == 1, f"{nombre}: {len(hallados)} copias de las funciones que colocan la ventanita"
    return hallados[0]


def test_los_dos_componentes_llevan_el_mismo_bloque():
    assert _bloque("metodo.html") == _bloque("vigilar.html"), "se corrigió uno y el otro no"


# `antes` y `ahora`: dónde empieza el contenido y dónde lo que va debajo del iframe.
_REVISAR = r"""
const caja = m => m.querySelector('.modal-box'), equis = m => m.querySelector('.modal-close');
function revisar(fe, m, pantalla, antes, ahora) {
  const f = fe.getBoundingClientRect(), c = caja(m).getBoundingClientRect(), mal = [];
  const arriba = f.top + c.top, abajo = f.top + c.bottom;
  if (!(arriba >= 19 && abajo <= pantalla - 19)) mal.push('sale en ' + Math.round(arriba) + '..' + Math.round(abajo) + ' de ' + pantalla);
  if (!(Math.abs(arriba + abajo - pantalla) <= 1)) mal.push('no queda centrada');
  if (c.top < 0 || arriba + c.height > f.bottom) mal.push('el iframe la corta');
  if (caja(m).scrollHeight > caja(m).clientHeight + 1 && c.height < pantalla - 41) mal.push('apretada: cabía más');
  if (f.top > .5 || f.bottom < pantalla - .5) mal.push('el iframe no llega a los bordes de la pantalla');
  if (f.bottom < antes.debajo - .5) mal.push('el iframe se acorta: al bajar la página queda un hueco');
  if (Math.abs(ahora.contenido - antes.contenido) > .5 || Math.abs(ahora.debajo - antes.debajo) > .5) mal.push('la página se mueve');
  return mal;
}
"""

_HARNESS = _REVISAR + r"""
const C = __CASO__, MARCADO = __MARCADO__, porId = {}, tocables = [], alGirar = [], delDocumento = {};
const px = v => parseFloat(v) || 0;
let foco = null;
function El(id) {
  const clases = new Set(), hijos = [], at = {}, oye = {};
  const e = { id, style: {}, scrollTop: 0, textContent: '', hidden: false, oye,
    setAttribute: (k, v) => { at[k] = String(v); }, getAttribute: k => k in at ? at[k] : null,
    appendChild: h => { hijos.push(h); return h; }, removeChild: h => { hijos.splice(hijos.indexOf(h), 1); },
    get firstChild() { return hijos[0] || null; },
    set className(v) { v.split(' ').filter(Boolean).forEach(c => clases.add(c)); if (clases.has('flag')) tocables.push(e); },
    classList: { add: c => clases.add(c), remove: c => clases.delete(c), contains: c => clases.has(c) },
    addEventListener: (t, f) => { (oye[t] = oye[t] || []).push(f); },
    focus: o => { foco = { de: e, quieta: !!(o && o.preventScroll) }; },
    querySelectorAll: () => [], getBoundingClientRect: () => ({ width: 0 }) };
  return e;
}
const raiz = { style: {} }, cuerpo = { style: {} };
const fe = { style: {}, getAttribute: k => k === 'height' ? String(C.alto) : null,
  getBoundingClientRect: () => { const top = C.empieza + (fe.style.position ? px(fe.style.top) : 0);
    return { top, bottom: top + (fe.style.height ? px(fe.style.height) : C.alto) }; },
  ownerDocument: { defaultView: { get innerHeight() { return C.pantalla; } } } };
for (const [, id] of MARCADO.matchAll(/\bid="([\w-]+)"/g)) porId[id] = El(id);
for (const [, tip] of MARCADO.matchAll(/<\w+[^<>]*\bdata-tip="([\w-]+)"/g)) { const t = El(tip); t.setAttribute('data-tip', tip); tocables.push(t); }
for (const [, id] of MARCADO.matchAll(/class="he-bridge-hit" id="([\w-]+)"/g)) tocables.push(porId[id]);
if (porId.tmSerieInfo) tocables.push(porId.tmSerieInfo);
/* La capa oscura: fija, de lado a lado del iframe, 20 px de margen y la caja centrada en flex. */
const ventanitas = [...MARCADO.matchAll(/<div id="([\w-]+)" role="dialog"[\s\S]*?class="modal-close" id="([\w-]+)"/g)].map(([, id, cierra]) => {
  const m = porId[id], c = El(id + '-caja'), marco = () => { const r = fe.getBoundingClientRect(); return r.bottom - r.top; };
  const alto = () => m.classList.contains('open') ? Math.min(C.natural, c.style.maxHeight ? px(c.style.maxHeight) : .9 * marco()) : 0;
  Object.defineProperties(c, { offsetHeight: { get: alto }, clientHeight: { get: alto }, scrollHeight: { get: () => C.natural } });
  c.getBoundingClientRect = () => { const h = alto(), margen = m.style.paddingTop ? px(m.style.paddingTop) : 20;
    const top = m.style.alignItems === 'flex-start' ? margen : margen + (marco() - margen - 20 - h) / 2;
    return { top, bottom: top + h, height: h }; };
  m.querySelector = s => s === '.modal-box' ? c : s === '.modal-close' ? porId[cierra] : null;
  return m;
});
const todos = s => s === '.flag' ? tocables : tocables.filter(t => s === '[data-tip="' + t.getAttribute('data-tip') + '"]');
globalThis.document = { documentElement: raiz, body: cuerpo, createElement: () => El(''), getElementById: id => porId[id] || null,
  querySelectorAll: todos, querySelector: s => todos(s)[0] || null,
  addEventListener: (t, f) => { (delDocumento[t] = delDocumento[t] || []).push(f); } };
globalThis.window = { addEventListener: (t, f) => { if (t === 'resize') alGirar.push(f); },
  get frameElement() { if (C.ajeno) throw new Error('cross-origin'); return fe; } };
globalThis.setInterval = globalThis.requestAnimationFrame = () => 0;
__SCRIPT__
function avisa(e, tipo, extra) {
  let parado = false; const ev = { target: e, stopPropagation() { parado = true; }, ...extra };
  if (e) (e.oye[tipo] || []).forEach(f => f(ev));
  if (!parado) (delDocumento[tipo] || []).forEach(f => f(ev));
}
const abiertas = () => ventanitas.filter(m => m.classList.contains('open'));
// Un `padding` negativo no existe: el navegador lo descarta.
const donde = () => { const r = fe.getBoundingClientRect(); return { contenido: r.top + Math.max(0, px(raiz.style.paddingTop)), debajo: C.empieza + r.bottom - r.top + px(fe.style.marginBottom) }; };
const quieto = () => ({ contenido: C.empieza, debajo: C.empieza + C.alto });
const estado = () => JSON.stringify([fe.style.position, fe.style.zIndex, fe.style.top, fe.style.marginBottom, raiz.style.paddingTop, cuerpo.style.background, fe.getBoundingClientRect()].map(x => x || ''));
/* Cambian la pantalla y el alto del contenido; el auto-alto escribe el nuevo y con eso quita lo alargado. */
function girar(a) { Object.assign(C, a); fe.style.height = a.alto + 'px'; alGirar.forEach(f => f()); }
const DE_PIE = { empieza: C.empieza, alto: C.alto, pantalla: C.pantalla };
const CIERRES = { equis: m => avisa(equis(m), 'click'), escape: () => avisa(null, 'keydown', { key: 'Escape' }), fuera: m => avisa(m, 'click') };
const out = { mudos: [], abre: [], mal: [] };
alGirar.forEach(f => f());
if (Object.keys(fe.style).length) out.mal.push('sin ninguna abierta, girar también toca el iframe');
for (const t of tocables) for (const [como, cerrar] of Object.entries(CIERRES)) {
  const limpio = estado(), falla = x => out.mal.push((t.id || t.textContent) + ' (' + como + '): ' + x);
  foco = null; avisa(t, 'click');
  const [m, otra] = abiertas();
  if (!m) { out.mudos.push(t.id || t.textContent); break; }
  if (otra) falla('abre más de una');
  if (out.abre.indexOf(m.id) < 0) out.abre.push(m.id);
  if (!(foco && foco.de === equis(m) && foco.quieta)) falla('el foco no va a la × sin mover la página');
  if (caja(m).scrollTop) falla('al reabrirla sale por donde se dejó de leer');
  if (!C.ajeno) {
    revisar(fe, m, C.pantalla, quieto(), donde()).forEach(falla);
    if (donde().contenido > 0 && cuerpo.style.background !== 'transparent') falla('el fondo del iframe esconde lo de arriba');
    if (fe.style.position && !(+fe.style.zIndex > 0)) falla('lo que rodea al iframe se le pone encima');
    girar(C.girada);
    revisar(fe, m, C.pantalla, quieto(), donde()).forEach(x => falla('al girar, ' + x));
  }
  caja(m).scrollTop = 300;
  cerrar(m);
  if (abiertas().length) falla('no se cierra');
  if (__VUELVE__ && !(foco.de === t && foco.quieta)) falla('el foco no vuelve a lo que se tocó');
  if (!C.ajeno) girar(DE_PIE);
  if (!C.ajeno && !out.mal.length && estado() !== limpio && limpio.indexOf('px') >= 0) falla('al cerrar no queda como estaba');
}
out.sucio = C.ajeno ? [] : [fe.style.position, fe.style.zIndex, fe.style.top, fe.style.marginBottom, raiz.style.paddingTop, cuerpo.style.background].filter(Boolean);
console.log(JSON.stringify(out));
"""

# Dónde empieza el iframe respecto a la pantalla (negativo: ya se bajó), su alto, el de la pantalla
# y el de la ventanita sin límites; `girada`, lo mismo con el teléfono de lado.
_LARGA = dict(empieza=-300, alto=1700, pantalla=375)
_BAJA = dict(empieza=90, alto=180, pantalla=375)
_CASOS = {
    "sin bajar": dict(empieza=150, alto=2780, pantalla=812, natural=465, girada=_LARGA),
    "a media página": dict(empieza=-1200, alto=2780, pantalla=812, natural=373, girada=_LARGA),
    "al final de la página": dict(empieza=-2380, alto=2780, pantalla=812, natural=465, girada=_LARGA),
    "la que no cabe entera": dict(empieza=-1200, alto=2780, pantalla=812, natural=895, girada=_LARGA),
    "iframe más bajo que la ventanita": dict(empieza=420, alto=236, pantalla=812, natural=452, girada=_BAJA),
    "iframe asomando por arriba": dict(empieza=-60, alto=236, pantalla=812, natural=452, girada=_BAJA),
    "escritorio": dict(empieza=-700, alto=1700, pantalla=800, natural=338, girada=dict(empieza=-500, alto=1650, pantalla=700)),
}


def _abrir_todas(vista, caso):
    html = componentes._plantilla(vista)
    guion = _SCRIPT_RE.findall(html)[0]
    if vista == "vigilar.html":
        guion = guion.replace("{{DATA_JSON}}", json.dumps(vigilar_data(RES, SALUD), ensure_ascii=False))
    else:   # solo lo de las ventanitas: el resto dibuja las tablas y la gráfica
        guion = "(function () {\nvar ajustarMetodoNra = null;\n" + guion[_BLOQUE.search(guion).start():]
    marcado = html[html.rindex("</style>"):html.index("<script>")]
    prog = (_HARNESS.replace("__CASO__", json.dumps(caso)).replace("__MARCADO__", json.dumps(marcado))
            .replace("__VUELVE__", json.dumps(vista == "vigilar.html")).replace("__SCRIPT__", guion))
    r = _corre_node(prog)
    assert r.returncode == 0, f"el <script> de {vista} reventó:\n{r.stderr}"
    out = json.loads(r.stdout.strip().splitlines()[-1])
    assert len(out["abre"]) == _VISTAS[vista][1], (
        f"{vista}: se abren {len(out['abre'])} ventanitas; si añadiste o quitaste una a propósito, "
        "actualiza el número")
    assert set(out["mudos"]) == (_SIN_VENTANITA if vista == "metodo.html" else set()), (
        f"{vista}: no abren nada {out['mudos']}")
    return out


@_node
@pytest.mark.parametrize("nombre", list(_CASOS))
@pytest.mark.parametrize("vista", list(_VISTAS))
def test_se_ve_entera_tambien_al_girar_y_al_cerrar_todo_queda_como_estaba(vista, nombre):
    out = _abrir_todas(vista, _CASOS[nombre])
    assert out["mal"] == [], f"{vista}, {nombre}: {len(out['mal'])} fallos, {out['mal'][:4]}"
    assert out["sucio"] == [], f"{vista}, {nombre}: tras cerrar queda puesto {out['sucio']}"


@_node
@pytest.mark.parametrize("vista", list(_VISTAS))
def test_sin_acceso_al_iframe_la_ventanita_se_abre_igual(vista):
    """Abierto suelto o desde otro dominio, `frameElement` lanza: se queda el centrado del CSS."""
    assert _abrir_todas(vista, dict(_CASOS["escritorio"], ajeno=True))["mal"] == []


# ── La misma pregunta, en Chromium y con los componentes enteros ────────────────────────────

# Como en la app: la cabecera encima, el pie debajo, y se desplaza el contenedor, no el documento.
_PAGINA = """<!doctype html><html><body style="margin:0">
<div id="sc" style="height:100vh;overflow-y:auto"><div style="height:246px"></div>
<div style="display:flex;padding:0 16px"><iframe id="fe" style="border:0;width:100%"></iframe></div>
<div id="pie" style="height:391px;position:relative"></div></div><script>""" + _REVISAR + r"""
const [fe, sc, pie] = ['fe', 'sc', 'pie'].map(i => document.getElementById(i));
const espera = ms => new Promise(r => setTimeout(r, ms));
const abiertas = () => [...fe.contentDocument.querySelectorAll('[role="dialog"]')].filter(m => fe.contentWindow.getComputedStyle(m).display !== 'none');
const donde = () => ({ contenido: fe.getBoundingClientRect().top + fe.contentDocument.body.getBoundingClientRect().top, debajo: pie.getBoundingClientRect().top });
const estado = () => [...['position', 'zIndex', 'top', 'marginBottom', 'height'].map(k => fe.style[k]), fe.contentDocument.documentElement.style.paddingTop, fe.contentDocument.body.style.background, sc.scrollTop].join('|');
// Los dos bordes de la pantalla y la ×: ahí tiene que estar el iframe, no otra parte de la página.
function tapada(m) {
  const f = fe.getBoundingClientRect(), x = equis(m).getBoundingClientRect();
  return [[f.left + 5, 2], [f.left + 5, innerHeight - 2], [f.left + x.left + x.width / 2, f.top + x.top + x.height / 2]].some(p => document.elementFromPoint(...p) !== fe);
}
async function recorrer([doc, gatillo, antes]) {
  await new Promise(r => { fe.onload = r; fe.srcdoc = doc; });
  const d = fe.contentDocument, w = fe.contentWindow, mal = [], abre = new Set();
  if (antes) d.querySelector(antes).click();
  await espera(300); w.__vdAjustarAlto();
  const cierres = [m => equis(m).click(), m => m.click(), () => d.dispatchEvent(new w.KeyboardEvent('keydown', { key: 'Escape' }))];
  let n = 0, medio = null;
  for (const t of d.querySelectorAll(gatillo)) {
    if (!t.getClientRects().length) continue;
    t.click(); if (!abiertas().length) continue;
    abre.add(abiertas()[0].id); equis(abiertas()[0]).click();
    sc.scrollTop = 0;
    const g = t.getBoundingClientRect(), y = fe.getBoundingClientRect().top + g.top;
    const desde = Math.max(0, Math.ceil(y + g.height - innerHeight)), hasta = Math.min(sc.scrollHeight - sc.clientHeight, Math.floor(y));
    for (let i = 0; i <= 4; i++) {
      sc.scrollTop = desde + (hasta - desde) * i / 4;
      const quieto = donde(), limpio = estado(), baja = sc.scrollTop;
      w.focus(); t.click(); n++;
      const [m, otra] = abiertas(), mio = [];
      caja(m).getAnimations().forEach(a => a.finish());   // la de entrada la sube 4 px
      w.__vdAjustarAlto();                                 // corre cada segundo: no puede moverla
      mio.push(...revisar(fe, m, innerHeight, quieto, donde()));
      if (otra) mio.push('abre más de una');
      if (sc.scrollTop !== baja) mio.push('la página salta');
      if (tapada(m)) mio.push('algo la tapa');
      if (d.activeElement !== equis(m)) mio.push('el foco no va a la ×');
      cierres[i % 3](m);
      if (abiertas().length || estado() !== limpio) mio.push('al cerrar no queda como estaba');
      mal.push(...mio.map(x => (t.dataset.tip || t.id || t.innerText) + ' en ' + Math.round(baja) + ': ' + x));
    }
    medio = medio || t;
  }
  return { n, mal, abre: [...abre] };
}
async function abrirPara(gatillo) {
  const t = [...fe.contentDocument.querySelectorAll(gatillo)].filter(t => t.getClientRects().length).pop();
  sc.scrollTop = 0; sc.scrollTop = fe.getBoundingClientRect().top + t.getBoundingClientRect().top - innerHeight / 2;
  t.click(); await espera(250); return abiertas().length;
}
async function trasGirar() {
  await espera(400);
  const [m] = abiertas(), ahora = donde(), f = revisar(fe, m, innerHeight, ahora, ahora);
  if (tapada(m)) f.push('algo la tapa');
  equis(m).click();
  const despues = donde();
  if (Math.abs(despues.contenido - ahora.contenido) + Math.abs(despues.debajo - ahora.debajo) > .5) f.push('al cerrar se mueve');
  if (estado().split('|').slice(0, 4).join('')) f.push('al cerrar no queda como estaba');
  return f;
}
</script></body></html>"""

# Componente, lo que se toca, qué pulsar antes y cuántas ventanitas distintas abre.
_RECORRIDOS = {
    "La matriz": ("metodo.html", _VISTAS["metodo.html"][0], None, 14),
    "La matriz, sin DRIP": ("metodo.html", '[data-tip^="tm-s-"], #tmSinDripBridge', '[data-vista="sin"]', 4),
    "alertas": ("vigilar.html", ".flag", None, 1),
}
_PANTALLAS = {"teléfono": (375, 812), "teléfono de lado": (812, 375), "escritorio": (1280, 800)}


@pytest.fixture(scope="module")
def en_chromium():
    sync_api = pytest.importorskip("playwright.sync_api")
    docs = []
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(componentes.st, "iframe", lambda doc, height=None: docs.append(doc))
        componentes.render_metodo("matriz", "Oscuro", metodo_data(), metodo_serie_data())
        componentes.render_vigilar(vigilar_data(RES, SALUD), "Oscuro")
    docs = dict(zip(_VISTAS, docs))
    with sync_api.sync_playwright() as pw:
        try:
            nav = pw.chromium.launch()
        except Exception as error:  # sin Chromium instalado (CI)
            pytest.skip(f"Chromium no disponible: {error}")
        out = {}
        for pantalla, (ancho, alto) in _PANTALLAS.items():
            for recorrido, (vista, gatillo, antes, _) in _RECORRIDOS.items():
                pagina = nav.new_page(viewport={"width": ancho, "height": alto})
                pagina.set_content(_PAGINA)
                r = pagina.evaluate("a => recorrer(a)", [docs[vista], gatillo, antes])
                if pantalla != "escritorio":
                    abiertas = pagina.evaluate("g => abrirPara(g)", gatillo)
                    pagina.set_viewport_size({"width": alto, "height": ancho})
                    r["girar"] = pagina.evaluate("() => trasGirar()") if abiertas == 1 else [f"antes hay {abiertas} abiertas"]
                out[recorrido, pantalla] = r
                pagina.close()
        nav.close()
    return out


@pytest.mark.parametrize("pantalla", list(_PANTALLAS))
@pytest.mark.parametrize("recorrido", list(_RECORRIDOS))
def test_en_el_navegador_se_ven_enteras_y_nada_se_mueve(en_chromium, recorrido, pantalla):
    r, cuantas = en_chromium[recorrido, pantalla], _RECORRIDOS[recorrido][3]
    assert len(r["abre"]) == cuantas, f"{recorrido}: se abren {r['abre']}"
    assert r["n"] >= 5 * cuantas
    assert r["mal"] == [], f"{recorrido}, {pantalla}: {len(r['mal'])} fallos en {r['n']}, {r['mal'][:4]}"
    assert r.get("girar", []) == [], f"{recorrido}, {pantalla}: al girar el teléfono, {r['girar']}"
