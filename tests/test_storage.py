"""Varias sesiones a la vez, archivos corruptos y copias de seguridad (storage.py + server.py)."""
import json
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import storage  # noqa: E402
import pytest



def _python(code: str, data_dir: Path, **popen):
    env = dict(os.environ, AGIX_MCP_DATA=str(data_dir), PYTHONPATH=str(ROOT))
    return subprocess.Popen([sys.executable, "-c", textwrap.dedent(code)], env=env, cwd=str(ROOT),
                            stderr=subprocess.DEVNULL, text=True, **popen)


def _decisions(data_dir: Path) -> list[str]:
    data = json.loads((data_dir / "metacognicion.json").read_text(encoding="utf-8"))
    return [d["accion"] for d in data["decisions"]]


# --------------------------------------------------------------------------- concurrencia


@pytest.mark.slow
def test_dos_sesiones_no_se_pisan(tmp_path):
    """Antes: A cargaba la memoria, B registraba, A registraba y borraba lo de B."""
    a = _python("""
        import sys, server
        print("listo", flush=True)
        sys.stdin.readline()
        server.agix_decision_record("decision A", True)
        print(server.agix_memory_search("episodio de B")["results"][0]["decision"], flush=True)
    """, tmp_path, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    assert a.stdout.readline().strip() == "listo"  # A ya tiene la memoria cargada
    b = _python("""
        import server
        server.agix_decision_record("decision B", True)
        server.agix_memory_record("episodio de B", "decision de B", "bien", True)
    """, tmp_path)
    assert b.wait(timeout=120) == 0
    out, _ = a.communicate("seguir\n", timeout=120)
    assert a.returncode == 0
    assert sorted(_decisions(tmp_path)) == ["decision A", "decision B"]
    assert out.strip() == "decision de B"  # A ve lo que B registró sin reiniciarse


@pytest.mark.slow
def test_registros_simultaneos_no_se_pierden_ni_comparten_id(tmp_path):
    code = """
        import sys, server
        tag = sys.argv[-1] if len(sys.argv) > 1 else "{tag}"
        for i in range(15):
            server.agix_decision_record(f"{tag}-{{i}}", True)
            server.agix_memory_record(f"{tag}-{{i}}", "d", "o", True)
    """
    procs = [_python(code.format(tag=t), tmp_path) for t in ("uno", "dos", "tres")]
    assert all(p.wait(timeout=240) == 0 for p in procs)
    decisions = json.loads((tmp_path / "metacognicion.json").read_text(encoding="utf-8"))["decisions"]
    episodes = json.loads((tmp_path / "memoria.json").read_text(encoding="utf-8"))["experiencias"]
    assert len(decisions) == 45 and len(episodes) == 45
    assert len({d["timestamp"] for d in decisions}) == 45
    assert len({e["timestamp"] for e in episodes}) == 45


def test_el_bloqueo_es_reentrante_y_excluye_a_otros_procesos(tmp_path):
    with storage.lock(tmp_path):
        with storage.lock(tmp_path):  # reentrante: no se bloquea a sí mismo
            pass
        other = _python(f"""
            import storage
            from pathlib import Path
            try:
                with storage.lock(Path(r"{tmp_path}"), timeout=0.5):
                    print("entró")
            except storage.StorageBusy:
                print("ocupado")
        """, tmp_path, stdout=subprocess.PIPE)
        out, _ = other.communicate(timeout=60)
    assert out.strip() == "ocupado"


# --------------------------------------------------------------------------- corrupción


def test_archivo_corrupto_se_aparta_y_no_se_sobrescribe(server, restart, tmp_path):
    data = Path(server.DATA_DIR)
    server.agix_decision_record("antes", True)
    storage.daily_backup(data)  # la copia del día, hecha cuando los datos estaban bien
    (data / "metacognicion.json").write_text('{"decisions": [{"accion": "ant', encoding="utf-8")
    (data / "memoria.json").write_text("no es json", encoding="utf-8")

    srv = restart(server)
    scope = srv.agix_memory_scope()
    assert len(scope["storage_problems"]) == 2
    quarantined = sorted(p.name.split(".corrupto-")[0] for p in data.glob("*.corrupto-*"))
    assert quarantined == ["memoria.json", "metacognicion.json"]
    srv.agix_decision_record("despues", True)
    assert _decisions(data) == ["despues"]
    # El contenido corrupto sigue intacto en su copia apartada, y la copia diaria tiene "antes".
    corrupt = next(data.glob("metacognicion.json.corrupto-*")).read_text(encoding="utf-8")
    assert corrupt == '{"decisions": [{"accion": "ant'
    backup = next((data / "backups").iterdir()) / "metacognicion.json"
    assert "antes" in backup.read_text(encoding="utf-8")


def test_la_copia_no_incluye_json_corruptos(tmp_path):
    (tmp_path / "bueno.json").write_text("{}", encoding="utf-8")
    (tmp_path / "roto.json").write_text("{", encoding="utf-8")
    today = storage.daily_backup(tmp_path)
    assert sorted(p.name for p in today.iterdir()) == ["bueno.json"]


def test_escritura_atomica_no_deja_temporales(tmp_path):
    storage.write_json(tmp_path / "x.json", {"a": 1})
    storage.write_json(tmp_path / "x.json", {"a": 2})
    assert json.loads((tmp_path / "x.json").read_text(encoding="utf-8")) == {"a": 2}
    assert [p.name for p in tmp_path.iterdir()] == ["x.json"]


# --------------------------------------------------------------------------- copias


def test_copia_diaria_una_vez_al_dia_y_rotacion(tmp_path):
    (tmp_path / "memoria.json").write_text('{"experiencias": []}', encoding="utf-8")
    import sqlite3

    conn = sqlite3.connect(tmp_path / "autonarrativa.db")
    conn.execute("create table t (x)")
    conn.execute("insert into t values (1)")
    conn.commit()
    root = tmp_path / "backups"
    for day in range(1, 10):
        (root / f"2026-01-0{day}").mkdir(parents=True)
    today = storage.daily_backup(tmp_path, keep=7)
    conn.close()
    assert today is not None and (today / "memoria.json").exists()
    assert sqlite3.connect(today / "autonarrativa.db").execute("select x from t").fetchone() == (1,)
    assert storage.daily_backup(tmp_path, keep=7) is None  # ya hay copia de hoy
    days = sorted(d.name for d in root.iterdir())
    assert len(days) == 7 and days[-1] == today.name and "2026-01-01" not in days


def test_el_servidor_hace_la_copia_al_arrancar(server, restart):
    server.agix_decision_record("algo", True)
    srv = restart(server)
    assert srv.agix_memory_scope()["backups"] == [time.strftime("%Y-%m-%d", time.gmtime())]


# ------------------------------------------- bytes no UTF-8, BOM y JSON roto en read_json
import logging  # noqa: E402

BOM = b"\xef\xbb\xbf"


def test_bytes_no_utf8_van_a_cuarentena_con_los_bytes_intactos(tmp_path, caplog, capsys):
    """Como un JSON roto: se aparta el original (mismos bytes), se devuelve el valor por defecto y
    el aviso va al log/stderr, nunca a stdout."""
    storage.problems.clear()
    raw = b'\xff\xfe\x00{"a": 1}\x80 corrupto'
    p = tmp_path / "memoria.json"
    p.write_bytes(raw)
    with caplog.at_level(logging.WARNING, logger="agix-mcp.storage"):
        assert storage.read_json(p, {"por": "defecto"}) == {"por": "defecto"}
    assert not p.exists()
    apartados = list(tmp_path.glob("memoria.json.corrupto-*"))
    assert len(apartados) == 1 and apartados[0].read_bytes() == raw
    aviso = " ".join(storage.problems)
    assert "memoria.json" in aviso and "UTF-8" in aviso and str(apartados[0]) in aviso
    assert "bytes intactos" in aviso and "original" in aviso      # la copia apartada es el original
    assert "backups" in aviso and "restaurar" in aviso            # y la alternativa: copias de seguridad
    assert any("UTF-8" in r.getMessage() and str(apartados[0]) in r.getMessage() for r in caplog.records)
    assert capsys.readouterr().out == ""
    assert storage.read_json(p, "otra vez") == "otra vez"  # ya no existe: sin segundo aviso


def test_json_roto_sigue_a_cuarentena_igual_que_antes(tmp_path):
    storage.problems.clear()
    p = tmp_path / "ontologia.json"
    p.write_text("{esto no es json", encoding="utf-8")
    assert storage.read_json(p, []) == []
    apartados = list(tmp_path.glob("ontologia.json.corrupto-*"))
    assert len(apartados) == 1 and apartados[0].read_text(encoding="utf-8") == "{esto no es json"
    assert "Expecting property name" in " ".join(storage.problems) or "corrupto" in " ".join(storage.problems)


@pytest.mark.parametrize("prefijo", [BOM, b""])
def test_utf8_valido_con_o_sin_bom_se_lee_sin_cuarentena(tmp_path, prefijo):
    """El Bloc de notas de Windows guarda UTF-8 con BOM: es un fichero válido."""
    storage.problems.clear()
    p = tmp_path / "metacognicion.json"
    p.write_bytes(prefijo + json.dumps({"nombre": "Ñandú ✓"}, ensure_ascii=False).encode("utf-8"))
    assert storage.read_json(p, {}) == {"nombre": "Ñandú ✓"}
    assert p.exists() and not list(tmp_path.glob("*.corrupto-*"))
    assert storage.problems == []


def test_se_escribe_siempre_sin_bom_aunque_el_original_lo_tuviera(tmp_path):
    p = tmp_path / "datos.json"
    p.write_bytes(BOM + b'{"a": 1}')
    data = storage.read_json(p, {})
    storage.write_json(p, data)
    assert not p.read_bytes().startswith(BOM)
    storage.write_text(tmp_path / "t.txt", "ñ")
    assert not (tmp_path / "t.txt").read_bytes().startswith(BOM)
    assert storage.read_json(p, {}) == {"a": 1}


def test_dos_cuarentenas_en_el_mismo_segundo_no_se_pisan(tmp_path, monkeypatch):
    """Con la marca de tiempo al segundo, la segunda cuarentena sobrescribía la primera."""
    from datetime import datetime as real, timezone

    class Fijo(real):
        @classmethod
        def now(cls, tz=None):
            return real(2026, 11, 30, 12, 0, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(storage, "datetime", Fijo)
    p = tmp_path / "memoria.json"
    for contenido in (b"\xff primero", b"\xfe segundo"):
        p.write_bytes(contenido)
        storage.read_json(p, None)
    guardados = sorted(x.read_bytes() for x in tmp_path.glob("memoria.json.corrupto-*"))
    assert guardados == sorted([b"\xff primero", b"\xfe segundo"])


def test_la_copia_diaria_incluye_json_con_bom_y_excluye_bytes_no_utf8(tmp_path):
    (tmp_path / "con_bom.json").write_bytes(BOM + b'{"a": 1}')
    (tmp_path / "invalido.json").write_bytes(b"\xff\xfe no utf8")
    destino = storage.daily_backup(tmp_path)
    nombres = {x.name for x in destino.iterdir()}
    assert "con_bom.json" in nombres and "invalido.json" not in nombres


def test_curation_lee_json_con_bom_sin_perder_las_retiradas(tmp_path):
    """curation.load devolvía vacío con BOM y el siguiente save sobrescribía lo retirado."""
    import curation
    datos = {"retired": {"e:x": {"reason": "obsoleto"}}, "lessons": {}, "corrections": {}}
    (tmp_path / curation.FILE).write_bytes(BOM + json.dumps(datos).encode("utf-8"))
    assert curation.load(tmp_path)["retired"] == datos["retired"]


def test_estado_de_qualia_con_bom_se_restaura(server):
    """server._load_spirit copiaba el estado leyendo con utf-8: con BOM, AGIX no podía cargarlo y
    solo quedaba un aviso en el log (la Qualia volvía a empezar sin que nadie lo notara)."""
    server.agix_qualia_experience("los tests pasan", 0.9, "alegría")
    antes = dict(server._spirit.estado_emocional.emociones)
    assert antes
    p = server.QUALIA_STATE_PATH
    p.write_bytes(BOM + p.read_bytes())
    assert dict(server._load_spirit().estado_emocional.emociones) == antes
    assert not list(p.parent.glob("*.corrupto-*"))
