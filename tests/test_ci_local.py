"""ci_local.py: el CI de GitHub Actions hecho en el PC.

Casi ningún test lanza pytest, pip, py, wsl ni gh de verdad: `ci_local._ejecutar` (no `subprocess.run`,
que usa también la biblioteca estándar) se sustituye por un simulador que contesta según el comando
y deja anotado todo lo que se le pidió. Las excepciones son los que prueban `_ejecutar` con un
proceso real y los de `bash` real (solo Linux), que ejecutan SCRIPT_WSL con un python falso."""
import datetime
import hashlib
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from subprocess import CompletedProcess

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import ci_local  # noqa: E402

_SUBPROCESS_RUN_ORIGINAL = subprocess.run  # el de verdad, antes de que ningún test lo toque

SHA = "5f5ad98" + "0" * 33
OTRO_SHA = "f" * 40
PIN = "c3a89afb84c3d86e27815329164f5ac87b009eff"
REQ_A = b"agix[fuzzy,game_theory]==1.11.1\nmcp>=2.3,<3\n"
REQ_B = b"agix[fuzzy,game_theory]==1.12.0\nmcp>=2.3,<3\n"
WORKFLOW_PIN = f"""jobs:
  x:
    steps:
      - uses: actions/checkout@v4
        with:
          repository: Alphonsus411/agi_core
          ref: {PIN}
          path: agix-core
"""


def _cp(cmd, rc=0, out=b""):
    return CompletedProcess(cmd, rc, stdout=out, stderr=b"")


class Simulador:
    """Sustituye a subprocess.run. Guarda cada llamada en `llamadas` como (cmd, kwargs)."""

    def __init__(self):
        self.llamadas = []
        self.head = SHA
        self.sucio = ""  # salida de git status --porcelain --untracked-files=no
        self.requirements = REQ_A
        self.clon_head = PIN
        self.clon_sucio = ""
        self.rc_contrato = 0
        self.rc_suite = 0
        self.rc_wsl = 0
        self.salida_wsl = "##OS=Ubuntu 24.04\n##PYTHON=3.12.3\n##AGIX=1.11.1\n"
        self.rc_gh = 0
        self.salida_gh = b"{}"
        self.rc_worktree = 0  # código de `git worktree add`
        self.cwd_actual = None  # carpeta desde la que se lanzó el último comando
        self.python_ausente = set()  # versiones para las que `py -<v>` falla

    # -- utilidades para los tests -------------------------------------------------------
    def comandos(self):
        return [c for c, _ in self.llamadas]

    @staticmethod
    def _contiene(cmd, elementos):
        """¿Aparecen `elementos` como una secuencia CONTIGUA de argumentos del comando, iguales
        uno a uno? No se buscan subcadenas del comando unido: las rutas temporales llevan un
        sufijo aleatorio y "...-base-r..." contiene "-r" sin que nadie haya pasado ese argumento."""
        n = len(elementos)
        return any(cmd[i:i + n] == list(elementos) for i in range(len(cmd) - n + 1))

    def con(self, *elementos):
        """Comandos lanzados que llevan esos argumentos seguidos (p. ej. "-m", "pip", "install")."""
        return [c for c in self.comandos() if self._contiene(c, elementos)]

    def con_kw(self, *elementos):
        """Como con(), pero devuelve (comando, kwargs) para mirar cwd o input."""
        return [(c, kw) for c, kw in self.llamadas if self._contiene(c, elementos)]

    # -- el _ejecutar falso --------------------------------------------------------------
    def __call__(self, cmd, cwd=None, entrada=None):
        """Sustituye a ci_local._ejecutar: devuelve (código, bytes) como él. Se anota cada llamada
        con las claves cwd e input."""
        cmd = [str(c) for c in cmd]
        self.llamadas.append((cmd, {"cwd": cwd, "input": entrada}))
        self.cwd_actual = cwd
        r = self._despachar(cmd)
        return r.returncode, r.stdout

    def _despachar(self, cmd):
        unido = " ".join(cmd)
        if cmd[0] == "git":
            return self._git(cmd)
        if cmd[0] == "py":
            return self._py(cmd)
        if cmd[0].lower().endswith("python.exe"):
            return self._python_del_venv(cmd)
        if cmd[0] == "wsl":
            return self._wsl(cmd)
        if cmd[0] == "gh":
            return _cp(cmd, self.rc_gh, self.salida_gh)
        raise AssertionError(f"comando inesperado: {unido}")

    def _git(self, cmd):
        unido = " ".join(cmd)
        en_clon = "-C" in cmd and "clon-agi_core" in cmd[cmd.index("-C") + 1]
        if "worktree" in cmd:
            return self._worktree(cmd)
        if "rev-parse" in cmd:
            return _cp(cmd, 0, ((self.clon_head if en_clon else self.head) + "\n").encode())
        if "status" in cmd:
            return _cp(cmd, 0, (self.clon_sucio if en_clon else self.sucio).encode())
        if "show" in cmd:
            return _cp(cmd, 0, self.requirements)
        if "archive" in cmd:
            return _cp(cmd, 0, b"TAR-" + cmd[-1].encode())
        raise AssertionError(f"git inesperado: {unido}")

    def _worktree(self, cmd):
        """`git worktree add --detach <dir> <sha>` deja solo lo seguido (no tests/test_nuevo.py)."""
        accion = cmd[cmd.index("worktree") + 1]
        if accion == "add":
            if self.rc_worktree:
                return _cp(cmd, self.rc_worktree, b"fatal: no se pudo crear el arbol")
            destino = Path(cmd[-2])
            (destino / "tests").mkdir(parents=True)
            (destino / "tests" / "test_ok.py").write_text("")
            (destino / "requirements.txt").write_bytes(self.requirements)
        elif accion == "remove":
            shutil.rmtree(cmd[-1], ignore_errors=True)
        return _cp(cmd)

    def _py(self, cmd):
        version = cmd[1].lstrip("-")
        if version in self.python_ausente:
            return _cp(cmd, 103, b"No suitable Python runtime found")
        if "venv" in cmd:
            destino = Path(cmd[-1])
            (destino / "Scripts").mkdir(parents=True, exist_ok=True)
            (destino / "Scripts" / "python.exe").write_text("")
        return _cp(cmd)

    def _python_del_venv(self, cmd):
        if "pytest" in cmd:
            contrato = any("test_dependency_contract" in c for c in cmd)
            rc = self.rc_contrato if contrato else self.rc_suite
            # un tests/test_nuevo.py (sin seguir) que falla: solo cuenta si está en la carpeta
            # donde se ejecuta pytest
            if self.cwd_actual and (Path(self.cwd_actual) / "tests" / "test_nuevo.py").exists():
                rc = 1
            ok = b"3 passed in 0.10s\n" if rc == 0 else b"1 failed, 2 passed in 0.10s\n"
            return _cp(cmd, rc, b"... linea previa\n" + ok)
        if "-c" in cmd:
            return _cp(cmd, 0, b"3.11.9 1.11.1\n")
        return _cp(cmd)  # pip install, pip check...

    def _wsl(self, cmd):
        if any("tar -x" in a for a in cmd):  # la extracción del árbol; el script va por stdin
            return _cp(cmd)
        salida = self.salida_wsl + ("... pytest\n1 passed in 0.1s\n" if self.rc_wsl == 0 else "1 failed\n")
        return _cp(cmd, self.rc_wsl, salida.encode())


@pytest.fixture()
def sim(monkeypatch):
    s = Simulador()
    # Se sustituye _ejecutar de ci_local, NO subprocess.run: ese lo usa también la biblioteca estándar
    monkeypatch.setattr(ci_local, "_ejecutar", s)
    return s


def _montar_entorno(carpeta_temporal, prefijo_repo="cilocal-repo-", prefijo_base="cilocal-base-"):
    """Repo de mentira con requirements.txt y el workflow fijado, más la carpeta de datos."""
    repo = carpeta_temporal.crear(prefijo_repo)
    base = carpeta_temporal.crear(prefijo_base)
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / ".github" / "workflows" / "mcp-pinned-source.yml").write_text(WORKFLOW_PIN, encoding="utf-8")
    (repo / "requirements.txt").write_bytes(REQ_A)
    return repo, base


@pytest.fixture()
def entorno(sim, carpeta_temporal, monkeypatch):
    return _montar_entorno(carpeta_temporal)


def ejecutar(entorno, *args):
    repo, base = entorno
    return ci_local.main(list(args), repo=repo, base=base)


def informe(entorno, sha=SHA):
    return (entorno[1] / "informes" / f"{sha}.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------- árbol sucio ----------------
def test_arbol_con_cambios_seguidos_se_niega_sin_ejecutar_nada(sim, entorno):
    sim.sucio = " M server.py\n"
    codigo = ejecutar(entorno, "--wsl", "--status")
    assert codigo != 0
    # solo se miró git: ni py, ni pytest, ni wsl, ni gh
    assert all(c[0] == "git" for c in sim.comandos())
    assert not (entorno[1] / "informes").exists()


def test_la_comprobacion_ignora_los_archivos_sin_seguir(sim, entorno):
    ejecutar(entorno)
    (estado,) = sim.con("status")
    assert "--porcelain" in estado and "--untracked-files=no" in estado


def test_arbol_limpio_ejecuta(sim, entorno):
    assert ejecutar(entorno) == 0
    assert sim.con("-m", "pytest")


# ------------------------------------------------------------------ el hash ------------------
def test_informe_y_estado_llevan_el_hash_de_head(sim, entorno):
    ejecutar(entorno, "--status")
    assert SHA in informe(entorno)
    (gh,) = sim.con("gh")
    assert f"statuses/{SHA}" in " ".join(gh)
    assert "repos/Alphonsus411/agix_only_mcp/" in " ".join(gh)


def test_el_informe_tiene_entornos_versiones_y_salida_de_pytest(sim, entorno, monkeypatch):
    fija = datetime.datetime(2026, 12, 14, 10, 30, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=1)))
    monkeypatch.setattr(ci_local, "ahora", lambda: fija)
    ejecutar(entorno)
    texto = informe(entorno)
    assert "3.11.9" in texto and "1.11.1" in texto
    assert platform.platform() in texto
    assert "3 passed in 0.10s" in texto
    assert "2026-12-14T10:30:00+01:00" in texto  # la fecha, la del reloj fijado


# ------------------------------------------------------------- fallos y --status -----------
def test_entorno_que_falla_da_salida_distinta_de_cero_e_informe_con_el_fallo(sim, entorno):
    sim.rc_suite = 1
    assert ejecutar(entorno) != 0
    texto = informe(entorno)
    assert "1 failed, 2 passed" in texto
    assert "FALLO" in texto


def test_status_con_fallo_publica_failure_y_nunca_success(sim, entorno):
    sim.rc_suite = 1
    assert ejecutar(entorno, "--status") != 0
    (gh,) = sim.con("gh")
    unido = " ".join(gh)
    assert "state=failure" in unido
    assert "state=success" not in unido


def test_status_con_todo_en_verde_publica_success_con_contexto_y_entornos(sim, entorno):
    assert ejecutar(entorno, "--status") == 0
    (gh,) = sim.con("gh")
    unido = " ".join(gh)
    assert "state=success" in unido
    assert "context=ci-local" in unido
    assert "3.11" in unido and "3.12" in unido


def test_sin_status_no_se_publica_nada(sim, entorno):
    ejecutar(entorno)
    assert not sim.con("gh")


def test_si_falla_el_contrato_no_se_lanza_la_suite_completa(sim, entorno):
    sim.rc_contrato = 1
    assert ejecutar(entorno, "--pythons", "3.11") != 0
    suites = [c for c in sim.con("-m", "pytest") if not any("test_dependency_contract" in x for x in c)]
    assert suites == []


def test_el_contrato_va_antes_que_la_suite(sim, entorno):
    ejecutar(entorno, "--pythons", "3.11")
    pytests = sim.con("-m", "pytest")
    assert "test_dependency_contract" in " ".join(pytests[0])
    assert "test_dependency_contract" not in " ".join(pytests[1])


def test_python_que_no_existe_cuenta_como_fallo_no_como_exito(sim, entorno):
    sim.python_ausente = {"3.12"}
    assert ejecutar(entorno, "--status") != 0
    (gh,) = sim.con("gh")
    assert "state=failure" in " ".join(gh)
    assert "3.12" in informe(entorno)


def test_fallo_al_publicar_el_estado_da_salida_distinta_de_cero(sim, entorno):
    sim.rc_gh = 1
    assert ejecutar(entorno, "--status") != 0


# ---------------------------------------------------------------- venv -----------------------
def test_usa_el_lanzador_py_y_un_venv_fuera_del_repo(sim, entorno):
    repo, base = entorno
    ejecutar(entorno, "--pythons", "3.11", "3.12")
    creaciones = sim.con("-m", "venv")
    assert [c[:2] for c in creaciones] == [["py", "-3.11"], ["py", "-3.12"]]
    for c in creaciones:
        destino = Path(c[-1])
        assert repo not in destino.parents
        assert base in destino.parents
        assert destino.name in ("py311", "py312")


def test_venv_reutilizado_si_requirements_no_cambia(sim, entorno):
    ejecutar(entorno, "--pythons", "3.11")
    assert len(sim.con("-m", "venv")) == 1
    instalaciones = len(sim.con("pip", "install", "-r"))
    ejecutar(entorno, "--pythons", "3.11")
    assert len(sim.con("-m", "venv")) == 1
    assert len(sim.con("pip", "install", "-r")) == instalaciones


def test_venv_reinstalado_si_cambia_requirements(sim, entorno):
    ejecutar(entorno, "--pythons", "3.11")
    sim.requirements = REQ_B
    ejecutar(entorno, "--pythons", "3.11")
    assert len(sim.con("-m", "venv")) == 2
    assert len(sim.con("pip", "install", "-r")) == 2


def test_el_hash_de_requirements_sale_del_commit_no_de_la_carpeta(sim, entorno):
    ejecutar(entorno, "--pythons", "3.11")
    (show,) = sim.con("show")
    assert f"{SHA}:requirements.txt" in " ".join(show)
    venv = entorno[1] / "py311"
    assert (venv / ".requirements.sha256").read_text().strip() == hashlib.sha256(REQ_A).hexdigest()


def test_instala_requirements_y_pytest(sim, entorno):
    ejecutar(entorno, "--pythons", "3.11")
    instalaciones = sim.con("pip", "install", "-r")
    assert len(instalaciones) == 1, (instalaciones, [c for c, _ in sim.llamadas])
    (instalacion,) = instalaciones
    assert "requirements.txt" in " ".join(instalacion) and "pytest" in instalacion


def test_instalacion_fallida_no_deja_el_venv_como_valido(sim, entorno, monkeypatch):
    original = sim._python_del_venv

    def falla_pip(cmd):
        if "pip" in cmd and "-r" in cmd:
            return _cp(cmd, 1, b"ERROR: no se pudo instalar\n")
        return original(cmd)

    monkeypatch.setattr(sim, "_python_del_venv", falla_pip)
    assert ejecutar(entorno, "--pythons", "3.11") != 0
    assert not (entorno[1] / "py311" / ".requirements.sha256").exists()


# ------------------------------------------------------------------- --wsl -------------------
def test_wsl_usa_git_archive_del_hash_y_no_la_carpeta_de_trabajo(sim, entorno):
    assert ejecutar(entorno, "--wsl", "--pythons", "3.11") == 0
    (archive,) = sim.con("archive")
    assert SHA in archive
    llamadas_wsl = [(c, kw) for c, kw in sim.llamadas if c[0] == "wsl"]
    assert llamadas_wsl
    for cmd, kw in llamadas_wsl:
        assert "/mnt/c" not in " ".join(cmd)
        assert "cwd" not in kw or kw["cwd"] is None
    # el árbol exacto del hash viaja por stdin al tar de WSL
    extraccion = [kw for c, kw in llamadas_wsl if any("tar -x" in a for a in c)]
    assert extraccion and extraccion[0]["input"] == b"TAR-" + SHA.encode()


def test_wsl_usa_la_distro_ubuntu_y_el_informe_la_incluye(sim, entorno):
    ejecutar(entorno, "--wsl", "--pythons", "3.11")
    for c in sim.con("wsl"):
        assert c[:3] == ["wsl", "-d", "Ubuntu"]
    assert "Ubuntu 24.04" in informe(entorno)
    assert "3.12.3" in informe(entorno)


def test_wsl_que_falla_da_salida_distinta_de_cero_y_status_failure(sim, entorno):
    sim.rc_wsl = 6
    assert ejecutar(entorno, "--wsl", "--status") != 0
    (gh,) = sim.con("gh")
    assert "state=failure" in " ".join(gh)
    assert "1 failed" in informe(entorno)


def test_wsl_sin_python3_venv_dice_que_instalar(sim, entorno):
    sim.rc_wsl = 3
    sim.salida_wsl = "##OS=Ubuntu 24.04\nThe virtual environment was not created successfully\n##FALTA_VENV\n"
    assert ejecutar(entorno, "--wsl") != 0
    assert "python3-venv" in informe(entorno)
    assert "apt install" in informe(entorno)


def test_wsl_sin_marca_pero_con_codigo_de_venv_tambien_se_detecta(sim, entorno):
    sim.rc_wsl = 3
    sim.salida_wsl = ""
    ejecutar(entorno, "--wsl")
    assert "python3-venv" in informe(entorno)


def test_wsl_el_script_comprueba_de_verdad_que_el_venv_tiene_pip():
    # `python3 -m venv --help` funciona aunque falte python3-venv: hay que crear el venv y usarlo
    script = ci_local.SCRIPT_WSL
    assert "-m venv" in script and "--help" not in script
    assert "-m pip --version" in script


def test_script_wsl_cada_paso_sale_con_su_propio_codigo_y_nunca_con_el_de_pytest_o_pip():
    """3 venv, 4 instalación, 5 contrato, 6 suite. pytest devuelve 3 en un error interno: no puede
    acabar siendo «falta python3-venv». Ningún paso deja pasar su código ni `exit $?`."""
    script = ci_local.SCRIPT_WSL
    lineas = [l.strip() for l in script.splitlines() if l.strip()]

    def con(trozo):
        return [l for l in lineas if trozo in l and "$V/bin/python" in l and not l.startswith("echo")]

    for trozo, codigo in (("-m pip install", 4), ("-m pytest tests/test_dependency_contract.py", 5),
                          ("-m pytest tests -q", 6)):
        encontradas = con(trozo)
        assert encontradas, trozo
        for linea in encontradas:
            assert linea.endswith(f"|| exit {codigo}"), linea
    assert 'echo "$REQ" > "$V/.requirements.sha256" || exit 4' in lineas  # la escritura del sello
    assert script.count("exit 3") == 1  # solo en el bloque de creación del venv
    assert lineas[-1].endswith("|| exit 6")  # lo último que se ejecuta es la suite, traducida
    for malo in ("exit $?", 'exit "$?"', "set -e", "exec "):
        assert malo not in script, malo


def _bash_real_de_linux():
    return sys.platform != "win32" and shutil.which("bash") is not None


@pytest.mark.skipif(not _bash_real_de_linux(), reason="el script de WSL solo se ejecuta en Linux")
@pytest.mark.parametrize("rc_contrato, rc_suite, esperado", [
    (3, 0, 5),  # error interno de pytest (3) en el contrato -> 5, NO 3
    (0, 3, 6),  # error interno de pytest (3) en la suite -> 6, NO 3
    (1, 0, 5), (0, 1, 6), (0, 0, 0),
])
def test_script_wsl_traduce_los_codigos_de_pytest_ejecutado_con_bash_real(
        carpeta_temporal, rc_contrato, rc_suite, esperado):
    home = carpeta_temporal.crear("cilocal-home-")
    base = home / "agix-mcp-ci"
    (base / f"src-{SHA}").mkdir(parents=True)
    bin_ = base / "venv-wsl" / "bin"
    bin_.mkdir(parents=True)
    (base / "venv-wsl" / ".requirements.sha256").write_text("hash\n")  # venv vigente: no se rehace
    falso = bin_ / "python"
    falso.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        f"  *test_dependency_contract*) exit {rc_contrato};;\n"
        f'  *"-m pytest tests"*) exit {rc_suite};;\n'
        "esac\n"
        "echo 3.12.0\n"
    )
    falso.chmod(0o755)
    r = subprocess.run(["bash", "-s", "--", SHA, "hash"], input=ci_local.SCRIPT_WSL.encode(),
                       env={**os.environ, "HOME": str(home)}, capture_output=True)
    assert r.returncode == esperado, r.stdout + r.stderr


@pytest.mark.skipif(not _bash_real_de_linux(), reason="el script de WSL solo se ejecuta en Linux")
@pytest.mark.parametrize("python3_falso, pip_install, esperado", [
    ("exit 1", 0, 3),  # `python3 -m venv` falla: falta python3-venv
    ("ok", 3, 4),  # el venv se crea pero pip install devuelve 3: instalación (4), NO 3
])
def test_script_wsl_venv_e_instalacion_tienen_codigos_distintos_con_bash_real(
        carpeta_temporal, python3_falso, pip_install, esperado):
    home = carpeta_temporal.crear("cilocal-home-")
    base = home / "agix-mcp-ci"
    (base / f"src-{SHA}").mkdir(parents=True)
    (base / f"src-{SHA}" / "requirements.txt").write_text("")
    path_falso = carpeta_temporal.crear("cilocal-path-")
    py3 = path_falso / "python3"
    crea_venv = (  # un python3 que "crea" el venv con un python falso dentro
        'V="$3"; mkdir -p "$V/bin"; '
        f'printf \'#!/bin/sh\\ncase "$*" in *"pip install"*) exit {pip_install};; esac\\nexit 0\\n\' > "$V/bin/python"; '
        'chmod +x "$V/bin/python"'
    )
    py3.write_text("#!/bin/sh\n" + (python3_falso if python3_falso != "ok" else crea_venv) + "\n")
    py3.chmod(0o755)
    r = subprocess.run(["bash", "-s", "--", SHA, "hash"], input=ci_local.SCRIPT_WSL.encode(),
                       env={**os.environ, "HOME": str(home), "PATH": f"{path_falso}:{os.environ['PATH']}"},
                       capture_output=True)
    assert r.returncode == esperado, r.stdout + r.stderr


@pytest.mark.skipif(not _bash_real_de_linux(), reason="el script de WSL solo se ejecuta en Linux")
def test_script_wsl_si_falla_solo_la_instalacion_de_requirements_sale_con_4_con_bash_real(carpeta_temporal):
    """`pip install --upgrade pip` pasa y falla solo `pip install -r requirements.txt pytest` (con 3,
    el código de pytest en error interno y el de «falta venv»): el script debe salir con 4."""
    home = carpeta_temporal.crear("cilocal-home-")
    base = home / "agix-mcp-ci"
    (base / f"src-{SHA}").mkdir(parents=True)
    (base / f"src-{SHA}" / "requirements.txt").write_text("")
    path_falso = carpeta_temporal.crear("cilocal-path-")
    py3 = path_falso / "python3"
    py3.write_text(
        "#!/bin/sh\n"
        'V="$3"; mkdir -p "$V/bin"; '
        "printf '#!/bin/sh\\ncase \"$*\" in *\"-r requirements.txt\"*) exit 3;; esac\\nexit 0\\n' > \"$V/bin/python\"; "
        'chmod +x "$V/bin/python"\n'
    )
    py3.chmod(0o755)
    r = subprocess.run(["bash", "-s", "--", SHA, "hash"], input=ci_local.SCRIPT_WSL.encode(),
                       env={**os.environ, "HOME": str(home), "PATH": f"{path_falso}:{os.environ['PATH']}"},
                       capture_output=True)
    assert r.returncode == 4, r.stdout + r.stderr


@pytest.mark.skipif(not _bash_real_de_linux(), reason="el script de WSL solo se ejecuta en Linux")
def test_script_wsl_si_falla_la_escritura_del_sello_sale_con_4_con_bash_real(carpeta_temporal):
    """El sello (.requirements.sha256) es una CARPETA: `echo > sello` falla. Sin `|| exit 4` el script
    seguiría y saldría con 0 (el python falso pasa contrato y suite), dando por bueno un venv sin sello."""
    home = carpeta_temporal.crear("cilocal-home-")
    base = home / "agix-mcp-ci"
    (base / f"src-{SHA}").mkdir(parents=True)
    (base / f"src-{SHA}" / "requirements.txt").write_text("")
    path_falso = carpeta_temporal.crear("cilocal-path-")
    py3 = path_falso / "python3"
    py3.write_text(
        "#!/bin/sh\n"
        'V="$3"; mkdir -p "$V/bin" "$V/.requirements.sha256"; '  # el sello ya existe, como carpeta
        "printf '#!/bin/sh\\nexit 0\\n' > \"$V/bin/python\"; chmod +x \"$V/bin/python\"\n"
    )
    py3.chmod(0o755)
    r = subprocess.run(["bash", "-s", "--", SHA, "hash"], input=ci_local.SCRIPT_WSL.encode(),
                       env={**os.environ, "HOME": str(home), "PATH": f"{path_falso}:{os.environ['PATH']}"},
                       capture_output=True)
    assert r.returncode == 4, r.stdout + r.stderr


def test_el_aviso_del_codigo_3_dice_que_falta_python3_o_python3_venv_en_wsl(sim, entorno):
    sim.rc_wsl = 3
    sim.salida_wsl = ""
    ejecutar(entorno, "--wsl")
    texto = informe(entorno)
    assert "falta python3 o python3-venv en WSL" in texto
    assert "apt install" in texto


def test_wsl_el_script_ejecuta_contrato_y_despues_la_suite():
    script = ci_local.SCRIPT_WSL
    assert script.index("test_dependency_contract") < script.index("pytest tests -q")


# ------------------------------------------------------------------ --pinned -----------------
def test_pinned_lee_el_commit_del_workflow(sim, entorno):
    repo, _ = entorno
    assert ci_local.commit_fijado(repo) == PIN


def test_pinned_usa_el_commit_del_workflow_y_no_uno_fijo_en_el_script(sim, entorno):
    repo, _ = entorno
    otro = "a" * 40
    workflow = repo / ".github" / "workflows" / "mcp-pinned-source.yml"
    workflow.write_text(WORKFLOW_PIN.replace(PIN, otro), encoding="utf-8")
    assert ci_local.commit_fijado(repo) == otro
    sim.clon_head = otro  # el clon está en el commit nuevo del workflow
    assert ejecutar(entorno, "--pinned", "clon-agi_core", "--pythons", "3.11") == 0
    assert otro in informe(entorno)
    sim.clon_head = PIN  # y el commit antiguo ya no vale
    assert ejecutar(entorno, "--pinned", "clon-agi_core", "--pythons", "3.11") != 0


def test_pinned_falla_si_el_workflow_no_trae_commit(sim, entorno):
    repo, _ = entorno
    (repo / ".github" / "workflows" / "mcp-pinned-source.yml").write_text("jobs: {}\n")
    with pytest.raises(ci_local.ErrorCI):
        ci_local.commit_fijado(repo)


def test_pinned_con_el_clon_en_el_commit_correcto_instala_desde_el_codigo(sim, entorno):
    assert ejecutar(entorno, "--pinned", "clon-agi_core", "--pythons", "3.11") == 0
    (instalacion,) = sim.con("--no-deps", "--force-reinstall")
    assert "clon-agi_core" in " ".join(instalacion)
    assert sim.con("pip", "check")
    assert "pinned" in informe(entorno).lower()
    assert PIN in informe(entorno)


def test_pinned_usa_un_venv_aparte(sim, entorno):
    ejecutar(entorno, "--pinned", "clon-agi_core", "--pythons", "3.11")
    destinos = {Path(c[-1]).name for c in sim.con("-m", "venv")}
    assert destinos == {"py311", "pinned-py311"}


def test_pinned_falla_si_el_clon_esta_en_otro_commit(sim, entorno):
    sim.clon_head = OTRO_SHA
    assert ejecutar(entorno, "--pinned", "clon-agi_core", "--pythons", "3.11", "--status") != 0
    assert not sim.con("--force-reinstall")
    assert OTRO_SHA in informe(entorno)
    (gh,) = sim.con("gh")
    assert "state=failure" in " ".join(gh)


def test_pinned_falla_si_el_clon_tiene_cambios_seguidos(sim, entorno):
    sim.clon_sucio = " M setup.py\n"
    assert ejecutar(entorno, "--pinned", "clon-agi_core", "--pythons", "3.11") != 0
    assert not sim.con("--force-reinstall")


def test_pinned_con_contrato_o_suite_fallidos_da_salida_distinta_de_cero(sim, entorno):
    sim.rc_suite = 1
    assert ejecutar(entorno, "--pinned", "clon-agi_core", "--pythons", "3.11") != 0


# ------------------------------------------------------------- argumentos ---------------------
def test_pythons_por_defecto_son_311_y_312(sim, entorno):
    ejecutar(entorno)
    assert [c[1] for c in sim.con("-m", "venv")] == ["-3.11", "-3.12"]


# ------------------------- Windows prueba el árbol exacto del commit, no la carpeta de trabajo ---
def _sin_seguir_que_falla(repo):
    """tests/test_nuevo.py creado y sin `git add`: no está en el commit y, si pytest lo viera, fallaría."""
    (repo / "tests").mkdir(exist_ok=True)
    (repo / "tests" / "test_nuevo.py").write_text("def test_nuevo():\n    assert False\n")


def test_un_test_sin_seguir_que_falla_no_afecta_al_resultado(sim, entorno):
    repo, base = entorno
    _sin_seguir_que_falla(repo)
    assert ejecutar(entorno, "--pythons", "3.11", "--status") == 0
    (gh,) = sim.con("gh")
    assert "state=success" in " ".join(gh)
    assert "FALLO" not in informe(entorno)


def test_pytest_se_ejecuta_en_el_arbol_del_commit_y_no_en_el_repo(sim, entorno):
    repo, base = entorno
    ejecutar(entorno, "--pythons", "3.11", "3.12")
    arbol = base / f"src-{SHA}"
    pytests = sim.con_kw("-m", "pytest")
    assert len(pytests) == 4  # contrato y suite, dos versiones
    for _, kw in pytests:
        assert Path(kw["cwd"]) == arbol
    # lo que se instala también sale del árbol del commit
    for c in sim.con("pip", "install", "-r"):
        assert str(arbol / "requirements.txt") in c


def test_el_arbol_se_crea_con_worktree_detach_del_hash_fuera_del_repo(sim, entorno):
    repo, base = entorno
    ejecutar(entorno, "--pythons", "3.11")
    (add,) = sim.con("worktree", "add")
    assert "--detach" in add and add[-1] == SHA
    assert Path(add[-2]) == base / f"src-{SHA}"
    assert repo not in Path(add[-2]).parents


def test_pinned_tambien_se_ejecuta_en_el_arbol_del_commit(sim, entorno):
    repo, base = entorno
    _sin_seguir_que_falla(repo)
    assert ejecutar(entorno, "--pinned", "clon-agi_core", "--pythons", "3.11") == 0
    pytests = sim.con_kw("-m", "pytest")
    assert len(pytests) == 4  # contrato y suite, del entorno normal y del fijado
    for _, kw in pytests:
        assert Path(kw["cwd"]) == base / f"src-{SHA}"


def test_quitar_arbol_no_toca_carpetas_fuera_de_la_carpeta_de_datos(sim, entorno):
    repo, base = entorno
    ci_local.quitar_arbol(repo, repo, base)  # le pasan el propio repo por error
    assert not sim.con("worktree", "remove")
    assert repo.exists()


def test_el_arbol_se_borra_al_terminar(sim, entorno):
    ejecutar(entorno, "--pythons", "3.11")
    (quitar,) = sim.con("worktree", "remove")
    assert quitar[-1] == str(entorno[1] / f"src-{SHA}")
    assert not (entorno[1] / f"src-{SHA}").exists()


def test_el_arbol_se_borra_aunque_falle_un_entorno(sim, entorno):
    sim.rc_suite = 1
    assert ejecutar(entorno, "--pythons", "3.11") != 0
    assert sim.con("worktree", "remove")
    assert not (entorno[1] / f"src-{SHA}").exists()


def test_se_borran_restos_de_arboles_de_ejecuciones_anteriores(sim, entorno):
    resto = entorno[1] / f"src-{OTRO_SHA}"
    resto.mkdir(parents=True)
    (resto / "viejo.txt").write_text("x")
    ejecutar(entorno, "--pythons", "3.11")
    assert not resto.exists()
    assert sim.con("worktree", "prune")


def test_si_no_se_puede_crear_el_arbol_el_entorno_falla_y_no_se_ejecuta_pytest(sim, entorno):
    sim.rc_worktree = 128
    assert ejecutar(entorno, "--pythons", "3.11", "--status") != 0
    assert not sim.con("-m", "pytest")
    (gh,) = sim.con("gh")
    assert "state=failure" in " ".join(gh)
    assert "no se pudo crear el arbol" in informe(entorno)


# ------------------------------------------------ --status: el commit tiene que estar en GitHub --
def test_status_con_commit_que_no_esta_en_github_dice_que_hay_que_hacer_push(sim, entorno, capsys):
    sim.rc_gh = 1
    sim.salida_gh = f"gh: No commit found for SHA: {SHA} (HTTP 422)".encode()
    assert ejecutar(entorno, "--status") != 0
    err = capsys.readouterr().err
    assert "push" in err.lower()
    assert SHA in err


def test_status_con_repo_no_visible_apunta_a_la_cuenta_de_gh(sim, entorno, capsys):
    sim.rc_gh = 1
    sim.salida_gh = b"gh: Not Found (HTTP 404)"
    assert ejecutar(entorno, "--status") != 0
    err = capsys.readouterr().err
    assert "Alphonsus411" in err
    assert "gh auth" in err
    assert "push" not in err.lower()


def test_status_con_otro_error_de_gh_muestra_su_salida(sim, entorno, capsys):
    sim.rc_gh = 1
    sim.salida_gh = b"gh: algo raro de red"
    assert ejecutar(entorno, "--status") != 0
    err = capsys.readouterr().err
    assert "algo raro de red" in err
    assert "push" not in err.lower()


# ------------------------------------------------------------- WSL: sin copias de otros commits --
def test_wsl_borra_las_copias_de_otros_commits_antes_de_extraer(sim, entorno):
    ejecutar(entorno, "--wsl", "--pythons", "3.11")
    (extraccion,) = [c for c in sim.con("wsl") if any("tar -x" in a for a in c)]
    orden = " ".join(extraccion)
    assert "rm -rf ~/agix-mcp-ci/src-*" in orden
    assert orden.index("rm -rf ~/agix-mcp-ci/src-*") < orden.index("tar -x")
    assert "venv" not in orden  # el venv de WSL se conserva entre ejecuciones


# ------------- el simulador compara ARGUMENTOS, no subcadenas de la ruta temporal ---------------
# El sufijo aleatorio de mkdtemp sigue a un prefijo que acaba en "-": con "r" la ruta contiene "-r"
# (1 de cada 37) y con "g"+"h" contiene "gh". Con subcadenas, `python.exe -m pip install --upgrade
# pip` casaba con ("pip", "install", "-r") y cualquier comando de la base casaba con ("gh").
def test_con_la_base_cuyo_nombre_lleva_guion_r_hay_una_sola_instalacion_de_requirements(sim, carpeta_temporal):
    entorno_r = _montar_entorno(carpeta_temporal, prefijo_base="cilocal-base-r")
    assert "-r" in str(entorno_r[1])
    ejecutar(entorno_r, "--pythons", "3.11")
    instalaciones = sim.con("pip", "install", "-r")
    assert len(instalaciones) == 1, instalaciones


def test_con_la_ruta_que_contiene_gh_solo_hay_una_llamada_a_gh(sim, carpeta_temporal):
    entorno_gh = _montar_entorno(carpeta_temporal, prefijo_base="cilocal-base-gh")
    assert "gh" in str(entorno_gh[1])
    ejecutar(entorno_gh, "--pythons", "3.11", "--status")
    llamadas_gh = sim.con("gh")
    assert len(llamadas_gh) == 1, llamadas_gh


# ---- el simulador sustituye _ejecutar de ci_local, NO subprocess.run de todo el proceso --------
# Con subprocess.run parcheado, la biblioteca estándar también caía en el simulador: platform.
# platform() lanza `ver` en Windows con Python 3.11 y `uname -p` en Linux, y el simulador lanzaba
# AssertionError("comando inesperado"). En Windows 3.12 no lanza nada, por eso no se veía.
def test_el_simulador_no_sustituye_subprocess_run_de_todo_el_proceso(sim):
    assert subprocess.run is _SUBPROCESS_RUN_ORIGINAL
    assert ci_local.subprocess.run is _SUBPROCESS_RUN_ORIGINAL


def test_un_proceso_real_de_la_biblioteca_estandar_funciona_durante_el_simulador(sim):
    r = subprocess.run([sys.executable, "-c", "print('ok')"], capture_output=True, text=True)
    assert r.stdout.strip() == "ok"


def test_platform_platform_no_pasa_por_el_simulador(sim, monkeypatch):
    monkeypatch.setattr(platform, "_platform_cache", {}, raising=False)  # que lance sus procesos
    monkeypatch.setattr(platform, "_uname_cache", None, raising=False)
    assert platform.platform()
    assert not [c for c in sim.comandos() if c[0] in ("ver", "uname") or "ver" == "".join(c)]


def test_ci_local_solo_usa_subprocess_dentro_de__ejecutar():
    import ast
    arbol = ast.parse((ROOT / "ci_local.py").read_text(encoding="utf-8"))
    permitidos = {id(n) for f in ast.walk(arbol) if isinstance(f, ast.FunctionDef) and f.name == "_ejecutar"
                  for n in ast.walk(f)}
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.ImportFrom) and nodo.module == "subprocess":
            pytest.fail(f"línea {nodo.lineno}: from subprocess import ...; usa _ejecutar")
        if isinstance(nodo, ast.Name) and nodo.id == "subprocess" and id(nodo) not in permitidos:
            pytest.fail(f"línea {nodo.lineno}: subprocess fuera de _ejecutar")
        if isinstance(nodo, ast.Attribute) and isinstance(nodo.value, ast.Name) and nodo.value.id == "os" \
                and nodo.attr in ("system", "popen"):
            pytest.fail(f"línea {nodo.lineno}: os.{nodo.attr} fuera de _ejecutar")


# ---- el aviso de python3-venv solo sale con el código 3, no por una marca en la salida -----------
def test_wsl_con_la_marca_en_la_salida_pero_otro_codigo_no_dice_que_falta_venv(sim, entorno):
    sim.rc_wsl = 6
    sim.salida_wsl = (  # una línea de traceback de un test que menciona la marca, como la real
        "##OS=Ubuntu 24.04\n##PYTHON=3.12.3\n##AGIX=1.11.1\n"
        "        sim.salida_wsl = '...\\n##FALTA_VENV\\n'\n1 failed\n"
    )
    assert ejecutar(entorno, "--wsl") != 0
    assert "FALTA_VENV" in informe(entorno)  # la línea del traceback sigue ahí
    assert "python3-venv" not in informe(entorno)
    assert "apt install" not in informe(entorno)


# ---- los procesos hijos escriben en UTF-8: nada de caracteres de reemplazo en el informe ----------
def test_ejecutar_recoge_la_salida_de_python_con_acentos_sin_caracteres_de_reemplazo():
    """Sin PYTHONUTF8=1, en Windows el hijo escribe en cp1252 por la tubería y se decodificaba mal
    («no est� definido»). Proceso real, sin simulador."""
    rc, salida = ci_local._ejecutar([sys.executable, "-c", "print('no está definido, 6×7')"])
    assert rc == 0
    assert ci_local._texto(salida).strip() == "no está definido, 6×7"


def test_ejecutar_anade_pythonutf8_a_una_copia_del_entorno_y_conserva_path(monkeypatch):
    """PYTHONUTF8=1 se SUMA a una copia de os.environ: sustituir el entorno entero perdería PATH
    (y con él git, gh, wsl, py...). Se captura lo que llega a subprocess.run, sin lanzar nada."""
    capturado = {}

    def falso(cmd, **kw):
        capturado.update(kw)
        return subprocess.CompletedProcess(cmd, 0, stdout=b"")

    monkeypatch.delenv("PYTHONUTF8", raising=False)
    monkeypatch.setattr(ci_local.subprocess, "run", falso)
    ci_local._ejecutar(["git", "--version"])
    env = capturado["env"]
    assert env["PYTHONUTF8"] == "1"
    assert env["PATH"] == os.environ["PATH"]
    assert env == {**os.environ, "PYTHONUTF8": "1"}
    assert "PYTHONUTF8" not in os.environ  # el entorno del propio proceso no se toca


def test_texto_no_lanza_nunca_por_la_codificacion():
    """git, gh y wsl.exe no hacen caso a PYTHONUTF8, y wsl.exe escribe sus mensajes en UTF-16."""
    assert "�" in ci_local._texto(b"error: \xff\xfe no es UTF-8 v\xe1lido")  # no lanza
    assert ci_local._texto(b"") == ""
    # UTF-16 sin BOM, como los mensajes propios de wsl.exe: los NUL no deben quedar en el informe
    assert ci_local._texto("Error de WSL".encode("utf-16-le")) == "Error de WSL"
    assert "\x00" not in ci_local._texto(b"a\x00b\x00")


# ------------------------------------------------- guarda: no se publica success a ciegas -----
def test_estado_nunca_es_success_si_no_se_ejecuto_ningun_entorno(sim, entorno):
    assert ci_local.estado_para_publicar([]) == "failure"


def test_estado_success_solo_si_todos_los_entornos_pasan():
    ok = ci_local.Entorno(nombre="a", so="x", python="3", agix="1", ok=True, salida="")
    mal = ci_local.Entorno(nombre="b", so="x", python="3", agix="1", ok=False, salida="")
    assert ci_local.estado_para_publicar([ok, ok]) == "success"
    assert ci_local.estado_para_publicar([ok, mal]) == "failure"


def test_la_descripcion_del_estado_cabe_en_140_caracteres(sim, entorno):
    ejecutar(entorno, "--status", "--wsl", "--pinned", "clon-agi_core")
    (gh,) = sim.con("gh")
    descripcion = next(a for a in gh if a.startswith("description="))
    assert len(descripcion) - len("description=") <= 140


def test_ci_local_no_llama_a_subprocess_con_shell_true():
    import ast
    arbol = ast.parse((ROOT / "ci_local.py").read_text(encoding="utf-8"))
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.keyword) and nodo.arg == "shell":
            pytest.fail("ci_local.py no debe usar shell=")
