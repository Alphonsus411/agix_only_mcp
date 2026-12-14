"""CI local: lo que hacían los workflows de GitHub Actions, ejecutado en este PC.

    python ci_local.py [--pythons 3.11 3.12] [--wsl] [--pinned RUTA_AL_CLON] [--status]

El resultado vale para UN commit: se niega a ejecutar con cambios en archivos seguidos y anota el
hash completo de HEAD. Deja el informe en %LOCALAPPDATA%\\agix-mcp-ci\\informes\\<sha>.md, lo imprime
y sale con código != 0 si falla cualquier entorno. Con --status publica el estado del commit
(context ci-local) con `gh api`: success solo si TODOS los entornos pasan.

Solo usa la biblioteca estándar. Los .github/workflows siguen en el repo (desactivados con
`gh workflow disable`); ver la sección "CI local" del README.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import os
import platform
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parent
REPO_GITHUB = "Alphonsus411/agix_only_mcp"
CONTEXTO_ESTADO = "ci-local"
DISTRO_WSL = "Ubuntu"
PYTHONS_POR_DEFECTO = ["3.11", "3.12"]
WORKFLOW_FIJADO = Path(".github") / "workflows" / "mcp-pinned-source.yml"
TEST_CONTRATO = "tests/test_dependency_contract.py"
LINEAS_DE_SALIDA = 15
MAX_DESCRIPCION_ESTADO = 140  # límite de GitHub para la descripción de un estado
SELLO = ".requirements.sha256"

# Script que se ejecuta DENTRO de WSL (se pasa por stdin a `bash -s -- <sha> <hash de requirements>`).
# Crea el venv de verdad y comprueba que tiene pip: `python3 -m venv --help` funciona aunque falte
# python3-venv. Códigos de salida: 3 = falta python3 o python3-venv, 4 = instalación, 5 = contrato,
# 6 = suite.
SCRIPT_WSL = """\
SHA="$1"
REQ="$2"
BASE="$HOME/agix-mcp-ci"
SRC="$BASE/src-$SHA"
V="$BASE/venv-wsl"
cd "$SRC" || exit 1
echo "##OS=$(. /etc/os-release; echo "$PRETTY_NAME")"
if [ ! -x "$V/bin/python" ] || [ "$(cat "$V/.requirements.sha256" 2>/dev/null)" != "$REQ" ]; then
  rm -rf "$V"
  if ! python3 -m venv "$V" || ! "$V/bin/python" -m pip --version; then
    rm -rf "$V"
    exit 3
  fi
  "$V/bin/python" -m pip install --upgrade pip || exit 4
  "$V/bin/python" -m pip install -r requirements.txt pytest || exit 4
  echo "$REQ" > "$V/.requirements.sha256" || exit 4
fi
echo "##PYTHON=$("$V/bin/python" -I -c 'import sys; print(sys.version.split()[0])')"
echo "##AGIX=$("$V/bin/python" -I -c 'import importlib.metadata as m; print(m.version("agix"))')"
"$V/bin/python" -m pytest tests/test_dependency_contract.py -q || exit 5
"$V/bin/python" -m pytest tests -q || exit 6
"""

AYUDA_VENV_WSL = (
    "Código 3: falta python3 o python3-venv en WSL (%s): ejecuta en WSL "
    "`sudo apt install python3 python3-venv` (si lo pide, `python3.X-venv` con tu versión) y repite."
    % DISTRO_WSL
)


class ErrorCI(Exception):
    """Fallo de un entorno o de la preparación; se cuenta como entorno fallido."""


@dataclass
class Entorno:
    nombre: str
    so: str
    python: str
    agix: str
    ok: bool
    salida: str


def ahora() -> datetime.datetime:
    """El reloj del informe (los tests lo sustituyen)."""
    return datetime.datetime.now().astimezone()


# ------------------------------------------------------------------------- subprocesos ------
def _ejecutar(cmd, cwd=None, entrada=None):
    """(código, bytes de stdout+stderr). Único punto por el que se lanzan procesos.

    Los hijos de Python (pytest, pip...) escriben en UTF-8 (PYTHONUTF8=1, sumado a una copia del
    entorno: no se sustituye, perdería PATH). Sin eso, en Windows lo hacen en cp1252 por la
    tubería y se decodificaban con caracteres de reemplazo. git, gh y wsl.exe no lo respetan:
    _texto decodifica sin lanzar nunca."""
    r = subprocess.run(
        [str(c) for c in cmd], cwd=None if cwd is None else str(cwd), input=entrada,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env={**os.environ, "PYTHONUTF8": "1"},
    )
    return r.returncode, r.stdout or b""


def _texto(datos: bytes) -> str:
    return datos.decode("utf-8", errors="replace").replace("\x00", "").replace("\r\n", "\n")


def _ultimas(texto: str, n: int = LINEAS_DE_SALIDA) -> str:
    lineas = [l.rstrip() for l in texto.splitlines() if not l.startswith("##")]
    while lineas and not lineas[-1]:
        lineas.pop()
    return "\n".join(lineas[-n:])


def _exigir(cmd, cwd=None, que=""):
    rc, salida = _ejecutar(cmd, cwd=cwd)
    if rc != 0:
        raise ErrorCI(f"{que or ' '.join(map(str, cmd))} falló (código {rc}):\n{_ultimas(_texto(salida))}")
    return _texto(salida)


# ------------------------------------------------------------------------------- git --------
def _git(repo, *args):
    return ["git", "-C", str(repo), *args]


def hash_de_head(repo) -> str:
    sha = _exigir(_git(repo, "rev-parse", "HEAD"), que="git rev-parse HEAD").strip()
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ErrorCI(f"HEAD no es un hash completo: {sha!r}")
    return sha


def cambios_seguidos(repo) -> str:
    """Salida de `git status --porcelain --untracked-files=no`: vacía = sin cambios seguidos
    (los archivos sin seguir, como .claude/, no cuentan)."""
    return _exigir(_git(repo, "status", "--porcelain", "--untracked-files=no"), que="git status").strip()


def hash_de_requirements(repo, sha) -> str:
    """Hash del requirements.txt DEL COMMIT (no de la carpeta: en Windows cambia con los CRLF)."""
    rc, datos = _ejecutar(_git(repo, "show", f"{sha}:requirements.txt"))
    if rc != 0:
        raise ErrorCI(f"no se pudo leer requirements.txt de {sha}: {_texto(datos)}")
    return hashlib.sha256(datos).hexdigest()


def commit_fijado(repo) -> str:
    """El commit de agi_core fijado en el workflow (se lee de ahí, no se duplica aquí)."""
    texto = (Path(repo) / WORKFLOW_FIJADO).read_text(encoding="utf-8")
    m = re.search(r"repository:\s*\S+/agi_core\s*\n\s*ref:\s*([0-9a-f]{40})\s*$", texto, re.MULTILINE)
    if not m:
        raise ErrorCI(f"no se encontró el commit fijado de agi_core en {WORKFLOW_FIJADO}")
    return m.group(1)


def comprobar_clon(clon, fijado) -> None:
    actual = _exigir(_git(clon, "rev-parse", "HEAD"), que=f"git rev-parse HEAD en {clon}").strip()
    if actual != fijado:
        raise ErrorCI(
            f"el clon de agi_core {clon} está en {actual}, pero el workflow fija {fijado}; "
            f"haz `git -C {clon} checkout {fijado}`"
        )
    if cambios_seguidos(clon):
        raise ErrorCI(f"el clon de agi_core {clon} tiene cambios en archivos seguidos: no vale como {fijado}")


# ----------------------------------------------------------------------------- Windows ------
def crear_arbol(repo, sha, base: Path) -> Path:
    """Árbol exacto del commit (git worktree --detach) donde se ejecuta todo en Windows: un archivo
    sin seguir de la carpeta de trabajo no puede entrar en el «verde en <sha>». También borra los
    restos de ejecuciones interrumpidas."""
    for resto in base.glob("src-*"):
        if resto.is_dir():
            shutil.rmtree(resto, ignore_errors=True)
    _ejecutar(_git(repo, "worktree", "prune"))
    base.mkdir(parents=True, exist_ok=True)
    destino = base / f"src-{sha}"
    _exigir(_git(repo, "worktree", "add", "--detach", destino, sha), que="git worktree add")
    return destino


def quitar_arbol(repo, arbol: Path, base: Path) -> None:
    """Borra el árbol temporal. Solo toca carpetas dentro de la carpeta de datos del CI."""
    if base not in arbol.parents:
        return
    _ejecutar(_git(repo, "worktree", "remove", "--force", arbol))
    if arbol.exists():
        shutil.rmtree(arbol, ignore_errors=True)
    _ejecutar(_git(repo, "worktree", "prune"))


def _python_de(venv: Path) -> Path:
    return venv / "Scripts" / "python.exe"


def preparar_venv(venv: Path, version: str, requirements: Path, sello_esperado: str) -> Path:
    """Reutiliza el venv si su sello coincide con el hash de requirements; si no, lo rehace."""
    py = _python_de(venv)
    sello = venv / SELLO
    if py.exists() and sello.exists() and sello.read_text(encoding="utf-8").strip() == sello_esperado:
        return py
    if venv.exists():
        shutil.rmtree(venv)
    _exigir(["py", f"-{version}", "-m", "venv", venv], que=f"py -{version} -m venv")
    _exigir([py, "-m", "pip", "install", "--upgrade", "pip"], que="pip install --upgrade pip")
    _exigir([py, "-m", "pip", "install", "-r", requirements, "pytest"], que="pip install -r requirements.txt pytest")
    sello.write_text(sello_esperado + "\n", encoding="utf-8")  # solo si todo lo anterior salió bien
    return py


def _versiones(py: Path, repo: Path):
    salida = _exigir(
        [py, "-I", "-c", "import sys, importlib.metadata as m; print(sys.version.split()[0], m.version('agix'))"],
        cwd=repo, que="versión de Python y de AGIX",
    ).split()
    return salida[0], salida[1]


def _contrato_y_suite(py: Path, repo: Path):
    """Igual que el CI: primero el contrato y, solo si pasa, la suite completa."""
    rc, salida = _ejecutar([py, "-m", "pytest", TEST_CONTRATO, "-q"], cwd=repo)
    contrato = _ultimas(_texto(salida))
    if rc != 0:
        return False, "[contrato]\n" + contrato
    rc, salida = _ejecutar([py, "-m", "pytest", "tests", "-q"], cwd=repo)
    ultima = contrato.splitlines()[-1] if contrato else ""
    return rc == 0, "[contrato] " + ultima + "\n" + _ultimas(_texto(salida))


def entorno_windows(version, repo, base, req_hash, clon=None, fijado=None) -> Entorno:
    """`repo` es aquí el árbol exacto del commit (crear_arbol), no la carpeta de trabajo."""
    nombre = f"Windows, Python {version}" + (f", AGIX pinned {fijado[:12]}" if clon else "")
    so, python, agix = platform.platform(), f"{version} (sin comprobar)", "?"
    try:
        venv = base / (f"pinned-py{version.replace('.', '')}" if clon else f"py{version.replace('.', '')}")
        sello = req_hash + (f":{fijado}" if clon else "")
        py = preparar_venv(venv, version, repo / "requirements.txt", sello)
        if clon:
            _exigir([py, "-m", "pip", "install", "--no-deps", "--force-reinstall", clon],
                    que="pip install --no-deps --force-reinstall del clon")
            _exigir([py, "-m", "pip", "check"], que="pip check")
        python, agix = _versiones(py, repo)
        if clon:
            agix += f" (instalado desde el código de agi_core en {fijado})"
        ok, salida = _contrato_y_suite(py, repo)
        return Entorno(nombre, so, python, agix, ok, salida)
    except (ErrorCI, OSError) as e:
        return Entorno(nombre, so, python, agix, False, str(e))


# --------------------------------------------------------------------------------- WSL ------
def entorno_wsl(repo, sha, req_hash) -> Entorno:
    nombre = f"WSL {DISTRO_WSL}"
    wsl = ["wsl", "-d", DISTRO_WSL, "--"]
    try:
        # El árbol exacto del commit (no la carpeta de trabajo, ni /mnt/c: lento y con CRLF).
        rc, tar = _ejecutar(_git(repo, "archive", "--format=tar", sha))
        if rc != 0:
            raise ErrorCI(f"git archive {sha} falló: {_texto(tar)}")
        destino = f"~/agix-mcp-ci/src-{sha}"
        rc, salida = _ejecutar(
            [*wsl, "bash", "-c",
             # borra también las copias de otros commits (no el venv, que se reutiliza)
             f"mkdir -p ~/agix-mcp-ci && rm -rf ~/agix-mcp-ci/src-* && mkdir {destino} && tar -x -C {destino}"],
            entrada=tar,
        )
        if rc != 0:
            raise ErrorCI("no se pudo copiar el árbol a WSL:\n" + _ultimas(_texto(salida)))
        rc, salida = _ejecutar([*wsl, "bash", "-s", "--", sha, req_hash], entrada=SCRIPT_WSL.encode("ascii"))
    except (ErrorCI, OSError) as e:
        return Entorno(nombre, "WSL", "?", "?", False, str(e))
    texto = _texto(salida)
    marcas = dict(re.findall(r"^##(OS|PYTHON|AGIX)=(.*)$", texto, re.MULTILINE))
    resumen = _ultimas(texto)
    if rc == 3:  # solo el código: la salida de los tests puede contener cualquier cadena
        resumen += "\n" + AYUDA_VENV_WSL
    return Entorno(nombre, marcas.get("OS", "WSL (SO desconocido)"), marcas.get("PYTHON", "?"),
                   marcas.get("AGIX", "?"), rc == 0, resumen)


# ------------------------------------------------------------------- informe y estado ------
def estado_para_publicar(entornos) -> str:
    """success solo si hubo entornos y TODOS pasaron; cualquier otra cosa es failure."""
    return "success" if entornos and all(e.ok for e in entornos) else "failure"


def informe_md(sha, fecha, entornos) -> str:
    global_ok = estado_para_publicar(entornos) == "success"
    lineas = [
        f"# CI local de agix-mcp en `{sha}`",
        "",
        f"- Commit: `{sha}`",
        f"- Fecha: {fecha}",
        f"- Resultado: {'✅ TODO EN VERDE' if global_ok else '❌ FALLO'}",
        "",
    ]
    for e in entornos:
        lineas += [
            f"## {e.nombre}: {'✅ OK' if e.ok else '❌ FALLO'}",
            "",
            f"- SO: {e.so}",
            f"- Python: {e.python}",
            f"- AGIX: {e.agix}",
            "",
            "```",
            e.salida,
            "```",
            "",
        ]
    return "\n".join(lineas)


def descripcion_estado(entornos) -> str:
    if estado_para_publicar(entornos) == "success":
        texto = "ci-local OK: " + "; ".join(e.nombre for e in entornos)
    else:
        fallidos = [e.nombre for e in entornos if not e.ok] or ["ningún entorno ejecutado"]
        texto = "ci-local FALLO: " + "; ".join(fallidos)
    return texto[:MAX_DESCRIPCION_ESTADO]


def publicar_estado(sha, entornos) -> bool:
    cmd = ["gh", "api", f"repos/{REPO_GITHUB}/statuses/{sha}",
           "-f", f"state={estado_para_publicar(entornos)}",
           "-f", f"context={CONTEXTO_ESTADO}",
           "-f", f"description={descripcion_estado(entornos)}"]
    rc, salida = _ejecutar(cmd)
    if rc != 0:
        print(_explicar_fallo_gh(sha, _texto(salida)), file=sys.stderr)
    return rc == 0


def _explicar_fallo_gh(sha, salida) -> str:
    bajo = salida.lower()
    if "no commit found" in bajo:  # HTTP 422: GitHub no conoce el commit
        return (f"El commit {sha} no está en GitHub: haz push primero y repite "
                f"(orden: push, y luego ci_local.py --wsl --status).")
    if "not found" in bajo or "404" in bajo:
        return (f"GitHub no encuentra {REPO_GITHUB} con la cuenta actual de gh: comprueba `gh auth status`; "
                "debe estar con la cuenta Alphonsus411 (`gh auth switch`).")
    return "No se pudo publicar el estado:\n" + _ultimas(salida)


# --------------------------------------------------------------------------------- main -----
def _base_por_defecto() -> Path:
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        raise ErrorCI("falta %LOCALAPPDATA%")
    return Path(local) / "agix-mcp-ci"


def _argumentos(argv):
    p = argparse.ArgumentParser(description="CI local de agix-mcp (sustituye a GitHub Actions).")
    p.add_argument("--pythons", nargs="+", default=PYTHONS_POR_DEFECTO, metavar="X.Y",
                   help="versiones de Python de Windows (por defecto: %(default)s)")
    p.add_argument("--wsl", action="store_true", help="repetir todo dentro de WSL (Ubuntu)")
    p.add_argument("--pinned", metavar="CLON", help="clon de agi_core en el commit fijado en el workflow")
    p.add_argument("--status", action="store_true", help="publicar el estado del commit con gh api")
    return p.parse_args(argv)


def main(argv=None, repo=REPO, base=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = _argumentos(argv)
    repo = Path(repo)
    try:
        base = Path(base) if base else _base_por_defecto()
        sha = hash_de_head(repo)
        if cambios_seguidos(repo):
            print("Hay cambios en archivos seguidos: confirma o descarta antes. El resultado vale "
                  "para un commit, no para un árbol sucio.", file=sys.stderr)
            return 2
        req_hash = hash_de_requirements(repo, sha)
    except ErrorCI as e:
        print(e, file=sys.stderr)
        return 2

    entornos = []
    try:
        arbol = crear_arbol(repo, sha, base)
    except (ErrorCI, OSError) as e:  # sin árbol no hay Windows: cuenta como fallo, no como éxito
        arbol, motivo = None, str(e)
    try:
        for v in args.pythons:
            entornos.append(entorno_windows(v, arbol, base, req_hash) if arbol else
                            Entorno(f"Windows, Python {v}", platform.platform(), "?", "?", False, motivo))
        if args.wsl:
            entornos.append(entorno_wsl(repo, sha, req_hash))
        if args.pinned:
            try:
                fijado = commit_fijado(repo)
                comprobar_clon(args.pinned, fijado)
                if not arbol:
                    raise ErrorCI(motivo)
            except (ErrorCI, OSError) as e:
                entornos.append(Entorno("AGIX pinned", platform.platform(), "?", "?", False, str(e)))
            else:
                entornos += [entorno_windows(v, arbol, base, req_hash, clon=args.pinned, fijado=fijado)
                             for v in args.pythons]
    finally:
        if arbol:
            quitar_arbol(repo, arbol, base)

    texto = informe_md(sha, ahora().isoformat(timespec="seconds"), entornos)
    destino = base / "informes" / f"{sha}.md"
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(texto, encoding="utf-8")
    print(texto)
    print(f"Informe guardado en {destino}")

    publicado = publicar_estado(sha, entornos) if args.status else True
    return 0 if estado_para_publicar(entornos) == "success" and publicado else 1


if __name__ == "__main__":
    sys.exit(main())
