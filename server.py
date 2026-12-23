"""Servidor MCP que expone AGIX como herramientas de apoyo al razonamiento.

Transporte: stdio. Nada debe escribirse en stdout salvo el protocolo MCP, por eso
el logging va a stderr y cada llamada a AGIX se envuelve en redirect_stdout.

Estado persistente en la carpeta que elige memory_scope.py (por defecto ~/.agix-mcp; por
proyecto con un .agix.json; AGIX_MCP_DATA la fija a mano):
  memoria.json   experiencias registradas (GestorDeMemoria)
  ontologia.json conceptos, atributos y relaciones (Ontology)
"""
from __future__ import annotations

import contextlib
import json
import logging
import math
import os
import re
import shutil
import sys
import warnings
from difflib import SequenceMatcher
from itertools import product
from pathlib import Path
from typing import Any

# --- Logging y entorno antes de importar agix (agix configura logging al importarse)
logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
warnings.filterwarnings("ignore", category=DeprecationWarning)
log = logging.getLogger("agix-mcp")

# Memoria por proyecto (memory_scope.py): se decide con la carpeta desde la que Claude Code
# lanza el servidor, antes del chdir. Con la memoria desactivada (.agix.json {"memoria": "off"})
# se usa una carpeta temporal que se borra al salir: nada se lee ni se conserva.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import curation  # noqa: E402
import huellas  # noqa: E402
import memory_scope  # noqa: E402
import modulos  # noqa: E402
import reposo  # noqa: E402
import storage  # noqa: E402
import tool_errors  # noqa: E402
from tool_errors import InputError  # noqa: E402

START_DIR = os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
SCOPE = memory_scope.resolve(START_DIR)
if SCOPE.enabled:
    DATA_DIR = SCOPE.data_dir.resolve()
else:
    import tempfile

    _TMP = tempfile.TemporaryDirectory(prefix="agix-off-", ignore_cleanup_errors=True)
    DATA_DIR = Path(_TMP.name).resolve()
DATA_DIR.mkdir(parents=True, exist_ok=True)
NARRATIVE_DB = DATA_DIR / "autonarrativa.db"
NARRATIVE_RECOVERY = storage.SqliteRecovery("ok")
# Varias sesiones comparten la carpeta (storage.py). Antes de tocar nada: una base SQLite dañada se
# aparta y se restaura de la última copia válida (el servidor debe arrancar siempre) y después se
# hace la copia diaria. Esto necesita el bloqueo de la carpeta, pero dura milisegundos (medido: de
# 1 a 150 ms). Si otra sesión lo tiene ocupado más de storage.STARTUP_LOCK_TIMEOUT, el servidor
# arranca igualmente y la tarea se aplaza: la hace la primera herramienta que use el
# almacenamiento (_run_deferred_startup), que mientras tanto devuelve el error transitorio.
_DEFERRED_STARTUP: list[str] = []  # tareas de arranque aplazadas: "datos", "qualia"


def _startup_data() -> None:
    """Recuperación de autonarrativa.db y copia diaria. Quien llama sostiene el bloqueo de DATA_DIR."""
    global NARRATIVE_RECOVERY
    NARRATIVE_RECOVERY = storage.recover_sqlite(NARRATIVE_DB)
    storage.daily_backup(DATA_DIR)


if SCOPE.enabled:
    try:
        with storage.lock(DATA_DIR, timeout=storage.STARTUP_LOCK_TIMEOUT):
            _startup_data()
    except storage.StorageBusy:
        _DEFERRED_STARTUP.append("datos")
        log.warning("La memoria está ocupada por otra sesión: el arranque continúa y la "
                    "comprobación de autonarrativa.db y la copia diaria se harán en la primera "
                    "llamada que use el almacenamiento.")
# Retiradas y fusiones de lecciones (curation.py): marcas aparte, AGIX no se entera.
storage.read_json(DATA_DIR / curation.FILE)  # si está corrupto, se aparta (no se sobrescribe)
_cur = curation.load(DATA_DIR)
PENDING_MARK = curation.PENDING_MARK


def _save_cur() -> None:
    curation.save(DATA_DIR, _cur)
    _seen[DATA_DIR / curation.FILE] = storage.mtime(DATA_DIR / curation.FILE)
# GestorDeMemoria solo acepta rutas dentro del cwd.
os.chdir(DATA_DIR)
MEMORY_FILE = "memoria.json"
ONTOLOGY_FILE = DATA_DIR / "ontologia.json"

with contextlib.redirect_stdout(sys.stderr):
    import agix.memory  # noqa: F401  (evita la importación circular de reasoning)
    import numpy as np
    from agix.memory import EpisodicMemory, GestorDeMemoria  # noqa: F401
    from agix.autonarrative import AutonarrativeCore, Experience
    from agix.autonarrative.autonarrative_core import SelfModel as _NarrativeSelfModel
    from agix.memory.symbolic import Ontology
    from agix.reasoning.logic_core import Fact
    from agix.evaluation.formal.verifier import verify as agix_verify
    from agix.evaluation.formal.fagi_index import compute_fagi_index
    from agix.evaluation.harmony import HarmonyEvaluator
    from agix.ethics import AlignmentInterface
    from agix.ethics.frameworks import DeontologicalEthics, UtilitarianEthics, VirtueEthics
    from agix.qualia.ecoethics import EcoEthics
    from agix.metacognition.intention_evaluator import IntentionEvaluator
    from agix.metacognition.dynamic_evaluator import DynamicMetaEvaluator
    from agix.metacognition.manager import MetacognitionManager
    from agix.metacognition.decision_reviewer import DecisionReviewer
    from agix.goals.goal_engine import GoalEngine
    from agix.emotion.emotion_simulator import EmotionSimulator, PADState
    from agix.qualia.qualia_core import EmotionalState
    from agix.qualia.spirit import QualiaSpirit
    from agix.qualia.neuro_plastic import EmotionalPlasticity
    from agix.qualia.emotional_rnn import EmotionalRNN
    from agix.qualia.qualia_spirit_core import QualiaSpiritCore
    from agix.qualia.aesthetic_engine import AestheticEngine
    from agix.qualia.dream_bank import DreamBank
    from agix.identity.personality import PersonalityProfile
    from agix.identity.identity_core import SyntheticIdentity
    from agix.learning.plasticity import HebbianPlasticity
    from agix.perception.sensor_map import Sensor, SensorMap
    with warnings.catch_warnings():  # el paquete orchestrator importa el hub y avisa del token
        warnings.simplefilter("ignore")
        from agix.orchestrator.synthetic_loop import SyntheticLoop

from mcp.server.mcpserver import MCPServer

INSTRUCTIONS = """\
Herramientas de AGIX (framework de Adolfo González) para apoyar el razonamiento y recordar entre
sesiones. Cada herramienta explica en su descripción cómo usarla; aquí, solo lo que cruza varias.
- Comprueba en vez de deducir de cabeza: agix_logic_infer (deducciones con variables:
  transitividad, reglas, dependencias), agix_verify_expression, agix_fuzzy_infer y
  agix_nash_equilibria.
- Memoria persistente de este proyecto (agix_memory_scope dice cuál): episodios, decisiones con su
  lección, autonarrativa, identidad y ontología. Registra lo que merezca recordarse; lo obsoleto o
  erróneo se retira, se fusiona o se corrige (agix_memory_retire / _merge, agix_lesson_correct), y
  nunca se borra. Si aún no se sabe si algo salió bien, success=null (⏳, fuera de los porcentajes);
  se fija después con agix_outcome_update.
- Ética, intención y afecto (agix_ethics_judge, agix_cognitive_cycle…): traduce el plan a
  puntuaciones 0..1, incluye "risk" cuando lo haya y recuerda que no_dano < 0.3 veta. Son
  heurísticas: una segunda opinión, no la verdad.
- Qualia (agix_qualia_*) es un único espíritu para todo el PC: un reset o un cambio de
  configuración afecta a todos los proyectos.
"""
INSTRUCTIONS += f"Memoria activa en esta sesión: {SCOPE.describe()}."
if not SCOPE.enabled:
    INSTRUCTIONS += (" Lo que registres se pierde al cerrar la sesión: no uses agix_*_record"
                     " salvo que el usuario lo pida.")

server = MCPServer(name="agix", version="1.0.0", instructions=INSTRUCTIONS)

# Cada llamada a una herramienta que usa el almacenamiento se ejecuta con el bloqueo de la carpeta
# de datos y tras recargar lo que otras sesiones hayan escrito (_sync): así ninguna sesión pisa los
# registros de otra.
#
# Cuánto dura ese bloqueo depende de lo que la herramienta toque (TOOL_STORAGE; todo lo que no esté
# aquí es "locked", que es el comportamiento de siempre). Está demostrado en
# tests/test_tool_storage_scope.py (análisis estático del código alcanzable desde cada herramienta
# más llamadas reales con storage prohibido):
#   "none": no toca ni lee el almacenamiento (ni directa ni indirectamente). Se ejecuta SIN el
#           bloqueo y sin _sync: una llamada lenta ya no impide a otras sesiones arrancar ni usar
#           la memoria. goal_register y cognitive_cycle guardan estado en memoria del proceso (no
#           se persiste ni se comparte con otras sesiones).
#   "read": solo lee estado en memoria que _sync acaba de refrescar y nunca toca el disco ni
#           SQLite: el bloqueo se toma solo para _sync y se suelta antes de ejecutarla.
#   "locked": lee y/o escribe (o no se ha podido demostrar que no lo haga): sincronizar, ejecutar
#           y guardar es un ciclo leer-modificar-escribir que debe ser atómico entre procesos.
# En "none" y "read" storage lanza PureToolStorageAccess si la herramienta lo llama (salvaguarda).
#
# Dentro de UNA sesión las llamadas siguen ejecutándose de una en una (_session_lock): el SDK
# lanza cada herramienta síncrona en un hilo, y sin este candado las "none" se solaparían con
# las demás. Es una decisión pendiente de consulta; ver EVIDENCIAS (sección 63).
import functools as _functools  # noqa: E402
import inspect as _inspect  # noqa: E402
import threading as _thr  # noqa: E402

TOOL_STORAGE: dict[str, str] = {
    **dict.fromkeys((
        "agix_aesthetic_decide", "agix_cognitive_cycle", "agix_emotion_update", "agix_ethics_judge",
        "agix_fagi_index", "agix_fuzzy_infer", "agix_goal_register", "agix_harmony",
        "agix_intention_evaluate", "agix_logic_infer", "agix_nash_equilibria", "agix_simulate_agent",
        "agix_verify_expression"), "none"),
    **dict.fromkeys((
        "agix_dreams_recent", "agix_memory_narrative", "agix_memory_recent", "agix_memory_search",
        "agix_memory_timeline", "agix_metacognition_state", "agix_ontology_query",
        "agix_resolve_internal_conflict"), "read"),
}
_session_lock = _thr.RLock()  # reentrante: agix_identity_event llama a agix_narrative_store

_register_tool = server.tool


def _tool(*args, **kwargs):
    register = _register_tool(*args, **kwargs)

    def decorate(fn):
        mode = TOOL_STORAGE.get(fn.__name__, "locked")

        @_functools.wraps(fn)
        def call(*a, **kw):
            # Único punto donde se decide qué error ve el cliente (ver tool_errors.py): el SDK
            # solo lleva el motivo al cliente si la excepción es un ToolError.
            try:
                with _session_lock:
                    if mode == "none":
                        with storage.forbid_storage():
                            return fn(*a, **kw)
                    with storage.lock(DATA_DIR):
                        _run_deferred_startup()
                        _sync()
                        if mode == "locked":
                            return fn(*a, **kw)
                    with storage.forbid_storage():  # "read": ya sin el bloqueo
                        return fn(*a, **kw)
            except storage.StorageBusy as exc:
                raise tool_errors.expected(
                    "Error transitorio: la memoria de AGIX está en uso por otra sesión o "
                    "proceso. No es un fallo de tus argumentos: reintenta la misma llamada "
                    "en unos segundos.") from exc
            except Exception as exc:
                error, unexpected = tool_errors.convert(exc)
                if error is exc:
                    raise
                if unexpected:  # el traceback completo solo va al stderr del servidor
                    log.error("Excepción inesperada en %s", fn.__name__, exc_info=True)
                raise error from exc

        register(call)
        tool = server._tool_manager.get_tool(call.__name__)
        if tool is not None:
            tool.parameters = _schema_without_titles(tool.parameters)
            # El SDK publica el docstring tal cual, con la sangría de cada línea (~850 caracteres
            # de espacios en toda la lista de herramientas): se quita, como hace help().
            if tool.description:
                tool.description = _inspect.cleandoc(tool.description)
        return call

    return decorate


# Claves de JSON Schema cuyo valor son datos (no subesquemas): un "title" ahí dentro es contenido.
_SCHEMA_DATA_KEYS = frozenset({"default", "const", "enum", "examples"})
# Claves cuyo valor es un diccionario {nombre: subesquema}: los nombres no se tocan.
_SCHEMA_NAMED_KEYS = frozenset({"properties", "patternProperties", "$defs", "definitions"})


def _schema_without_titles(schema: Any) -> Any:
    """Quita los "title" que pydantic pone en el esquema de cada herramienta ("Facts", "Rules",
    "agix_logic_inferArguments"…): repiten el nombre del parámetro, solo son una anotación y
    ocupaban ~4.000 de los ~35.000 caracteres que Claude recibe en cada sesión con la lista de
    herramientas. La validación de los argumentos la hace pydantic en el servidor y no cambia.
    Un parámetro que se llame "title" se conserva."""
    if isinstance(schema, list):
        return [_schema_without_titles(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    result = {}
    for key, value in schema.items():
        if key == "title":
            continue
        if key in _SCHEMA_DATA_KEYS:
            result[key] = value
        elif key in _SCHEMA_NAMED_KEYS and isinstance(value, dict):
            result[key] = {name: _schema_without_titles(sub) for name, sub in value.items()}
        else:
            result[key] = _schema_without_titles(value)
    return result


server.tool = _tool

# --------------------------------------------------------------------------- utilidades


def _as_float(value: Any, name: str) -> float:
    """float() sobre un argumento del usuario: si no es un número, InputError que dice cuál."""
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise InputError(f"{name} debe ser un número; recibido {value!r}") from exc


def _plain(obj: Any) -> Any:
    """Convierte numpy, tuplas, dataclasses y similares a tipos JSON."""
    if isinstance(obj, dict):
        return {str(k): _plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_plain(v) for v in obj]
    if isinstance(obj, np.ndarray):
        return _plain(obj.tolist())
    if isinstance(obj, np.generic):
        return obj.item()
    if isinstance(obj, float):
        return round(obj, 4)
    if hasattr(obj, "__dataclass_fields__"):
        return _plain({k: getattr(obj, k) for k in obj.__dataclass_fields__})
    if isinstance(obj, (str, int, bool)) or obj is None:
        return obj
    if hasattr(obj, "isoformat"):  # datetime / date
        return obj.isoformat()
    return str(obj)


@contextlib.contextmanager
def _quiet():
    with contextlib.redirect_stdout(sys.stderr):
        yield


# --------------------------------------------------------------------------- estado

# Marcas de tiempo: todas en UTC con la zona explícita ("...+00:00"). AGIX mezclaba UTC sin zona
# (episodios, decisiones) con hora local sin zona (sueños, metas): el mismo minuto real salía
# como 08:05 en la memoria y 09:06 en los sueños.
from datetime import datetime as _datetime, timezone as _timezone  # noqa: E402


_last_stamp: _datetime | None = None


def _see_stamp(value) -> None:
    """Las marcas nuevas serán posteriores a esta (también a las escritas por otras sesiones)."""
    global _last_stamp
    try:
        dt = _to_utc(value)
    except (TypeError, ValueError):
        return
    if _last_stamp is None or dt > _last_stamp:
        _last_stamp = dt


def _utc_now_iso() -> str:
    """Hora UTC estrictamente creciente: el reloj de Windows avanza a saltos y dos registros
    seguidos (de esta sesión o de otra) podían compartir marca de tiempo, que es también su id
    (curation.py)."""
    global _last_stamp
    from datetime import timedelta

    now = _datetime.now(_timezone.utc)
    if _last_stamp is not None and now <= _last_stamp:
        now = _last_stamp + timedelta(microseconds=1)
    _last_stamp = now
    return now.isoformat()


def _to_utc(value, naive_is_local: bool = False) -> _datetime:
    """datetime o ISO → datetime en UTC. Sin zona: UTC (lo que AGIX guardaba en memoria y
    decisiones) o, con naive_is_local, la hora local de esta máquina (sueños antiguos)."""
    dt = value if isinstance(value, _datetime) else _datetime.fromisoformat(str(value))
    if dt.tzinfo is None:
        dt = dt.astimezone(_timezone.utc) if naive_is_local else dt.replace(tzinfo=_timezone.utc)
    return dt.astimezone(_timezone.utc)


def _to_utc_iso(value, naive_is_local: bool = False):
    try:
        return _to_utc(value, naive_is_local).isoformat()
    except (TypeError, ValueError):
        return value  # ilegible: se deja como estaba


# Memoria episódica: registro completo (memoria.json, formato de GestorDeMemoria) + árbol
# narrativo resumido. Se lee y escribe aquí (no con cargar/guardar de AGIX) para que la escritura
# sea atómica y un archivo corrupto se aparte en vez de sobrescribirse con una memoria vacía.
from dataclasses import asdict as _asdict  # noqa: E402

from agix.memory.experiential import Experiencia as _Experiencia  # noqa: E402

MEMORY_PATH = DATA_DIR / MEMORY_FILE


def _episode_fragment(e) -> str:
    return f"{e.timestamp}: {e.entrada} -> {e.resultado}"


def _load_memory() -> None:
    global _memory
    mem = EpisodicMemory()
    data = storage.read_json(MEMORY_PATH, {}) or {}
    for d in data.get("experiencias", []) if isinstance(data, dict) else []:
        try:
            e = _Experiencia(**d)
        except TypeError as exc:
            log.warning("Episodio ilegible, se omite: %s", exc)
            continue
        if e.timestamp:  # episodios antiguos: UTC sin zona → UTC explícito
            e.timestamp = _to_utc_iso(e.timestamp)
            _see_stamp(e.timestamp)
        mem.experiencias.append(e)
    mem.dialogos = list(data.get("dialogos", [])) if isinstance(data, dict) else []
    # El árbol narrativo no se persiste en AGIX: se reconstruye reinsertando los episodios.
    for e in mem.experiencias:
        mem.insert(_episode_fragment(e))
    _memory = mem


def _save_memory() -> None:
    data = {"experiencias": [{**_asdict(e), "emocion": e.emocion if not hasattr(e.emocion, "__dataclass_fields__")
                              else _asdict(e.emocion)} for e in _memory.experiencias],
            "dialogos": _memory.dialogos}
    storage.write_json(MEMORY_PATH, data)
    _seen[MEMORY_PATH] = storage.mtime(MEMORY_PATH)


_seen: dict[Path, int | None] = {}  # mtime de cada archivo la última vez que esta sesión lo leyó
_load_memory()
_seen[MEMORY_PATH] = storage.mtime(MEMORY_PATH)

# Autonarrativa: experiencias en SQLite + SelfModel (valores, metas, afectos) derivado de ellas.
NARRATIVE_SCORES = DATA_DIR / "autonarrativa_scores.json"
import sqlite3 as _sqlite3  # noqa: E402
import threading as _threading  # noqa: E402

NARRATIVE_OFF: str | None = None  # motivo si la autonarrativa está desactivada (base inutilizable)


class _NarrativeOff:
    """Sustituye a AutonarrativeCore cuando la base de datos no se puede usar: cualquier uso lanza
    un error esperado que explica el motivo, y el resto del MCP sigue funcionando."""

    def __init__(self, reason: str) -> None:
        object.__setattr__(self, "_reason", reason)

    def __getattr__(self, name: str):
        raise InputError(f"La autonarrativa está desactivada: {self._reason} "
                         "El resto del MCP funciona con normalidad.")


_narrative = _NarrativeOff("el arranque de la memoria aún no ha terminado")  # sustituido por _init_narrative()
_narrative_lock = _threading.Lock()


def _init_narrative() -> None:
    """Abre autonarrativa.db (ya comprobada o recuperada por _startup_data) o la desactiva."""
    global _narrative, NARRATIVE_OFF
    NARRATIVE_OFF = None
    if NARRATIVE_RECOVERY.status == "bloqueada":
        NARRATIVE_OFF = NARRATIVE_RECOVERY.reason
    else:
        try:
            _narrative = AutonarrativeCore(str(NARRATIVE_DB))
            # AGIX abre la conexión en el hilo de importación; las herramientas pueden ejecutarse en otros hilos.
            _narrative.conn.close()
            _narrative.conn = _sqlite3.connect(str(NARRATIVE_DB), check_same_thread=False)
        except _sqlite3.Error as exc:
            NARRATIVE_OFF = (f"no se pudo abrir autonarrativa.db ({type(exc).__name__}: {exc}); no se ha "
                             "borrado ni modificado nada.")
            storage.report_problem(f"autonarrativa.db: {NARRATIVE_OFF} La autonarrativa queda desactivada.")
    if NARRATIVE_OFF:
        _narrative = _NarrativeOff(NARRATIVE_OFF)
    else:
        _narrative.conn.text_factory = _lenient_text  # solo afecta a las lecturas de esta conexión


def _require_narrative() -> None:
    if NARRATIVE_OFF:
        raise InputError(f"La autonarrativa está desactivada: {NARRATIVE_OFF} "
                         "El resto del MCP funciona con normalidad.")


def _reject_narrative_ids(ids) -> None:
    if NARRATIVE_OFF and any(str(i).startswith("n:") for i in ids):
        raise InputError("No se pueden curar entradas de la autonarrativa (n:...) mientras esté "
                         f"desactivada: {NARRATIVE_OFF}")


class _CorruptText:
    """Marcador de un TEXT de SQLite que no es UTF-8 válido (sqlite3 lanzaría al leer la fila)."""


_CORRUPT = _CorruptText()


def _lenient_text(raw: bytes):
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return _CORRUPT


def _narrative_problem(row_id: int, why: str) -> None:
    """Avisa de un registro corrupto: tabla, id y motivo, nunca el contenido."""
    storage.report_problem(f"autonarrativa.db, tabla experiences, registro id={row_id} "
                           f"({curation.narrative_id(row_id)}): {why}. Se omite; el registro "
                           "sigue intacto en la base de datos.")


def _narrative_rows(*, meta: bool = True, embedding_dim: int | None = None):
    """Registros legibles de la autonarrativa y cuántos se omitieron por corruptos.

    Devuelve ([(id, texto, metadatos | None, embedding | None)], omitidos). Un registro corrupto
    (texto o metadatos que no se pueden leer, metadatos que no son un objeto o con una forma que el
    modelo no admite, embedding inválido) se omite con un aviso y NO se modifica ni se borra de la
    base de datos. Quien llama sostiene _narrative_lock si hay otras sesiones activas."""
    columnas = "id, text" + (", metadata" if meta else "") + (", embedding" if embedding_dim else "")
    rows, omitidos = [], 0
    for row_id, text, *resto in _narrative.conn.execute(f"SELECT {columnas} FROM experiences ORDER BY id"):
        raw_meta = resto.pop(0) if meta else None
        blob = resto.pop(0) if embedding_dim else None
        data = emb = None
        why = None
        if text is _CORRUPT:
            why = "el texto no es UTF-8 válido"
        elif meta:
            if raw_meta is _CORRUPT:
                why = "los metadatos no son UTF-8 válido"
            elif raw_meta is None:
                why = "los metadatos están vacíos (NULL)"
            else:
                try:
                    data = json.loads(raw_meta)
                except (TypeError, ValueError) as exc:
                    detalle = exc.msg if isinstance(exc, json.JSONDecodeError) else type(exc).__name__
                    why = f"los metadatos no son JSON válido ({detalle})"
                else:
                    if not isinstance(data, dict):
                        why = f"los metadatos no son un objeto JSON (son de tipo {type(data).__name__})"
                    else:
                        try:  # en un modelo desechable: así uno con forma rara no deja el real a medias
                            _NarrativeSelfModel().update_self_model(Experience(text, data))
                        except Exception as exc:
                            why = f"los metadatos no tienen la forma esperada ({type(exc).__name__})"
        if why is None and embedding_dim:
            if not isinstance(blob, (bytes, bytearray)):
                why = "el embedding no es binario"
            elif len(blob) != 4 * embedding_dim:
                why = f"el embedding tiene {len(blob)} bytes (se esperaban {4 * embedding_dim})"
            else:
                emb = np.frombuffer(bytes(blob), dtype=np.float32)
        if why:
            _narrative_problem(row_id, why)
            omitidos += 1
            continue
        rows.append((row_id, text, data, emb))
    return rows, omitidos


def _replay_narrative_self_model() -> None:
    """AGIX no persiste el SelfModel: se reconstruye a partir de la base de datos. Un registro
    corrupto se omite (con aviso); el resto, y las puntuaciones guardadas, se cargan igual."""
    if NARRATIVE_OFF:
        return
    rows, _ = _narrative_rows()
    for _id, text, data, _emb in rows:
        _narrative.self_model.update_self_model(Experience(text, data))
    scores = storage.read_json(NARRATIVE_SCORES)
    if isinstance(scores, dict):
        _narrative.self_model.planning_score = scores.get("planning_score", 0.5)
        _narrative.self_model.motivation_score = scores.get("motivation_score", 0.5)


def _save_narrative_scores() -> None:
    sm = _narrative.self_model
    storage.write_json(NARRATIVE_SCORES, {"planning_score": sm.planning_score,
                                          "motivation_score": sm.motivation_score}, indent=None)


def _finish_narrative_startup() -> None:
    _init_narrative()
    try:
        _replay_narrative_self_model()
    except Exception as exc:
        log.warning("No se pudo reconstruir el modelo autonarrativo: %s", exc)


if "datos" not in _DEFERRED_STARTUP:
    _finish_narrative_startup()

_ontology = Ontology()


def _load_ontology() -> None:
    global _ontology
    _ontology = Ontology()
    data = storage.read_json(ONTOLOGY_FILE, {})
    if not isinstance(data, dict):
        return
    for name, c in data.items():
        concept = _ontology.conceptualize(name)
        concept.attributes.update(c.get("attributes", {}))
        for rel, targets in c.get("relations", {}).items():
            concept.relations.setdefault(rel, [])
            for t in targets:
                if t not in concept.relations[rel]:
                    concept.relations[rel].append(t)


def _save_ontology() -> None:
    data = {
        n: {"attributes": c.attributes, "relations": c.relations}
        for n, c in _ontology.concepts.items()
    }
    storage.write_json(ONTOLOGY_FILE, data)
    _seen[ONTOLOGY_FILE] = storage.mtime(ONTOLOGY_FILE)


try:
    _load_ontology()
except Exception as exc:
    log.warning("No se pudo cargar la ontología: %s", exc)
_seen[ONTOLOGY_FILE] = storage.mtime(ONTOLOGY_FILE)

# --- Espíritu Qualia persistente --------------------------------------------
# Qualia es única para todo el PC (memory_scope.qualia_dir): vive fuera de la carpeta del proyecto
# y todas las sesiones, de cualquier proyecto, leen y escriben el mismo estado con su propio
# bloqueo. Con la memoria desactivada se usa la carpeta temporal de la sesión.
_qdir = memory_scope.qualia_dir(SCOPE)
QUALIA_DIR = _qdir.resolve() if _qdir is not None else DATA_DIR
QUALIA_SHARED = QUALIA_DIR != DATA_DIR
QUALIA_DIR.mkdir(parents=True, exist_ok=True)
QUALIA_CONFIG = QUALIA_DIR / "qualia_config.json"
QUALIA_STATE = "qualia_estado.json"
QUALIA_STATE_PATH = QUALIA_DIR / QUALIA_STATE
QUALIA_MODELS = QUALIA_DIR / "qualia_modelos.json"
QUALIA_PROVENANCE = QUALIA_DIR / "qualia_procedencia.json"
QUALIA_REPOSO = QUALIA_DIR / reposo.ARCHIVO
DREAMS_FILE = "suenos.json"


def _qualia_tmp() -> str:
    """Archivo temporal en DATA_DIR (el cwd): guardar_estado/cargar_estado exigen rutas dentro del cwd."""
    return f"qualia_estado.{os.getpid()}.tmp"


def _seed_qualia(timeout: float | None = None) -> None:
    """Primera vez con la Qualia global: se parte de la que había en la raíz de la memoria global."""
    if not QUALIA_SHARED:
        return
    with storage.lock(QUALIA_DIR, timeout=timeout):
        if not QUALIA_STATE_PATH.exists():
            legacy = memory_scope.base_dir()
            for name in memory_scope.QUALIA_FILES:
                src, dst = legacy / name, QUALIA_DIR / name
                if src.is_file() and not dst.exists():
                    shutil.copy2(src, dst)
        storage.daily_backup(QUALIA_DIR)


try:
    _seed_qualia(storage.STARTUP_LOCK_TIMEOUT)
except storage.StorageBusy:  # otra sesión usa la Qualia global: se aplaza (ver _run_deferred_startup)
    _DEFERRED_STARTUP.append("qualia")
    log.warning("La Qualia global está ocupada por otra sesión: la preparación se hará en la "
                "primera llamada que use el almacenamiento.")

DEFAULT_QUALIA_CONFIG = {
    "nombre": "Claude",
    "optimismo": 0.6,
    "introversion": 0.4,
    "energia": 0.6,
    "atenuacion": 0.9,
    "plasticidad": True,
    "modos": "balance",  # "balance" (experimental) o "suma" (criterio original de AGIX)
}

# --- Modos por balance afectivo (experimental) -------------------------------
# El criterio original de AGIX compara SUMAS absolutas (total > 1.5 → euforia; tristeza+miedo
# > 0.8 → desconexión): con varias emociones activas la euforia salta casi siempre, sin mirar
# su signo, y el espíritu oscila entre extremos. Aquí se usan:
#   balance  = (positivas − negativas) / (positivas + negativas)   ∈ [-1, 1]
#   activación = intensidad media de las emociones activas          ∈ [0, 1]
# con histéresis (umbral de entrada más exigente que el de salida) para no saltar de modo
# en cada experiencia. Las emociones sin valencia conocida (sorpresa...) solo cuentan en la
# activación.
POSITIVE_EMOTIONS = {"alegria", "curiosidad", "gozo", "serenidad", "satisfaccion", "entusiasmo",
                     "alivio", "amor", "gratitud", "orgullo", "calma", "confianza", "esperanza"}
NEGATIVE_EMOTIONS = reposo.NEGATIVE_EMOTIONS  # las mismas que pierden carga con el reposo
_strip_accents = reposo.sin_tildes
MODE_THRESHOLDS = {
    "euforia_entrada": (0.5, 0.5),   # balance > 0.5 y activación > 0.5
    "euforia_salida": (0.3, 0.4),    # sale si balance < 0.3 o activación < 0.4
    "desconexion_entrada": -0.4,     # balance < -0.4 (o activación < 0.1: apatía)
    "desconexion_salida": -0.2,      # sale si balance > -0.2 y activación >= 0.15
}


def affect_balance(emotions: dict[str, float]) -> tuple[float, float]:
    """(balance, activación) de un conjunto de emociones."""
    active = {k: v for k, v in emotions.items() if v > 0.05}
    if not active:
        return 0.0, 0.0
    pos = sum(v for k, v in active.items() if _strip_accents(k) in POSITIVE_EMOTIONS)
    neg = sum(v for k, v in active.items() if _strip_accents(k) in NEGATIVE_EMOTIONS)
    balance = (pos - neg) / (pos + neg) if pos + neg > 0 else 0.0
    return balance, sum(active.values()) / len(active)


class BalancedQualiaSpirit(QualiaSpirit):
    """QualiaSpirit cuyos modos dependen del balance afectivo, con histéresis."""

    def experimentar(self, evento: str, carga: float, tipo_emocion="sorpresa"):
        was_euphoric, was_disconnected = self.modo_euforia, self.modo_desconexion
        super().experimentar(evento, carga, tipo_emocion)  # aplica también el criterio original
        balance, arousal = affect_balance(self.estado_emocional.emociones)
        t = MODE_THRESHOLDS
        if was_disconnected:
            disconnected = not (balance > t["desconexion_salida"] and arousal >= 0.15)
        else:
            disconnected = balance < t["desconexion_entrada"] or arousal < 0.1
        if disconnected:
            euphoric = False
        elif was_euphoric:
            euphoric = balance >= t["euforia_salida"][0] and arousal >= t["euforia_salida"][1]
        else:
            euphoric = balance > t["euforia_entrada"][0] and arousal > t["euforia_entrada"][1]
        self.modo_desconexion, self.modo_euforia = disconnected, euphoric
        self.ultimo_balance = (balance, arousal)

# --- Plasticidad con mezcla parcial (fase 1 de la hoja de ruta de Qualia) -----
# La plasticidad de AGIX sustituye cada emoción por la mezcla de todas que da la W normalizada por
# filas (equivale a α = 1): con una W que ya ha acumulado co-activaciones, lo nunca vivido no baja
# de ~0,10 y la dominante apenas se distingue de la segunda (estado aplanado). Aquí solo se mezcla
# una parte: (1 − α)·e + α·norm(W)·e. α = 0,1 es decisión del usuario, medida con las últimas 100
# entradas reales del diario (la única variante en la que lo nunca vivido cae a la mitad, en 9
# entradas, y el estado sigue el orden de lo vivido); 0,3 y 0,5 mantenían un suelo de ~0,10.
# No es configurable: no hay margen en las descripciones de las herramientas.
PLASTICITY_MIX = 0.1


class MixedEmotionalPlasticity(EmotionalPlasticity):
    """EmotionalPlasticity cuyo adjust mezcla solo una parte (PLASTICITY_MIX) de norm(W)·e.

    update() es el de AGIX: la W guardada sigue acumulando en bruto (su diagonal puede pasar de 1)
    y no se normaliza ni se reescribe nunca; norm(W) se calcula en cada uso."""

    def norm_weights(self) -> np.ndarray:
        """W recortada a ≥ 0 y dividida por la suma de cada fila. Una fila con suma 0 es la fila
        de la identidad (esa emoción no se mezcla). Devuelve una matriz nueva: la W no se toca."""
        w = np.clip(np.asarray(self.model.weights, dtype=float), 0.0, None)
        sums = w.sum(axis=1, keepdims=True)
        vacia = sums[:, 0] == 0
        sums[vacia] = 1.0
        norm = w / sums
        norm[vacia] = np.eye(len(w))[vacia]
        return norm

    def adjust(self, emociones: dict) -> dict:
        if self.model is None or not emociones:
            return dict(emociones)
        vec = self._vector(emociones)
        mod = np.clip((1 - PLASTICITY_MIX) * vec + PLASTICITY_MIX * (self.norm_weights() @ vec), 0.0, 1.0)
        resultado = {e: float(mod[i]) for i, e in enumerate(self.emotion_order)}
        for k, v in emociones.items():
            resultado.setdefault(k, v)  # lo que el modelo aún no conoce, sin cambios (como AGIX)
        return resultado


def _with_mixed_plasticity(sp: QualiaSpirit) -> None:
    """Cambia la plasticidad de AGIX del espíritu por la de mezcla parcial, con su learning_rate y
    la W y el orden que ya tuviera. No hace nada si no hay plasticidad o ya es la de mezcla."""
    old = sp.plasticidad
    if old is None or isinstance(old, MixedEmotionalPlasticity):
        return
    new = MixedEmotionalPlasticity(learning_rate=old.learning_rate)
    new.model, new.emotion_order = old.model, old.emotion_order
    sp.plasticidad = new


_RNN_PARAMS = ("Wxh", "Whh", "bh", "Wf", "Wi", "Wc", "Wo", "bf", "bi", "bc", "bo", "Why", "by")


def _load_qualia_config() -> dict:
    cfg = dict(DEFAULT_QUALIA_CONFIG)
    data = storage.read_json(QUALIA_CONFIG)
    if isinstance(data, dict):
        cfg.update(data)
    return cfg


def _new_spirit(cfg: dict) -> QualiaSpirit:
    personality = PersonalityProfile(cfg["optimismo"], cfg["introversion"], cfg["energia"])
    cls = BalancedQualiaSpirit if cfg.get("modos", "balance") == "balance" else QualiaSpirit
    sp = cls(nombre=cfg["nombre"], plasticidad=bool(cfg["plasticidad"]),
             personality=personality, atenuacion=float(cfg["atenuacion"]))
    _with_mixed_plasticity(sp)
    return sp


def _save_models(sp: QualiaSpirit) -> None:
    data: dict[str, Any] = {"modos": {"euforia": sp.modo_euforia, "desconexion": sp.modo_desconexion}}
    if sp.plasticidad is not None and sp.plasticidad.model is not None:
        data["plasticidad"] = {"order": sp.plasticidad.emotion_order,
                               "weights": sp.plasticidad.model.weights.tolist()}
    if sp.predictor is not None:
        p = sp.predictor
        data["rnn"] = {
            "order": sp.emotion_order, "type": p.rnn_type, "hidden": p.hidden_size,
            "params": {n: getattr(p, n).tolist() for n in _RNN_PARAMS if hasattr(p, n)},
            "history": [v.tolist() for v in sp._historial_vectores],
        }
    storage.write_json(QUALIA_MODELS, data, indent=None)


def _load_models(sp: QualiaSpirit) -> None:
    data = storage.read_json(QUALIA_MODELS)
    if not isinstance(data, dict):
        return
    modes = data.get("modos") or {}
    sp.modo_euforia = bool(modes.get("euforia", False))
    sp.modo_desconexion = bool(modes.get("desconexion", False))
    _with_mixed_plasticity(sp)
    if "plasticidad" in data and sp.plasticidad is not None:
        pl = data["plasticidad"]
        n = len(pl["order"])
        sp.plasticidad.emotion_order = list(pl["order"])
        sp.plasticidad.model = HebbianPlasticity(n, n, learning_rate=sp.plasticidad.learning_rate)
        sp.plasticidad.model.weights = np.array(pl["weights"], dtype=float)
    if "rnn" in data:
        r = data["rnn"]
        rnn = EmotionalRNN(len(r["order"]), hidden_size=r["hidden"], rnn_type=r["type"])
        for name, value in r["params"].items():
            setattr(rnn, name, np.array(value, dtype=float))
        sp.predictor = rnn
        sp.emotion_order = list(r["order"])
        sp._historial_vectores = [np.array(v, dtype=float) for v in r["history"]]


def _save_spirit() -> bool:
    """Guarda la Qualia en la carpeta global. Se llama con el bloqueo de QUALIA_DIR tomado.
    False si no se pudo guardar."""
    tmp = _qualia_tmp()
    try:
        # AGIX escribe directamente sobre el archivo: se le hace escribir un temporal (en el cwd)
        # y se sustituye de golpe en su sitio, para que un corte no deje el estado a medias.
        with _quiet():
            _spirit.guardar_estado(tmp)
        storage.write_text(QUALIA_STATE_PATH, (DATA_DIR / tmp).read_text(encoding="utf-8"))
        _save_models(_spirit)
        _seen[QUALIA_STATE_PATH] = storage.mtime(QUALIA_STATE_PATH)
        return True
    except Exception as exc:  # la persistencia no debe romper la herramienta
        log.warning("No se pudo guardar el estado de Qualia: %s", exc)
        return False
    finally:
        (DATA_DIR / tmp).unlink(missing_ok=True)


def _load_spirit() -> QualiaSpirit:
    cfg = _load_qualia_config()
    sp = _new_spirit(cfg)
    if storage.read_json(QUALIA_STATE_PATH) is not None:
        tmp = _qualia_tmp()
        try:
            (DATA_DIR / tmp).write_text(QUALIA_STATE_PATH.read_text(encoding="utf-8-sig"), encoding="utf-8")
            with _quiet():
                sp.cargar_estado(tmp)
            _load_models(sp)
        except Exception as exc:
            log.warning("No se pudo restaurar el estado de Qualia: %s", exc)
        finally:
            (DATA_DIR / tmp).unlink(missing_ok=True)
    return sp


_spirit = _load_spirit()
_seen[QUALIA_STATE_PATH] = storage.mtime(QUALIA_STATE_PATH)
_meta = DynamicMetaEvaluator(spirit=_spirit)


def _sync_qualia() -> None:
    """Recarga la Qualia si otra sesión (de este u otro proyecto) la ha guardado desde la última vez.
    Hay un solo estado de ánimo para todo el PC: se lee y escribe con el bloqueo de QUALIA_DIR."""
    global _spirit
    with storage.lock(QUALIA_DIR):
        current = storage.mtime(QUALIA_STATE_PATH)
        if current != _seen.get(QUALIA_STATE_PATH):
            _spirit = _load_spirit()
            _meta.spirit = _spirit
            _seen[QUALIA_STATE_PATH] = current


# --- Reposo (reposo.py) ------------------------------------------------------
# Sin experiencias, las emociones negativas pierden carga. No hay nada en segundo plano: se
# calcula al volver, a partir de la hora de la última experiencia (QUALIA_REPOSO). Solo se guarda
# junto con la experiencia siguiente; las lecturas lo muestran y dejan el espíritu como estaba.


def _apply_rest(sp: QualiaSpirit) -> None:
    """Descansa el espíritu en memoria. Si cambia alguna emoción, el historial de la RNN pasa a
    ser solo el estado descansado: así la red no aprende el reposo como si lo hubiera vivido."""
    before = sp.estado_emocional.emociones
    after = reposo.reposar(before, reposo.transcurrido(QUALIA_DIR, len(sp.diario())))
    if after == before:
        return
    sp.estado_emocional.emociones = after
    if sp.predictor is not None:
        sp._historial_vectores = [np.array([after.get(e, 0.0) for e in sp.emotion_order], dtype=float)]


@contextlib.contextmanager
def _rested():
    """El espíritu como está tras el reposo, para leerlo. No escribe nada y al salir (también con
    una excepción) lo deja como estaba: _apply_rest sustituye los objetos, no los modifica."""
    with storage.lock(QUALIA_DIR):  # el diario y la hora de reposo, de la misma experiencia
        _sync_qualia()
        sp = _spirit
        before = sp.estado_emocional.emociones, sp._historial_vectores
        try:
            _apply_rest(sp)
            yield sp
        finally:
            sp.estado_emocional.emociones, sp._historial_vectores = before


def _write_rest_mark() -> None:
    """Hora de la experiencia recién guardada. Con el bloqueo de QUALIA_DIR tomado."""
    try:
        storage.write_json(QUALIA_REPOSO, reposo.marca(len(_spirit.diario())), indent=None)
    except Exception as exc:  # sin marca al día no hay reposo, pero la experiencia ya está
        log.warning("No se pudo guardar la hora de reposo de Qualia: %s", exc)


# --- Procedencia del diario de Qualia ---------------------------------------
# El diario de AGIX guarda (evento, emoción, carga) sin decir de qué memoria viene, y la Qualia es
# de todo el PC. qualia_procedencia.json (en QUALIA_DIR) es una lista paralela al diario con la
# memoria de origen de cada entrada (nombre del scope, o null si se desconoce). Se lee y escribe
# siempre con el bloqueo de QUALIA_DIR y, tras la migración, sale del scope, nunca del texto.
# Detalles:
# - Migración única, si el archivo no existe: una entrada cuyo texto empieza exactamente por
#   "Turno en <nombre>:" (formato de hooks/agix_stop.py:build_experience) es de <nombre>; el resto,
#   desconocida. Un archivo ilegible NO vuelve a migrar (no se aparta como hace storage.read_json):
#   sus entradas cuentan como desconocidas.
# - Lo que falte, lo ilegible y lo de otro tipo cuentan como desconocido (anónimo, nunca "propio") y
#   se avisa en el log; si sobra, no se sabe qué entrada es cuál y todas cuentan como desconocidas
#   (recortar atribuiría a las nuevas la procedencia de las antiguas). Nunca rompe la herramienta.
# - El disco no cambia: qualia_estado.json conserva el texto; solo se anonimiza la salida.
_OTHER_PROJECT = "otro proyecto"
_THIS_PROJECT = "este proyecto"
_TURN_ORIGIN = re.compile(r"Turno en ([A-Za-z0-9][A-Za-z0-9_-]{0,63}):")
_NO_FILE = object()
_UNREADABLE = object()
_origin_local = _thr.local()


@contextlib.contextmanager
def qualia_origin(name: str):
    """Atribuye a la memoria `name` las experiencias de Qualia vividas dentro del bloque (en este
    hilo). No es una herramienta MCP: la usa el hook Stop, que resuelve la memoria por el cwd del
    evento y no por el del proceso donde se importa este módulo."""
    previous = getattr(_origin_local, "name", None)
    _origin_local.name = name
    try:
        yield
    finally:
        _origin_local.name = previous


def _current_origin() -> str:
    return getattr(_origin_local, "name", None) or SCOPE.name


def _origin_from_text(text) -> str | None:
    match = _TURN_ORIGIN.match(text) if isinstance(text, str) else None
    return match.group(1) if match else None


def _read_provenance():
    """Lo que hay en el archivo: _NO_FILE, _UNREADABLE o el JSON tal cual (sin validar)."""
    try:
        return json.loads(QUALIA_PROVENANCE.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return _NO_FILE
    except (OSError, ValueError) as exc:  # JSON roto, bytes que no son UTF-8 o archivo inaccesible
        log.warning("No se pudo leer la procedencia del diario de Qualia (%s): sus entradas cuentan "
                    "como desconocidas", exc)
        return _UNREADABLE


def _write_provenance(items: list) -> None:
    try:
        storage.write_json(QUALIA_PROVENANCE, items, indent=None)
    except Exception as exc:  # la procedencia no debe romper la herramienta
        log.warning("No se pudo guardar la procedencia del diario de Qualia: %s", exc)


def _aligned_provenance(raw, size: int) -> list:
    """La procedencia ajustada al diario: str (memoria) o None (desconocida), exactamente `size`."""
    items: list = []
    if isinstance(raw, list):
        items = [x if isinstance(x, str) and x else None for x in raw]
        if any(x is not None and not (isinstance(x, str) and x) for x in raw):
            log.warning("La procedencia del diario de Qualia tiene elementos de otro tipo: cuentan "
                        "como desconocidos")
        if len(items) < size:
            log.warning("La procedencia del diario de Qualia tiene %d entradas y el diario %d: las "
                        "que faltan cuentan como desconocidas", len(items), size)
        elif len(items) > size:
            # Algo vació el diario sin pasar por el MCP (p. ej. un servidor con el código viejo hizo
            # reset): no se sabe qué entrada es cuál, y recortar daría a las nuevas la procedencia de
            # las antiguas (se vería el texto de otro proyecto). Todas, desconocidas.
            log.warning("La procedencia del diario de Qualia tiene %d entradas y el diario %d: no se "
                        "sabe cuál es cuál; todas cuentan como desconocidas", len(items), size)
            return [None] * size
    elif raw is not _UNREADABLE:
        log.warning("La procedencia del diario de Qualia no es una lista (%s): sus entradas cuentan "
                    "como desconocidas", type(raw).__name__)
    return items + [None] * (size - len(items))


def _qualia_provenance() -> list:
    """Procedencia del diario actual. Con el bloqueo de QUALIA_DIR tomado y tras _sync_qualia."""
    diary = _spirit.diario()
    raw = _read_provenance()
    if raw is _NO_FILE:  # migración única, a partir del texto de las entradas antiguas
        items = [_origin_from_text(e[0] if isinstance(e, (list, tuple)) and e else None) for e in diary]
        _write_provenance(items)
        return items
    return _aligned_provenance(raw, len(diary))


def _diary_view(diary: list, provenance: list, last: int) -> tuple[list, int]:
    """Las últimas `last` entradas en orden: completas las de esta memoria; de las demás (otra
    memoria o desconocida) solo emoción y carga. Y cuántas del diario entero son de esta memoria."""
    mine = SCOPE.name
    own_total = sum(1 for origin in provenance if origin == mine)
    pairs = list(zip(diary, provenance))
    rows = []
    for entry, origin in (pairs[-last:] if last > 0 else []):  # 0 o negativo: ninguna entrada
        event, emotion, charge = (list(entry) + [None] * 3)[:3]
        own = origin == mine
        rows.append({"event": event if own else None, "emotion": emotion, "charge": charge,
                     "origin": _THIS_PROJECT if own else _OTHER_PROJECT})
    return rows, own_total


_goals = GoalEngine()
_dreams = DreamBank()
DREAMS_PATH = DATA_DIR / DREAMS_FILE


def _save_dreams() -> None:
    storage.write_json(DREAMS_PATH, _dreams.suenos)
    _seen[DREAMS_PATH] = storage.mtime(DREAMS_PATH)


def _load_dreams() -> None:
    data = storage.read_json(DREAMS_PATH, [])
    _dreams.suenos = list(data) if isinstance(data, list) else []
    # DreamBank guardaba la hora local sin zona: se convierte a UTC explícito y se persiste
    migrated = False
    for s in _dreams.suenos:
        new = _to_utc_iso(s.get("timestamp"), naive_is_local=True)
        if new != s.get("timestamp"):
            s["timestamp"], migrated = new, True
    if migrated:
        _save_dreams()


try:
    with storage.lock(DATA_DIR, timeout=storage.STARTUP_LOCK_TIMEOUT):
        _load_dreams()
    _seen[DREAMS_PATH] = storage.mtime(DREAMS_PATH)
except storage.StorageBusy:
    pass  # sin entrada en _seen: el primer _sync (con el bloqueo) los carga
except Exception as exc:
    log.warning("No se pudo cargar el banco de sueños: %s", exc)
    _seen[DREAMS_PATH] = storage.mtime(DREAMS_PATH)
_loop: SyntheticLoop | None = None

# --------------------------------------------------------------------------- razonamiento lógico

_ATOM = re.compile(r"^\s*(?P<neg>no\s+|not\s+|!)?(?P<pred>[\wáéíóúñü]+)\s*\((?P<args>[^()]*)\)\s*$", re.I)


def _parse_atom(text: str) -> tuple[bool, str, tuple[str, ...]]:
    m = _ATOM.match(text)
    if not m:
        raise InputError(f"Átomo mal formado: {text!r}. Formato: predicado(a, b)")
    args = tuple(a.strip() for a in m.group("args").split(",") if a.strip())
    return bool(m.group("neg")), m.group("pred"), args


def _is_var(term: str) -> bool:
    return term[:1].isupper() or term.startswith("?") or term == "_"


def _split_top(text: str, sep: str) -> list[str]:
    parts, depth, cur = [], 0, ""
    for ch in text:
        depth += ch == "("
        depth -= ch == ")"
        if ch == sep and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    parts.append(cur)
    return [p.strip() for p in parts if p.strip()]


def _parse_rule(text: str):
    if "->" not in text:
        raise InputError(f"Regla sin '->': {text!r}. Formato: p(X,Y), q(Y,Z) -> r(X,Z)")
    body, head = text.split("->", 1)
    conds = [_parse_atom(a) for a in _split_top(body, ",")]
    heads = [_parse_atom(a) for a in _split_top(head, ",")]
    if any(neg for neg, _, _ in heads):
        raise InputError("La conclusión de una regla no puede estar negada")
    if not any(not neg for neg, _, _ in conds):
        raise InputError("Cada regla necesita al menos una condición positiva")
    return conds, heads


def _unify(pattern: tuple[str, ...], fact: tuple[str, ...], binding: dict) -> dict | None:
    if len(pattern) != len(fact):
        return None
    b = dict(binding)
    for p, v in zip(pattern, fact):
        if p == "_":
            continue
        if _is_var(p):
            if p in b and b[p] != v:
                return None
            b[p] = v
        elif p != v:
            return None
    return b


def _ground(args: tuple[str, ...], b: dict) -> tuple[str, ...]:
    return tuple(b.get(a, a) for a in args)


def _matches(conds, idx, facts: set, binding: dict):
    if idx == len(conds):
        yield binding
        return
    neg, pred, args = conds[idx]
    if neg:  # negación por fallo: se evalúa con las variables ya ligadas
        ground = _ground(args, binding)
        if any(_is_var(a) and a != "_" for a in ground):
            raise InputError("Las variables de una condición negada deben aparecer antes en positivo ('_' sí vale)")
        if not any(fp == pred and _unify(ground, fa, {}) is not None for fp, fa in facts):
            yield from _matches(conds, idx + 1, facts, binding)
        return
    for fpred, fargs in list(facts):
        if fpred != pred:
            continue
        b = _unify(args, fargs, binding)
        if b is not None:
            yield from _matches(conds, idx + 1, facts, b)


def _fact_str(pred: str, args: tuple[str, ...]) -> str:
    return str(Fact(pred, list(args)))


def _strata(parsed) -> list[list]:
    """Agrupa las reglas en estratos para que la negación por fallo sea correcta.

    Un predicado negado en una regla debe estar completo antes de usar la regla: su estrato es
    estrictamente menor que el de la conclusión (y una condición positiva, menor o igual). Las
    conclusiones de una misma regla comparten estrato. Si la negación forma parte de un ciclo
    (p depende de "no q" y q de p), no hay orden válido y se rechaza.
    """
    stratum: dict[str, int] = {}
    for _, conds, heads in parsed:
        for _, pred, _ in [*conds, *heads]:
            stratum.setdefault(pred, 0)
    limit = len(stratum)
    changed = True
    while changed:
        changed = False
        for text, conds, heads in parsed:
            need = max([stratum[p] + (1 if neg else 0) for neg, p, _ in conds]
                       + [stratum[p] for _, p, _ in heads])
            for _, hpred, _ in heads:
                if stratum[hpred] < need:
                    if need > limit:
                        raise InputError(
                            "Las reglas no se pueden ordenar: una negación forma parte de un ciclo "
                            f"(revisa {text!r}). La negación por fallo exige que el predicado "
                            "negado no dependa de la conclusión.")
                    stratum[hpred] = need
                    changed = True
    groups: dict[int, list] = {}
    for rule in parsed:
        groups.setdefault(stratum[rule[2][0][1]], []).append(rule)  # sus conclusiones comparten estrato
    return [groups[s] for s in sorted(groups)]


@server.tool()
def agix_logic_infer(
    facts: list[str],
    rules: list[str] | None = None,
    transitive: list[str] | None = None,
    symmetric: list[str] | None = None,
    query: str | None = None,
    max_iterations: int = 50,
) -> dict:
    """Encadenamiento hacia delante hasta punto fijo, con variables y explicación.

    facts: hechos base, p. ej. ["padre(ana,juan)", "padre(juan,maria)"].
    rules: "cond1, cond2 -> conclusion"; variables con mayúscula o '?', '_' comodín, "no p(X)"
        negación por fallo, por estratos (un ciclo con negación da error). Ej.:
        "padre(X,Y), padre(Y,Z) -> abuelo(X,Z)".
    transitive / symmetric: predicados binarios con esa propiedad.
    query: patrón opcional para filtrar, p. ej. "abuelo(ana, Q)".
    Devuelve los hechos derivados con la regla y la sustitución que los produjo.
    """
    base = set()
    for f in facts:
        neg, pred, args = _parse_atom(f)
        if neg:
            raise InputError(f"Los hechos no pueden estar negados: {f!r}")
        base.add((pred, args))

    rule_texts = list(rules or [])
    for p in transitive or []:
        rule_texts.append(f"{p}(X,Y), {p}(Y,Z) -> {p}(X,Z)")
    for p in symmetric or []:
        rule_texts.append(f"{p}(X,Y) -> {p}(Y,X)")
    parsed = [(t, *_parse_rule(t)) for t in rule_texts]

    known = set(base)
    derived: list[dict] = []
    iterations = 0
    complete = True
    # Cada estrato llega a su punto fijo antes del siguiente: así un "no p(X)" se evalúa con p
    # ya completo. max_iterations cuenta las rondas de todos los estratos.
    for layer in _strata(parsed) or [[]]:  # sin reglas, una ronda vacía (iterations=1, como antes)
        while True:
            if iterations >= max_iterations:
                complete = False
                break
            iterations += 1
            new = []
            for text, conds, heads in layer:
                for b in _matches(conds, 0, known, {}):
                    for _, hpred, hargs in heads:
                        g = _ground(hargs, b)
                        if any(_is_var(a) for a in g):
                            raise InputError(f"Variable sin ligar en la conclusión de: {text}")
                        if (hpred, g) not in known and all(x["key"] != (hpred, g) for x in new):
                            new.append({"key": (hpred, g), "rule": text, "binding": b,
                                        "iteration": iterations})
            if not new:
                break
            for n in new:
                known.add(n["key"])
            derived.extend(new)
    if not complete:
        # Al agotar el límite no se evalúa ningún estrato más: un predicado sin terminar no se
        # usa para negar
        log.warning("Límite de iteraciones alcanzado")

    out = [
        {"fact": _fact_str(*d["key"]), "rule": d["rule"], "binding": d["binding"], "iteration": d["iteration"]}
        for d in derived
    ]
    result: dict[str, Any] = {
        "derived": out,
        "derived_count": len(out),
        "total_facts": len(known),
        "iterations": iterations,
        "fixed_point": complete,
    }
    if query:
        qneg, qpred, qargs = _parse_atom(query)
        answers = []
        for pred, args in sorted(known):
            if pred == qpred:
                b = _unify(qargs, args, {})
                if b is not None:
                    answers.append({"fact": _fact_str(pred, args), "binding": b})
        result["query"] = query
        result["answers"] = answers if not qneg else []
        if qneg:
            result["holds"] = not answers
    return result


@server.tool()
def agix_memory_scope() -> dict:
    """Qué memoria de AGIX usa esta sesión y por qué, sus copias diarias y los problemas de
    almacenamiento detectados (storage_problems).

    La memoria se elige con un .agix.json en la carpeta del proyecto o una superior:
    {"memoria": "nombre" | "global" | "off"}. Sin archivo, cada proyecto (raíz con .git) tiene la
    suya. AGIX_MCP_DATA manda sobre todo.
    """
    # Detalles: "nombre" usa ~/.agix-mcp/proyectos/nombre; "global", ~/.agix-mcp; la memoria
    # automática de cada proyecto vive en ~/.agix-mcp/proyectos/. Las copias diarias, en backups/.
    backups = DATA_DIR / storage.BACKUP_DIR
    return {
        "memory": SCOPE.name,
        "description": SCOPE.describe(),
        "persistent": SCOPE.enabled,
        "data_dir": str(DATA_DIR) if SCOPE.enabled else None,
        "decided_by": SCOPE.source,
        "problem": SCOPE.problem,
        "project_dir": START_DIR,
        "qualia": {"shared": QUALIA_SHARED, "dir": str(QUALIA_DIR) if SCOPE.enabled else None},
        "backups": sorted(d.name for d in backups.iterdir() if d.is_dir()) if backups.exists() else [],
        "storage_problems": list(storage.problems),
        **({"narrative_disabled": NARRATIVE_OFF} if NARRATIVE_OFF else {}),
    }


# Límites de agix_verify_expression: el verificador de AGIX prueba 3^n asignaciones y calcula
# potencias sin tope, así que una expresión larga, con muchas variables o con una torre de
# potencias (9**9**9) dejaba el servidor colgado.
VERIFY_MAX_LENGTH = 500
VERIFY_MAX_VARIABLES = 8  # 3^8 = 6561 asignaciones
VERIFY_MAX_POWERS = 3
VERIFY_MAX_EXPONENT = 16
# Mismo criterio que el verificador de AGIX para contar variables.
_VERIFY_NAME = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*")


def _check_verify_limits(expression: str) -> None:
    import ast

    if len(expression) > VERIFY_MAX_LENGTH:
        raise InputError(f"Expresión demasiado larga ({len(expression)} caracteres; "
                         f"máximo {VERIFY_MAX_LENGTH})")
    names = {v for v in _VERIFY_NAME.findall(expression)
             if not re.fullmatch(r"True|False|and|or|not", v)}
    if len(names) > VERIFY_MAX_VARIABLES:
        raise InputError(f"Demasiadas variables ({len(names)}; máximo {VERIFY_MAX_VARIABLES}): "
                         f"se probarían 3^{len(names)} asignaciones")
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError:
        return  # el verificador de AGIX devuelve 'unknown'

    def small_exponent(node: ast.AST) -> bool:
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            node = node.operand
        if isinstance(node, ast.Name):  # una variable vale -1, 0 o 1
            return True
        return (isinstance(node, ast.Constant) and isinstance(node.value, (int, float))
                and abs(node.value) <= VERIFY_MAX_EXPONENT)

    powers = [n for n in ast.walk(tree) if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Pow)]
    if len(powers) > VERIFY_MAX_POWERS:
        raise InputError(f"Demasiadas potencias ({len(powers)}; máximo {VERIFY_MAX_POWERS})")
    if not all(small_exponent(p.right) for p in powers):
        raise InputError("El exponente de una potencia debe ser una variable o un número de valor "
                         f"absoluto ≤ {VERIFY_MAX_EXPONENT} (no otra potencia ni una operación)")


@server.tool()
def agix_verify_expression(expression: str) -> dict:
    """Comprueba si una expresión aritmética/booleana en Python es satisfacible.

    Usa el verificador formal de AGIX: prueba todas las asignaciones de variables en {-1, 0, 1}.
    Devuelve 'sat', 'unsat' o 'unknown'. 'unsat' solo es fiable dentro de ese dominio.
    Ej.: "x + y == 2 and x != y".
    Límites (para que no se cuelgue): 500 caracteres, 8 variables, 3 potencias y exponentes que
    sean una variable o un número de valor absoluto ≤ 16.
    """
    _check_verify_limits(expression)
    with _quiet():
        res = agix_verify(expression)
    return {"expression": expression, "result": res, "domain": [-1, 0, 1],
            "note": "unsat significa sin solución en {-1,0,1}, no en general"}


@server.tool()
def agix_fuzzy_infer(inputs: dict[str, dict], output: dict, rules: list[dict]) -> dict:
    """Inferencia difusa de Mamdani (scikit-fuzzy) con términos bajo/medio/alto.

    inputs: {"riesgo": {"value": 7, "range": [0, 10]}, "beneficio": {"value": 3, "range": [0, 10]}}
    output: {"name": "prioridad", "range": [0, 10]}
    rules: [{"if": {"riesgo": "alto", "beneficio": "bajo"}, "then": "bajo", "op": "and"}, ...]
       op puede ser "and" (por defecto) u "or". Términos válidos: bajo, medio, alto.
    Devuelve el valor desfuzzificado y su término dominante.
    """
    import skfuzzy as fuzz
    from skfuzzy import control as ctrl

    terms = ["bajo", "medio", "alto"]

    def bounds(rng, what):
        if not isinstance(rng, (list, tuple)) or len(rng) < 2:
            raise InputError(f"'range' de {what} debe ser [mínimo, máximo] (dos números); "
                             f"recibido {rng!r}")
        lo = _as_float(rng[0], f"range[0] de {what}")
        hi = _as_float(rng[1], f"range[1] de {what}")
        if lo > hi:
            raise InputError(f"'range' de {what} debe tener el mínimo antes que el máximo "
                             f"([{lo:g}, {hi:g}] está invertido); usa [{hi:g}, {lo:g}]")
        return lo, hi

    def universe(lo, hi):
        return np.linspace(lo, hi, 201)

    def add_terms(var, lo, hi):
        mid = (lo + hi) / 2
        var["bajo"] = fuzz.trimf(var.universe, [lo, lo, mid])
        var["medio"] = fuzz.trimf(var.universe, [lo, mid, hi])
        var["alto"] = fuzz.trimf(var.universe, [mid, hi, hi])

    ants = {}
    for name, spec in inputs.items():
        if "value" not in spec:
            raise InputError(f"Falta 'value' en la entrada {name!r} (inputs); "
                             f"ejemplo: {{\"value\": 7, \"range\": [0, 10]}}")
        lo, hi = bounds(spec.get("range", [0, 10]), f"la entrada {name!r} (inputs)")
        a = ctrl.Antecedent(universe(lo, hi), name)
        add_terms(a, lo, hi)
        ants[name] = a
    if "name" not in output:
        raise InputError("Falta 'name' en output; ejemplo: {\"name\": \"prioridad\", \"range\": [0, 10]}")
    lo, hi = bounds(output.get("range", [0, 10]), "la salida (output)")
    cons = ctrl.Consequent(universe(lo, hi), output["name"])
    add_terms(cons, lo, hi)

    if not rules:
        raise InputError("'rules' necesita al menos una regla, p. ej. "
                         "{\"if\": {\"riesgo\": \"alto\"}, \"then\": \"alto\"}")
    frules = []
    used = set()
    for i, r in enumerate(rules):
        if "if" not in r or "then" not in r:
            raise InputError(f"La regla {i} (rules) necesita 'if' y 'then'; recibido con las "
                             f"claves {sorted(r)}")
        if not isinstance(r["if"], dict) or not r["if"]:
            raise InputError(f"'if' de la regla {i} (rules) debe ser un objeto no vacío "
                             f"{{entrada: término}}; recibido {r['if']!r}")
        clauses = []
        for var, term in r["if"].items():
            if var not in ants or term not in terms:
                raise InputError(f"Cláusula inválida {var}={term}; términos: {terms}")
            used.add(var)
            clauses.append(ants[var][term])
        expr = clauses[0]
        for c in clauses[1:]:
            expr = (expr | c) if r.get("op", "and") == "or" else (expr & c)
        if r["then"] not in terms:
            raise InputError(f"Término de salida inválido en 'then': {r['then']!r}; válidos: {terms}")
        frules.append(ctrl.Rule(expr, cons[r["then"]]))

    unused = [n for n in inputs if n not in used]
    if unused:
        raise InputError(f"Las entradas {unused} (inputs) no aparecen en ninguna regla: añade una "
                         "regla que las use en 'if' o quítalas de inputs")

    sim = ctrl.ControlSystemSimulation(ctrl.ControlSystem(frules))
    for name, spec in inputs.items():
        sim.input[name] = _as_float(spec["value"], f"'value' de la entrada {name!r} (inputs)")
    no_output = (f"No se pudo calcular la salida {output['name']!r}: ninguna regla se activó con "
                 "estos valores (o los rangos son demasiado grandes). Ajusta 'value' o 'range' de "
                 "las entradas, o añade reglas que cubran este caso")
    with _quiet():
        try:
            sim.compute()
        except ValueError as exc:  # scikit-fuzzy: "Crisp output cannot be calculated..."
            if "Crisp output cannot be calculated" not in str(exc):
                raise
            raise InputError(no_output) from exc
    try:
        value = float(sim.output[output["name"]])
    except KeyError as exc:  # esta versión de scikit-fuzzy no deja la salida si nada se activa
        raise InputError(no_output) from exc
    memberships = {t: float(fuzz.interp_membership(cons.universe, cons[t].mf, value)) for t in terms}
    return {"output": output["name"], "value": round(value, 4),
            "term": max(memberships, key=memberships.get), "memberships": _plain(memberships)}


def _payoff_shape(matrix: list[list[float]], name: str) -> tuple[int, int]:
    """(filas, columnas) de una matriz de pagos; InputError si está vacía o es irregular."""
    if not matrix:
        raise InputError(f"{name} debe ser una matriz no vacía, p. ej. [[3, 0], [5, 1]]")
    width = len(matrix[0])
    for i, row in enumerate(matrix):
        if len(row) != width:
            raise InputError(f"{name} debe ser rectangular: la fila {i} tiene {len(row)} pagos y la "
                             f"fila 0 tiene {width}")
    return len(matrix), width


# nashpy enumera los soportes de ambos jugadores: su coste crece como 2^(filas + columnas) con
# independencia de la forma. Medido con el peor caso (pagos todos iguales, muchísimos equilibrios):
# filas + columnas = 12 → 0,24 s; 13 → 0,49 s; 14 → 1,0 s; 18 (9×9) → 21 s; 1×20 → más de 15 s.
# El tope de 13 deja un margen de ~4× sobre los 2 s en esta máquina.
NASH_MAX_STRATEGIES = 13


@server.tool()
def agix_nash_equilibria(row_payoffs: list[list[float]], col_payoffs: list[list[float]] | None = None) -> dict:
    """Equilibrios de Nash (enumeración de soportes, nashpy) de un juego bimatricial.

    row_payoffs[i][j]: pago del jugador fila con la estrategia i frente a j.
    col_payoffs: pagos del jugador columna; si se omite, juego de suma cero (-row_payoffs).
    Límite: filas + columnas ≤ 13 (p. ej. 6×7): el coste crece exponencialmente con ese total.
    """
    import nashpy

    shape = _payoff_shape(row_payoffs, "row_payoffs")
    if col_payoffs is not None:
        other = _payoff_shape(col_payoffs, "col_payoffs")
        if other != shape:
            raise InputError(f"col_payoffs debe tener la misma forma que row_payoffs "
                             f"({shape[0]}×{shape[1]}); recibido {other[0]}×{other[1]}")
    if shape[0] + shape[1] > NASH_MAX_STRATEGIES:
        raise InputError(
            f"El juego es de {shape[0]}×{shape[1]} (filas + columnas = {shape[0] + shape[1]}; "
            f"máximo {NASH_MAX_STRATEGIES}): la enumeración de equilibrios crece exponencialmente "
            f"con ese total y con matrices más grandes no terminaría en un tiempo razonable. "
            f"Reduce el número de estrategias (p. ej. elimina las dominadas) o divide el juego")
    A = np.array(row_payoffs, dtype=float)
    B = -A if col_payoffs is None else np.array(col_payoffs, dtype=float)
    game = nashpy.Game(A, B)
    eqs = []
    with _quiet(), warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for sr, sc in game.support_enumeration():
            eqs.append({"row_strategy": _plain(sr), "col_strategy": _plain(sc),
                        "payoffs": _plain(game[sr, sc])})
    return {"equilibria": eqs, "count": len(eqs), "zero_sum": col_payoffs is None}


# --------------------------------------------------------------------------- memoria


def _exp_dict(e) -> dict:
    d = _plain(e)
    eid = curation.episode_id(e.timestamp)
    d["id"] = eid
    if e.exito is None:
        d["mark"] = PENDING_MARK
    n = curation.repeats(_cur, eid)
    if n > 1:
        d["repeats"] = n
    if curation.is_retired(_cur, eid):
        d["retired"] = _cur["retired"][eid]
    return d


def _episode_active(e) -> bool:
    return not curation.is_retired(_cur, curation.episode_id(e.timestamp))


@server.tool()
def agix_memory_record(
    situation: str,
    decision: str,
    outcome: str,
    success: bool | None,
    ethical_judgment: str | None = None,
    emotion: dict[str, float] | None = None,
) -> dict:
    """Registra un episodio en la memoria episódica persistente de AGIX (memoria.json).

    situation: contexto o problema; decision: qué se hizo; outcome: qué pasó / lección.
    success: true/false, o null si aún no se sabe (pendiente: no cuenta en los porcentajes hasta
        fijarlo con agix_outcome_update).
    emotion: opcional, p. ej. {"placer": 0.2, "activacion": 0.5, "dominancia": 0.1}.
    Además del registro completo, añade un fragmento al árbol narrativo (agix_memory_narrative)
    y queda disponible en la línea temporal (agix_memory_timeline).
    """
    with _quiet():
        exp = _memory.store_episode(situation, decision, outcome, success,
                                    juicio_etico=ethical_judgment, timestamp=_utc_now_iso(),
                                    emocion=emotion)
    _save_memory()
    return {"stored": _exp_dict(exp), "total": len(_memory.experiencias)}


_STOPWORDS = {
    # español (sin tildes, como las deja _norm)
    "que", "los", "las", "del", "una", "uno", "unos", "unas", "con", "por", "para", "como", "mas",
    "pero", "sin", "sobre", "entre", "hasta", "desde", "este", "esta", "estos", "estas", "ese",
    "esa", "eso", "esto", "aquel", "sus", "nos", "les", "muy", "tambien", "cuando", "donde",
    "porque", "aunque", "otra", "otro", "otras", "otros", "todo", "toda", "todos", "todas", "hay",
    "ser", "estar", "haber", "tener", "hacer", "vez", "ya", "solo", "bien", "asi", "cada", "mismo",
    # inglés
    "the", "and", "for", "with", "that", "this", "from", "but", "not", "are", "was", "into", "than",
}


def _norm(text: str) -> str:
    """Minúsculas sin tildes, para comparar palabras con y sin acento."""
    import unicodedata

    nfkd = unicodedata.normalize("NFKD", (text or "").lower())
    return "".join(c for c in nfkd if not unicodedata.combining(c))


def _score(query: str, text: str) -> float:
    qn, tn = _norm(query), _norm(text)
    q = set(re.findall(r"\w+", qn))
    t = set(re.findall(r"\w+", tn))
    overlap = len(q & t) / len(q) if q else 0.0
    return 0.7 * overlap + 0.3 * SequenceMatcher(None, qn, tn).ratio()


@server.tool()
def agix_memory_search(query: str, n: int = 5, only_success: bool | None = None) -> dict:
    """Busca experiencias pasadas por palabras clave y similitud en todos los campos.

    No devuelve los episodios retirados (agix_memory_retire) ni los fusionados en otro.
    """
    scored = []
    for e in _memory.experiencias:
        if not _episode_active(e):
            continue
        if only_success is not None and e.exito != only_success:
            continue
        blob = " ".join(str(x) for x in (e.entrada, e.decision, e.resultado, e.juicio_etico or ""))
        s = _score(query, blob)
        if s > 0.15:
            scored.append((s, e))
    scored.sort(key=lambda x: x[0], reverse=True)
    return {"query": query, "results": [{"score": round(s, 3), **_exp_dict(e)} for s, e in scored[:n]],
            "total_memories": len(_memory.experiencias)}


@server.tool()
def agix_memory_recent(n: int = 10) -> dict:
    """Devuelve las n experiencias más recientes (sin las retiradas) y el balance de aciertos
    de todo el historial."""
    exps = _memory.experiencias
    ok = sum(1 for e in exps if e.exito is True)
    errors = sum(1 for e in exps if e.exito is not None) - ok  # las pendientes no cuentan
    active = [e for e in exps if _episode_active(e)]
    return {"recent": [_exp_dict(e) for e in active[-n:]], "total": len(exps),
            "success_rate": curation.rate(ok, errors)}


def _parse_when(value: str, end: bool = False, name: str = "start"):
    """Acepta 'YYYY-MM-DD' o ISO completo (sin zona = UTC). Una fecha sola como fin abarca todo
    ese día. `name` es el argumento de la herramienta, para el mensaje de error."""
    from datetime import timedelta

    try:
        dt = _to_utc(value)
    except ValueError as exc:
        raise InputError(f"'{name}' debe ser una fecha ISO 8601, como 2026-11-30 o "
                         f"2026-11-30T08:00:00; recibido {value!r}") from exc
    if end and len(value) == 10:
        try:
            dt = dt + timedelta(days=1) - timedelta(microseconds=1)
        except OverflowError as exc:  # 9999-12-31 + 1 día no existe
            raise InputError(f"'{name}' ({value!r}) está en el último día que admite el calendario; "
                             "usa una fecha anterior, p. ej. 9999-12-30") from exc
    return dt


@server.tool()
def agix_memory_timeline(start: str, end: str | None = None, n: int = 50,
                         only_success: bool | None = None, include_retired: bool = False) -> dict:
    """Episodios entre dos fechas en orden cronológico (memoria episódica).

    start / end: 'YYYY-MM-DD' o ISO 'YYYY-MM-DDTHH:MM:SS[+HH:MM]'; sin zona se entienden en UTC,
        que es la zona de todas las marcas de tiempo.
    include_retired: incluir los episodios retirados o fusionados (llevan la clave "retired").
    Devuelve como mucho los n episodios más recientes del intervalo y el balance de aciertos (sin
    los pendientes, que se cuentan aparte en "pending" y llevan ⏳).
    """
    lo = _parse_when(start, name="start")
    hi = _parse_when(end, end=True, name="end") if end else _datetime.max.replace(tzinfo=_timezone.utc)
    events = []
    for e in _memory.experiencias:
        if not include_retired and not _episode_active(e):
            continue
        try:
            ts = _to_utc(e.timestamp)
        except (TypeError, ValueError):
            continue
        if lo <= ts <= hi and (only_success is None or e.exito == only_success):
            events.append((ts, e))
    events.sort(key=lambda x: x[0])
    picked = events[-n:]
    ok = sum(1 for _, e in events if e.exito is True)
    pending = sum(1 for _, e in events if e.exito is None)
    return {"start": start, "end": end, "count": len(events),
            "success_rate": curation.rate(ok, len(events) - pending - ok), "pending": pending,
            "episodes": [_exp_dict(e) for _, e in picked], "truncated": len(events) > len(picked)}


@server.tool()
def agix_memory_narrative() -> dict:
    """Resumen narrativo jerárquico de la memoria episódica (NarrativeMemoryTree de AGIX).

    Es un resumen con pérdida: conserva los primeros episodios y los más recientes y va
    olvidando los intermedios; el árbol crece en profundidad al llenarse. El registro completo
    está en agix_memory_timeline / agix_memory_search.
    """
    tree = _memory.tree
    return {"narrative": _memory.retrieve(), "nodes": tree.node_count() - 1,
            "capacity": tree.capacity(), "load_factor": round(tree.load_factor(), 3),
            "depth": tree.D, "branching": tree.K, "episodes_total": len(_memory.experiencias)}


# --------------------------------------------------------------------------- autonarrativa


def _as_list(value) -> list[str]:
    if value is None:
        return []
    return [value] if isinstance(value, str) else [str(v) for v in value]


@server.tool()
def agix_narrative_store(
    text: str,
    values: list[str] | None = None,
    goals: list[str] | None = None,
    affects: list[str] | None = None,
    metadata: dict | None = None,
) -> dict:
    """Añade una experiencia a la autonarrativa (AutonarrativeCore, SQLite persistente).

    text: la experiencia contada en primera persona o como hecho.
    values / goals / affects: palabras clave (una palabra cada una, p. ej. "calidad", "estabilidad",
        "alivio"); alimentan el modelo de sí mismo que usa agix_narrative_evaluate_action.
    metadata: datos libres adicionales, filtrables por igualdad en agix_narrative_query.
    """
    meta = dict(metadata or {})
    meta.update({"values": _as_list(values), "goals": _as_list(goals),
                 "affective_states": _as_list(affects)})
    with _quiet(), _narrative_lock:
        exp_id = _narrative.store_experience(Experience(text, meta))
    return {"id": exp_id, "self_model": _narrative_self_summary(top=5)}


@server.tool()
def agix_narrative_query(query: str, top: int = 5, filters: dict | None = None) -> dict:
    """Busca en la autonarrativa las experiencias más relevantes para una consulta.

    Puntuación: 0.6 coincidencia de palabras (sin tildes, también en valores/metas/afectos)
    + 0.4 similitud del embedding de AGIX. filters: igualdad exacta sobre metadata.
    Un registro corrupto se omite (campo skipped_corrupt) y se avisa en agix_memory_scope, en
    storage_problems; no se borra ni se modifica.
    """
    q_emb = _narrative._embed(query)
    with _narrative_lock:
        rows, omitidos = _narrative_rows(embedding_dim=len(q_emb))
    scored = []
    for exp_id, text, meta, emb in rows:
        if curation.is_retired(_cur, curation.narrative_id(exp_id)):
            continue
        if filters and not all(meta.get(k) == v for k, v in filters.items()):
            continue
        denom = float(np.linalg.norm(q_emb) * np.linalg.norm(emb))
        cos = float(np.dot(q_emb, emb)) / denom if denom else 0.0
        tags = " ".join(_as_list(meta.get("values")) + _as_list(meta.get("goals"))
                        + _as_list(meta.get("affective_states")))
        q = set(re.findall(r"\w+", _norm(query)))
        t = set(re.findall(r"\w+", _norm(f"{text} {tags}")))
        overlap = len(q & t) / len(q) if q else 0.0
        scored.append((0.6 * overlap + 0.4 * cos, exp_id, text, meta))
    scored.sort(key=lambda x: x[0], reverse=True)
    out = {"query": query, "total": len(rows) + omitidos,
           "results": [{"id": i, "entry_id": curation.narrative_id(i), "score": round(s, 3),
                        "text": t, "metadata": m} for s, i, t, m in scored[:top]]}
    if omitidos:  # registros corruptos omitidos (siguen en la base de datos; ver storage_problems)
        out["skipped_corrupt"] = omitidos
    return out


def _ranked(counts: dict, top: int) -> list[dict]:
    return [{"name": k, "count": v} for k, v in sorted(counts.items(), key=lambda kv: -kv[1])[:top]]


def _narrative_self_summary(top: int = 10) -> dict:
    if NARRATIVE_OFF:  # el retrato de identidad sigue funcionando, sin la parte narrativa
        return {"values": [], "goals": [], "affects": [], "planning_score": None,
                "motivation_score": None, "experiences": 0, "disabled": NARRATIVE_OFF}
    sm = _narrative.self_model
    return {"values": _ranked(sm.values, top), "goals": _ranked(sm.goals, top),
            "affects": _ranked(sm.affective_states, top),
            "planning_score": round(sm.planning_score, 3),
            "motivation_score": round(sm.motivation_score, 3),
            "experiences": len(sm.history)}


@server.tool()
def agix_narrative_self(top: int = 10) -> dict:
    """Modelo de sí mismo derivado de la autonarrativa: valores, metas y afectos más frecuentes,
    y las puntuaciones de planificación y motivación."""
    _require_narrative()
    return _narrative_self_summary(top)


@server.tool()
def agix_narrative_evaluate_action(action: str, commit: bool = False) -> dict:
    """Evalúa si una acción encaja con la identidad narrativa (valores, metas, afectos).

    compatibility es léxica: proporción de palabras de la acción que coinciden con valores, metas
    o afectos; léase junto a matched / unmatched.
    commit: False (por defecto) solo consulta. True aplica y guarda el efecto en la planificación
    y la motivación: úsalo cuando la acción se lleva a cabo.
    """
    # Detalles: compatibility = palabras con contenido de la acción (sin palabras vacías) que
    # coinciden ÷ palabras con contenido distintas; una frase hecha de palabras clave puntúa alto
    # aunque no describa una acción. commit=True aplica el efecto de AGIX: planning_score +0.1 por
    # meta tocada o −0.05, y motivation_score igual con los afectos.
    sm = _narrative.self_model
    known = {_norm(k): k for k in list(sm.values) + list(sm.goals) + list(sm.affective_states)}
    words = [w for w in re.findall(r"\w+", _norm(action)) if len(w) > 2 and w not in _STOPWORDS]
    content = list(dict.fromkeys(words))  # distintas, en orden
    matched = sorted({known[w] for w in content if w in known})
    unmatched = [w for w in content if w not in known]
    compatibility = (len(content) - len(unmatched)) / len(content) if content else 0.0
    if commit:
        # AGIX compara palabras exactas: se traducen las variantes sin tilde a la forma registrada
        normalized = " ".join(known.get(w, w) for w in content)
        with _quiet():
            _narrative.evaluate_action(normalized)
        _save_narrative_scores()
    # Antes: cada evaluación (incluida una consulta) cambiaba y guardaba planning/motivation, y la
    # compatibilidad dividía por todas las palabras, vacías incluidas.
    return {"compatibility": round(compatibility, 3), "matched": matched, "unmatched": unmatched,
            "planning_score": round(sm.planning_score, 3),
            "motivation_score": round(sm.motivation_score, 3), "committed": commit}


# --------------------------------------------------------------------------- ontología


@server.tool()
def agix_ontology_add(
    concept: str,
    attributes: dict[str, str] | None = None,
    relations: dict[str, list[str]] | None = None,
) -> dict:
    """Añade o amplía un concepto en la ontología persistente.

    relations: {"es_un": ["animal"], "parte_de": ["sistema"]}; crea los conceptos destino si faltan.
    """
    c = _ontology.conceptualize(concept)
    for k, v in (attributes or {}).items():
        c.add_attribute(k, str(v))
    for rel, targets in (relations or {}).items():
        for t in targets:
            _ontology.conceptualize(t)
            if t not in c.relations.get(rel, []):
                _ontology.relate_concepts(concept, t, rel)
    _save_ontology()
    return {"concept": concept, "attributes": c.attributes, "relations": c.relations,
            "total_concepts": len(_ontology.concepts)}


@server.tool()
def agix_ontology_query(
    concept: str | None = None,
    attribute: str | None = None,
    value: str | None = None,
    relation: str | None = None,
    depth: int = 3,
) -> dict:
    """Consulta la ontología.

    - concept: devuelve sus atributos, relaciones salientes y entrantes; con relation,
      recorre esa relación de forma transitiva hasta 'depth' (p. ej. cadena es_un).
    - attribute + value: conceptos con ese atributo.
    - sin argumentos: lista de conceptos.
    """
    if attribute is not None:
        hits = _ontology.find_by_attribute(attribute, value) if value is not None else [
            c for c in _ontology.concepts.values() if attribute in c.attributes]
        return {"matches": [{"concept": c.name, "attributes": c.attributes} for c in hits]}
    if concept is None:
        return {"concepts": sorted(_ontology.concepts), "total": len(_ontology.concepts)}
    c = _ontology.get_concept(concept)
    if c is None:
        return {"error": f"Concepto desconocido: {concept}", "concepts": sorted(_ontology.concepts)}
    incoming = {}
    for other in _ontology.concepts.values():
        for rel, targets in other.relations.items():
            if concept in targets:
                incoming.setdefault(rel, []).append(other.name)
    out: dict[str, Any] = {"concept": concept, "attributes": c.attributes,
                           "relations": c.relations, "incoming": incoming}
    if relation:
        chain, frontier, seen = [], [concept], {concept}
        for level in range(1, depth + 1):
            nxt = []
            for name in frontier:
                node = _ontology.get_concept(name)
                for t in (node.relations.get(relation, []) if node else []):
                    if t not in seen:
                        seen.add(t)
                        nxt.append(t)
                        chain.append({"concept": t, "level": level})
            frontier = nxt
            if not frontier:  # nada más que recorrer: las demás vueltas serían vacías
                break
        out["closure"] = {"relation": relation, "reachable": chain}
        inherited = {}
        for item in chain:  # herencia de atributos por la cadena
            node = _ontology.get_concept(item["concept"])
            for k, v in (node.attributes if node else {}).items():
                inherited.setdefault(k, v)
        out["inherited_attributes"] = {k: v for k, v in inherited.items() if k not in c.attributes}
    return out


# --------------------------------------------------------------------------- ética e intención

def _generic_action(action: dict[str, float]) -> dict[str, float]:
    """Acción para los marcos de claves libres (utilitarista, deontológico, virtudes), que
    tratan todo valor alto como bueno: claves sin tildes, valores en [0, 1], el riesgo como
    coste (seguridad = 1 − risk) y sin "impact", que no es ni bueno ni malo. Antes un riesgo
    alto subía la nota y la regla deontológica por defecto exigía risk ≥ 0.6."""
    out: dict[str, float] = {}
    for k, v in action.items():
        key = _norm(str(k)).strip().replace(" ", "_").replace("-", "_")
        value = min(max(float(v), 0.0), 1.0)
        if key in ("risk", "riesgo"):
            out["seguridad"] = round(1.0 - value, 4)
        elif key not in ("impact", "impacto"):
            out[key] = value
    return out


_FRAMEWORKS = {
    "eco": lambda cfg: EcoEthics(),
    "utilitarian": lambda cfg: UtilitarianEthics(cfg.get("weights")),
    "deontological": lambda cfg: DeontologicalEthics(cfg.get("rules")),
    "virtue": lambda cfg: VirtueEthics(cfg.get("virtues")),
}


def _check_framework_config(kind: str, cfg: dict, index: int) -> None:
    """'weights' (utilitarian) y 'rules' (deontological) deben ser {clave: número}."""
    key = {"utilitarian": "weights", "deontological": "rules"}.get(kind)
    if key is None or cfg.get(key) is None:
        return
    where = f"'{key}' del marco {kind!r} (frameworks[{index}])"
    if not isinstance(cfg[key], dict):
        raise InputError(f"{where} debe ser un objeto {{clave: número}}; recibido {cfg[key]!r}")
    for k, v in cfg[key].items():
        _as_float(v, f"{where}, clave {k!r},")


@server.tool()
def agix_ethics_judge(action: dict[str, float], frameworks: list[dict] | None = None) -> dict:
    """Evalúa una acción con los marcos éticos de AGIX (eco, utilitarista, deontológico, virtud).

    action: puntuaciones 0..1, p. ej. {"pro_vida": 0.8, "no_dano": 0.9, "respeto": 0.7, "risk": 0.2};
        "risk" cuenta como coste. EcoEthics veta si no_dano < 0.3.
    frameworks: [{"type": "eco|utilitarian|deontological|virtue", ...}]; utilitarian: weights,
        deontological: rules {clave: mínimo}, virtue: virtues [claves]. Por defecto, los cuatro.
    Etiquetas: justo ≥ 0.85, aceptable ≥ 0.6, cuestionable ≥ 0.4, nocivo; warnings explica recortes,
    veto y claves desconocidas.
    """
    # Detalles (fuera de la descripción que recibe Claude): EcoEthics usa pro_vida / no_dano /
    # respeto y penaliza el riesgo (× 1 − 0.5·risk); los demás marcos reciben el riesgo
    # ("risk"/"riesgo") como "seguridad" = 1 − risk. "impact" se ignora (no es ni bueno ni malo).
    # Los valores se recortan a [0, 1] y las claves se aceptan sin tildes. Deontológico por
    # defecto: cada clave ≥ 0.6, incluida la seguridad. Límites de etiqueta inclusivos.
    generic = _generic_action(action)
    specs = frameworks or [{"type": "eco"}, {"type": "utilitarian"},
                           {"type": "deontological", "rules": {k: 0.6 for k in generic}},
                           {"type": "virtue"}]
    verdicts = {}
    for i, s in enumerate(specs):
        t = s.get("type")
        if t not in _FRAMEWORKS:
            raise InputError(f"Marco desconocido {t}; opciones: {list(_FRAMEWORKS)}")
        _check_framework_config(t, s, i)
        obj = _FRAMEWORKS[t](s)
        with _quiet():
            score, label = AlignmentInterface([obj]).judge(action if t == "eco" else generic)
        verdicts[obj.__class__.__name__] = {"score": round(float(score), 4), "label": label}
    mean = sum(v["score"] for v in verdicts.values()) / len(verdicts)
    return {"verdicts": verdicts, "mean_score": round(mean, 4),
            "worst": min(verdicts.items(), key=lambda kv: kv[1]["score"])[0],
            "generic_action": generic, "warnings": EcoEthics().diagnosticar(action)}


@server.tool()
def agix_intention_evaluate(
    consequences: dict[str, float] | None = None,
    goals: list[dict] | None = None,
    history: list[dict] | None = None,
) -> dict:
    """Evaluador de intenciones de AGIX (metacognición).

    consequences: {"beneficio": 0..1, "riesgo": 0..1, "cooperacion": 0..1} -> prob. de éxito y decisión.
    goals: [{"nombre": str, "prioridad": 0..10, "incompatibles": [nombres]}] -> nivel de conflicto 0..1.
    history: [{"etica": 0..1, "motivacion": 0..1}] -> veredicto sobre la conducta.
    """
    for i, item in enumerate(history or []):
        for key in ("etica", "motivacion"):
            if key in item:
                _as_float(item[key], f"'{key}' del elemento {i} de 'history'")
    ev = IntentionEvaluator()
    out: dict[str, Any] = {}
    with _quiet():
        if consequences is not None:
            out["consequences"] = ev.simular_consecuencias(consequences)
        if goals is not None:
            out["goal_conflict"] = ev.evaluar_conflictos(goals)
        if history is not None:
            out["conduct"] = ev.juzgar_conducta(history)
    return _plain(out)


# --------------------------------------------------------------------------- metacognición persistente
# Un único MetacognitionManager para todo el servidor: su registro de decisiones y los datos de
# módulos y dependencias se guardan en metacognicion.json (AGIX los mantiene solo en memoria) y sus
# revisiones se escriben en la autonarrativa persistente en vez de en una base :memory:.
METACOG_FILE = DATA_DIR / "metacognicion.json"
with _quiet():
    _metacog = MetacognitionManager(agent_name="Claude")
if not NARRATIVE_OFF:  # desactivada: la metacognición conserva su autonarrativa en memoria
    _metacog.autonarrative.conn.close()
    _metacog.autonarrative = _narrative
_meta.manager = _metacog  # agix_meta_evaluate comparte historial con agix_decision_*


def _module_name(name: Any) -> str:
    """Nombre canónico de un módulo (reglas en modulos.py). Vacío o no texto → InputError."""
    try:
        return modulos.nombre_canonico(name)
    except ValueError as exc:
        raise InputError(str(exc)) from None


def _clean_modules(names: Any, *, strict: bool) -> list[str]:
    """Nombres normalizados en el orden de llegada, con repetidos. strict=True (al registrar) falla
    con los no válidos; strict=False (vista de datos antiguos) los omite para no romper la lectura."""
    if not isinstance(names, (list, tuple)):
        if strict:
            raise InputError("Los módulos deben ser una lista de nombres.")
        return []
    out: list[str] = []
    for raw in names:
        try:
            out.append(_module_name(raw))
        except InputError:
            if strict:
                raise
    return out


def _clean_deps(deps: Any, *, strict: bool) -> dict[str, list[str]]:
    """Dependencias con claves y valores normalizados; las claves que coinciden tras normalizar se
    unen. Misma regla de strict que _clean_modules."""
    if not isinstance(deps, dict):
        if strict:
            raise InputError("Las dependencias deben ser un objeto {módulo: [dependencias]}.")
        return {}
    out: dict[str, list[str]] = {}
    for mod, targets in deps.items():
        try:
            key = _module_name(mod)
        except InputError:
            if strict:
                raise
            continue
        out.setdefault(key, []).extend(_clean_modules(targets, strict=strict))
    return out


def _modules_view() -> list[str]:
    """Módulos de la metacognición para mostrar: normalizados, sin repetidos y ordenados. Las
    entradas antiguas de metacognicion.json se normalizan aquí, sin reescribir el archivo."""
    return sorted(set(_clean_modules(_metacog.self_organization.active_modules, strict=False)))


def _dependencies_view() -> dict[str, list[str]]:
    """Dependencias para mostrar: normalizadas, sin repetidos y ordenadas."""
    deps = _clean_deps(_metacog.self_organization.dependencies, strict=False)
    return {mod: sorted(set(targets)) for mod, targets in sorted(deps.items())}


def _save_metacog() -> None:
    so = _metacog.self_organization
    data = {"decisions": _metacog.logic.registro_reflexivo, "active_modules": so.active_modules,
            "dependencies": so.dependencies, "activation_times": so.activation_times,
            "last_review": _metacog.self_model.state.get("decision_review")}
    storage.write_json(METACOG_FILE, data, indent=None)
    _seen[METACOG_FILE] = storage.mtime(METACOG_FILE)


def _load_metacog() -> None:
    data = storage.read_json(METACOG_FILE, {})
    if not isinstance(data, dict):
        data = {}
    _metacog.logic.registro_reflexivo = list(data.get("decisions", []))
    for ev in _metacog.logic.registro_reflexivo:  # decisiones antiguas: UTC sin zona → explícito
        if isinstance(ev, dict) and ev.get("timestamp"):
            ev["timestamp"] = _to_utc_iso(ev["timestamp"])
            _see_stamp(ev["timestamp"])
    so = _metacog.self_organization
    so.active_modules = list(data.get("active_modules", []))
    so.dependencies = dict(data.get("dependencies", {}))
    so.activation_times = list(data.get("activation_times", []))
    _metacog.self_model.update_self_organization(so.compute_score())
    if data.get("last_review"):
        _metacog.self_model.update_state("decision_review", data["last_review"])


try:
    _load_metacog()
except Exception as exc:
    log.warning("No se pudo cargar la metacognición: %s", exc)
_seen[METACOG_FILE] = storage.mtime(METACOG_FILE)


def _stamp_last_decision() -> dict:
    event = _metacog.logic.registro_reflexivo[-1]
    event.setdefault("timestamp", _utc_now_iso())
    return event


# Resultado pendiente. Una decisión con "exito": null aún no tiene resultado. AGIX 1.11.1 (que no se
# modifica) cuenta cualquier resultado sin "exito" verdadero como fallo, así que toda llamada a AGIX
# que calcule un porcentaje o revise decisiones pasa por las tres funciones siguientes, que le
# enseñan el registro sin las pendientes. test_percentage_guard.py impide llamarla desde otro sitio.


def _is_pending(event: dict) -> bool:
    return curation.is_pending(event.get("resultado"))


@contextlib.contextmanager
def _without_pending():
    """Durante el bloque, AGIX ve el registro de decisiones sin las pendientes. Al salir se
    restaura entero, con las decisiones que AGIX haya añadido durante el bloque."""
    full = _metacog.logic.registro_reflexivo
    resolved = [e for e in full if not _is_pending(e)]
    n = len(resolved)
    _metacog.logic.registro_reflexivo = resolved
    try:
        yield
    finally:
        _metacog.logic.registro_reflexivo = full + _metacog.logic.registro_reflexivo[n:]


def _self_assess() -> float | None:
    """Coherencia (proporción de aciertos) de las decisiones con resultado; None si no hay."""
    with _without_pending():
        return _metacog.self_assess()


def _meta_evaluate(context: dict, action: str, result: dict) -> dict:
    """agix_meta_evaluate: registra la acción en el historial compartido y su coherencia sale
    de _self_assess (la que calcula AGIX dentro del informe no sabría excluir la acción si
    llegara con "exito": null)."""
    with _without_pending():
        report = _meta.meta_evaluate(context, action, result)
    return {**report, "coherence": _self_assess()}


def _review_decisions(shown: list[dict], max_items: int, store_in_narrative: bool) -> dict:
    """Revisión de AGIX sobre `shown`, que ya viene sin pendientes ni retiradas."""
    full = _metacog.logic.registro_reflexivo
    _metacog.logic.registro_reflexivo = shown
    try:
        if store_in_narrative:
            with _quiet(), _narrative_lock:
                analysis = _metacog.review_decisions(max_items)
        else:
            with _quiet():
                analysis = DecisionReviewer(_metacog.logic, AutonarrativeCore()).review(max_items)
            _metacog.self_model.update_state("decision_review", analysis)
    finally:
        _metacog.logic.registro_reflexivo = full
    return analysis


@server.tool()
def agix_meta_evaluate(context: dict, action: str, result: dict) -> dict:
    """Metaevaluación lógica, afectiva y ética (DynamicMetaEvaluator).

    context: {"metas": [{"nombre","prioridad","incompatibles"}], "historial": [{"etica","motivacion"}]}
    result: {"exito": bool, "impacto": {"pro_vida","no_dano","respeto" | "beneficio","riesgo","cooperacion"}}
    La acción queda en el registro persistente de decisiones: la coherencia es la de todas las que
    tienen resultado (compartido con agix_decision_record / agix_decision_review).
    """
    if context.get("historial") is not None and not isinstance(context["historial"], list):
        raise InputError("'historial' de 'context' debe ser una lista de {\"etica\", \"motivacion\"}; "
                         f"recibido {context['historial']!r}")
    if result.get("impacto") is not None and not isinstance(result["impacto"], dict):
        raise InputError("'impacto' de 'result' debe ser un objeto con puntuaciones 0..1 "
                         f"(pro_vida, no_dano, respeto o beneficio, riesgo, cooperacion); "
                         f"recibido {result['impacto']!r}")
    with _rested(), _quiet():
        report = _meta_evaluate(context, action, result)
        message = "No sé qué pensar de esta acción" if report["coherence"] is None else (
            "No me siento cómodo con esta acción." if report["coherence"] < 0.4 or report["ethics"] < 0.5
            else "Acción aceptada sin conflictos.")
    _stamp_last_decision()
    _save_metacog()
    return _plain({**report, "message": message})


def _check_practices(context: dict | None) -> None:
    """context["practicas"], si viene, es una lista de nombres de huellas.PRACTICAS."""
    if not context or "practicas" not in context:
        return
    value = context["practicas"]
    if not isinstance(value, list) or any(p not in huellas.PRACTICAS for p in value):
        raise InputError(f"'practicas' de 'context' debe ser una lista con valores de "
                         f"{list(huellas.PRACTICAS)}; recibido {value!r}")


@server.tool()
def agix_decision_record(
    action: str,
    success: bool | None,
    lesson: str | None = None,
    goal: str | None = None,
    context: dict | None = None,
    modules: list[str] | None = None,
    dependencies: dict[str, list[str]] | None = None,
) -> dict:
    """Registra una decisión tomada y su resultado en la metacognición persistente.

    action: qué se decidió; success: true/false, o null si aún no se sabe (pendiente: no cuenta en
        ningún porcentaje hasta fijarlo con agix_outcome_update); lesson: por qué salió así / qué
        aprender. goal: meta a la que servía (permite medir el acierto por meta).
    modules / dependencies: módulos o componentes implicados y sus dependencias. Los nombres se
        normalizan (server.py y tests/x.py → server y tests) y no pueden estar vacíos.
    Devuelve la coherencia (proporción de aciertos entre las que tienen resultado).
    """
    _check_practices(context)
    ctx = dict(context or {})
    if goal:
        ctx["goal"] = goal
    if modules:
        ctx["active_modules"] = list(dict.fromkeys(_clean_modules(modules, strict=True)))
    if dependencies:
        ctx["dependencies"] = {mod: list(dict.fromkeys(targets))
                               for mod, targets in _clean_deps(dependencies, strict=True).items()}
    result: dict[str, Any] = {"exito": None if success is None else bool(success)}
    if lesson:
        result["leccion"] = lesson
    with _quiet():
        _metacog.observe_decision(ctx, action, result)
        coherence = _self_assess()
    event = _stamp_last_decision()
    _save_metacog()
    return _plain({"recorded": event, "coherence": coherence,
                   "total_decisions": len(_metacog.logic.registro_reflexivo)})


def _decision_rows(events: list[dict]) -> list[dict]:
    rows = []
    for e in events:
        did = curation.decision_id(e.get("timestamp"))
        res = e.get("resultado") or {}
        row = {"id": did, "action": e.get("accion"),
               "success": None if curation.is_pending(res) else bool(res.get("exito")),
               "lesson": curation.lesson(_cur, did, res.get("leccion")),
               "goal": (e.get("contexto") or {}).get("goal"), "timestamp": e.get("timestamp")}
        if row["success"] is None:
            row["mark"] = PENDING_MARK
        n = curation.repeats(_cur, did)
        if n > 1:
            row["repeats"] = n
        if curation.is_retired(_cur, did):
            row["retired"] = _cur["retired"][did]
        rows.append(row)
    return rows


def _decision_active(e: dict) -> bool:
    return not curation.is_retired(_cur, curation.decision_id(e.get("timestamp")))


def _repeated_errors(events: list[dict]) -> list[str]:
    """Acciones que han fallado al menos dos veces. Cuentan las fusionadas (son repeticiones)
    pero no las retiradas por obsoletas ni las pendientes (aún no han fallado)."""
    counts: dict[str, int] = {}
    for e in events:
        did = curation.decision_id(e.get("timestamp"))
        if curation.is_obsolete(_cur, did) or _is_pending(e) or (e.get("resultado") or {}).get("exito"):
            continue
        target = did
        while curation.is_retired(_cur, target):  # fusionada: cuenta para la que la absorbió
            target = _cur["retired"][target]["merged_into"]
        counts[target] = counts.get(target, 0) + 1
    actions = {curation.decision_id(e.get("timestamp")): e.get("accion") for e in events}
    by_action: dict[str, int] = {}
    for did, n in counts.items():
        action = actions.get(did)
        if action:
            by_action[action] = by_action.get(action, 0) + n
    return sorted(a for a, n in by_action.items() if n >= 2)


def _group_rate(rows: list[dict], key: str) -> dict:
    """Aciertos y errores por acción o meta. Las pendientes (success None) no cuentan ni crean
    el grupo: una meta con solo pendientes aún no tiene porcentaje."""
    groups: dict[str, dict] = {}
    for r in rows:
        k = r.get(key)
        if not k or r["success"] is None:
            continue
        g = groups.setdefault(k, {"successes": 0, "errors": 0})
        g["successes" if r["success"] else "errors"] += 1
    for g in groups.values():
        g["success_rate"] = curation.rate(g["successes"], g["errors"])
    return groups


@server.tool()
def agix_decision_review(max_items: int = 20, store_in_narrative: bool = False) -> dict:
    """Revisa las decisiones vigentes y extrae lecciones: aciertos y errores, lecciones registradas,
    acierto por acción y por meta, y repeated_errors (acciones que han fallado ≥ 2 veces en todo el
    historial, contando las fusionadas). Las retiradas o fusionadas no aparecen como decisiones.
    Las pendientes (sin resultado, ⏳) van aparte en "pending" y no entran en ningún recuento.

    store_in_narrative: guarda también el resumen en la autonarrativa; solo para revisiones que
        marquen un hito (si no, repite lecciones y añade ruido).
    """
    # Detalles: el análisis es el DecisionReviewer de AGIX (aciertos, errores, tono emocional,
    # resumen). Las lecciones consolidadas (agix_memory_merge) sustituyen a la original.
    # repeated_errors usa el mismo criterio que el hook de inicio: cuentan las fusionadas, que son
    # repeticiones de la que queda, y no las obsoletas.
    if store_in_narrative:
        _require_narrative()
    full = _metacog.logic.registro_reflexivo
    active = [e for e in full if _decision_active(e)]
    resolved = [e for e in active if not _is_pending(e)]
    # El DecisionReviewer de AGIX lee el registro entero: se le enseña solo lo vigente y con
    # resultado, con las lecciones consolidadas, y se restaura después.
    shown = []
    for e in resolved:
        did = curation.decision_id(e.get("timestamp"))
        if did in _cur["lessons"]:
            e = {**e, "resultado": {**(e.get("resultado") or {}), "leccion": _cur["lessons"][did]}}
        shown.append(e)
    analysis = _review_decisions(shown, max_items, store_in_narrative)
    picked = resolved[-max_items:] if max_items > 0 else resolved
    rows = _decision_rows(picked)
    _save_metacog()
    return _plain({
        **analysis,
        "pending": _decision_rows([e for e in active if _is_pending(e)]),
        "recorded_lessons": [r for r in rows if r["lesson"]],
        "by_action": _group_rate(rows, "action"),
        "by_goal": _group_rate(rows, "goal"),
        "repeated_errors": _repeated_errors(full),
        "stored_in_narrative": store_in_narrative,
    })


@server.tool()
def agix_metacognition_state(recent: int = 10) -> dict:
    """Estado de la metacognición: coherencia, módulos y dependencias, proto-agencia,
    acierto por meta, decisiones recientes y la última revisión."""
    with _quiet():
        coherence = _self_assess()
    rows = _decision_rows(_metacog.logic.registro_reflexivo)
    return _plain({
        "total_decisions": len(rows),
        "coherence": coherence,
        "modules": _modules_view(),
        "dependencies": _dependencies_view(),
        "proto_agency": _metacog.proto_agency,
        "by_goal": _group_rate(rows, "goal"),
        "recent": rows[-recent:],
        "last_review": _metacog.self_model.state.get("decision_review"),
    })


# --------------------------------------------------------------------------- curación


def _curable_entries() -> dict[str, dict]:
    """Todas las entradas que se pueden retirar o fusionar, por id."""
    out: dict[str, dict] = {}
    for e in _memory.experiencias:
        out[curation.episode_id(e.timestamp)] = {
            "text": f"{e.entrada} → {e.decision} → {e.resultado}",
            "success": None if e.exito is None else bool(e.exito), "timestamp": e.timestamp}
    for e in _metacog.logic.registro_reflexivo:
        did = curation.decision_id(e.get("timestamp"))
        res = e.get("resultado") or {}
        out[did] = {"text": f"{e.get('accion') or ''}: {curation.lesson(_cur, did, res.get('leccion')) or ''}",
                    "success": None if curation.is_pending(res) else bool(res.get("exito")),
                    "timestamp": e.get("timestamp")}
    rows = []
    if not NARRATIVE_OFF:  # sin autonarrativa, episodios y decisiones siguen siendo curables
        with _narrative_lock:
            rows, _ = _narrative_rows(meta=False)  # aquí solo importan id y texto
    for row_id, text, _meta, _emb in rows:
        out[curation.narrative_id(row_id)] = {"text": text, "success": None, "timestamp": row_id}
    return out


@server.tool()
def agix_memory_retire(ids: list[str], reason: str = "", restore: bool = False) -> dict:
    """Retira (o restaura) lecciones y recuerdos obsoletos o erróneos, sin borrarlos.

    ids: los "id" / "entry_id" de las demás herramientas ("e:…" episodio, "d:…" decisión, "n:…"
    autonarrativa). reason: obligatorio al retirar, p. ej. "el fallo se corrigió en 4fab2eb".
    Lo retirado deja de salir en búsquedas, revisiones y hooks, pero sigue en el historial.
    restore=True lo reactiva (también deshace una fusión).
    """
    # Detalles: lo retirado sigue en agix_memory_timeline con include_retired y cuenta para la
    # coherencia.
    if not ids:
        raise InputError("Indica al menos un id")
    _reject_narrative_ids(ids)
    known = _curable_entries()
    unknown = [i for i in ids if i not in known]
    if unknown:
        raise InputError(f"Ids desconocidos en 'ids': {unknown}. Usa los 'id' que devuelven "
                         "agix_memory_search, agix_memory_recent, agix_memory_timeline o agix_decision_review")
    if not restore and not reason.strip():
        raise InputError("Indica el motivo (reason) por el que la lección ya no vale")
    changed = []
    for i in ids:
        if restore:
            if curation.restore(_cur, i):
                changed.append(i)
        elif not curation.is_retired(_cur, i):
            curation.retire(_cur, i, reason.strip())
            changed.append(i)
    _save_cur()
    return {"action": "restored" if restore else "retired", "changed": changed,
            "unchanged": [i for i in ids if i not in changed],
            "retired_total": len(_cur["retired"])}


@server.tool()
def agix_memory_duplicates(threshold: float = 0.6, kinds: list[str] | None = None) -> dict:
    """Busca recuerdos y lecciones duplicados (solo consulta; no cambia nada).

    Compara entradas vigentes del mismo tipo y resultado por las palabras que comparten.
    threshold: similitud mínima 0..1 (más bajo = más candidatos y más dudosos).
    kinds: subconjunto de ["e", "d", "n"]; por defecto, todos. Para fusionar: agix_memory_merge.
    """
    # Detalles: similitud de Jaccard sin tildes ni palabras vacías. Solo agrupa entradas con el
    # mismo resultado: un fallo y un acierto parecidos cuentan cosas distintas.
    if not 0 < threshold <= 1:
        raise InputError("threshold debe estar entre 0 (excluido) y 1")
    kinds = kinds or list(curation.KINDS)
    entries = _curable_entries()
    groups = []
    for k in kinds:
        if k not in curation.KINDS:
            raise InputError(f"Tipo desconocido {k!r}; opciones: {list(curation.KINDS)}")
        items = [{"id": i, **v} for i, v in entries.items()
                 if curation.kind(i) == k and not curation.is_retired(_cur, i)]
        for g in curation.duplicate_groups(items, threshold):
            groups.append({"kind": curation.KINDS[k], "suggested_keep": g[-1]["id"],
                           "entries": [{"id": it["id"], "text": it["text"], "success": it["success"],
                                        "similarity": it["similarity"]} for it in g]})
    return {"threshold": threshold, "groups": groups,
            "note": "Revisa cada grupo antes de fusionar: la similitud es léxica, no de significado."}


@server.tool()
def agix_memory_merge(keep: str, merge: list[str], lesson: str | None = None) -> dict:
    """Fusiona duplicados en una sola entrada, sin borrar nada.

    keep: id de la que queda (suele ser la más reciente); merge: ids del mismo tipo que se
    fusionan en ella. Las fusionadas dejan de mostrarse y la que queda cuenta sus repeticiones.
    lesson: lección consolidada opcional para `keep` (solo decisiones; la original se conserva).
    Se deshace con agix_memory_retire(ids, restore=True).
    """
    # Detalles: la que queda guarda las repeticiones en "repeats"; para los errores repetidos las
    # fusionadas siguen contando.
    _reject_narrative_ids([keep, *merge])
    entries = _curable_entries()
    merge = [m for m in dict.fromkeys(merge) if m != keep]
    if not merge:
        raise InputError("Indica al menos un id distinto de keep en merge")
    unknown = [i for i in [keep, *merge] if i not in entries]
    if unknown:
        raise InputError(f"Ids desconocidos en 'keep'/'merge': {unknown}. Usa los 'id' que devuelven "
                         "las búsquedas o agix_memory_duplicates")
    if any(curation.kind(m) != curation.kind(keep) for m in merge):
        raise InputError("Solo se fusionan entradas del mismo tipo (e:, d: o n:)")
    retired = [i for i in [keep, *merge] if curation.is_retired(_cur, i)]
    if retired:
        raise InputError(f"Hay entradas ya retiradas o fusionadas: {retired}; restáuralas antes")
    if lesson and curation.kind(keep) != "d":
        raise InputError("Solo las decisiones tienen lección consolidable (lesson)")
    for m in merge:
        curation.retire(_cur, m, f"duplicada de {keep}", merged_into=keep)
    if lesson:
        curation.set_lesson(_cur, keep, lesson.strip(), reason=f"consolidada al fusionar {merge}")
    _save_cur()
    return {"kept": keep, "merged": merge, "repeats": curation.repeats(_cur, keep),
            "lesson": curation.lesson(_cur, keep, None)}


@server.tool()
def agix_lesson_correct(id: str, lesson: str | None, reason: str) -> dict:
    """Corrige el texto de la lección de una decisión sin perder la original.

    Para lecciones en parte erróneas o no verificadas; si toda la decisión está obsoleta, mejor
    agix_memory_retire. id: "d:<timestamp>". lesson: texto corregido (None vuelve a la original).
    reason: obligatorio. La corregida es la que muestran la revisión y los hooks.
    """
    # Detalles: el id lo devuelven la revisión y agix_metacognition_state. La original sigue en
    # metacognicion.json y cada cambio queda anotado.
    if curation.kind(id) != "d":
        raise InputError("Solo se corrigen lecciones de decisiones (d:...); un episodio "
                         "obsoleto se retira con agix_memory_retire")
    if id not in _curable_entries():
        raise InputError(f"Id desconocido en 'id': {id!r}. Usa el 'id' (d:...) de una decisión que "
                         "devuelva agix_decision_review o agix_memory_timeline")
    if not reason.strip():
        raise InputError("Indica el motivo (reason) de la corrección")
    original = next(((e.get("resultado") or {}).get("leccion") for e in _metacog.logic.registro_reflexivo
                     if curation.decision_id(e.get("timestamp")) == id), None)
    curation.set_lesson(_cur, id, lesson.strip() if lesson else None, reason=reason.strip())
    _save_cur()
    return {"id": id, "original": original, "lesson": curation.lesson(_cur, id, original),
            "corrections": _cur["corrections"].get(id, [])}


@server.tool()
def agix_outcome_update(id: str, success: bool | None, reason: str, lesson: str | None = None,
                        outcome: str | None = None) -> dict:
    """Fija o cambia el resultado (success) de un episodio (e:…) o una decisión (d:…).

    success: true, false, o null para dejarlo pendiente (⏳: no cuenta en ningún porcentaje).
    reason: obligatorio. lesson (solo decisiones) u outcome (solo episodios): texto nuevo.
    Se permite en entradas retiradas y fusionadas. Un valor igual al actual no cambia nada
    ("changed": false). Cada cambio anota su campo en curacion.json (corrections).
    """
    # Detalles: success se escribe en el propio registro (metacognicion.json o memoria.json) y la
    # marca de tiempo, que es el id, no cambia. El valor anterior de success y el texto anterior
    # del outcome quedan en corrections; la lección pasa por curation.set_lesson.
    if not reason or not reason.strip():
        raise InputError("Indica el motivo (reason) del cambio de resultado")
    reason = reason.strip()
    kind = curation.kind(id)
    if kind == "n":
        raise InputError("Las entradas de la autonarrativa (n:...) no tienen resultado: usa el 'id' "
                         "de un episodio (e:...) o de una decisión (d:...)")
    if kind == "d":
        target = next((e for e in _metacog.logic.registro_reflexivo
                       if curation.decision_id(e.get("timestamp")) == id), None)
    elif kind == "e":
        target = next((e for e in _memory.experiencias if curation.episode_id(e.timestamp) == id), None)
    else:
        target = None
    if target is None:
        raise InputError(f"Id desconocido en 'id': {id!r}. Usa el 'id' (e:... o d:...) que devuelven "
                         "agix_memory_recent, agix_memory_timeline o agix_decision_review")
    if lesson is not None and kind != "d":
        raise InputError("'lesson' es solo de decisiones (d:...); para un episodio usa 'outcome'")
    if outcome is not None and kind != "e":
        raise InputError("'outcome' es solo de episodios (e:...); para una decisión usa 'lesson'")
    if (lesson is not None and not lesson.strip()) or (outcome is not None and not outcome.strip()):
        raise InputError("'lesson' u 'outcome' no pueden estar vacíos; omítelos para no cambiarlos")

    fields: list[str] = []
    if kind == "d":
        res = target.get("resultado")
        res = res if isinstance(res, dict) else {}
        current = None if curation.is_pending(res) else bool(res.get("exito"))
    else:
        current = None if target.exito is None else bool(target.exito)
    if current != success:
        if kind == "d":
            target["resultado"] = {**res, "exito": success}
        else:
            target.exito = success
        curation.add_correction(_cur, id, "success", current, success, reason)
        fields.append("success")
    if lesson is not None:
        old_lesson = curation.lesson(_cur, id, res.get("leccion"))
        if lesson.strip() != (old_lesson or ""):
            curation.set_lesson(_cur, id, lesson.strip(), reason=reason)
            fields.append("lesson")
    if outcome is not None and outcome.strip() != target.resultado:
        curation.add_correction(_cur, id, "outcome", target.resultado, outcome.strip(), reason)
        target.resultado = outcome.strip()
        fields.append("outcome")

    if "success" in fields and kind == "d":
        _save_metacog()
    if {"success", "outcome"} & set(fields) and kind == "e":
        _save_memory()
    if fields:
        _save_cur()
    return {"id": id, "success": success, "changed": bool(fields), "fields": fields}


def _memory_evidence(memory: str | None) -> dict:
    """Respaldo de la memoria episódica para una voz: episodios cuya situación o decisión
    contienen `memory` (sin tildes ni mayúsculas), su balance de aciertos y su placer.

    El resultado no se busca: el éxito o fracaso es del episodio entero, y un resultado como
    "falló; se repitió con X" haría que X heredara un fracaso que no es suyo.
    """
    q = _norm(memory or "").strip()
    if not q:
        return {"episodes": 0, "successes": 0, "failures": 0, "outcome": 0.0, "affect": 0.0}
    # Los retirados por obsoletos no respaldan nada; los fusionados sí (son repeticiones).
    # Los pendientes (sin resultado) no respaldan ni restan: no son aciertos ni fallos.
    eps = [e for e in _memory.experiencias
           if not curation.is_obsolete(_cur, curation.episode_id(e.timestamp))
           and e.exito is not None
           and q in _norm(" ".join(str(x) for x in (e.entrada, e.decision)))]
    ok = sum(1 for e in eps if e.exito)
    placer = [float((e.emocion or {}).get("placer", 0.0)) for e in eps
              if isinstance(getattr(e, "emocion", None), dict)]
    return {"episodes": len(eps), "successes": ok, "failures": len(eps) - ok,
            "outcome": (2 * ok - len(eps)) / len(eps) if eps else 0.0,
            "affect": sum(placer) / len(placer) if placer else 0.0}


@server.tool()
def agix_resolve_internal_conflict(hypotheses: list[dict], threshold: float = 0.1) -> dict:
    """Delibera entre voces internas apoyándose en la memoria episódica.

    hypotheses: [{"text": str, "weight": 0..1, "memory": str opcional}, ...]. "memory" se busca en
    los episodios registrados: los aciertos coincidentes suman a la voz, los fallos restan y el
    tono registrado la matiza; sin coincidencias queda con su peso.
    resolved: la ganadora supera a la segunda en al menos threshold; si no, el conflicto sigue
    abierto.
    """
    # Detalles: "memory" se busca en la situación y la decisión de cada episodio, no en el
    # resultado (que puede mencionar la alternativa que sí funcionó). Puntuación de cada voz:
    # peso + 0.2·resultado + 0.1·tono, con resultado = (aciertos − fallos) / episodios coincidentes
    # ∈ [-1, 1] y tono = placer medio registrado en esos episodios ∈ [-1, 1].
    if len(hypotheses) < 2:
        raise InputError("Se necesitan al menos dos hipótesis")
    # Antes (MetaReflectionEngine): el tono PAD era el de un simulador nuevo (siempre 0) y común a
    # todas las voces; el respaldo era "la cadena aparece en el resumen narrativo" (+0.1 aunque los
    # episodios fueran fracasos) y se acumulaba en cada iteración hasta que la voz respaldada
    # ganaba aunque partiera con mucho menos peso.
    voices = []
    for i, h in enumerate(hypotheses):
        if "text" not in h:
            raise InputError(f"Falta 'text' en la hipótesis {i} (hypotheses); ejemplo: "
                             "{\"text\": \"opción A\", \"weight\": 0.6}")
        if h.get("memory") is not None and not isinstance(h["memory"], str):
            raise InputError(f"'memory' de la hipótesis {i} (hypotheses) debe ser texto; "
                             f"recibido {h['memory']!r}")
        ev = _memory_evidence(h.get("memory"))
        weight = _as_float(h.get("weight", 0.5), f"'weight' de la hipótesis {i} (hypotheses)")
        voices.append({"text": h["text"], "weight": weight, "evidence": ev,
                       "score": round(weight + 0.2 * ev["outcome"] + 0.1 * ev["affect"], 4)})
    ranked = sorted(voices, key=lambda v: v["score"], reverse=True)
    margin = round(ranked[0]["score"] - ranked[1]["score"], 4)
    return _plain({
        "winner": ranked[0]["text"],
        "scores": {v["text"]: v["score"] for v in voices},
        "evidence": {v["text"]: v["evidence"] for v in voices},
        "memory_backed": [v["text"] for v in voices if v["evidence"]["episodes"]],
        "margin": margin,
        "resolved": margin >= threshold,
    })


@server.tool()
def agix_goal_register(description: str, impact: dict[str, float], priority: int = 5) -> dict:
    """Registra una meta en el GoalEngine; se rechaza si su puntuación ética (EcoEthics) < 0.6.

    impact: {"pro_vida", "no_dano", "respeto"} en 0..1. priority: 1 (máxima) .. 10.
    """
    try:
        with _quiet():
            g = _goals.agregar_meta(description, prioridad=priority, impacto=impact)
        if getattr(g, "timestamp_creacion", None) is not None:  # GoalEngine usa la hora local
            g.timestamp_creacion = _to_utc(g.timestamp_creacion, naive_is_local=True)
        accepted, goal, reason = True, _plain(getattr(g, "__dict__", g)), None
    except ValueError as exc:
        accepted, goal, reason = False, None, str(exc)
    with _quiet():
        summary = _goals.resumen_metas()
    return {"accepted": accepted, "goal": goal, "reason": reason, "goals": _plain(summary)}


# --------------------------------------------------------------------------- emoción y qualia


@server.tool()
def agix_emotion_update(
    events: dict[str, float],
    weights: dict[str, list[float]],
    feelings: dict[str, float] | None = None,
) -> dict:
    """Calcula un estado emocional PAD (placer, activación, dominancia) con EmotionSimulator.

    events: intensidad de cada estímulo, p. ej. {"amenaza": 1, "logro": 0.5}.
    weights: efecto PAD de cada estímulo, p. ej. {"amenaza": [-0.4, 0.6, -0.3], "logro": [0.5, 0.3, 0.4]}.
    feelings: emociones previas con intensidad, p. ej. {"miedo": 0.7}.
    """
    for k, v in weights.items():
        if len(v) > 3:
            raise InputError(f"weights[{k!r}] debe tener como máximo 3 valores "
                             f"[placer, activación, dominancia]; recibidos {len(v)}")
    pesos = {k: PADState(*map(float, v)) for k, v in weights.items()}
    sim = EmotionSimulator(pesos=pesos)
    qualia = EmotionalState()
    with _quiet():
        for k, v in (feelings or {}).items():
            qualia.sentir(k, float(v))
        sim.actualizar(events, {}, qualia)
        st = sim.estado()
    return {"pad": {"placer": round(st.placer, 4), "activacion": round(st.activacion, 4),
                    "dominancia": round(st.dominancia, 4)},
            "tone": qualia.tono_general() if feelings else None}


def _mode(sp: QualiaSpirit) -> str:
    return "euforia" if sp.modo_euforia else "desconexion" if sp.modo_desconexion else "normal"


def _associations(sp: QualiaSpirit, top: int = 5) -> list[dict]:
    """Co-activaciones aprendidas por la plasticidad (pesos fuera de la diagonal)."""
    p = sp.plasticidad
    if p is None or p.model is None:
        return []
    w, order, pairs = p.model.weights, p.emotion_order, []
    for i, a in enumerate(order):
        for j, b in enumerate(order):
            if i != j and w[i, j] > 1e-6:
                pairs.append({"from": b, "to": a, "weight": round(float(w[i, j]), 4)})
    return sorted(pairs, key=lambda x: x["weight"], reverse=True)[:top]


@server.tool()
def agix_qualia_experience(event: str, charge: float, emotion: str) -> dict:
    """El espíritu Qualia persistente vive una experiencia, reflexiona y predice su siguiente estado.

    charge: intensidad 0..1; emotion: alegría, tristeza, miedo, enojo, sorpresa, curiosidad u otra.
    Aplica atenuación de emociones previas, plasticidad hebbiana y entrena online la RNN emocional.
    El estado se guarda en disco y sobrevive a reinicios.
    """
    origin = _current_origin()
    with storage.lock(QUALIA_DIR):  # leer, vivir la experiencia y guardar sin que otra sesión se cuele
        _sync_qualia()
        provenance = _qualia_provenance()  # antes de vivirla: migra lo antiguo con su texto antiguo
        try:
            _apply_rest(_spirit)  # una vez, justo antes de vivir
            with _quiet():
                _spirit.experimentar(event, float(charge), emotion)
                reflection = _spirit.reflexionar()
                prediction = _spirit.predecir_futuro()
        except Exception:
            _seen.pop(QUALIA_STATE_PATH, None)  # a medias en memoria: se relee del disco
            raise
        saved = _save_spirit()
        _write_provenance(provenance + [origin])  # en el mismo bloqueo que el diario
        if saved:
            _write_rest_mark()
    balance, arousal = affect_balance(_spirit.estado_emocional.emociones)
    return _plain({"reflection": reflection, "emotions": _spirit.estado_emocional.emociones,
                   "tone": _spirit.estado_emocional.tono_general(), "mode": _mode(_spirit),
                   "balance": balance, "arousal": arousal, "predicted_next": prediction})


@server.tool()
def agix_qualia_state(diary_entries: int = 20) -> dict:
    """Estado del espíritu Qualia: emociones, tono, modo, predicción, asociaciones, diario,
    introspección, configuración y metaevaluación.

    diary: últimas diary_entries (0 = ninguna); solo las de este proyecto llevan texto (las de otros,
    event null). diary_this_project cuenta las propias. introspection y meta salen de la
    metacognición (como agix_metacognition_state); la ética, aparte: agix_ethics_judge.
    """
    # Detalles: el diario es de todo el PC; la procedencia (qualia_procedencia.json) decide qué
    # entradas son de esta memoria. Se lee junto al diario, con el bloqueo de la Qualia.
    with _rested():
        diary, provenance = list(_spirit.diario()), _qualia_provenance()
        with _quiet():
            prediction = _spirit.predecir_futuro()
        emotions = dict(_spirit.estado_emocional.emociones)
        tone = _spirit.estado_emocional.tono_general()
    rows, own_total = _diary_view(diary, provenance, diary_entries)
    with _quiet():
        coherence = _self_assess()
    # QualiaSpirit.metaevaluar() creaba cada vez un evaluador vacío, se inventaba una decisión
    # "estado" con éxito (coherencia siempre 1.0) y evaluaba la ética sobre un impacto vacío
    # (ethics 0.0, prob_exito 0.0 y aun así "cooperar"); el SelfModel del espíritu nadie lo
    # alimenta (modules {}, self_organization 0.0). Se usan los datos reales de la metacognición.
    intro = {"identity": dict(_spirit.self_model.identity),
             "modules": _modules_view(),
             "traits": list(_metacog.self_model.traits)}
    meta = {"coherence": coherence, "decisions": len(_metacog.logic.registro_reflexivo),
            "proto_agency": _metacog.proto_agency,
            "affective_tone": tone}
    balance, arousal = affect_balance(emotions)
    return _plain({"name": _spirit.nombre, "emotions": emotions,
                   "tone": tone, "mode": _mode(_spirit),
                   "balance": balance, "arousal": arousal,
                   "predicted_next": prediction, "learned_associations": _associations(_spirit),
                   "diary": rows, "diary_total": len(diary), "diary_this_project": own_total,
                   "introspection": intro, "config": _load_qualia_config(), "meta": meta})


@server.tool()
def agix_qualia_configure(
    decay: float | None = None,
    plasticity: bool | None = None,
    name: str | None = None,
    optimism: float | None = None,
    introversion: float | None = None,
    energy: float | None = None,
    reset: bool = False,
    modes: str | None = None,
) -> dict:
    """Configura el espíritu Qualia, que es global: los cambios afectan a todos los proyectos.

    decay en (0..1] (1 = sin atenuación), plasticity (hebbiana) y modes ("balance" | "suma") se
    aplican al momento. name, optimism, introversion y energy (0..1) solo se aplican al renacer el
    espíritu: requieren reset=True, que borra emociones, diario y modelos aprendidos.
    """
    # Detalles: modes decide el criterio de euforia/desconexión: "balance" compara emociones
    # positivas y negativas con histéresis (experimental); "suma" es el criterio original de AGIX.
    with storage.lock(QUALIA_DIR):
        _sync_qualia()
        return _qualia_configure(decay, plasticity, name, optimism, introversion, energy, reset, modes)


def _qualia_configure(decay, plasticity, name, optimism, introversion, energy, reset, modes) -> dict:
    global _spirit
    cfg = _load_qualia_config()
    if decay is not None:
        if not 0.0 < decay <= 1.0:
            raise InputError("decay debe estar en (0, 1]")
        cfg["atenuacion"] = float(decay)
    if plasticity is not None:
        cfg["plasticidad"] = bool(plasticity)
    if modes is not None:
        if modes not in ("balance", "suma"):
            raise InputError('modes debe ser "balance" o "suma"')
        cfg["modos"] = modes
    identity = {"nombre": name, "optimismo": optimism, "introversion": introversion, "energia": energy}
    identity = {k: v for k, v in identity.items() if v is not None}
    for k, v in identity.items():
        if k != "nombre" and not 0.0 <= v <= 1.0:
            raise InputError(f"{k} debe estar en [0, 1]")
    if identity and not reset:
        raise InputError("Cambiar nombre o personalidad requiere reset=True (crea un espíritu nuevo)")
    cfg.update(identity)
    storage.write_json(QUALIA_CONFIG, cfg)

    if reset:
        for f in (QUALIA_STATE_PATH, QUALIA_MODELS, QUALIA_REPOSO):
            f.unlink(missing_ok=True)
        _spirit = _new_spirit(cfg)
        _meta.spirit = _spirit
        _write_provenance([])  # el diario nace vacío: su procedencia también
    else:
        _spirit.atenuacion = cfg["atenuacion"]
        # Mismo estado, distinto criterio de modos: basta con cambiar la clase
        _spirit.__class__ = BalancedQualiaSpirit if cfg.get("modos", "balance") == "balance" else QualiaSpirit
        if cfg["plasticidad"] and _spirit.plasticidad is None:
            _spirit.plasticidad = MixedEmotionalPlasticity()
        elif not cfg["plasticidad"]:
            _spirit.plasticidad = None
    _save_spirit()  # sin descansar: el reposo solo se guarda con la siguiente experiencia
    with _rested() as sp:
        return _plain({"config": cfg, "reset": reset, "emotions": sp.estado_emocional.emociones,
                       "tone": sp.estado_emocional.tono_general(), "mode": _mode(sp)})


@server.tool()
def agix_cognitive_cycle(inputs: dict[str, float], reset: bool = False) -> dict:
    """Ejecuta un ciclo cognitivo de AGIX (SyntheticLoop): percepción, atención, emoción PAD, juicio
    ético, control (o aborto) y metarreflexión.

    inputs: señales 0..1; pro_vida, no_dano, respeto, risk e impact afectan a la ética y la emoción,
        otras claves van como contexto. Si la ética da < 0.6, la acción se aborta.
    reset: reinicia el bucle. El estado PAD se acumula entre ciclos de la sesión; coherence es la
    proporción de acciones que superaron el juicio ético.
    """
    # Detalles: el estado PAD es una media móvil entre ciclos de la misma sesión: 50 % el ánimo
    # anterior y 50 % el impulso de las entradas (el primer ciclo toma el impulso entero). reset
    # reinicia también el modelo propio y la memoria narrativa del bucle. No hay entorno que dé
    # recompensa, así que no se devuelve puntuación de la acción.
    global _loop
    if reset or _loop is None:
        _loop = SyntheticLoop(SensorMap())
    sensors = _loop.perception.sensores
    for name in list(sensors):
        if name not in inputs:  # que no persistan señales de ciclos anteriores
            sensors[name].ultima_entrada = None
    for name, value in inputs.items():
        if name not in sensors:
            _loop.perception.registrar_sensor(Sensor(name, "interno"))
        _loop.perception.enviar_entrada(name, float(value))
    with _quiet():
        out = _loop.cycle()
    pad = out["emocion"]
    # score/performance del controlador son 0.0 fijos (corre sin entorno y con recompensa 0.0) y
    # self_organization_score solo cuenta objetos no vacíos (casi siempre 1.0): no se exponen.
    action = {k: v for k, v in out["accion"].items() if k not in ("score", "performance")}
    return _plain({
        "inputs": out["entradas"],
        "pad": {"placer": pad.placer, "activacion": pad.activacion, "dominancia": pad.dominancia},
        "ethics": out["etica"],
        "action": action,
        "aborted": bool(out["accion"].get("aborted")),
        "reflection": out["reflexion"],
        "coherence": out.get("coherencia"),
    })


@server.tool()
def agix_aesthetic_decide(options: list[dict]) -> dict:
    """Elige entre opciones por armonía estética (AestheticEngine de AGIX).

    options: [{"nombre": "A", "simetría": 0..1, "coherencia": 0..1, "emotividad": 0..1}, ...]
    (se acepta "simetria"). Devuelve la elegida con su explicación, la puntuación y categoría de
    cada opción y el afecto de la decisión.
    """
    # Detalles: QualiaSpiritCore + AestheticEngine. Pesos: simetría 0.7, coherencia 0.8,
    # emotividad 0.9. El afecto es el de esta decisión, sin arrastrar las anteriores: intensidad =
    # puntuación de la elegida; emoción = gozo, serenidad o tristeza según su categoría.
    if not options:
        raise InputError("Se necesita al menos una opción")
    norm = []
    for o in options:
        o = dict(o)
        if "simetria" in o and "simetría" not in o:
            o["simetría"] = o.pop("simetria")
        for key in ("simetría", "coherencia", "emotividad"):
            if key in o:
                _as_float(o[key], f"'{key}' de la opción {len(norm)} (options)")
        norm.append(o)
    motor = AestheticEngine()
    scored = [{"nombre": o.get("nombre", f"opción {i + 1}"), "score": motor.evaluar(o),
               "category": motor.clasificar(motor.evaluar(o))} for i, o in enumerate(norm)]
    best = max(s["score"] for s in scored)
    # Antes: un núcleo global con intensidad_amor fija (1.0), así que el afecto decía siempre
    # "Con amor (intensidad 1.00)" con puntuaciones de 0.69, y su estado emocional acumulaba todas
    # las decisiones del proceso (y se perdía al reiniciar). Ahora, un núcleo por decisión con la
    # intensidad igual a la puntuación de la elegida.
    core = QualiaSpiritCore(intensidad_amor=best)
    with _quiet():
        chosen = core.decidir(norm)
        explanation = core.explicar_decision()
    emotions = core.estado_emocional.emociones
    tone = core.estado_emocional.tono_general()
    return _plain({"chosen": chosen.get("nombre", chosen), "explanation": explanation,
                   "affect": chosen.get("afecto"), "options": scored,
                   "core_emotion": tone, "core_emotion_intensity": emotions.get(tone)})


@server.tool()
def agix_dream_record(content: str, emotion: str, intensity: float) -> dict:
    """Guarda un sueño, visión o recuerdo simbólico en el DreamBank persistente (suenos.json)."""
    _dreams.registrar_sueno(content, emotion, float(intensity))
    _dreams.suenos[-1]["timestamp"] = _utc_now_iso()  # DreamBank usa la hora local sin zona
    _save_dreams()
    return {"stored": _dreams.suenos[-1], "total": len(_dreams.suenos)}


@server.tool()
def agix_dreams_recent(n: int = 5) -> dict:
    """Últimos n sueños del DreamBank, en forma poética y en bruto."""
    return {"poetic": _dreams.resumen_reciente(n), "raw": _dreams.suenos[-n:],
            "total": len(_dreams.suenos)}


# --------------------------------------------------------------------------- identidad
# SyntheticIdentity persistente (identidad.json) + rasgos en el SelfModel de la metacognición.
# agix_identity_portrait la combina con Qualia, la autonarrativa y la metacognición.
IDENTITY_FILE = DATA_DIR / "identidad.json"


def _load_identity() -> SyntheticIdentity:
    data = storage.read_json(IDENTITY_FILE, {})
    if not isinstance(data, dict):
        data = {}
    ident = SyntheticIdentity(data.get("nombre", _load_qualia_config()["nombre"]),
                              data.get("origen", "AGIX MCP"), dict(data.get("atributos", {})))
    ident.historia = list(data.get("historia", []))
    _metacog.self_model.traits = []
    for trait in data.get("rasgos", []):
        _metacog.self_model.add_trait(trait)
    _metacog.self_model.identity["name"] = ident.nombre
    return ident


def _save_identity() -> None:
    data = {"nombre": _identity.nombre, "origen": _identity.origen, "atributos": _identity.atributos,
            "historia": _identity.historia, "rasgos": _metacog.self_model.traits}
    storage.write_json(IDENTITY_FILE, data)
    _seen[IDENTITY_FILE] = storage.mtime(IDENTITY_FILE)


_identity = _load_identity()
_seen[IDENTITY_FILE] = storage.mtime(IDENTITY_FILE)
_seen[DATA_DIR / curation.FILE] = storage.mtime(DATA_DIR / curation.FILE)


def _run_deferred_startup() -> None:
    """Tareas de arranque que no se pudieron hacer porque otra sesión tenía el bloqueo (ver el
    arranque de server.py). Se llama con el bloqueo de DATA_DIR tomado, antes de _sync. Si el
    bloqueo de la Qualia sigue ocupado lanza StorageBusy (error transitorio) y se reintenta en la
    llamada siguiente."""
    if "datos" in _DEFERRED_STARTUP:
        _startup_data()
        _finish_narrative_startup()
        _DEFERRED_STARTUP.remove("datos")
        log.warning("Arranque aplazado: comprobación de autonarrativa.db y copia diaria hechas.")
    if "qualia" in _DEFERRED_STARTUP:
        _seed_qualia()
        _DEFERRED_STARTUP.remove("qualia")
        log.warning("Arranque aplazado: Qualia global preparada.")


def _sync() -> None:
    """Recarga lo que otras sesiones hayan escrito desde la última vez (se llama con el bloqueo
    tomado, antes de cada herramienta). Como toda escritura ocurre con el bloqueo y justo después
    de un _sync, el disco tiene siempre lo de esta sesión más lo de las demás: basta recargar.

    La autonarrativa no se recarga: es SQLite, que ya admite varias sesiones (su modelo de sí
    mismo se reconstruye al arrancar). La Qualia sí, aparte: es global para todo el PC y la
    comparten todos los proyectos (_sync_qualia, con el bloqueo de su propia carpeta).
    """
    global _identity, _cur
    _sync_qualia()
    reloads = {
        MEMORY_PATH: _load_memory,
        METACOG_FILE: _load_metacog,
        ONTOLOGY_FILE: _load_ontology,
        DREAMS_PATH: _load_dreams,
        DATA_DIR / curation.FILE: lambda: None,
        IDENTITY_FILE: lambda: None,
    }
    for path, reload in reloads.items():
        current = storage.mtime(path)
        if current == _seen.get(path):
            continue
        if path == IDENTITY_FILE:
            _identity = _load_identity()
        elif path == DATA_DIR / curation.FILE:
            data = storage.read_json(path)
            _cur = curation.load(DATA_DIR) if data is not None else curation.empty()
        else:
            reload()
        _seen[path] = storage.mtime(path)


@server.tool()
def agix_identity_define(
    name: str | None = None,
    origin: str | None = None,
    attributes: dict[str, str] | None = None,
    remove_attributes: list[str] | None = None,
    add_traits: list[str] | None = None,
    remove_traits: list[str] | None = None,
) -> dict:
    """Define o ajusta la identidad sintética persistente (SyntheticIdentity de AGIX).

    name / origin: nombre y origen ("nací en ..."). attributes: rasgos simbólicos clave: valor
    (p. ej. {"rol": "asistente de ingeniería", "estilo": "riguroso"}). add_traits / remove_traits:
    rasgos breves del SelfModel (p. ej. "curioso", "prudente").
    El nombre de la identidad no renombra al espíritu Qualia (eso requiere agix_qualia_configure).
    """
    if name:
        _identity.nombre = name
        _metacog.self_model.identity["name"] = name
    if origin:
        _identity.origen = origin
    for k, v in (attributes or {}).items():
        _identity.actualizar_atributo(k, v)
    for k in remove_attributes or []:
        _identity.atributos.pop(k, None)
    for t in add_traits or []:
        _metacog.self_model.add_trait(t)
    for t in remove_traits or []:
        if t in _metacog.self_model.traits:
            _metacog.self_model.traits.remove(t)
    _save_identity()
    return {"name": _identity.nombre, "origin": _identity.origen, "attributes": _identity.atributos,
            "traits": _metacog.self_model.traits, "narrative": _identity.generar_narrativa()}


@server.tool()
def agix_identity_event(
    event: str,
    to_narrative: bool = False,
    values: list[str] | None = None,
    goals: list[str] | None = None,
    affects: list[str] | None = None,
) -> dict:
    """Añade un hito a la historia de la identidad (eventos que definen quién es).

    to_narrative: además lo guarda en la autonarrativa con sus valores/metas/afectos, para que
    influya en el modelo de sí mismo y en agix_narrative_evaluate_action.
    """
    if to_narrative:
        _require_narrative()  # antes de registrar nada: el hito no debe guardarse a medias
    _identity.agregar_evento(event)
    _save_identity()
    out: dict[str, Any] = {"event": event, "history_length": len(_identity.historia)}
    if to_narrative:
        out["narrative_id"] = agix_narrative_store(event, values=values, goals=goals, affects=affects)["id"]
    return out


@server.tool()
def agix_identity_portrait(recent_events: int = 5) -> dict:
    """Autorretrato unificado: quién soy según todos los módulos de AGIX.

    Combina la identidad (narrativa, rasgos, historia reciente), el estado afectivo de Qualia
    (tono, modo, personalidad), la autonarrativa (valores, metas y afectos dominantes) y la
    metacognición (coherencia, metas en las que acierto o fallo), y termina
    con la pregunta de autoevaluación de AGIX y una síntesis en texto.
    """
    with _quiet():
        coherence = _self_assess()
        self_query = _metacog.self_model.generate_self_query()
    narrative_self = _narrative_self_summary(top=3)
    rows = [r for r in _decision_rows(_metacog.logic.registro_reflexivo) if r["success"] is not None]
    by_goal = _group_rate(rows, "goal")
    strong = sorted(g for g, s in by_goal.items() if s["success_rate"] >= 0.75)
    weak = sorted(g for g, s in by_goal.items() if s["success_rate"] < 0.5)
    cfg = _load_qualia_config()
    with _rested() as sp:
        tone = sp.estado_emocional.tono_general()
        emotions = dict(sp.estado_emocional.emociones)
    history = _identity.historia[-recent_events:]

    base = _identity.generar_narrativa().rstrip()
    parts = [base if base.endswith(".") else base + "."]
    if _metacog.self_model.traits:
        parts.append("Me describo como " + ", ".join(_metacog.self_model.traits) + ".")
    if narrative_self["values"]:
        parts.append("Lo que más valoro: " + ", ".join(v["name"] for v in narrative_self["values"]) + ".")
    if narrative_self["goals"]:
        parts.append("Persigo: " + ", ".join(g["name"] for g in narrative_self["goals"]) + ".")
    parts.append(f"Ahora mismo mi tono es {tone} y estoy en modo {_mode(_spirit)}.")
    if coherence is not None:
        parts.append(f"He acertado en el {coherence:.0%} de mis {len(rows)} decisiones registradas.")
    if strong:
        parts.append("Se me da bien: " + ", ".join(strong) + ".")
    if weak:
        parts.append("Debo mejorar en: " + ", ".join(weak) + ".")
    if history:
        parts.append("Mis últimos hitos: " + " → ".join(history) + ".")

    return _plain({
        "identity": {"name": _identity.nombre, "origin": _identity.origen,
                     "attributes": _identity.atributos, "traits": _metacog.self_model.traits,
                     "recent_history": history, "history_length": len(_identity.historia)},
        "affect": {"spirit": _spirit.nombre, "tone": tone, "mode": _mode(_spirit),
                   "emotions": emotions,
                   "personality": {k: cfg[k] for k in ("optimismo", "introversion", "energia")}},
        "narrative_self": narrative_self,
        "metacognition": {"coherence": coherence, "decisions": len(rows), "strong_goals": strong,
                          "weak_goals": weak,
                          "proto_agency": _metacog.proto_agency},
        "self_query": self_query,
        "synthesis": " ".join(parts),
    })


# --------------------------------------------------------------------------- métricas y simulación


FAGI_WEIGHT_KEYS = ("task", "adaptability", "transfer")


def _fagi_weights(weights: dict[str, float]) -> dict[str, float]:
    """Valida y normaliza los pesos de fAGI; InputError accionable si no son utilizables."""
    example = '{"task": 0.5, "adaptability": 0.3, "transfer": 0.2}'
    if not isinstance(weights, dict):
        raise InputError(f"weights debe ser un objeto con las claves {', '.join(FAGI_WEIGHT_KEYS)}, "
                         f"p. ej. {example}; recibido {weights!r}")
    missing = [k for k in FAGI_WEIGHT_KEYS if k not in weights]
    extra = [k for k in weights if k not in FAGI_WEIGHT_KEYS]
    if missing or extra:
        problems = []
        if missing:
            problems.append("faltan " + ", ".join(missing))
        if extra:
            problems.append("sobran " + ", ".join(repr(k) for k in extra))
        raise InputError(f"weights debe tener exactamente las claves {', '.join(FAGI_WEIGHT_KEYS)} "
                         f"({'; '.join(problems)}), p. ej. {example}")
    clean: dict[str, float] = {}
    for k in FAGI_WEIGHT_KEYS:
        v = weights[k]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0:
            raise InputError(f"weights['{k}'] debe ser un número no negativo; recibido {v!r}")
        clean[k] = float(v)
    total = sum(clean.values())
    if total <= 0:
        raise InputError("weights no puede sumar cero: al menos un peso debe ser mayor que 0, "
                         f"p. ej. {example}")
    return {k: v / total for k, v in clean.items()}


@server.tool()
def agix_fagi_index(
    task_scores: list[float],
    adaptability_scores: list[float],
    transfer_scores: list[float],
    weights: dict[str, float] | None = None,
) -> dict:
    """Índice de generalidad fAGI de AGIX a partir de puntuaciones 0..1.

    weights: opcional, {"task": x, "adaptability": y, "transfer": z} con las tres claves, números
    no negativos y suma > 0; se normalizan para que sumen 1 (el índice queda en 0..1). Sin
    weights se usan los pesos por defecto de AGIX (0.33, 0.33, 0.34).
    """
    if weights is not None:
        weights = _fagi_weights(weights)
    with _quiet():
        v = compute_fagi_index(task_scores, adaptability_scores, transfer_scores, weights)
    return {"fagi_index": round(float(v), 4)}


@server.tool()
def agix_harmony(goals_vs_actions: float, emotions_vs_actions: float, identity_vs_actions: float) -> dict:
    """Armonía interna (0..1) entre metas, emociones, identidad y acciones, con diagnóstico."""
    data = {"metas_vs_acciones": goals_vs_actions, "emociones_vs_acciones": emotions_vs_actions,
            "identidad_vs_acciones": identity_vs_actions}
    h = HarmonyEvaluator()
    with _quiet():
        score = h.evaluar(data)
        diag = h.diagnostico(data)
    return _plain({"score": score, "diagnosis": diag})


# Límites de agix_simulate_agent: sin tope una llamada podía bloquear el servidor durante
# minutos. El coste crece con los pasos y, más deprisa, con los episodios cuando hay muchas
# observaciones (10000 episodios con 1000 observaciones tardaban 155 s). Peor caso permitido
# (100 observaciones, 20 acciones, 1000 episodios × 100 pasos): unos 2 s.
SIM_MAX_OBSERVATIONS = 100
SIM_MAX_ACTIONS = 20
SIM_MAX_EPISODES = 1000
SIM_MAX_STEPS = 10_000
SIM_MAX_TOTAL_STEPS = 100_000


@server.tool()
def agix_simulate_agent(observations: int = 10, actions: int = 4, episodes: int = 3,
                        max_steps: int = 5, seed: int | None = None) -> dict:
    """Simula un GeneticAgent de AGIX en ToyEnvironment con AutoAgent y devuelve sus métricas.

    Límites (para que no se cuelgue): observations ≤ 100, actions ≤ 20, episodes ≤ 1000,
    max_steps ≤ 10000 y episodes × max_steps ≤ 100000 (unos 2 s como mucho).
    """
    import random

    for name, value, top in (("observations", observations, SIM_MAX_OBSERVATIONS),
                             ("actions", actions, SIM_MAX_ACTIONS),
                             ("episodes", episodes, SIM_MAX_EPISODES),
                             ("max_steps", max_steps, SIM_MAX_STEPS)):
        if not 1 <= value <= top:
            raise InputError(f"{name} debe estar entre 1 y {top} (recibido {value})")
    if seed is not None and not 0 <= seed < 2 ** 32:
        raise InputError(f"seed debe estar entre 0 y {2 ** 32 - 1} (recibido {seed})")
    if episodes * max_steps > SIM_MAX_TOTAL_STEPS:
        raise InputError(f"episodes × max_steps = {episodes * max_steps}; máximo {SIM_MAX_TOTAL_STEPS}")

    from agix.agents.genetic import GeneticAgent
    from agix.autoagent import AutoAgent
    from agix.environments.toy_env import ToyEnvironment
    from agix.evaluation import evaluar

    if seed is not None:
        random.seed(seed)
        np.random.seed(seed)
    with _quiet():
        agent = AutoAgent(GeneticAgent(actions), ToyEnvironment(observations), evaluator=evaluar)
        metrics = agent.run(episodes=episodes, max_steps=max_steps)
    return _plain({"metrics": metrics, "episodes": episodes, "max_steps": max_steps})


def main() -> None:
    server.run("stdio")


if __name__ == "__main__":
    main()
