"""Prueba de humo por stdio: arranca server.py como un proceso aparte, igual que lo lanza Claude Code
(el ejecutable de Python con server.py como único argumento y PYTHONIOENCODING=utf-8), y habla con
él por el cliente stdio del SDK de MCP. Comprueba lo que antes se verificaba a mano en cada PR:
handshake, catálogo exacto de herramientas, stdout limpio (solo JSON-RPC), stderr sin tracebacks,
llamadas representativas y errores con motivo.

Aislamiento: el test nunca lee ni escribe el ~/.agix-mcp real (con el MCP de agix y el hook Stop
activos en la máquina de quien lo ejecuta, comparar ese directorio daría falsos fallos). En su lugar
comprueba, de forma determinista, que todas las rutas que informa el servidor caen dentro de las
carpetas temporales del test y que lo que escribe está donde debe.
"""
import asyncio
import json
import logging
import os
import re
import sys
import tempfile
import time
from pathlib import Path

import pytest
from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]

# Arranca servidores reales (~1-3 s cada uno): fuera de la tanda rápida (pytest -m "not slow").
pytestmark = pytest.mark.slow

# Tiempos máximos generosos: solo evitan que el CI se quede colgado, no miden rendimiento.
ARRANQUE_MAX = 120.0     # initialize
LLAMADA_MAX = 60.0       # cada petición
TOTAL_MAX = 300.0        # toda la sesión

# Catálogo esperado, explícito a propósito: añadir o perder una herramienta exige actualizarlo.
HERRAMIENTAS = frozenset({
    "agix_aesthetic_decide", "agix_cognitive_cycle", "agix_decision_record", "agix_decision_review",
    "agix_dream_record", "agix_dreams_recent", "agix_emotion_update", "agix_ethics_judge",
    "agix_fagi_index", "agix_fuzzy_infer", "agix_goal_register", "agix_harmony",
    "agix_identity_define", "agix_identity_event", "agix_identity_portrait",
    "agix_intention_evaluate", "agix_lesson_correct", "agix_logic_infer", "agix_memory_duplicates",
    "agix_memory_merge", "agix_memory_narrative", "agix_memory_recent", "agix_memory_record",
    "agix_memory_retire", "agix_memory_scope", "agix_memory_search", "agix_memory_timeline",
    "agix_meta_evaluate", "agix_metacognition_state", "agix_narrative_evaluate_action",
    "agix_narrative_query", "agix_narrative_self", "agix_narrative_store", "agix_nash_equilibria",
    "agix_ontology_add",
    "agix_ontology_query", "agix_qualia_configure", "agix_qualia_experience", "agix_qualia_state",
    "agix_resolve_internal_conflict", "agix_simulate_agent", "agix_verify_expression",
})

_IGNORADAS = {".git", ".venv", "venv", "__pycache__", ".pytest_cache", ".idea", "node_modules"}


def _instantanea(raiz: Path, ignorar_cache: bool) -> dict[str, tuple[int, int]]:
    """{ruta relativa: (tamaño, mtime_ns)} de todos los ficheros bajo `raiz`."""
    foto: dict[str, tuple[int, int]] = {}
    if not raiz.exists():
        return foto
    for dirpath, dirnames, filenames in os.walk(raiz):
        if ignorar_cache:
            dirnames[:] = [d for d in dirnames if d not in _IGNORADAS]
        for nombre in filenames:
            p = Path(dirpath) / nombre
            try:
                st = p.stat()
            except OSError:
                continue
            foto[str(p.relative_to(raiz))] = (st.st_size, st.st_mtime_ns)
    return foto


def _texto(resultado) -> str:
    return " ".join(getattr(c, "text", "") for c in resultado.content)


class _CapturaStdio(logging.Handler):
    """El cliente del SDK registra con logger.exception cada línea de stdout que no es JSON-RPC."""
    def __init__(self):
        super().__init__(level=logging.ERROR)
        self.lineas_invalidas: list[str] = []

    def emit(self, record):
        if "Failed to parse JSONRPC" in record.getMessage():
            self.lineas_invalidas.append(record.getMessage())


async def _sesion(params: StdioServerParameters, errlog, informe: dict, completa: bool = True) -> None:
    """Toda la conversación con el servidor; rellena `informe` con lo observado."""
    excepciones: list[BaseException] = []

    async def alerta(mensaje) -> None:  # una línea que no es JSON-RPC llega aquí como excepción
        if isinstance(mensaje, BaseException):
            excepciones.append(mensaje)

    inicio = time.perf_counter()
    async with Client(stdio_client(params, errlog=errlog), message_handler=alerta, read_timeout_seconds=LLAMADA_MAX) as client:
        informe["arranque_s"] = time.perf_counter() - inicio
        informe["server_info"] = client.server_info

        async def llamar(nombre: str, args: dict):
            return await asyncio.wait_for(client.call_tool(nombre, args), LLAMADA_MAX)

        informe["scope"] = await llamar("agix_memory_scope", {})
        if not completa:
            informe["excepciones_stdout"] = excepciones
            return
        informe["herramientas"] = (await asyncio.wait_for(client.list_tools(), LLAMADA_MAX)).tools
        informe["qualia"] = await llamar("agix_qualia_state", {"diary_entries": 1})
        informe["fuzzy"] = await llamar("agix_fuzzy_infer", {
            "inputs": {"riesgo": {"value": 7, "range": [0, 10]},
                       "beneficio": {"value": 3, "range": [0, 10]}},
            "output": {"name": "prioridad", "range": [0, 10]},
            "rules": [{"if": {"riesgo": "alto", "beneficio": "bajo"}, "then": "bajo"},
                      {"if": {"riesgo": "bajo", "beneficio": "alto"}, "then": "alto"}],
        })
        informe["id_invalido"] = await llamar(
            "agix_memory_retire", {"ids": ["e:no-existe"], "reason": "prueba de humo"})
    informe["excepciones_stdout"] = excepciones


def _ejecutar(params: StdioServerParameters, errlog, completa: bool = True) -> dict:
    informe: dict = {}
    captura = _CapturaStdio()
    logger = logging.getLogger("mcp.client.stdio")
    logger.addHandler(captura)
    try:
        asyncio.run(asyncio.wait_for(_sesion(params, errlog, informe, completa), TOTAL_MAX))
    finally:
        logger.removeHandler(captura)
    informe["lineas_invalidas"] = captura.lineas_invalidas
    return informe


def _ficheros(carpeta: Path) -> list[Path]:
    return [p for p in carpeta.rglob("*") if p.is_file()] if carpeta.exists() else []


def _dentro(ruta, carpeta: Path) -> bool:
    try:
        Path(os.path.realpath(ruta)).relative_to(os.path.realpath(carpeta))
        return True
    except ValueError:
        return False


def _scope(resultado) -> dict:
    assert not resultado.is_error, _texto(resultado)
    return json.loads(_texto(resultado))


def _rutas(valor):
    """Todas las cadenas que son rutas absolutas, a cualquier profundidad (cubre claves nuevas)."""
    if isinstance(valor, dict):
        for v in valor.values():
            yield from _rutas(v)
    elif isinstance(valor, list):
        for v in valor:
            yield from _rutas(v)
    elif isinstance(valor, str) and os.path.isabs(valor):
        yield valor


def _lanzar(base: Path, nombre: str, con_data: bool, completa: bool) -> dict:
    """Una sesión con sus propias carpetas temporales (AGIX_MCP_HOME, HOME/USERPROFILE y cwd).
    Con `con_data` también fija AGIX_MCP_DATA; sin ella el servidor decide las rutas como en uso real."""
    casa, datos, home_falso, cwd, logs = (
        base / f"{nombre}-{n}" for n in ("agix-home", "datos", "home", "cwd", "logs"))
    for d in (casa, home_falso, cwd, logs) + ((datos,) if con_data else ()):
        d.mkdir()
    env = {"PYTHONIOENCODING": "utf-8", "AGIX_MCP_HOME": str(casa),
           "HOME": str(home_falso), "USERPROFILE": str(home_falso)}
    if con_data:
        env["AGIX_MCP_DATA"] = str(datos)
    # Igual que la entrada "agix" de la configuración MCP de Claude Code: el ejecutable de Python y
    # server.py; solo se añade el aislamiento.
    params = StdioServerParameters(command=sys.executable, args=[str(ROOT / "server.py")], env=env, cwd=cwd)
    with open(logs / "stderr.txt", "w+", encoding="utf-8", errors="replace") as errlog:
        informe = _ejecutar(params, errlog, completa)
    informe["stderr"] = (logs / "stderr.txt").read_text(encoding="utf-8", errors="replace")
    informe.update(base=base, casa=casa, datos=datos, home_falso=home_falso, cwd=cwd)
    informe["ficheros_casa"] = _ficheros(casa) + (_ficheros(datos) if con_data else [])
    informe["ficheros_home_falso"] = _ficheros(home_falso)
    return informe


@pytest.fixture(scope="module")
def sesion_stdio():
    """Sesión completa con AGIX_MCP_DATA fijada (como los demás tests); devuelve lo observado."""
    antes_repo = _instantanea(ROOT, ignorar_cache=True)
    with tempfile.TemporaryDirectory(prefix="agixmcp-stdio-", ignore_cleanup_errors=True) as base:
        informe = _lanzar(Path(base), "a", con_data=True, completa=True)
        informe["repo_cambiado"] = _instantanea(ROOT, True) != antes_repo
        yield informe


@pytest.fixture(scope="module")
def sesion_sin_data():
    """Sin AGIX_MCP_DATA: el servidor resuelve memoria y Qualia global a partir de AGIX_MCP_HOME,
    como en uso real. Es la que detecta que se ignore AGIX_MCP_HOME."""
    with tempfile.TemporaryDirectory(prefix="agixmcp-stdio-", ignore_cleanup_errors=True) as base:
        yield _lanzar(Path(base), "b", con_data=False, completa=False)


# ------------------------------------------------------------------------------------ pruebas

def test_initialize_correcto_con_nombre_y_version(sesion_stdio, capsys):
    info = sesion_stdio["server_info"]
    assert info.name == "agix"
    assert re.fullmatch(r"\d+\.\d+(\.\d+)?.*", info.version or ""), info.version
    with capsys.disabled():  # informativo: no es una aserción (evita fallos intermitentes)
        print(f"\n[stdio] arranque hasta initialize: {sesion_stdio['arranque_s']:.2f} s", end=" ")


def test_catalogo_de_herramientas_exacto(sesion_stdio):
    reales = {t.name for t in sesion_stdio["herramientas"]}
    assert not HERRAMIENTAS - reales, f"faltan herramientas: {sorted(HERRAMIENTAS - reales)}"
    assert not reales - HERRAMIENTAS, f"herramientas nuevas sin declarar: {sorted(reales - HERRAMIENTAS)}"
    assert len(sesion_stdio["herramientas"]) == len(reales)  # sin duplicados


def test_cada_herramienta_tiene_descripcion_y_esquema(sesion_stdio):
    for t in sesion_stdio["herramientas"]:
        assert (t.description or "").strip(), f"{t.name} sin descripción"
        esquema = t.input_schema
        assert isinstance(esquema, dict) and esquema.get("type") == "object", f"{t.name} sin esquema"
        assert isinstance(esquema.get("properties", {}), dict)


def test_stdout_solo_contiene_json_rpc(sesion_stdio):
    assert sesion_stdio["lineas_invalidas"] == []
    assert sesion_stdio["excepciones_stdout"] == []


def test_stderr_sin_tracebacks_en_un_arranque_limpio(sesion_stdio):
    assert "Traceback (most recent call last)" not in sesion_stdio["stderr"], sesion_stdio["stderr"][-2000:]


def test_memory_scope_usa_la_carpeta_temporal(sesion_stdio):
    scope = _scope(sesion_stdio["scope"])
    assert scope["decided_by"] == "variable AGIX_MCP_DATA"
    assert os.path.realpath(scope["data_dir"]) == os.path.realpath(sesion_stdio["datos"])
    assert _dentro(scope["qualia"]["dir"], sesion_stdio["datos"])   # con DATA, la Qualia va junto a los datos
    assert _dentro(scope["project_dir"], sesion_stdio["cwd"])


def test_todas_las_rutas_del_servidor_estan_en_las_carpetas_temporales(sesion_stdio):
    scope = _scope(sesion_stdio["scope"])
    rutas = list(_rutas(scope))
    assert len(rutas) >= 3, rutas                      # data_dir, qualia.dir, project_dir como mínimo
    fuera = [r for r in rutas if not _dentro(r, sesion_stdio["base"])]
    assert not fuera, f"rutas fuera de las carpetas temporales: {fuera}"
    assert not scope["storage_problems"], scope["storage_problems"]


def test_sin_data_memoria_y_qualia_global_respetan_agix_mcp_home(sesion_sin_data):
    """Como en uso real (sin AGIX_MCP_DATA): memoria del proyecto y Qualia global dentro de
    AGIX_MCP_HOME. Si el servidor lo ignora, caen en HOME/USERPROFILE (también temporal) y esto falla."""
    s = sesion_sin_data
    scope = _scope(s["scope"])
    casa = s["casa"]
    assert _dentro(scope["data_dir"], casa / "proyectos"), scope["data_dir"]
    assert os.path.realpath(scope["qualia"]["dir"]) == os.path.realpath(casa / "qualia"), scope["qualia"]
    assert scope["qualia"]["shared"] is True
    assert _dentro(scope["project_dir"], s["cwd"])
    fuera = [r for r in _rutas(scope) if not _dentro(r, s["base"])]
    assert not fuera, f"rutas fuera de las carpetas temporales: {fuera}"
    assert s["ficheros_casa"], "el servidor no escribió nada en AGIX_MCP_HOME"
    assert not s["ficheros_home_falso"], f"escribió en HOME en vez de en AGIX_MCP_HOME: {s['ficheros_home_falso']}"


def test_qualia_state_responde(sesion_stdio):
    r = sesion_stdio["qualia"]
    assert not r.is_error, _texto(r)
    assert "emotion" in _texto(r).lower() or "mode" in _texto(r).lower()


def test_fuzzy_infer_responde(sesion_stdio):
    r = sesion_stdio["fuzzy"]
    assert not r.is_error, _texto(r)
    assert "value" in _texto(r).lower() or "valor" in _texto(r).lower()


def test_id_invalido_devuelve_error_con_el_motivo(sesion_stdio):
    r = sesion_stdio["id_invalido"]
    texto = _texto(r)
    assert r.is_error
    assert "Ids desconocidos" in texto and "e:no-existe" in texto and "'ids'" in texto


def test_el_servidor_escribe_en_la_carpeta_temporal_y_no_en_el_repositorio(sesion_stdio):
    assert sesion_stdio["ficheros_casa"], "el servidor no escribió nada en la carpeta temporal"
    assert not sesion_stdio["repo_cambiado"], "el servidor escribió dentro del repositorio"
