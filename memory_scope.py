"""Qué memoria de AGIX usa cada proyecto (compartido por server.py y los hooks; sin dependencias).

Orden de resolución:
1. AGIX_MCP_DATA: si está definida, esa carpeta y nada más (uso explícito y tests).
2. Un archivo `.agix.json` en la carpeta del proyecto o en cualquiera de sus ancestros:
       {"memoria": "cliente-x"}  -> memoria propia en ~/.agix-mcp/proyectos/cliente-x
       {"memoria": "global"}     -> la memoria global (~/.agix-mcp)
       {"memoria": "off"}        -> sin memoria: ni se lee ni se guarda nada
   Si el archivo está roto o el nombre no es válido, la memoria se desactiva: ante la duda,
   es mejor no guardar nada que mezclar proyectos.
3. Sin archivo: memoria propia del proyecto, aislada de las demás. Su nombre sale de la raíz del
   proyecto (el ancestro más cercano con .git; si no hay, la propia carpeta): `<carpeta>-<hash>`
   en ~/.agix-mcp/proyectos/. Así dos proyectos nunca comparten memoria sin pedirlo, y cualquier
   subcarpeta de un mismo repo usa la misma. La memoria global solo se usa si se pide con
   {"memoria": "global"} o con AGIX_MCP_DEFAULT=global (recupera el comportamiento anterior).

El espíritu Qualia no es por proyecto: es uno solo para todo el PC, en ~/.agix-mcp/qualia
(qualia_dir). Los episodios, decisiones y autonarrativa siguen aislados por proyecto.

AGIX_MCP_REQUIRE_SCOPE=1 desactiva la memoria si no hay .agix.json, en vez de crear la automática.
La carpeta base (~/.agix-mcp) se puede cambiar con AGIX_MCP_HOME.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

MARKER = ".agix.json"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


@dataclass(frozen=True)
class Scope:
    name: str                 # "global", "off", "AGIX_MCP_DATA" o el nombre del proyecto
    data_dir: Path | None     # None si la memoria está desactivada
    source: str               # de dónde sale la decisión
    marker: Path | None = None
    problem: str | None = None
    auto: bool = False        # memoria propia deducida de la carpeta, sin .agix.json

    @property
    def enabled(self) -> bool:
        return self.data_dir is not None

    def describe(self) -> str:
        if not self.enabled:
            why = f" ({self.problem})" if self.problem else ""
            return f"memoria de AGIX desactivada en este proyecto{why}"
        if self.name == "global":
            return "memoria global de AGIX"
        if self.name == "AGIX_MCP_DATA":
            return f"memoria de AGIX en {self.data_dir} (fijada con AGIX_MCP_DATA)"
        if self.auto:
            return f"memoria de AGIX del proyecto «{self.name}» (automática, sin .agix.json)"
        return f"memoria de AGIX del proyecto «{self.name}»"


def base_dir(env: dict | None = None) -> Path:
    env = os.environ if env is None else env
    return Path(env.get("AGIX_MCP_HOME") or Path.home() / ".agix-mcp")


QUALIA_SUBDIR = "qualia"
QUALIA_FILES = ("qualia_estado.json", "qualia_modelos.json", "qualia_config.json")


def qualia_dir(scope: Scope, env: dict | None = None) -> Path | None:
    """Carpeta del espíritu Qualia: una sola, global para todo el PC (~/.agix-mcp/qualia), sea cual
    sea la memoria del proyecto. Excepciones: AGIX_MCP_DATA la deja junto a los datos (tests y uso
    explícito) y, con la memoria desactivada, no hay carpeta (None: nada se lee ni se guarda)."""
    env = os.environ if env is None else env
    if env.get("AGIX_MCP_DATA"):
        return scope.data_dir
    if not scope.enabled:
        return None
    return base_dir(env) / QUALIA_SUBDIR


def find_marker(start: Path) -> Path | None:
    try:
        start = start.resolve()
    except OSError:
        return None
    for folder in (start, *start.parents):
        candidate = folder / MARKER
        if candidate.is_file():
            return candidate
    return None


def project_root(start: Path) -> Path:
    """Raíz del proyecto: el ancestro más cercano con .git; si no hay, la propia carpeta."""
    try:
        start = start.resolve()
    except OSError:
        return start
    for folder in (start, *start.parents):
        if (folder / ".git").exists():
            return folder
    return start


def auto_name(root: Path) -> str:
    """Nombre válido y estable: carpeta en minúsculas + hash corto de la ruta (evita choques)."""
    slug = re.sub(r"[^a-z0-9_-]+", "-", root.name.lower()).strip("-_")[:40] or "proyecto"
    digest = hashlib.sha256(str(root).lower().encode("utf-8")).hexdigest()[:6]
    return f"{slug}-{digest}"


def resolve(start: str | Path | None = None, env: dict | None = None) -> Scope:
    env = os.environ if env is None else env
    if env.get("AGIX_MCP_DATA"):
        return Scope("AGIX_MCP_DATA", Path(env["AGIX_MCP_DATA"]), "variable AGIX_MCP_DATA")

    base = base_dir(env)
    start = Path(start or env.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    marker = find_marker(start)
    if marker is None:
        if env.get("AGIX_MCP_REQUIRE_SCOPE", "").strip().lower() in ("1", "true", "yes", "on"):
            return Scope("off", None, "AGIX_MCP_REQUIRE_SCOPE", None,
                         "sin .agix.json: memoria desactivada por política de aislamiento")
        if env.get("AGIX_MCP_DEFAULT", "").strip().lower() == "global":
            return Scope("global", base, "sin .agix.json: AGIX_MCP_DEFAULT=global")
        name = auto_name(project_root(start))
        return Scope(name, base / "proyectos" / name,
                     "sin .agix.json: memoria propia de la carpeta del proyecto", auto=True)

    def off(problem: str | None) -> Scope:
        return Scope("off", None, str(marker), marker, problem)

    # utf-8-sig: el Bloc de notas de Windows guarda UTF-8 con BOM, que es un fichero válido.
    try:
        raw = marker.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        return off(f"{marker} no es texto UTF-8 válido ({exc.reason} en el byte {exc.start}); "
                   "guárdalo como UTF-8")
    except OSError as exc:
        return off(f"no se pudo leer {marker}: {exc.strerror or type(exc).__name__}")
    try:
        config = json.loads(raw)
    except ValueError as exc:
        detail = (f"{exc.msg} (línea {exc.lineno}, columna {exc.colno})"
                  if isinstance(exc, json.JSONDecodeError) else str(exc))
        return off(f"{marker} no es un JSON válido: {detail}")
    if not isinstance(config, dict):
        return off(f'{marker} debe ser un objeto JSON, como {{"memoria": "mi-proyecto"}}')
    if "memoria" not in config:
        return off(f'a {marker} le falta la clave "memoria"')
    value = config["memoria"]
    if not isinstance(value, str):
        return off(f'"memoria" debe ser un texto en {marker}')
    value = value.strip().lower()
    if value == "off":
        return off(None)
    if value == "global":
        return Scope("global", base, str(marker), marker)
    if not NAME_RE.fullmatch(value):
        return off(f"nombre de memoria no válido en {marker}: usa minúsculas, números, - y _")
    return Scope(value, base / "proyectos" / value, str(marker), marker)
