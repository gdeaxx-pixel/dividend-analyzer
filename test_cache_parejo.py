"""El refresco de precios no publica un caché cuyos símbolos no terminan el mismo día.

Incidente: la corrida 50516321569 del 19-dic-2026 falló para ocho fondos YieldMax, que se
quedaron en el 11-dic, y aun así commiteó los otros nueve símbolos al 18-dic (`d750671`).

Dos niveles. La comprobación (`tools/cache_parejo.py`) contra carpetas armadas aquí. Y el
paso de `.github/workflows/refresh-price-cache.yml` que publica, ejecutado tal como está
escrito en un repo de juguete con su remoto: lo que se mira es si el remoto recibió el commit.

Qué NO vigila: las condiciones `if:` de los pasos, que evalúa GitHub y aquí no corren. De
ellas solo se comprueba que cada `steps.<id>` nombre un paso anterior que existe.
"""
import importlib.util
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest
import yaml

RAIZ = Path(__file__).resolve().parent
GUION = RAIZ / "tools" / "cache_parejo.py"
FLUJO = RAIZ / ".github" / "workflows" / "refresh-price-cache.yml"

VIERNES_11, JUEVES_17, VIERNES_18 = "2026-12-11", "2026-12-17", "2026-12-18"


@pytest.fixture(scope="module")
def cp():
    spec = importlib.util.spec_from_file_location("cache_parejo_cli", GUION)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _historia(fin, filas=6, cierres=None):
    idx = pd.bdate_range(end=fin, periods=filas)
    return pd.DataFrame({"Close": cierres or [10.0] * filas, "Dividends": 0.0}, index=idx)


def _carpeta(tmp_path, historias):
    for simbolo, historia in historias.items():
        historia.to_parquet(tmp_path / f"{simbolo}.parquet")
    return str(tmp_path)


# ── La comprobación ─────────────────────────────────────────────────────────────────────

def test_si_todos_terminan_el_mismo_dia_pasa(cp, tmp_path, capsys):
    """Los fondos nacieron después que sus acciones: el largo no cuenta, solo el último día."""
    carpeta = _carpeta(tmp_path, {"MSTY": _historia(VIERNES_18, filas=6),
                                  "NVDA": _historia(VIERNES_18, filas=300)})
    (tmp_path / "_meta.yaml").write_text("MSTY: {end: '2020-01-01'}\n")
    assert cp.main(["cache_parejo.py", carpeta]) == 0
    assert "Los 2 símbolos terminan el 2026-12-18." in capsys.readouterr().out


@pytest.mark.parametrize("fin_del_fondo", [VIERNES_11, JUEVES_17])
def test_un_fondo_atrasado_no_pasa_y_se_dice_cual(cp, tmp_path, capsys, fin_del_fondo):
    """Una semana detrás, como el 19-dic, o un solo día."""
    carpeta = _carpeta(tmp_path, {"MSTY": _historia(fin_del_fondo),
                                  "NVDA": _historia(VIERNES_18), "SCHB": _historia(VIERNES_18)})
    assert cp.main(["cache_parejo.py", carpeta]) == 1
    aviso = capsys.readouterr().err
    assert f"2 símbolo(s) al 2026-12-18 y atrasados MSTY {fin_del_fondo}." in aviso
    assert "No se publica." in aviso


def test_el_ultimo_dia_es_el_del_ultimo_cierre_no_el_de_la_ultima_fila(cp, tmp_path, capsys):
    """Una fila final sin cierre es una barra que aún no se publicó: no cuenta como dato."""
    con_barra_pendiente = _historia(VIERNES_18, cierres=[10.0] * 5 + [float("nan")])
    carpeta = _carpeta(tmp_path, {"MSTY": con_barra_pendiente, "NVDA": _historia(VIERNES_18)})
    assert cp.main(["cache_parejo.py", carpeta]) == 1
    assert "atrasados MSTY 2026-12-17." in capsys.readouterr().err


def test_un_parquet_que_no_se_puede_leer_no_pasa(cp, tmp_path, capsys):
    carpeta = _carpeta(tmp_path, {"NVDA": _historia(VIERNES_18)})
    (tmp_path / "MSTY.parquet").write_bytes(b"esto no es un parquet")
    assert cp.main(["cache_parejo.py", carpeta]) == 1
    assert "sin cierres que leer: MSTY." in capsys.readouterr().err


def test_un_parquet_sin_ningun_cierre_no_pasa(cp, tmp_path, capsys):
    carpeta = _carpeta(tmp_path, {"MSTY": _historia(VIERNES_18, cierres=[float("nan")] * 6),
                                  "NVDA": _historia(VIERNES_18)})
    assert cp.main(["cache_parejo.py", carpeta]) == 1
    assert "sin cierres que leer: MSTY." in capsys.readouterr().err


def test_una_carpeta_sin_parquets_no_pasa(cp, tmp_path, capsys):
    """Sin nada que mirar no hay nada comprobado: una ruta equivocada no puede dar verde."""
    assert cp.main(["cache_parejo.py", str(tmp_path)]) == 1
    assert "no hay ningún parquet que comprobar" in capsys.readouterr().err


# ── El paso del flujo que publica ────────────────────────────────────────────────────────

def _pasos():
    flujo = yaml.safe_load(FLUJO.read_text(encoding="utf-8"))
    (trabajo,) = flujo["jobs"].values()
    return trabajo["steps"]


def _git(carpeta, *args, env):
    r = subprocess.run(["git", "-C", str(carpeta), *args], env=env, capture_output=True,
                       text=True, timeout=60)
    assert r.returncode == 0, f"git {' '.join(args)}: {r.stderr}"
    return r.stdout.strip()


class _Repo:
    """Un clon con `tools/cache_parejo.py` y un caché de dos símbolos al 11-dic, ya subido a
    un remoto local. `python` es el de esta corrida y git no lee la configuración del equipo."""

    def __init__(self, tmp_path):
        (tmp_path / "bin").mkdir()
        python = tmp_path / "bin" / "python"
        python.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
        python.chmod(0o755)
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith("GIT_") and k != "PYTHONPATH"}
        self.env.update(PATH=f"{tmp_path / 'bin'}{os.pathsep}{self.env['PATH']}",
                        HOME=str(tmp_path), GIT_CONFIG_GLOBAL=os.devnull,
                        GIT_CONFIG_NOSYSTEM="1", PYTHONDONTWRITEBYTECODE="1")
        self.remoto, self.trabajo = tmp_path / "remoto.git", tmp_path / "trabajo"
        _git(tmp_path, "init", "--quiet", "--bare", "-b", "main", str(self.remoto), env=self.env)
        _git(tmp_path, "init", "--quiet", "-b", "main", str(self.trabajo), env=self.env)
        (self.trabajo / "tools").mkdir()
        shutil.copy(GUION, self.trabajo / "tools" / GUION.name)
        self.cache = self.trabajo / "knowledge" / "price_cache"
        self.cache.mkdir(parents=True)
        for simbolo in ("MSTY", "NVDA"):
            self.escribir(simbolo, VIERNES_11)
        _git(self.trabajo, "add", "-A", env=self.env)
        _git(self.trabajo, "-c", "user.name=prueba", "-c", "user.email=prueba@example.com",
             "commit", "--quiet", "-m", "base", env=self.env)
        _git(self.trabajo, "remote", "add", "origin", str(self.remoto), env=self.env)
        _git(self.trabajo, "push", "--quiet", "-u", "origin", "main", env=self.env)

    def escribir(self, simbolo, fin):
        _historia(fin).to_parquet(self.cache / f"{simbolo}.parquet")

    def publicado(self):
        return _git(self.remoto, "rev-parse", "main", env=self.env)

    def correr_el_paso_que_publica(self):
        publican = [p for p in _pasos() if "git push" in str(p.get("run", ""))]
        assert len(publican) == 1, f"se esperaba un solo paso con `git push` y hay {len(publican)}"
        guion = publican[0]["run"]
        assert "${{" not in guion, "el paso usa expresiones de GitHub: aquí no se pueden evaluar"
        return subprocess.run(["bash", "-e", "-c", guion], cwd=self.trabajo, env=self.env,
                              capture_output=True, text=True, timeout=120)


@pytest.fixture
def repo(tmp_path):
    return _Repo(tmp_path)


def test_el_paso_no_publica_si_un_fondo_se_quedo_atras(repo):
    """El 19-dic: la acción avanza una semana y su fondo conserva el caché previo."""
    antes = repo.publicado()
    repo.escribir("NVDA", VIERNES_18)
    r = repo.correr_el_paso_que_publica()
    assert repo.publicado() == antes, "el remoto recibió un caché que no termina el mismo día"
    assert _git(repo.trabajo, "rev-parse", "HEAD", env=repo.env) == antes
    assert r.returncode != 0, "sin publicar, el paso tiene que salir en rojo"
    assert "1 símbolo(s) al 2026-12-18 y atrasados MSTY 2026-12-11." in r.stderr


def test_el_mismo_cambio_con_el_fondo_al_dia_si_se_publica(repo):
    antes = repo.publicado()
    repo.escribir("NVDA", VIERNES_18)
    repo.escribir("MSTY", VIERNES_18)
    r = repo.correr_el_paso_que_publica()
    assert r.returncode == 0, r.stderr
    assert repo.publicado() != antes
    subidos = _git(repo.remoto, "show", "--name-only", "--format=", "main", env=repo.env)
    assert sorted(subidos.split()) == ["knowledge/price_cache/MSTY.parquet",
                                       "knowledge/price_cache/NVDA.parquet"]


def test_sin_cambios_el_paso_termina_bien_y_no_commitea(repo):
    antes = repo.publicado()
    r = repo.correr_el_paso_que_publica()
    assert r.returncode == 0, r.stderr
    assert "Sin cambios" in r.stdout
    assert repo.publicado() == antes


def test_cada_steps_id_del_flujo_nombra_un_paso_anterior():
    """Un `steps.<id>` que no existe vale cadena vacía sin avisar: la condición que lo lee
    deja de cumplirse y su paso no vuelve a correr."""
    definidos, leidos = set(), 0
    for paso in _pasos():
        texto = yaml.safe_dump({k: v for k, v in paso.items() if k != "id"})
        for referido in re.findall(r"steps\.([A-Za-z0-9_-]+)\.", texto):
            leidos += 1
            assert referido in definidos, (
                f"«{paso.get('name')}» lee steps.{referido}, que no es el id de un paso anterior")
        if "id" in paso:
            definidos.add(paso["id"])
    assert leidos, "no se encontró ningún `steps.<id>`: el patrón dejó de leer el flujo"
