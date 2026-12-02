"""Una base SQLite dañada se aparta, se restaura la última copia válida y el servidor arranca siempre.

Antes: si autonarrativa.db estaba dañada ("file is not a database") el servidor no arrancaba, porque
AutonarrativeCore se crea al importar server.py; y la copia diaria fallaba entera por esa base.
"""
import asyncio
import importlib
import json
import logging
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import pytest
from mcp import Client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import storage  # noqa: E402

BASURA = b"esto no es una base de datos sqlite " * 40
APARTADA = re.compile(r"^autonarrativa\.db\.corrupto-\d{8}T\d{6}(-\d+)?$")


# ------------------------------------------------------------------------------- utilidades

def _crear_bd(path: Path, textos: list[str]) -> None:
    from agix.autonarrative import AutonarrativeCore, Experience
    core = AutonarrativeCore(str(path))
    for t in textos:
        core.store_experience(Experience(t, {"values": [t.split()[0]], "goals": ["meta"]}))
    core.conn.close()


def _copia(data: Path, dia: str, contenido) -> None:
    """Deja backups/<dia>/autonarrativa.db: una base válida (lista de textos) o bytes tal cual."""
    carpeta = data / "backups" / dia
    carpeta.mkdir(parents=True, exist_ok=True)
    if isinstance(contenido, bytes):
        (carpeta / "autonarrativa.db").write_bytes(contenido)
    else:
        _crear_bd(carpeta / "autonarrativa.db", contenido)


def _apartadas(data: Path) -> list[Path]:
    return sorted(p for p in data.iterdir() if APARTADA.match(p.name))


def _textos(path: Path) -> list[str]:
    con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        return [r[0] for r in con.execute("SELECT text FROM experiences ORDER BY id")]
    finally:
        con.close()


def avisos() -> list[str]:
    return [p for p in storage.problems if "autonarrativa.db" in p]


def call(server, name, args=None):
    async def run():
        async with Client(server.server) as client:
            return await client.call_tool(name, args or {})
    return asyncio.run(run())


def texto(r) -> str:
    return " ".join(getattr(c, "text", "") for c in r.content)


@pytest.fixture()
def arrancar(monkeypatch, carpeta_temporal):
    """Prepara una carpeta de datos (con la función dada) y arranca el servidor sobre ella."""
    cwd = os.getcwd()

    def _arrancar(preparar=None, antes_de_importar=None):
        data = carpeta_temporal.crear("agixmcp-dbfile-")
        monkeypatch.setenv("AGIX_MCP_DATA", str(data))
        monkeypatch.syspath_prepend(str(ROOT))
        if preparar:
            preparar(data)
        if antes_de_importar:
            antes_de_importar(monkeypatch)
        sys.modules.pop("server", None)
        storage.problems.clear()
        mod = importlib.import_module("server")
        carpeta_temporal.soltar(mod)
        return mod, data

    yield _arrancar
    os.chdir(cwd)
    sys.modules.pop("server", None)


# -------------------------------------------------------- base dañada con una copia válida

def test_base_con_bytes_basura_se_aparta_y_se_restaura_la_ultima_copia_valida(arrancar, caplog, capsys):
    def preparar(data):
        (data / "autonarrativa.db").write_bytes(BASURA)
        _copia(data, "2026-11-27", ["uno antiguo"])
        _copia(data, "2026-11-28", ["uno", "dos"])
        _copia(data, "2026-11-29", BASURA)                    # la más reciente está dañada: se salta
    with caplog.at_level(logging.WARNING, logger="agix-mcp.storage"):
        server, data = arrancar(preparar)
    assert server.NARRATIVE_OFF is None and server.NARRATIVE_RECOVERY.status == "recuperada"
    # la base restaurada es la del 28: sus datos, y nada más
    assert _textos(data / "autonarrativa.db") == ["uno", "dos"]
    assert len(server._narrative.self_model.history) == 2
    r = call(server, "agix_narrative_query", {"query": "uno dos", "top": 10})
    assert not r.is_error and sorted(x["text"] for x in json.loads(texto(r))["results"]) == ["dos", "uno"]
    # la base dañada, apartada con sus bytes intactos y nombre único
    apartadas = _apartadas(data)
    assert len(apartadas) == 1 and apartadas[0].read_bytes() == BASURA
    # el aviso: qué pasó, dónde está la apartada, de qué fecha es la copia restaurada
    aviso = avisos()
    assert len(aviso) == 1
    for fragmento in ("no es una base de datos válida", str(apartadas[0].resolve()), "copia de seguridad del 2026-11-28",
                      "posteriores a esa fecha solo están en la copia apartada", "intactos"):
        assert fragmento in aviso[0], aviso[0]
    assert len([x for x in caplog.records if "2026-11-28" in x.getMessage()]) == 1
    assert capsys.readouterr().out == ""
    # las copias no se tocan y la copia diaria de hoy sale de la base ya restaurada
    assert (data / "backups" / "2026-11-29" / "autonarrativa.db").read_bytes() == BASURA
    hoy = data / "backups" / datetime.now(timezone.utc).strftime("%Y-%m-%d") / "autonarrativa.db"
    assert storage.sqlite_problem(hoy) is None and _textos(hoy) == ["uno", "dos"]
    # sin restos del proceso de restauración
    assert not list(data.glob("*.restaurando.tmp"))


def test_base_truncada_se_restaura_igual(arrancar):
    def preparar(data):
        _crear_bd(data / "autonarrativa.db", [f"entrada{i} " + "x" * 400 for i in range(300)])
        original = (data / "autonarrativa.db").read_bytes()
        (data / "autonarrativa.db").write_bytes(original[: len(original) // 2])
        assert storage.sqlite_problem(data / "autonarrativa.db") is not None   # la prueba es válida
        _copia(data, "2026-11-28", ["copia"])
    server, data = arrancar(preparar)
    assert server.NARRATIVE_RECOVERY.status == "recuperada"
    assert _textos(data / "autonarrativa.db") == ["copia"]
    assert len(_apartadas(data)) == 1
    assert "quick_check" in avisos()[0] or "no es una base" in avisos()[0]


# ------------------------------------------------------------------ base válida: sin cambios

def test_base_valida_no_cambia_ni_avisa(arrancar):
    server, data = arrancar(lambda d: _crear_bd(d / "autonarrativa.db", ["uno", "dos", "tres"]))
    assert server.NARRATIVE_RECOVERY.status == "ok" and server.NARRATIVE_OFF is None
    assert avisos() == [] and _apartadas(data) == []
    assert _textos(data / "autonarrativa.db") == ["uno", "dos", "tres"]
    assert len(server._narrative.self_model.history) == 3
    assert not call(server, "agix_narrative_query", {"query": "uno"}).is_error


def test_sin_base_no_hace_nada(arrancar):
    server, data = arrancar()
    assert server.NARRATIVE_RECOVERY.status == "ok" and avisos() == [] and _apartadas(data) == []


# ------------------------------------------------------------- sin copias válidas: base vacía

@pytest.mark.parametrize("preparar_copias", [
    lambda d: None,                                          # no hay carpeta backups
    lambda d: _copia(d, "2026-11-28", BASURA),               # solo copias dañadas
    lambda d: (d / "backups" / "2026-11-28").mkdir(parents=True),   # copia sin la base
], ids=["sin copias", "copias dañadas", "copia sin la base"])
def test_sin_copias_validas_empieza_con_base_vacia(arrancar, preparar_copias):
    def preparar(data):
        (data / "autonarrativa.db").write_bytes(BASURA)
        preparar_copias(data)
    server, data = arrancar(preparar)
    assert server.NARRATIVE_RECOVERY.status == "vacia" and server.NARRATIVE_OFF is None
    assert _textos(data / "autonarrativa.db") == [] and len(server._narrative.self_model.history) == 0
    apartadas = _apartadas(data)
    assert len(apartadas) == 1 and apartadas[0].read_bytes() == BASURA
    aviso = avisos()
    assert len(aviso) == 1 and "base vacía" in aviso[0] and str(apartadas[0].resolve()) in aviso[0]
    assert "solo están en la copia apartada" in aviso[0]
    # el servidor funciona con la base nueva
    assert not call(server, "agix_narrative_store", {"text": "nueva", "values": ["calidad"]}).is_error


# ---------------------------------------------------- -wal/-shm/-journal junto a la base

def test_los_auxiliares_se_apartan_junto_a_la_base(arrancar):
    def preparar(data):
        (data / "autonarrativa.db").write_bytes(BASURA)
        (data / "autonarrativa.db-wal").write_bytes(b"wal-" * 50)
        (data / "autonarrativa.db-shm").write_bytes(b"shm-" * 50)
        (data / "autonarrativa.db-journal").write_bytes(b"jrn-" * 50)
        _copia(data, "2026-11-28", ["copia"])
    server, data = arrancar(preparar)
    base = _apartadas(data)
    assert len(base) == 1
    for sufijo, contenido in (("", BASURA), ("-wal", b"wal-" * 50), ("-shm", b"shm-" * 50),
                              ("-journal", b"jrn-" * 50)):
        assert Path(str(base[0]) + sufijo).read_bytes() == contenido
    # ningún auxiliar viejo se queda junto a la base nueva (SQLite lo aplicaría a la base restaurada)
    for sufijo in ("-wal", "-shm", "-journal"):
        assert not (data / f"autonarrativa.db{sufijo}").exists()
    assert _textos(data / "autonarrativa.db") == ["copia"]


def test_auxiliares_basura_junto_a_una_base_valida_no_la_apartan(arrancar):
    def preparar(data):
        _crear_bd(data / "autonarrativa.db", ["uno", "dos"])
        (data / "autonarrativa.db-journal").write_bytes(b"jrn-" * 50)   # journal inválido: se ignora
    server, data = arrancar(preparar)
    assert server.NARRATIVE_RECOVERY.status == "ok" and server.NARRATIVE_OFF is None
    assert _apartadas(data) == [] and avisos() == []
    assert _textos(data / "autonarrativa.db") == ["uno", "dos"]


def test_la_comprobacion_con_auxiliares_no_toca_los_originales(tmp_path):
    (tmp_path / "autonarrativa.db").write_bytes(BASURA)
    (tmp_path / "autonarrativa.db-journal").write_bytes(b"jrn-" * 50)
    (tmp_path / "autonarrativa.db-wal").write_bytes(b"wal-" * 50)
    antes = {x.name for x in Path(tempfile.gettempdir()).iterdir() if x.name.startswith("agix-check-")}
    problema = storage.sqlite_problem(tmp_path / "autonarrativa.db")
    assert problema is not None and "no es una base de datos válida" in problema
    assert (tmp_path / "autonarrativa.db").read_bytes() == BASURA
    assert (tmp_path / "autonarrativa.db-journal").read_bytes() == b"jrn-" * 50
    assert (tmp_path / "autonarrativa.db-wal").read_bytes() == b"wal-" * 50
    despues = {x.name for x in Path(tempfile.gettempdir()).iterdir() if x.name.startswith("agix-check-")}
    assert despues == antes                                  # la copia de trabajo no queda atrás


def test_si_un_auxiliar_no_se_puede_mover_se_deshace_todo(arrancar):
    def preparar(data):
        (data / "autonarrativa.db").write_bytes(BASURA)
        (data / "autonarrativa.db-wal").write_bytes(b"wal-" * 50)

    def bloquear(monkeypatch):
        real = os.replace

        def falso(src, dst, *a, **k):
            if str(src).endswith("-wal"):
                raise PermissionError(13, "Acceso denegado")
            return real(src, dst, *a, **k)
        monkeypatch.setattr(os, "replace", falso)
    server, data = arrancar(preparar, bloquear)
    assert server.NARRATIVE_RECOVERY.status == "bloqueada" and server.NARRATIVE_OFF
    assert (data / "autonarrativa.db").read_bytes() == BASURA            # la base vuelve a su sitio
    assert (data / "autonarrativa.db-wal").read_bytes() == b"wal-" * 50
    assert _apartadas(data) == [] and not [p for p in data.iterdir() if "corrupto" in p.name]


# ----------------------------------------------- fichero bloqueado (simulado): herramientas off

@pytest.fixture()
def bloqueada(arrancar):
    def preparar(data):
        (data / "autonarrativa.db").write_bytes(BASURA)
        _copia(data, "2026-11-28", ["copia"])

    def bloquear(monkeypatch):
        real = os.replace

        def falso(src, dst, *a, **k):
            if Path(str(src)).name == "autonarrativa.db":      # como en Windows con otro proceso dentro
                raise PermissionError(13, "Acceso denegado")
            return real(src, dst, *a, **k)
        monkeypatch.setattr(os, "replace", falso)
    return arrancar(preparar, bloquear)


def test_con_la_base_bloqueada_el_servidor_arranca_y_no_se_toca_nada(bloqueada):
    server, data = bloqueada
    assert server.NARRATIVE_RECOVERY.status == "bloqueada" and server.NARRATIVE_OFF
    assert (data / "autonarrativa.db").read_bytes() == BASURA and _apartadas(data) == []
    assert _textos(data / "backups" / "2026-11-28" / "autonarrativa.db") == ["copia"]
    aviso = [p for p in avisos() if "no se pudo apartar" in p]
    assert len(aviso) == 1 and "no se ha borrado ni modificado" in aviso[0] and "desactivadas" in aviso[0]
    # y la copia diaria dice por separado que omitió esa base dañada, sin abortar el resto
    assert any("No se copió autonarrativa.db" in p for p in avisos())


@pytest.mark.parametrize("herramienta, args", [
    ("agix_narrative_query", {"query": "x"}),
    ("agix_narrative_store", {"text": "x"}),
    ("agix_narrative_self", {}),
    ("agix_narrative_evaluate_action", {"action": "hacer algo"}),
    ("agix_decision_review", {"store_in_narrative": True}),
    ("agix_identity_event", {"event": "hito", "to_narrative": True}),
])
def test_las_herramientas_de_la_autonarrativa_dan_un_error_claro(bloqueada, herramienta, args):
    server, data = bloqueada
    r = call(server, herramienta, args)
    msg = texto(r)
    assert r.is_error
    assert "La autonarrativa está desactivada" in msg and "no se pudo apartar" in msg
    assert "El resto del MCP funciona" in msg and "inesperado" not in msg


def test_el_resto_del_mcp_funciona_con_la_autonarrativa_desactivada(bloqueada):
    server, data = bloqueada
    assert not call(server, "agix_memory_record", {"situation": "s", "decision": "d", "outcome": "o",
                                                   "success": True}).is_error
    assert json.loads(texto(call(server, "agix_memory_recent", {"n": 5})))["total"] == 1
    assert not call(server, "agix_decision_record", {"action": "a", "success": True, "lesson": "l"}).is_error
    assert not call(server, "agix_decision_review", {}).is_error             # sin guardar en la autonarrativa
    assert not call(server, "agix_qualia_experience", {"event": "e", "charge": 0.5, "emotion": "alegría"}).is_error
    assert not call(server, "agix_memory_duplicates").is_error
    retrato = call(server, "agix_identity_portrait")
    assert not retrato.is_error and "disabled" in json.loads(texto(retrato))["narrative_self"]
    scope = json.loads(texto(call(server, "agix_memory_scope")))
    assert scope["narrative_disabled"] and any("no se pudo apartar" in p for p in scope["storage_problems"])
    # el hito no se guarda a medias si pide guardarlo en la autonarrativa
    antes = json.loads(texto(retrato))["identity"]["history_length"]
    assert call(server, "agix_identity_event", {"event": "hito", "to_narrative": True}).is_error
    despues = json.loads(texto(call(server, "agix_identity_portrait")))["identity"]["history_length"]
    assert despues == antes
    # curar entradas de la autonarrativa da un error claro; las demás se pueden curar
    r = call(server, "agix_memory_retire", {"ids": ["n:1"], "reason": "x"})
    assert r.is_error and "autonarrativa" in texto(r) and "desactivada" in texto(r)
    episodio = json.loads(texto(call(server, "agix_memory_recent", {"n": 1})))["recent"][0]["id"]
    assert not call(server, "agix_memory_retire", {"ids": [episodio], "reason": "prueba"}).is_error


def test_base_ocupada_no_es_un_dano_y_no_se_aparta(tmp_path, monkeypatch):
    """Si no se puede comprobar porque otro proceso la tiene bloqueada, no se mueve nada."""
    _crear_bd(tmp_path / "autonarrativa.db", ["uno"])
    bloqueo = sqlite3.connect(tmp_path / "autonarrativa.db")
    bloqueo.execute("BEGIN EXCLUSIVE")
    try:
        with pytest.raises(storage.StorageBusy):
            storage.sqlite_problem(tmp_path / "autonarrativa.db", timeout=0.2)
    finally:
        bloqueo.rollback()
        bloqueo.close()

    def ocupada(path, timeout=5.0):
        raise storage.StorageBusy("database is locked")
    storage.problems.clear()
    monkeypatch.setattr(storage, "sqlite_problem", ocupada)
    antes = (tmp_path / "autonarrativa.db").read_bytes()
    r = storage.recover_sqlite(tmp_path / "autonarrativa.db")
    assert r.status == "sin_comprobar" and (tmp_path / "autonarrativa.db").read_bytes() == antes
    assert not [p for p in tmp_path.iterdir() if "corrupto" in p.name]
    assert len(storage.problems) == 1 and "no se pudo comprobar" in storage.problems[0]


# ----------------------------------------------------------------- copia diaria con la API de backup

def test_la_copia_diaria_es_coherente_con_la_base_en_uso_y_sin_auxiliares(tmp_path):
    """Base en modo WAL con datos solo en el -wal y la conexión abierta: una copia de fichero los
    perdería; la API de backup los incluye, y los -wal/-shm no se copian aparte."""
    db = tmp_path / "autonarrativa.db"
    con = sqlite3.connect(db)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE experiences (id INTEGER PRIMARY KEY, text TEXT)")
    con.executemany("INSERT INTO experiences (text) VALUES (?)", [(f"fila{i}",) for i in range(50)])
    con.commit()
    try:
        assert (tmp_path / "autonarrativa.db-wal").stat().st_size > 0
        plano = tmp_path.parent / (tmp_path.name + "-plano.db")
        shutil.copy2(db, plano)                                        # copia de fichero normal
        try:
            perdidas = len(_textos(plano)) < 50
        except sqlite3.OperationalError:                               # ni siquiera llega la tabla
            perdidas = True
        assert perdidas                                                # perdería datos: la prueba discrimina
        destino = storage.daily_backup(tmp_path)
    finally:
        con.close()
    copia = destino / "autonarrativa.db"
    assert storage.sqlite_problem(copia) is None and len(_textos(copia)) == 50
    assert not [p.name for p in destino.iterdir() if p.name.endswith(("-wal", "-shm", "-journal"))]


def test_la_copia_diaria_omite_una_base_danada_sin_abortar_el_resto(tmp_path):
    (tmp_path / "autonarrativa.db").write_bytes(BASURA)
    (tmp_path / "memoria.json").write_text(json.dumps({"experiencias": []}), encoding="utf-8")
    storage.problems.clear()
    destino = storage.daily_backup(tmp_path)
    assert destino is not None and (destino / "memoria.json").exists()
    assert not (destino / "autonarrativa.db").exists()
    assert any("No se copió autonarrativa.db" in p and "dañada" in p for p in storage.problems)


def test_una_copia_que_no_pasa_quick_check_se_descarta(tmp_path, monkeypatch):
    _crear_bd(tmp_path / "autonarrativa.db", ["uno"])
    (tmp_path / "memoria.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(storage, "_backup_sqlite", lambda src, dst: Path(dst).write_bytes(BASURA))
    storage.problems.clear()
    destino = storage.daily_backup(tmp_path)
    assert (destino / "memoria.json").exists() and not (destino / "autonarrativa.db").exists()
    assert any("no pasó quick_check" in p for p in storage.problems)


def test_si_solo_hay_una_base_danada_no_se_crea_una_carpeta_de_copia_vacia(tmp_path):
    """Una carpeta vacía de hoy impediría reintentar y rotaría las copias buenas más antiguas."""
    (tmp_path / "autonarrativa.db").write_bytes(BASURA)
    assert storage.daily_backup(tmp_path) is None
    assert not (tmp_path / "backups").exists() or not list((tmp_path / "backups").iterdir())


def test_la_copia_diaria_copia_una_base_valida_y_la_valida(tmp_path):
    _crear_bd(tmp_path / "autonarrativa.db", ["uno", "dos"])
    destino = storage.daily_backup(tmp_path)
    assert _textos(destino / "autonarrativa.db") == ["uno", "dos"]
    assert storage.sqlite_problem(destino / "autonarrativa.db") is None


def test_dos_cuarentenas_de_la_base_en_el_mismo_segundo_no_se_pisan(tmp_path, monkeypatch):
    """Con la marca de tiempo al segundo, la segunda cuarentena sobrescribía la primera (y sus auxiliares)."""
    from datetime import datetime as real

    class Fijo(real):
        @classmethod
        def now(cls, tz=None):
            return real(2026, 11, 30, 12, 0, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(storage, "datetime", Fijo)
    contenidos = (b"primera " * 30, b"segunda " * 30)
    for contenido in contenidos:
        (tmp_path / "autonarrativa.db").write_bytes(contenido)
        (tmp_path / "autonarrativa.db-wal").write_bytes(b"w" + contenido)
        assert storage.recover_sqlite(tmp_path / "autonarrativa.db").status == "vacia"
    base = sorted(_apartadas(tmp_path), key=lambda p: p.name)
    assert sorted(p.read_bytes() for p in base) == sorted(contenidos)
    for p in base:                                  # cada auxiliar queda junto a SU base
        assert Path(str(p) + "-wal").read_bytes() == b"w" + p.read_bytes()


# ------------------------------------------------- rotación: nunca se borra la última copia válida

def _dias_sin_base(data: Path, cuantos: int = 8) -> None:
    """Carpetas de copia antiguas (2026-01-02...) sin la base, para que la válida quede fuera de keep."""
    for n in range(2, 2 + cuantos):
        carpeta = data / "backups" / f"2026-01-{n:02d}"
        carpeta.mkdir(parents=True)
        (carpeta / "memoria.json").write_text("{}", encoding="utf-8")


def _carpetas(data: Path) -> list[str]:
    return sorted(d.name for d in (data / "backups").iterdir())


def test_una_base_omitida_mas_de_keep_dias_conserva_su_ultima_copia_valida(tmp_path):
    _copia(tmp_path, "2026-01-01", ["viejo"])
    _dias_sin_base(tmp_path)                         # 8 días más recientes sin la base
    (tmp_path / "autonarrativa.db").write_bytes(BASURA)
    (tmp_path / "memoria.json").write_text("{}", encoding="utf-8")
    storage.problems.clear()
    hoy = storage.daily_backup(tmp_path, keep=7)
    carpetas = _carpetas(tmp_path)
    assert "2026-01-01" in carpetas                  # conservada aunque supere keep
    assert _textos(tmp_path / "backups" / "2026-01-01" / "autonarrativa.db") == ["viejo"]
    assert len(carpetas) == 7 + 1 and hoy.name in carpetas
    assert "2026-01-02" not in carpetas              # el resto rota con normalidad
    assert any("Se conserva la copia del 2026-01-01 porque es la última válida de autonarrativa.db" in p
               for p in storage.problems)


def test_cuando_la_base_vuelve_a_copiarse_bien_la_carpeta_rota_con_normalidad(tmp_path):
    _copia(tmp_path, "2026-01-01", ["viejo"])
    _dias_sin_base(tmp_path)
    (tmp_path / "autonarrativa.db").write_bytes(BASURA)
    (tmp_path / "memoria.json").write_text("{}", encoding="utf-8")
    hoy = storage.daily_backup(tmp_path, keep=7)
    assert "2026-01-01" in _carpetas(tmp_path)
    shutil.rmtree(hoy)                               # "al día siguiente", ya con la base sana
    (tmp_path / "autonarrativa.db").unlink()
    _crear_bd(tmp_path / "autonarrativa.db", ["nuevo"])
    storage.problems.clear()
    hoy = storage.daily_backup(tmp_path, keep=7)
    assert _textos(hoy / "autonarrativa.db") == ["nuevo"]
    assert "2026-01-01" not in _carpetas(tmp_path) and len(_carpetas(tmp_path)) == 7
    assert not any("Se conserva" in p for p in storage.problems)


def test_con_la_base_siempre_valida_la_rotacion_no_cambia(tmp_path):
    _copia(tmp_path, "2026-01-01", ["viejo"])
    _dias_sin_base(tmp_path)
    _crear_bd(tmp_path / "autonarrativa.db", ["actual"])
    storage.problems.clear()
    hoy = storage.daily_backup(tmp_path, keep=7)
    assert len(_carpetas(tmp_path)) == 7 and "2026-01-01" not in _carpetas(tmp_path)
    assert _textos(hoy / "autonarrativa.db") == ["actual"]
    assert not any("Se conserva" in p for p in storage.problems)


def test_si_la_ultima_copia_de_la_base_esta_danada_se_conserva_la_anterior_valida(tmp_path):
    _copia(tmp_path, "2026-01-01", ["buena"])
    _dias_sin_base(tmp_path, 2)
    _copia(tmp_path, "2026-01-05", BASURA)           # más reciente pero inservible
    _dias_sin_base(tmp_path, 0)
    for n in range(6, 12):
        (tmp_path / "backups" / f"2026-01-{n:02d}").mkdir()
    (tmp_path / "autonarrativa.db").write_bytes(BASURA)
    (tmp_path / "memoria.json").write_text("{}", encoding="utf-8")
    storage.daily_backup(tmp_path, keep=7)
    assert "2026-01-01" in _carpetas(tmp_path) and "2026-01-05" not in _carpetas(tmp_path)
