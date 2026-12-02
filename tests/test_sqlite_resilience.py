"""Un registro corrupto de la autonarrativa (SQLite) se omite, se avisa y no rompe nada.

Antes: _replay_narrative_self_model abortaba en el primer metadato corrupto (el modelo quedaba a
medias y las puntuaciones guardadas no se cargaban, con solo un aviso en el log) y
agix_narrative_query fallaba entera con "Error inesperado" por una sola fila.
"""
import asyncio
import importlib
import json
import logging
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from mcp import Client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import storage  # noqa: E402

HOOK = ROOT / "hooks" / "agix_context.py"
SENSIBLE = "SECRETO-no-debe-salir-en-el-aviso"
SCORES = {"planning_score": 0.9, "motivation_score": 0.8}


# ------------------------------------------------------------------------------- utilidades

def _crear_bd(data_dir: Path, n: int = 3) -> None:
    from agix.autonarrative import AutonarrativeCore, Experience
    core = AutonarrativeCore(str(data_dir / "autonarrativa.db"))
    for i in range(1, n + 1):
        core.store_experience(Experience(f"experiencia {i}", {"values": [f"valor{i}"], "goals": [f"meta{i}"]}))
    core.conn.close()


def _sql(data_dir: Path, sentencia: str, parametros=()) -> None:
    con = sqlite3.connect(data_dir / "autonarrativa.db")
    con.execute(sentencia, parametros)
    con.commit()
    con.close()


def _filas_crudas(data_dir: Path) -> list[tuple]:
    """Las filas tal cual están guardadas (bytes), para comprobar que no se tocan."""
    con = sqlite3.connect(data_dir / "autonarrativa.db")
    con.text_factory = bytes
    filas = con.execute("SELECT id, text, metadata, embedding FROM experiences ORDER BY id").fetchall()
    con.close()
    return filas


def call(server, name, args=None):
    async def run():
        async with Client(server.server) as client:
            return await client.call_tool(name, args or {})
    return asyncio.run(run())


def datos(resultado) -> dict:
    return json.loads(" ".join(getattr(c, "text", "") for c in resultado.content))


def avisos_narrativa() -> list[str]:
    return [p for p in storage.problems if "autonarrativa.db" in p]


@pytest.fixture()
def arrancar(monkeypatch, carpeta_temporal):
    """Crea una carpeta de datos con 3 experiencias, la corrompe y arranca el servidor sobre ella."""
    cwd = os.getcwd()

    def _arrancar(corromper=None, scores=SCORES, n: int = 3):
        data = carpeta_temporal.crear("agixmcp-sqlite-")
        monkeypatch.setenv("AGIX_MCP_DATA", str(data))
        monkeypatch.syspath_prepend(str(ROOT))
        _crear_bd(data, n)
        if scores:
            (data / "autonarrativa_scores.json").write_text(json.dumps(scores), encoding="utf-8")
        if corromper:
            corromper(data)
        antes = _filas_crudas(data)
        sys.modules.pop("server", None)
        storage.problems.clear()
        mod = importlib.import_module("server")
        carpeta_temporal.soltar(mod)
        return mod, data, antes

    yield _arrancar
    os.chdir(cwd)
    sys.modules.pop("server", None)


# Cada caso: (nombre, cómo se corrompe la fila 2, palabra clave del aviso, ¿se puede retirar por id?)
CASOS = [
    ("json roto", lambda d: _sql(d, "UPDATE experiences SET metadata=? WHERE id=2", ("{roto " + SENSIBLE,)),
     "JSON válido", True),
    ("metadatos que no son un objeto",
     lambda d: _sql(d, "UPDATE experiences SET metadata=? WHERE id=2", (json.dumps([SENSIBLE]),)),
     "objeto JSON", True),
    ("metadatos NULL", lambda d: _sql(d, "UPDATE experiences SET metadata=NULL WHERE id=2"), "vacíos", True),
    ("metadatos no UTF-8",
     lambda d: _sql(d, "UPDATE experiences SET metadata=CAST(x'fffe41' AS TEXT) WHERE id=2"), "UTF-8", True),
    ("forma no válida",
     lambda d: _sql(d, "UPDATE experiences SET metadata=? WHERE id=2", (json.dumps({"values": 5}),)),
     "forma esperada", True),
    ("texto no UTF-8",
     lambda d: _sql(d, "UPDATE experiences SET text=CAST(x'ff80' AS TEXT) WHERE id=2"), "texto no es UTF-8", False),
]


# -------------------------------------------------------------- arranque con un registro corrupto

@pytest.mark.parametrize("nombre, corromper, clave, retirable", CASOS, ids=[c[0] for c in CASOS])
def test_el_servidor_arranca_y_reconstruye_el_resto_del_modelo(arrancar, caplog, capsys,
                                                               nombre, corromper, clave, retirable):
    with caplog.at_level(logging.WARNING, logger="agix-mcp.storage"):
        server, data, antes = arrancar(corromper)
    sm = server._narrative.self_model
    # el resto del modelo se reconstruye: las experiencias 1 y 3, y las puntuaciones guardadas
    assert len(sm.history) == 2 and sorted(sm.values) == ["valor1", "valor3"]
    assert sm.planning_score == 0.9 and sm.motivation_score == 0.8
    # aviso: tabla, id del registro, motivo; nunca el contenido
    avisos = avisos_narrativa()
    assert len(avisos) == 1
    aviso = avisos[0]
    for fragmento in ("experiences", "id=2", "n:2", clave, "intacto"):
        assert fragmento in aviso, aviso
    assert SENSIBLE not in aviso
    # el log (stderr) lo recibe una vez; stdout, nada
    assert len([r for r in caplog.records if "id=2" in r.getMessage()]) == 1
    assert capsys.readouterr().out == ""
    # los registros corruptos se quedan en la base de datos tal cual
    assert _filas_crudas(data) == antes


@pytest.mark.parametrize("nombre, corromper, clave, retirable", CASOS, ids=[c[0] for c in CASOS])
def test_la_consulta_omite_el_registro_y_el_aviso_no_se_duplica(arrancar, caplog,
                                                                nombre, corromper, clave, retirable):
    with caplog.at_level(logging.WARNING, logger="agix-mcp.storage"):
        server, data, antes = arrancar(corromper)
        for _ in range(3):                                   # cada llamada vuelve a leer la fila
            r = call(server, "agix_narrative_query", {"query": "experiencia", "top": 10})
            assert not r.is_error, nombre
    resultado = datos(r)
    assert sorted(x["id"] for x in resultado["results"]) == [1, 3]
    assert resultado["total"] == 3 and resultado["skipped_corrupt"] == 1
    assert len(avisos_narrativa()) == 1                       # sin acumularse
    assert len([x for x in caplog.records if "id=2" in x.getMessage()]) == 1
    # el aviso llega al usuario por agix_memory_scope
    scope = datos(call(server, "agix_memory_scope"))
    assert any("id=2" in p and clave in p for p in scope["storage_problems"])
    assert _filas_crudas(data) == antes


@pytest.mark.parametrize("nombre, corromper, clave, retirable", CASOS, ids=[c[0] for c in CASOS])
def test_las_entradas_curables_no_se_rompen(arrancar, nombre, corromper, clave, retirable):
    """agix_memory_retire & co. leen id y texto: con metadatos corruptos el registro sigue pudiendo
    retirarse por su id; con el texto ilegible se omite. En ningún caso falla la herramienta."""
    server, data, antes = arrancar(corromper)
    entradas = server._curable_entries()
    assert {"n:1", "n:3"} <= set(entradas)
    assert ("n:2" in entradas) == retirable
    assert not call(server, "agix_memory_duplicates").is_error


def test_el_servidor_sigue_funcionando_y_guarda_nuevas_experiencias(arrancar):
    server, data, antes = arrancar(CASOS[0][1])
    r = call(server, "agix_narrative_store", {"text": "otra", "values": ["calidad"]})
    assert not r.is_error
    assert _filas_crudas(data)[1] == antes[1]                # la fila corrupta, intacta


# ---------------------------------------------------------------- reinicio y embeddings corruptos

def test_el_mismo_registro_corrupto_en_cada_arranque_no_acumula_avisos(arrancar, caplog):
    with caplog.at_level(logging.WARNING, logger="agix-mcp.storage"):
        server, data, antes = arrancar(CASOS[0][1])
        for _ in range(3):
            server = importlib.reload(server)                # "reiniciar": se relee la base entera
    assert len(avisos_narrativa()) == 1
    assert len([x for x in caplog.records if "id=2" in x.getMessage()]) == 1
    assert len(server._narrative.self_model.history) == 2


@pytest.mark.parametrize("nombre, sentencia, parametros, clave", [
    ("embedding de longitud errónea", "UPDATE experiences SET embedding=x'0102' WHERE id=2", (), "bytes"),
    ("embedding NULL", "UPDATE experiences SET embedding=NULL WHERE id=2", (), "no es binario"),
    ("embedding de texto", "UPDATE experiences SET embedding=? WHERE id=2", (SENSIBLE,), "no es binario"),
])
def test_embedding_corrupto_solo_afecta_a_la_consulta(arrancar, nombre, sentencia, parametros, clave):
    server, data, antes = arrancar(lambda d: _sql(d, sentencia, parametros))
    assert len(server._narrative.self_model.history) == 3 and avisos_narrativa() == []  # arranque normal
    for _ in range(2):
        r = call(server, "agix_narrative_query", {"query": "experiencia", "top": 10})
        assert not r.is_error
    resultado = datos(r)
    assert sorted(x["id"] for x in resultado["results"]) == [1, 3] and resultado["skipped_corrupt"] == 1
    avisos = avisos_narrativa()
    assert len(avisos) == 1 and "id=2" in avisos[0] and clave in avisos[0] and SENSIBLE not in avisos[0]
    assert _filas_crudas(data) == antes


# ------------------------------------------------------------------- registros válidos sin cambios

def test_registros_validos_no_cambian(arrancar):
    server, data, antes = arrancar()
    sm = server._narrative.self_model
    assert len(sm.history) == 3 and sorted(sm.values) == ["valor1", "valor2", "valor3"]
    assert sorted(sm.goals) == ["meta1", "meta2", "meta3"] and sm.planning_score == 0.9
    assert avisos_narrativa() == []
    r = datos(call(server, "agix_narrative_query", {"query": "experiencia 2", "top": 10}))
    assert sorted(x["id"] for x in r["results"]) == [1, 2, 3] and r["total"] == 3
    assert "skipped_corrupt" not in r
    assert r["results"][0]["id"] == 2 and r["results"][0]["metadata"]["values"] == ["valor2"]
    assert {"n:1", "n:2", "n:3"} <= set(server._curable_entries())
    assert _filas_crudas(data) == antes


# ---------------------------------------------------------------------------------------- hook

def _hook(data_dir: Path):
    env = dict(os.environ, AGIX_MCP_DATA=str(data_dir))
    p = subprocess.run([sys.executable, str(HOOK), "session"], input="{}", capture_output=True,
                       text=True, encoding="utf-8", env=env, timeout=30)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout) if p.stdout.strip() else None


def test_el_hook_ignora_los_registros_corruptos_y_conserva_el_resto(tmp_path):
    """Antes: un metadato que no fuera un objeto hacía fallar el hook, y un texto no UTF-8 descartaba
    en silencio TODA la autonarrativa del contexto."""
    _crear_bd(tmp_path, 3)
    _sql(tmp_path, "UPDATE experiences SET metadata=? WHERE id=2", (json.dumps([SENSIBLE]),))
    _sql(tmp_path, "INSERT INTO experiences (text, metadata, embedding) VALUES "
                   "(CAST(x'ff80' AS TEXT), '{\"values\": [\"x\"]}', x'00')")
    _sql(tmp_path, "INSERT INTO experiences (text, metadata, embedding) VALUES ('roto', '{roto', x'00')")
    _sql(tmp_path, "INSERT INTO experiences (text, metadata, embedding) VALUES "
                   "('forma', '{\"values\": 5, \"goals\": \"abc\"}', x'00')")
    salida = _hook(tmp_path)
    contexto = salida["hookSpecificOutput"]["additionalContext"]
    assert "valor1" in contexto and "valor3" in contexto
    assert SENSIBLE not in contexto
    assert "valor2" not in contexto                           # su metadato no era un objeto: omitido


def test_el_hook_con_registros_validos_da_el_mismo_contexto(tmp_path):
    _crear_bd(tmp_path, 3)
    contexto = _hook(tmp_path)["hookSpecificOutput"]["additionalContext"]
    for valor in ("valor1", "valor2", "valor3"):
        assert valor in contexto
