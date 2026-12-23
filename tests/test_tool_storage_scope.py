"""Qué herramientas necesitan el bloqueo de la memoria y la prueba de que las que no lo toman no
tocan el almacenamiento (server.TOOL_STORAGE).

Tres pruebas independientes de la clasificación:
  1. Estática: el código alcanzable desde cada herramienta (cierre transitorio por las funciones de
     server.py que llama) no menciona storage, el estado compartido ni las rutas de datos. Cubre
     TODAS las ramas, no solo las que recorre una llamada.
  2. Dinámica: cada herramienta se ejecuta con datos reales por el despachador y, mientras tanto,
     storage lanza PureToolStorageAccess si alguien lo llama.
  3. Alcance del bloqueo: se mide si el bloqueo está tomado mientras corre el cuerpo de la herramienta.
Cualquier herramienta nueva obliga a clasificarla aquí; sin clasificar se queda dentro del bloqueo.
"""
import ast
import re
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

NONE = {  # no leen ni escriben el almacenamiento: se ejecutan sin el bloqueo
    "agix_aesthetic_decide", "agix_cognitive_cycle", "agix_emotion_update", "agix_ethics_judge",
    "agix_fagi_index", "agix_fuzzy_infer", "agix_goal_register", "agix_harmony",
    "agix_intention_evaluate", "agix_logic_infer", "agix_nash_equilibria", "agix_simulate_agent",
    "agix_verify_expression",
}
READ = {  # solo leen estado en memoria que _sync acaba de refrescar: el bloqueo solo dura el _sync
    "agix_dreams_recent", "agix_memory_narrative", "agix_memory_recent", "agix_memory_search",
    "agix_memory_timeline", "agix_metacognition_state", "agix_ontology_query",
    "agix_resolve_internal_conflict",
}
LOCKED = {  # escriben, o leen disco/SQLite, o hacen leer-modificar-escribir: todo dentro del bloqueo
    "agix_decision_record", "agix_decision_review", "agix_dream_record", "agix_identity_define",
    "agix_identity_event", "agix_identity_portrait", "agix_lesson_correct", "agix_memory_duplicates",
    "agix_memory_merge", "agix_memory_record", "agix_memory_retire", "agix_memory_scope",
    "agix_meta_evaluate", "agix_narrative_evaluate_action", "agix_narrative_query",
    "agix_narrative_self", "agix_narrative_store", "agix_ontology_add", "agix_outcome_update",
    "agix_qualia_configure", "agix_qualia_experience", "agix_qualia_state",
}


# ------------------------------------------------------------------ análisis estático de server.py

TREE = ast.parse((ROOT / "server.py").read_text(encoding="utf-8"))
DEFS = {n.name: n for n in TREE.body if isinstance(n, (ast.FunctionDef, ast.ClassDef))}
TOOLS = sorted(n for n, node in DEFS.items()
               if n.startswith("agix_") and isinstance(node, ast.FunctionDef)
               and any("tool" in ast.unparse(d) for d in node.decorator_list))


def alcanzable(tool: str) -> tuple[set[str], set[str]]:
    """(nombres usados, atributos de `curation` usados) por la herramienta y todo lo que llama de server.py."""
    vistos, nombres, attrs, pendientes = set(), set(), set(), [tool]
    while pendientes:
        f = pendientes.pop()
        if f in vistos:
            continue
        vistos.add(f)
        node = DEFS.get(f)
        if node is None:
            continue
        for m in ast.walk(node):
            if isinstance(m, ast.Name):
                nombres.add(m.id)
                if m.id in DEFS:
                    pendientes.append(m.id)
            elif isinstance(m, ast.Attribute) and isinstance(m.value, ast.Name) and m.value.id == "curation":
                attrs.add(m.attr)
    return nombres, attrs


ESTADO = {"_narrative", "_memory", "_cur", "_ontology", "_spirit", "_meta", "_dreams", "_identity",
          "_metacog", "_seen"}
RUTAS = {"DATA_DIR", "QUALIA_DIR", "QUALIA_CONFIG", "QUALIA_STATE_PATH", "QUALIA_MODELS", "QUALIA_REPOSO", "MEMORY_PATH",
         "ONTOLOGY_FILE", "DREAMS_PATH", "IDENTITY_FILE", "METACOG_FILE", "NARRATIVE_DB", "NARRATIVE_OFF"}
DISCO = {"storage", "os", "shutil", "open", "Path", "_sqlite3", "tempfile", "_narrative_lock"}
CICLO = {"_sync", "_sync_qualia", "_run_deferred_startup", "_startup_data", "_seed_qualia",
         "_init_narrative", "_finish_narrative_startup"}
PERSISTENCIA = re.compile(r"^_(save|load|persist|store|write)")
# funciones de curation.py que solo operan sobre el diccionario en memoria (load y save son las únicas con disco)
CURATION_EN_MEMORIA = {"empty", "episode_id", "decision_id", "narrative_id", "kind", "is_retired", "is_obsolete",
                       "repeats", "lesson", "tokens", "similarity", "duplicate_groups",
                       "is_pending", "rate"}  # las dos últimas, del resultado pendiente: funciones puras


def test_cada_herramienta_esta_clasificada_exactamente_una_vez():
    assert len(TOOLS) == 43
    assert not (NONE & READ or NONE & LOCKED or READ & LOCKED)
    assert set(TOOLS) == NONE | READ | LOCKED, (
        f"herramientas sin clasificar: {sorted(set(TOOLS) - (NONE | READ | LOCKED))}; "
        f"inexistentes: {sorted((NONE | READ | LOCKED) - set(TOOLS))}")


def test_la_tabla_del_servidor_coincide_con_la_clasificacion(server):
    esperado = {**dict.fromkeys(NONE, "none"), **dict.fromkeys(READ, "read")}
    assert server.TOOL_STORAGE == esperado  # lo que no está en la tabla es "locked"


@pytest.mark.parametrize("tool", sorted(NONE))
def test_estatico_las_herramientas_sin_almacenamiento_no_alcanzan_nada_del_almacenamiento(tool):
    nombres, attrs = alcanzable(tool)
    prohibidos = (nombres & (ESTADO | RUTAS | DISCO | CICLO | {"curation"})) | {n for n in nombres if PERSISTENCIA.match(n)}
    assert not prohibidos, f"{tool} alcanza {sorted(prohibidos)}: debe salir de NONE"
    assert not attrs


@pytest.mark.parametrize("tool", sorted(READ))
def test_estatico_las_de_solo_lectura_no_alcanzan_disco_ni_sqlite(tool):
    nombres, attrs = alcanzable(tool)
    prohibidos = (nombres & (RUTAS | DISCO | CICLO | {"_narrative"})) | {n for n in nombres if PERSISTENCIA.match(n)}
    assert not prohibidos, f"{tool} alcanza {sorted(prohibidos)}: debe salir de READ"
    assert attrs <= CURATION_EN_MEMORIA, f"{tool} usa curation.{sorted(attrs - CURATION_EN_MEMORIA)}"


def test_el_analisis_estatico_detecta_lo_que_prometen_las_que_si_tocan_el_almacenamiento():
    """Control del propio análisis: los escritores conocidos sí alcanzan storage y su _save."""
    nombres, _ = alcanzable("agix_memory_record")
    assert "storage" in nombres and "_save_memory" in nombres
    nombres, _ = alcanzable("agix_memory_scope")  # lista backups/ y lee storage.problems
    assert {"storage", "DATA_DIR"} <= nombres
    nombres, _ = alcanzable("agix_narrative_query")  # SQLite
    assert "_narrative" in nombres


# ------------------------------------------------------------------ salvaguarda de storage

def test_forbid_storage_cubre_toda_la_api_que_toca_el_disco(tmp_path):
    import storage
    llamadas = {
        "lock": lambda: storage.lock(tmp_path).__enter__(),
        "write_text": lambda: storage.write_text(tmp_path / "a.txt", "x"),
        "write_json": lambda: storage.write_json(tmp_path / "a.json", {}),
        "read_json": lambda: storage.read_json(tmp_path / "a.json"),
        "mtime": lambda: storage.mtime(tmp_path / "a.json"),
        "quarantine": lambda: storage.quarantine(tmp_path / "a.json", "x"),
        "sqlite_problem": lambda: storage.sqlite_problem(tmp_path / "a.db"),
        "recover_sqlite": lambda: storage.recover_sqlite(tmp_path / "a.db"),
        "daily_backup": lambda: storage.daily_backup(tmp_path),
    }
    for nombre, llamar in llamadas.items():
        with storage.forbid_storage():
            with pytest.raises(storage.PureToolStorageAccess, match=nombre):
                llamar()
    with storage.forbid_storage():
        storage.report_problem("solo en memoria y en el log: permitido")  # no toca el disco
    storage.mtime(tmp_path / "a.json")  # fuera del bloque vuelve a funcionar
    assert not (tmp_path / "a.txt").exists() and not (tmp_path / "a.json").exists()


def test_forbid_storage_es_por_hilo_y_anidable(tmp_path):
    import storage
    resultado = {}

    def otro_hilo():
        try:
            storage.mtime(tmp_path)
            resultado["ok"] = True
        except BaseException as e:  # noqa: BLE001
            resultado["e"] = e

    with storage.forbid_storage():
        with storage.forbid_storage():
            pass
        with pytest.raises(storage.PureToolStorageAccess):  # el bloque interior no lo desactivó
            storage.mtime(tmp_path)
        t = threading.Thread(target=otro_hilo)
        t.start()
        t.join(10)
    assert resultado == {"ok": True}


def test_una_herramienta_none_que_llama_a_storage_falla(server, monkeypatch, tmp_path):
    import storage

    def toca_el_disco(*a, **kw):
        storage.mtime(tmp_path)
        return 0.5

    monkeypatch.setattr(server, "compute_fagi_index", toca_el_disco)
    with pytest.raises(Exception) as e:
        server.agix_fagi_index([0.5], [0.5], [0.5])
    assert isinstance(e.value.__cause__, storage.PureToolStorageAccess), repr(e.value)


def test_una_herramienta_read_que_llama_a_storage_falla(server, monkeypatch, tmp_path):
    import storage
    server.agix_memory_record("s", "d", "o", True)

    def toca_el_disco(e):
        storage.read_json(tmp_path / "x.json")

    monkeypatch.setattr(server, "_exp_dict", toca_el_disco)
    with pytest.raises(Exception) as e:
        server.agix_memory_recent(1)
    assert isinstance(e.value.__cause__, storage.PureToolStorageAccess), repr(e.value)


def test_una_herramienta_locked_si_puede_usar_storage(server, tmp_path):
    server.agix_memory_record("s", "d", "o", True)
    assert (server.DATA_DIR / "memoria.json").is_file()


def test_una_herramienta_nueva_sin_clasificar_se_queda_dentro_del_bloqueo(server):
    import storage

    @server.server.tool()
    def agix_zzz_herramienta_nueva() -> dict:
        return {"mtime": storage.mtime(server.DATA_DIR), "locked": _bloqueo_tomado(server)}

    assert "agix_zzz_herramienta_nueva" not in server.TOOL_STORAGE
    assert agix_zzz_herramienta_nueva()["locked"] is True


# ------------------------------------------------------------------ alcance real del bloqueo

def _bloqueo_tomado(server) -> bool:
    import os
    import storage
    held = getattr(storage._local, "held", None) or {}
    return bool(held.get(os.path.normcase(str(server.DATA_DIR.resolve()))))


def test_alcance_del_bloqueo_por_clase_medido_con_el_cuerpo_de_cada_herramienta(server, monkeypatch):
    """locked: el cuerpo corre con el bloqueo tomado; read: sin él; none: ni se toma ni se sincroniza."""
    server.agix_memory_record("s", "d", "o", True)
    original_exp = server._exp_dict
    visto = []

    def espia(e):
        visto.append(_bloqueo_tomado(server))
        return original_exp(e)

    monkeypatch.setattr(server, "_exp_dict", espia)
    server.agix_memory_recent(1)           # read
    assert visto == [False]
    visto.clear()
    server.agix_memory_record("s2", "d", "o", True)   # locked
    assert visto == [True]

    sincronizados = []
    original_sync = server._sync
    monkeypatch.setattr(server, "_sync", lambda: (sincronizados.append(1), original_sync())[1])
    server.agix_harmony(0.5, 0.5, 0.5)     # none: sin bloqueo ni _sync
    assert sincronizados == []
    server.agix_memory_recent(1)           # read: un _sync
    assert sincronizados == [1]


# ------------------------------------------------------------------ dinámica: todas, con datos reales

ARGS = {
    "agix_aesthetic_decide": dict(options=[{"nombre": "A", "simetría": 0.5, "coherencia": 0.5, "emotividad": 0.5}]),
    "agix_cognitive_cycle": dict(inputs={"alegria": 0.5}),
    "agix_emotion_update": dict(events={"alegria": 0.5}, weights={"alegria": [0.5, 0.2, 0.1]}),
    "agix_ethics_judge": dict(action={"pro_vida": 0.8, "no_dano": 0.9, "respeto": 0.7}),
    "agix_fagi_index": dict(task_scores=[0.5], adaptability_scores=[0.5], transfer_scores=[0.5],
                            weights={"task": 1, "adaptability": 1, "transfer": 1}),
    "agix_fuzzy_infer": dict(inputs={"riesgo": {"value": 7, "range": [0, 10]}, "beneficio": {"value": 3, "range": [0, 10]}},
                             output={"name": "prioridad", "range": [0, 10]},
                             rules=[{"if": {"riesgo": "alto", "beneficio": "bajo"}, "then": "bajo"},
                                    {"if": {"riesgo": "bajo", "beneficio": "alto"}, "then": "alto"}]),
    "agix_goal_register": dict(description="meta", impact={"pro_vida": 0.8, "no_dano": 0.9, "respeto": 0.8}),
    "agix_harmony": dict(goals_vs_actions=0.5, emotions_vs_actions=0.5, identity_vs_actions=0.5),
    "agix_intention_evaluate": dict(consequences={"bien": 0.8}),
    "agix_logic_infer": dict(facts=["a(x)"], query="a(x)"),
    "agix_nash_equilibria": dict(row_payoffs=[[3, 0], [5, 1]], col_payoffs=[[3, 5], [0, 1]]),
    "agix_simulate_agent": dict(episodes=2, max_steps=5, seed=1),
    "agix_verify_expression": dict(expression="x + 1 == 2"),
    "agix_dreams_recent": dict(n=3),
    "agix_memory_narrative": {},
    "agix_memory_recent": dict(n=3),
    "agix_memory_search": dict(query="situacion"),
    "agix_memory_timeline": dict(start="2020-01-01"),
    "agix_metacognition_state": dict(recent=3),
    "agix_ontology_query": dict(concept="perro", relation="es_un"),
    "agix_resolve_internal_conflict": dict(hypotheses=[{"text": "a", "weight": 0.5, "memory": "situacion"},
                                                       {"text": "b", "weight": 0.5}]),
}


@pytest.fixture()
def con_datos(server):
    server.agix_memory_record("situacion de prueba", "decision", "resultado", True)
    server.agix_decision_record("accion", True, lesson="leccion")
    server.agix_ontology_add("perro", {"patas": "4"}, {"es_un": ["animal"]})
    server.agix_dream_record("un sueño", "alegria", 0.5)
    return server


def test_la_tabla_de_argumentos_cubre_todas_las_herramientas_sin_almacenamiento():
    assert set(ARGS) == NONE | READ


@pytest.mark.parametrize("tool", sorted(NONE | READ))
def test_dinamico_ninguna_herramienta_none_o_read_toca_storage_con_datos_reales(con_datos, tool):
    resultado = getattr(con_datos, tool)(**ARGS[tool])  # PureToolStorageAccess se vería como error aquí
    assert isinstance(resultado, dict) and "error" not in resultado or tool == "agix_ontology_query"


def test_resolve_internal_conflict_si_lee_la_memoria_en_proceso(con_datos):
    """La rama que lee _memory (hipótesis con 'memory'): la prueba estática la ve aunque una llamada sin 'memory' no."""
    r = con_datos.agix_resolve_internal_conflict(**ARGS["agix_resolve_internal_conflict"])
    assert r["memory_backed"] == ["a"]
