"""Alcance del bloqueo de la memoria: una llamada lenta que no usa el almacenamiento no bloquea a las
demás sesiones, las que escriben siguen siendo exclusivas, y el servidor arranca aunque el bloqueo
esté ocupado.

Todo con carpetas temporales (datos, HOME y AGIX_MCP_HOME propios) y sin nada que pueda colgar la
suite: los procesos auxiliares se matan al terminar y se autodestruyen a los 90 s, y cada espera
tiene plazo. La "llamada lenta" es un doble que espera a una puerta controlada por el test, no
nash real.
"""
import json
import os
import queue
import shutil
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# Cabecera de los procesos auxiliares: plazos cortos (el bloqueo de 15 s y el de arranque de 2 s
# harían los tests lentos) y vigilante que los mata a los 90 s pase lo que pase.
PRE = """
import os, sys, time, threading
_vigilante = threading.Timer(90, lambda: os._exit(99))
_vigilante.daemon = True  # si no, mantendría vivo el proceso cuando ya ha terminado
_vigilante.start()
import storage
storage.LOCK_TIMEOUT = float(os.environ.get("T_LOCK", "2"))
storage.STARTUP_LOCK_TIMEOUT = float(os.environ.get("T_START", "1"))
from pathlib import Path
"""


class Proc:
    """Proceso auxiliar con su stdout leído por un hilo (nunca se bloquea el test esperando)."""

    def __init__(self, code: str, env: dict):
        self.lines: "queue.Queue[str]" = queue.Queue()
        self.seen: list[str] = []
        self.p = subprocess.Popen([sys.executable, "-c", textwrap.dedent(PRE) + textwrap.dedent(code)],
                                  env=env, cwd=env["T_CWD"], text=True, encoding="utf-8",
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.p.stdout:
            self.lines.put(line.rstrip("\n"))

    def wait_line(self, prefix: str, timeout: float = 60) -> str:
        deadline = time.monotonic() + timeout
        while True:
            for line in self.seen:
                if line.startswith(prefix):
                    return line
            try:
                line = self.lines.get(timeout=max(0.05, deadline - time.monotonic()))
            except queue.Empty:
                line = None
            if line is not None:
                self.seen.append(line)
                if line.startswith(prefix):
                    return line
            if time.monotonic() > deadline or (line is None and self.p.poll() is not None and self.lines.empty()):
                raise AssertionError(f"no apareció {prefix!r}; salida: {self.seen}; código: {self.p.poll()}")

    def finish(self, timeout: float = 90) -> int:
        try:
            code = self.p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.p.kill()
            time.sleep(0.3)
            while not self.lines.empty():
                self.seen.append(self.lines.get())
            raise AssertionError(f"el proceso auxiliar no terminó en {timeout} s; salida: {self.seen}")
        while not self.lines.empty():
            self.seen.append(self.lines.get())
        return code

    def kill(self):
        if self.p.poll() is None:
            self.p.kill()
        self.p.wait(timeout=10)


class World:
    """Datos, HOME y AGIX_MCP_HOME temporales + los procesos auxiliares lanzados."""

    def __init__(self, tmp_path: Path, with_data: bool = True):
        self.tmp = tmp_path
        self.home = tmp_path / "home"
        self.agix_home = tmp_path / "agixhome"
        self.cwd = tmp_path / "cwd"
        self.data = tmp_path / "data"
        for d in (self.home, self.agix_home, self.cwd, self.data):
            d.mkdir(exist_ok=True)
        self.with_data = with_data
        self.release = tmp_path / "release"
        self.procs: list[Proc] = []

    def env(self, **extra) -> dict:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("AGIX_", "CLAUDE_PROJECT"))}
        env.update(PYTHONPATH=str(ROOT), PYTHONIOENCODING="utf-8", HOME=str(self.home),
                   USERPROFILE=str(self.home), AGIX_MCP_HOME=str(self.agix_home), T_CWD=str(self.cwd),
                   T_RELEASE=str(self.release))
        if self.with_data:
            env["AGIX_MCP_DATA"] = str(self.data)
        env.update({k: str(v) for k, v in extra.items()})
        return env

    def spawn(self, code: str, **env) -> Proc:
        p = Proc(code, self.env(**env))
        self.procs.append(p)
        return p

    def hold_lock(self, folder: Path) -> Proc:
        p = self.spawn(f"""
            import storage
            with storage.lock(Path(r"{folder}")):
                print("LOCKED", flush=True)
                t = time.time()
                while not os.path.exists(os.environ["T_RELEASE"]) and time.time() - t < 80:
                    time.sleep(0.05)
            print("RELEASED", flush=True)
        """)
        p.wait_line("LOCKED")
        return p

    def close(self):
        for p in self.procs:
            p.kill()


@pytest.fixture()
def world(tmp_path):
    w = World(tmp_path)
    yield w
    w.close()


def memoria(data: Path) -> list[dict]:
    return json.loads((data / "memoria.json").read_text(encoding="utf-8"))["experiencias"]


RECORD = """
import server
r = server.agix_memory_record("{situation}", "decision", "resultado", True)
print("OK", flush=True)
"""

RECORD_O_ERROR = """
import server
try:
    server.agix_memory_record("{situation}", "decision", "resultado", True)
    print("OK", flush=True)
except Exception as e:
    print("ERR " + type(e).__name__ + ": " + str(e)[:150], flush=True)
"""


def en_hilo(fn, *args):
    out = {}

    def run():
        try:
            out["r"] = fn(*args)
        except BaseException as e:  # noqa: BLE001
            out["e"] = e

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t, out


class Puerta:
    """Doble de una llamada lenta: avisa de que ha entrado y espera a que el test la abra."""

    def __init__(self):
        self.entered = threading.Event()
        self.gate = threading.Event()

    def esperar(self):
        self.entered.set()
        self.gate.wait(45)  # plazo de seguridad: nunca cuelga la suite


# El servidor en proceso de estos tests (fixture `server`) usa la carpeta de datos temporal de
# conftest; los procesos auxiliares comparten esa misma carpeta.

def mundo_con(server, tmp_path) -> World:
    w = World(tmp_path)
    w.data = Path(server.DATA_DIR)
    return w


# ================================================================== 3.1 llamada pura lenta

@pytest.mark.slow
def test_una_llamada_pura_lenta_no_impide_arrancar_ni_usar_la_memoria_a_otra_sesion(server, tmp_path, monkeypatch):
    import nashpy
    w = mundo_con(server, tmp_path)
    puerta = Puerta()

    class JuegoLento:
        def __init__(self, a, b):
            pass

        def support_enumeration(self):
            puerta.esperar()
            return iter(())

    monkeypatch.setattr(nashpy, "Game", JuegoLento)
    hilo, out = en_hilo(server.agix_nash_equilibria, [[1]], [[1]])
    try:
        assert puerta.entered.wait(30), "la llamada lenta no llegó a empezar"
        t0 = time.monotonic()
        otra = w.spawn(RECORD.format(situation="desde otra sesion"))  # arranque (import) + herramienta de almacenamiento
        assert otra.finish() == 0, otra.seen
        assert "OK" in otra.seen
        assert time.monotonic() - t0 < 60
        assert hilo.is_alive(), "la llamada lenta ya había terminado: el test no mide nada"
        assert [e["entrada"] for e in memoria(w.data)] == ["desde otra sesion"]
    finally:
        puerta.gate.set()
        w.close()
    hilo.join(30)
    assert not hilo.is_alive() and "e" not in out, out


@pytest.mark.slow
def test_dentro_de_una_sesion_las_llamadas_siguen_ejecutandose_de_una_en_una(server, monkeypatch):
    """No se introduce paralelismo dentro de la sesión: harmony espera a que acabe la llamada lenta
    (decisión pendiente de consulta; ver EVIDENCIAS)."""
    import nashpy
    puerta = Puerta()

    class JuegoLento:
        def __init__(self, a, b):
            pass

        def support_enumeration(self):
            puerta.esperar()
            return iter(())

    monkeypatch.setattr(nashpy, "Game", JuegoLento)
    lenta, out_lenta = en_hilo(server.agix_nash_equilibria, [[1]], [[1]])
    try:
        assert puerta.entered.wait(30)
        rapida, out_rapida = en_hilo(server.agix_harmony, 0.5, 0.5, 0.5)
        rapida.join(1.0)
        assert rapida.is_alive(), "harmony se ejecutó a la vez que la llamada lenta"
    finally:
        puerta.gate.set()
    rapida.join(30)
    lenta.join(30)
    assert not rapida.is_alive() and not lenta.is_alive()
    assert "r" in out_rapida and "e" not in out_lenta


# ================================================================== 3.2 solo lectura

@pytest.mark.slow
def test_una_herramienta_de_solo_lectura_en_memoria_no_retiene_el_bloqueo(server, tmp_path, monkeypatch):
    w = mundo_con(server, tmp_path)
    server.agix_memory_record("semilla", "d", "o", True)
    puerta = Puerta()
    original = server._exp_dict

    def lento(e):
        puerta.esperar()
        return original(e)

    monkeypatch.setattr(server, "_exp_dict", lento)
    hilo, out = en_hilo(server.agix_memory_recent, 1)
    try:
        assert puerta.entered.wait(30)
        otra = w.spawn(RECORD.format(situation="mientras se lee"))
        assert otra.finish() == 0, otra.seen
        assert "OK" in otra.seen
        assert hilo.is_alive()
    finally:
        puerta.gate.set()
        w.close()
    hilo.join(30)
    assert "e" not in out, out


# ================================================================== 3.3 escritura: sigue siendo exclusiva

@pytest.mark.slow
def test_una_herramienta_que_escribe_retiene_el_bloqueo_y_otra_sesion_recibe_el_error_transitorio(
        server, tmp_path, monkeypatch):
    w = mundo_con(server, tmp_path)
    puerta = Puerta()
    original = server._save_memory

    def lento():
        puerta.esperar()  # dentro del bloqueo, a medio guardar
        original()

    monkeypatch.setattr(server, "_save_memory", lento)
    hilo, out = en_hilo(server.agix_memory_record, "la que escribe", "d", "o", True)
    try:
        assert puerta.entered.wait(30)
        otra = w.spawn(RECORD_O_ERROR.format(situation="la que espera"), T_LOCK="1.5")
        assert otra.finish() == 0, otra.seen
        err = [x for x in otra.seen if x.startswith("ERR")]
        assert err and "transitorio" in err[0], otra.seen
    finally:
        puerta.gate.set()
    hilo.join(30)
    assert "e" not in out, out
    despues = w.spawn(RECORD.format(situation="tras liberar"))
    try:
        assert despues.finish() == 0, despues.seen
    finally:
        w.close()
    assert sorted(e["entrada"] for e in memoria(w.data)) == ["la que escribe", "tras liberar"]


# ================================================================== 3.4 consistencia

@pytest.mark.slow
def test_dos_procesos_que_escriben_a_la_vez_dejan_la_memoria_consistente(tmp_path):
    w = World(tmp_path)
    code = """
        import server
        tag = os.environ["T_TAG"]
        print("READY", flush=True)
        t = time.time()
        while not os.path.exists(os.environ["T_RELEASE"]) and time.time() - t < 60:
            time.sleep(0.01)
        for i in range(12):
            server.agix_memory_record(f"{tag}-{i}", "d", "o", True)
            server.agix_decision_record(f"{tag}-{i}", True)
        print("DONE", flush=True)
    """
    try:
        a = w.spawn(code, T_TAG="a")
        b = w.spawn(code, T_TAG="b")
        a.wait_line("READY")
        b.wait_line("READY")
        w.release.write_text("go")  # los dos empiezan a escribir a la vez
        assert a.finish() == 0 and b.finish() == 0, (a.seen, b.seen)
    finally:
        w.close()
    eps = memoria(w.data)
    assert len(eps) == 24 and len({e["timestamp"] for e in eps}) == 24
    assert sorted(e["entrada"] for e in eps) == sorted(f"{t}-{i}" for t in "ab" for i in range(12))
    decisions = json.loads((w.data / "metacognicion.json").read_text(encoding="utf-8"))["decisions"]
    assert len(decisions) == 24 and len({d["timestamp"] for d in decisions}) == 24
    assert not list(w.data.glob("*.tmp")), "quedaron archivos temporales de escritura"


# ================================================================== 3.5 arranque con el bloqueo ocupado

ARRANQUE_OCUPADO = """
t0 = time.time()
import server
print("IMPORTED %.1f" % (time.time() - t0), flush=True)
print("DEFERRED " + ",".join(server._DEFERRED_STARTUP), flush=True)
server.agix_harmony(0.5, 0.5, 0.5)
print("PURE-OK", flush=True)
try:
    server.agix_memory_record("durante el bloqueo", "d", "o", True)
    print("MEM-OK", flush=True)
except Exception as e:
    print("MEM-ERR " + str(e)[:150], flush=True)
t = time.time()
while not os.path.exists(os.environ["T_RELEASE"]) and time.time() - t < 60:
    time.sleep(0.05)
server.agix_memory_record("tras liberar", "d", "o", True)
print("MEM-OK2", flush=True)
print("DEFERRED2 " + ",".join(server._DEFERRED_STARTUP), flush=True)
print("DREAMS %d" % server.agix_dreams_recent(5)["total"], flush=True)
print("NARRATIVE-OFF %s %s" % (server.NARRATIVE_OFF, type(server._narrative).__name__), flush=True)
nid = server.agix_narrative_store("texto de prueba tras el arranque aplazado")["id"]
print("NARRATIVE-OK", flush=True)
print("BACKUPS " + ",".join(sorted(p.name for p in (server.DATA_DIR / "backups").iterdir())), flush=True)
print("DONE", flush=True)
"""


@pytest.mark.slow
def test_el_servidor_arranca_con_el_bloqueo_ocupado_y_completa_el_arranque_despues(tmp_path):
    w = World(tmp_path)
    try:
        previo = w.spawn("""
            import server
            server.agix_dream_record("un sueño previo", "alegria", 0.5)
            print("OK", flush=True)
        """)
        assert previo.finish() == 0, previo.seen
        if (w.data / "backups").exists():
            shutil.rmtree(w.data / "backups")  # sin copia de hoy: la copia aplazada tiene que crearla

        holder = w.hold_lock(w.data)
        helper = w.spawn(ARRANQUE_OCUPADO)
        imp = helper.wait_line("IMPORTED", timeout=60)
        assert float(imp.split()[1]) < 30, imp                    # arrancó sin esperar los 15 s del bloqueo
        assert "datos" in helper.wait_line("DEFERRED")            # y dejó la tarea aplazada
        helper.wait_line("PURE-OK")                               # una herramienta pura funciona
        assert "transitorio" in helper.wait_line("MEM-ERR", timeout=60)   # la de almacenamiento: error transitorio
        w.release.write_text("go")                                # se libera el bloqueo
        assert holder.finish() == 0
        helper.wait_line("MEM-OK2", timeout=60)
        assert helper.wait_line("DEFERRED2").strip() == "DEFERRED2"   # nada pendiente
        assert helper.wait_line("DREAMS") == "DREAMS 1"           # los sueños se cargaron en el primer _sync
        assert helper.wait_line("NARRATIVE-OFF") == "NARRATIVE-OFF None AutonarrativeCore"
        helper.wait_line("NARRATIVE-OK")
        assert helper.wait_line("BACKUPS").strip() != "BACKUPS"   # la copia diaria aplazada se hizo
        helper.wait_line("DONE")
        assert helper.finish() == 0, helper.seen
    finally:
        w.close()
    assert sorted(e["entrada"] for e in memoria(w.data)) == ["tras liberar"]


@pytest.mark.slow
def test_el_servidor_arranca_con_la_qualia_global_ocupada_y_la_prepara_despues(tmp_path):
    w = World(tmp_path, with_data=False)  # sin AGIX_MCP_DATA: Qualia global en AGIX_MCP_HOME/qualia
    qualia = w.agix_home / "qualia"
    qualia.mkdir()
    # Qualia heredada de la raíz de la memoria global: la preparación (aplazada) la copia a qualia/
    (w.agix_home / "qualia_config.json").write_text('{"nombre": "Heredada"}', encoding="utf-8")
    try:
        holder = w.hold_lock(qualia)
        helper = w.spawn("""
            t0 = time.time()
            import server
            print("IMPORTED %.1f" % (time.time() - t0), flush=True)
            print("SHARED %s" % server.QUALIA_SHARED, flush=True)
            print("DEFERRED " + ",".join(server._DEFERRED_STARTUP), flush=True)
            server.agix_harmony(0.5, 0.5, 0.5)
            print("PURE-OK", flush=True)
            try:
                server.agix_memory_recent(1)
                print("MEM-OK", flush=True)
            except Exception as e:
                print("MEM-ERR " + str(e)[:150], flush=True)
            t = time.time()
            while not os.path.exists(os.environ["T_RELEASE"]) and time.time() - t < 60:
                time.sleep(0.05)
            server.agix_memory_recent(1)
            print("DEFERRED2 " + ",".join(server._DEFERRED_STARTUP), flush=True)
            print("DONE", flush=True)
        """)
        assert float(helper.wait_line("IMPORTED", timeout=60).split()[1]) < 30
        assert helper.wait_line("SHARED") == "SHARED True"
        assert helper.wait_line("DEFERRED").strip() == "DEFERRED qualia"
        helper.wait_line("PURE-OK")
        assert "transitorio" in helper.wait_line("MEM-ERR", timeout=60)
        w.release.write_text("go")
        assert holder.finish() == 0
        assert helper.wait_line("DEFERRED2").strip() == "DEFERRED2"
        helper.wait_line("DONE")
        assert helper.finish() == 0, helper.seen
    finally:
        w.close()
    assert (qualia / "qualia_config.json").is_file()  # la preparación aplazada de la Qualia se hizo


@pytest.mark.slow
def test_el_arranque_sin_bloqueo_ocupado_no_aplaza_nada(tmp_path):
    w = World(tmp_path)
    try:
        p = w.spawn("""
            import server
            print("DEFERRED [" + ",".join(server._DEFERRED_STARTUP) + "]", flush=True)
        """)
        assert p.finish() == 0, p.seen
        assert "DEFERRED []" in p.seen
    finally:
        w.close()


@pytest.mark.slow
def test_storage_lock_lee_el_plazo_al_llamar(tmp_path):
    """El plazo por defecto ya no se fija al definir la función: cambiar storage.LOCK_TIMEOUT surte efecto."""
    w = World(tmp_path)
    try:
        holder = w.hold_lock(w.data)
        p = w.spawn(f"""
            t = time.time()
            try:
                with storage.lock(Path(r"{w.data}")):
                    print("TOMADO", flush=True)
            except storage.StorageBusy:
                print("OCUPADO %.1f" % (time.time() - t), flush=True)
        """, T_LOCK="1")
        assert p.finish() == 0, p.seen
        espera = float([x for x in p.seen if x.startswith("OCUPADO")][0].split()[1])
        assert 0.8 <= espera < 8, espera
    finally:
        w.release.write_text("go")
        w.close()
