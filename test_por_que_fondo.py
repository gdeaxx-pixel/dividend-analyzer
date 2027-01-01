"""«¿Por qué pasa esto en X?», el desplegable de Fondo por fondo (2027-01-01).

Lo que aprobó Daniel: se entra siempre con él cerrado, en español sencillo, y solo en los
fondos cuya ficha trae los dos textos de pantalla (`erosion_pantalla` y `pago_pantalla`). Casi
todas las fichas tienen ya `nav_erosion` y `sustainability`, pero son la versión técnica y no
todas están contrastadas: que se cuelen en pantalla es el fallo que más importa aquí.

Los documentos salen de `vistas.render_cash_flow`, no de `render_cashflow` con un dict armado
a mano: el texto se añade en la vista y ninguna otra prueba pasaba por ella.
"""
import ast
import json
import re
from pathlib import Path

import pytest

import logic
from test_cascada_eje import STATS_MSTY
from ui import componentes, vistas
from ui.chrome import Ruta

TECNICA = {"nav_erosion": "Erosión técnica.", "sustainability": "Sostenibilidad técnica."}
EROSION = {"erosion_pantalla": "Su precio **cayó a la mitad** este año."}
PAGO = {"pago_pantalla": "El pago **no es fijo**: cambia cada semana."}
HOSTIL = '<img src=x onerror="window.__colado=1">'

_CANTIDAD = re.compile(r"\d+%?|\w+ (?:mitad|tercios?|cuartas? partes?|tercera parte)")
_INGLES = re.compile(r"\b(yield|split|reverse|payout|upside|covered|calls?|puts?|strike|drip)\b", re.I)


def _documento(mp, fondo, ficha=None, paso=6):
    """El HTML que la vista le entrega a `st.iframe`, con la ficha dada o con la real."""
    salida = []
    if ficha is not None:
        mp.setattr(logic, "load_instruments", lambda: {fondo: ficha})
    mp.setattr(vistas, "_stats_o_aviso", lambda ruta: STATS_MSTY)
    mp.setattr(vistas, "_tax_summary", lambda fondo: None)
    mp.setattr(vistas, "render_aviso_retencion", lambda stats, fondo: None)
    mp.setattr(vistas, "verificar_identidades", lambda datos, stats: [])
    mp.setattr(vistas, "render_rail", lambda etiquetas, activo: paso)
    mp.setattr(componentes.st, "iframe", lambda doc, height: salida.append(doc))
    vistas.render_cash_flow(Ruta(categoria="dividendos", vista="viaje", etf=fondo, tema="Claro"))
    (doc,) = salida
    return doc


def _por_que(doc):
    return json.loads(re.search(r"^\s*var D = (\{.*\});$", doc, re.M).group(1)).get("POR_QUE")


@pytest.mark.parametrize("ficha", [{}, TECNICA, {**TECNICA, **EROSION}, {**TECNICA, **PAGO}],
                         ids=["sin ficha", "solo la técnica", "falta el pago", "falta la erosión"])
def test_sin_los_dos_textos_de_pantalla_no_hay_desplegable(monkeypatch, ficha):
    assert _por_que(_documento(monkeypatch, "ZZZY", ficha)) is None


def test_cada_ficha_llega_a_la_pantalla_con_sus_textos_o_sin_nada(monkeypatch):
    con_texto = []
    for fondo, ficha in logic.load_instruments().items():
        textos = {"erosion": ficha.get("erosion_pantalla"), "pago": ficha.get("pago_pantalla")}
        assert _por_que(_documento(monkeypatch, fondo)) == (textos if any(textos.values()) else None), fondo
        con_texto += [fondo] if any(textos.values()) else []
    assert con_texto, "ninguna ficha trae textos de pantalla: el desplegable no sale en ningún fondo"


def test_el_texto_de_pantalla_es_sencillo_y_dice_las_cifras_de_la_ficha_tecnica():
    """Las cifras viven en dos sitios de la misma ficha: si se actualiza uno y el otro no, el
    cliente lee un dato viejo sin que nada avise."""
    fallos = []
    for fondo, ficha in logic.load_instruments().items():
        for pantalla, tecnica in (("erosion_pantalla", "nav_erosion"), ("pago_pantalla", "sustainability")):
            texto = ficha.get(pantalla)
            if not texto:
                continue
            donde = f"{fondo}.{pantalla}"
            if len(re.findall(r"\*\*[^*]+\*\*", texto)) != 1 or texto.count("*") != 4:
                fallos.append(f"{donde}: lleva una sola frase en negrita")
            sobran = set(_CANTIDAD.findall(texto)) - set(_CANTIDAD.findall(ficha[tecnica]))
            if sobran:
                fallos.append(f"{donde}: {sorted(sobran)} no está en {tecnica}")
            siglas = set(re.findall(r"\b[A-ZÁÉÍÓÚÑ]{2,}\b", texto)) - {fondo, ficha["underlying"]}
            if siglas or _INGLES.search(texto):
                fallos.append(f"{donde}: siglas o inglés {sorted(siglas)} {_INGLES.findall(texto)}")
    assert not fallos, "\n".join(fallos)


@pytest.fixture(scope="module")
def pagina():
    sync_api = pytest.importorskip("playwright.sync_api")
    pw = sync_api.sync_playwright().start()
    try:
        nav = pw.chromium.launch()
    except Exception as error:  # sin Chromium instalado (CI)
        pw.stop()
        pytest.skip(f"Chromium no disponible: {error}")
    pagina = nav.new_page(viewport={"width": 900, "height": 900})
    pagina.set_default_timeout(5000)
    # Con dirección propia, como la app: en una página en blanco no hay sessionStorage, y una
    # versión que recordara ahí lo abierto pasaría la prueba sin fallar.
    pagina.route("http://app.test/", lambda ruta: ruta.fulfill(content_type="text/html", body="<!doctype html><body>"))
    pagina.goto("http://app.test/")
    yield pagina
    nav.close()
    pw.stop()


@pytest.fixture
def marco(pagina, monkeypatch):
    """`marco(fondo, ficha, paso)` carga el documento de la vista en el mismo iframe, que es lo
    que hace Streamlit al cambiar de paso o de fondo, y también al ir a Comparación, Impuestos o
    Portafolios (`marco.poner(doc)` pone esa otra pantalla). `marco.nuevo()` estrena iframe, que
    es lo que pasa al volver de Riesgo."""
    def nuevo():
        pagina.evaluate("""() => { document.body.innerHTML =
            '<iframe id="m" name="m" style="width:100%;border:0"></iframe>'; }""")

    def poner(doc):
        pagina.evaluate("""doc => new Promise(listo => {
            const m = document.getElementById("m"); m.onload = () => setTimeout(listo, 50); m.srcdoc = doc; })""", doc)
        return pagina.frame(name="m")

    def cargar(fondo="ZZZY", ficha=None, paso=6):
        return poner(_documento(monkeypatch, fondo, {**TECNICA, **EROSION, **PAGO} if ficha is None else ficha, paso))
    cargar.nuevo, cargar.poner = nuevo, poner
    nuevo()
    return cargar


def _se_lee(f):
    return f.locator("#pqErosion").is_visible() and f.locator("#pqPago").is_visible()


def _alto(pagina):
    return pagina.locator("#m").bounding_box()["height"]


def test_se_entra_cerrado_y_al_tocarlo_se_lee_entero(pagina, marco):
    f = marco()
    assert f.locator("#pqTitulo").inner_text() == "¿Por qué pasa esto en ZZZY?"
    assert not _se_lee(f)
    cerrado = _alto(pagina)
    f.click("#pq summary")
    assert _se_lee(f)
    f.evaluate("() => window.__vdAjustarAlto()")
    crece = _alto(pagina) - cerrado
    assert crece == pytest.approx(f.locator(".pq-b").bounding_box()["height"], abs=2), "el iframe no le hizo sitio"
    for campo, texto in (("#pqErosion", EROSION["erosion_pantalla"]), ("#pqPago", PAGO["pago_pantalla"])):
        assert f.locator(campo).inner_text() == texto.replace("**", "")
        assert f.locator(f"{campo} b").all_inner_texts() == [texto.split("**")[1]]


def test_recorrer_los_pasos_no_lo_cierra(marco):
    """Cada paso recarga el documento: si se cerrara solo, los cuadritos saltarían de sitio."""
    marco(paso=6).click("#pq summary")
    for paso in (0, 3, 6):
        f = marco(paso=paso)
        assert _se_lee(f), f"se cerró al pasar al paso {paso + 1}"
    f.click("#pq summary")
    assert not _se_lee(marco(paso=2)), "se volvió a abrir después de cerrarlo"


def test_dos_pasos_muy_seguidos_no_lo_cierran(pagina, marco, monkeypatch):
    """El segundo paso llega cuando el primero aún carga. Un guion que nunca responde lo deja
    siempre a medias en el mismo sitio: con la nota ya leída y el desplegable sin montar."""
    marco(paso=6).click("#pq summary")
    pagina.route("http://app.test/no-responde.js", lambda ruta: None)
    antes, caja, despues = _documento(monkeypatch, "ZZZY", {**TECNICA, **EROSION, **PAGO}, 0).partition('<details class="pq"')
    assert caja
    pagina.evaluate('doc => { document.getElementById("m").srcdoc = doc; }',
                    f'{antes}<script src="http://app.test/no-responde.js"></script>{caja}{despues}')
    pagina.wait_for_function("""() => { const w = document.getElementById("m").contentWindow;
        return w.__vdNota === "ZZZY" && w.document.readyState === "loading"; }""")
    assert _se_lee(marco(paso=1)), "se cerró al pasar dos pasos seguidos"


def test_otro_fondo_o_volver_a_entrar_empieza_cerrado(marco):
    marco("ZZZY").click("#pq summary")
    assert not _se_lee(marco("ZZZX")), "el de otro fondo se abrió solo"
    assert not _se_lee(marco("ZZZY")), "recordó el fondo anterior"
    marco("ZZZY").click("#pq summary")
    marco.nuevo()
    assert not _se_lee(marco("ZZZY")), "al volver a entrar seguía abierto"


def test_volver_de_otra_pantalla_empieza_cerrado(marco, monkeypatch):
    otra = []
    monkeypatch.setattr(componentes.st, "iframe", lambda doc, height: otra.append(doc))
    componentes.render_metodologia("Claro")
    marco("ZZZY").click("#pq summary")
    marco.poner(otra[0])
    assert not _se_lee(marco("ZZZY")), "al volver de otra pantalla seguía abierto"


def test_todo_iframe_de_la_app_sale_de_montar():
    """`_montar` gasta la nota que dice qué estaba abierto. Una pantalla que montara su iframe por
    otro lado la dejaría viva, y al volver de ella se entraría con el desplegable abierto."""
    raiz = Path(componentes.__file__).parents[2]
    sitios = [f"{ruta.relative_to(raiz)}:{getattr(bloque, 'name', bloque.lineno)}"
              for ruta in [raiz / "app.py", *sorted((raiz / "ui").rglob("*.py"))]
              for bloque in ast.parse(ruta.read_text(encoding="utf-8")).body
              for n in ast.walk(bloque)
              if isinstance(n, ast.Attribute) and (n.attr == "iframe" or ast.unparse(n).endswith("components.v1"))]
    assert sitios == ["ui/componentes/__init__.py:_montar"]


def test_un_fondo_sin_texto_no_deja_ni_la_caja(marco):
    assert not marco("ZZZY", TECNICA).locator("#pq").is_visible()


def test_la_ficha_se_pinta_como_texto_nunca_como_etiquetas(marco):
    f = marco("ZZZY", {"erosion_pantalla": f"Antes **{HOSTIL}** después", "pago_pantalla": f"{HOSTIL} **sí** no"})
    f.click("#pq summary")
    assert f.locator("#pq img").count() == 0
    assert f.evaluate("() => window.__colado") is None
    assert f.locator("#pqErosion").inner_text() == f"Antes {HOSTIL} después"
