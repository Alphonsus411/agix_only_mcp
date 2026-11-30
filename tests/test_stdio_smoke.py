"""Prueba de humo por stdio: arranca server.py como un proceso aparte, igual que lo lanza Claude Code
(el ejecutable de Python con server.py como único argumento y PYTHONIOENCODING=utf-8), y habla con
él por el cliente stdio del SDK de MCP. Comprueba lo que antes se verificaba a mano en cada PR:
handshake, catálogo exacto de herramientas, stdout limpio (solo JSON-RPC), stderr sin tracebacks,
llamadas representativas y errores con motivo, todo con aislamiento total del HOME real.
"""
import asyncio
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


async def _sesion(params: StdioServerParameters, errlog, informe: dict) -> None:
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

        informe["herramientas"] = (await asyncio.wait_for(client.list_tools(), LLAMADA_MAX)).tools
        informe["scope"] = await llamar("agix_memory_scope", {})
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


def _ejecutar(params: StdioServerParameters, errlog) -> dict:
    informe: dict = {}
    captura = _CapturaStdio()
    logger = logging.getLogger("mcp.client.stdio")
    logger.addHandler(captura)
    try:
        asyncio.run(asyncio.wait_for(_sesion(params, errlog, informe), TOTAL_MAX))
    finally:
        logger.removeHandler(captura)
    informe["lineas_invalidas"] = captura.lineas_invalidas
    return informe


@pytest.fixture(scope="module")
def sesion_stdio(tmp_path_factory):
    """Lanza el servidor aislado, ejecuta la sesión completa y devuelve lo observado."""
    real_home = Path.home()
    antes_home = _instantanea(real_home / ".agix-mcp", ignorar_cache=False)
    antes_repo = _instantanea(ROOT, ignorar_cache=True)

    with tempfile.TemporaryDirectory(prefix="agixmcp-stdio-", ignore_cleanup_errors=True) as base:
        base = Path(base)
        casa, datos, home_falso, cwd, logs = (base / n for n in ("agix-home", "datos", "home", "cwd", "logs"))
        for d in (casa, datos, home_falso, cwd, logs):
            d.mkdir()
        # Igual que la entrada "agix" de la configuración MCP de Claude Code: el ejecutable de
        # Python y server.py; solo se añade el aislamiento.
        params = StdioServerParameters(
            command=sys.executable,
            args=[str(ROOT / "server.py")],
            env={"PYTHONIOENCODING": "utf-8",
                 "AGIX_MCP_HOME": str(casa), "AGIX_MCP_DATA": str(datos),
                 "HOME": str(home_falso), "USERPROFILE": str(home_falso)},
            cwd=cwd,
        )
        with open(logs / "stderr.txt", "w+", encoding="utf-8", errors="replace") as errlog:
            informe = _ejecutar(params, errlog)
        informe["stderr"] = (logs / "stderr.txt").read_text(encoding="utf-8", errors="replace")
        informe["datos"] = datos
        informe["ficheros_temporales"] = [p.name for p in datos.rglob("*") if p.is_file()]
        informe["home_cambiado"] = _instantanea(real_home / ".agix-mcp", False) != antes_home
        informe["repo_cambiado"] = _instantanea(ROOT, True) != antes_repo
        yield informe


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
    r = sesion_stdio["scope"]
    assert not r.is_error, _texto(r)
    texto = _texto(r)
    assert "AGIX_MCP_DATA" in texto
    assert str(sesion_stdio["datos"]) in texto or sesion_stdio["datos"].name in texto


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


def test_no_se_ha_escrito_fuera_de_las_carpetas_temporales(sesion_stdio):
    assert sesion_stdio["ficheros_temporales"], "el servidor no escribió nada en la carpeta temporal"
    assert not sesion_stdio["home_cambiado"], "el servidor tocó el ~/.agix-mcp real"
    assert not sesion_stdio["repo_cambiado"], "el servidor escribió dentro del repositorio"
