"""Hook Stop de Claude Code: guarda las improntas de la sesión y registra en la Qualia global la
emoción del turno. Las reglas de ambas están en turnos.py.

Uso (lo invoca Claude Code; recibe el JSON del evento por stdin):
    python agix_stop.py

A diferencia de agix_context.py, este hook ESCRIBE, en dos pasos independientes (si uno falla, el
otro se hace igual):
1. Improntas: rechazos, permisos denegados, interrupciones y turnos en rojo de toda la sesión, en
   improntas.json de la memoria del proyecto, dentro de su bloqueo.
2. Emoción del turno, con la misma función que la herramienta agix_qualia_experience del servidor
   (mismo bloqueo de la carpeta de Qualia y misma sincronización con las demás sesiones). Solo si
   el turno tiene emoción y han pasado al menos MIN_INTERVAL segundos desde la última.
El bloqueo de la memoria se suelta antes de importar el servidor: nunca se toman los dos en orden
inverso al fijado (proyecto y después Qualia).

Nunca bloquea ni imprime nada: cualquier error se silencia (un hook no debe romper la sesión).
Se desactiva con AGIX_STOP_HOOK=0.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(Path(__file__).resolve().parent))

MIN_INTERVAL = 60.0          # segundos entre dos experiencias registradas por el hook
THROTTLE_FILE = ".stop_hook.json"
SUMMARY_CHARS = 160
IMPRONTAS_FILE = "improntas.json"


def read_entries(transcript: Path) -> list[dict]:
    """Entradas del transcript. Se separa solo por \\n: un texto puede llevar U+2028 y similares."""
    entries = []
    for line in transcript.read_text(encoding="utf-8", errors="replace").split("\n"):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            entries.append(entry)
    return entries


def save_improntas(data_dir: Path, cwd: str | None, entries: list[dict]) -> None:
    import memory_scope
    import storage
    import turnos

    start = Path(cwd or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    events = turnos.improntas(entries, memory_scope.project_root(start))
    if not events:
        return
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / IMPRONTAS_FILE
    with storage.lock(data_dir):
        missing = object()
        state = storage.read_json(path, missing)
        if state is not missing and not turnos.valido(state):
            storage.quarantine(path, "no tiene la forma de las improntas")
            if path.exists():
                return  # no se pudo apartar: no se pisa
            state = missing
        state = {"improntas": [], "vistos": []} if state is missing else state
        seen = set(state["vistos"])
        if any(event["id"] not in seen for event in events):
            storage.write_json(path, turnos.acumular(state, events))


def build_experience(project: str, turn: dict) -> tuple[str, float, str]:
    import agix_context  # solo para reutilizar la redacción de credenciales

    summary = " ".join(turn["text"].split())[:SUMMARY_CHARS] or "sin resumen"
    event = agix_context._redact_context(f"Turno en {project}: {summary}")
    charge = min(0.2 + 0.05 * turn["mutating"], 0.5)
    return event, round(charge, 2), turn["emotion"]


def _throttled(qualia_dir: Path, now: float) -> bool:
    path = qualia_dir / THROTTLE_FILE
    try:
        last = float(json.loads(path.read_text(encoding="utf-8")).get("last", 0))
    except Exception:
        last = 0.0
    return now - last < MIN_INTERVAL


def _mark(qualia_dir: Path, now: float) -> None:
    (qualia_dir / THROTTLE_FILE).write_text(json.dumps({"last": now}), encoding="utf-8")


def live_turn(project: str, qdir: Path, entries: list[dict]) -> None:
    import turnos

    turn = turnos.ultimo_turno(entries)
    now = time.time()
    if not turn["emotion"] or _throttled(qdir, now):
        return
    event, charge, emotion = build_experience(project, turn)
    # Importar el servidor es lo caro (numpy + AGIX); se hace solo si hay algo que registrar.
    with contextlib.redirect_stdout(io.StringIO()):
        import server

        # La procedencia es la memoria del payload (project), no la del proceso donde se importa el
        # servidor: pueden diferir si el cwd del proceso no es el del evento.
        with server.qualia_origin(project):
            server.agix_qualia_experience(event, charge, emotion)
    _mark(qdir, now)


def main() -> int:
    if os.environ.get("AGIX_STOP_HOOK") == "0":
        return 0
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        if not isinstance(payload, dict):
            return 0
        import memory_scope

        cwd = payload.get("cwd") or None
        scope = memory_scope.resolve(cwd)
        qdir = memory_scope.qualia_dir(scope)
        transcript = payload.get("transcript_path")
        if not scope.enabled or qdir is None or not transcript or not Path(transcript).is_file():
            return 0
        entries = read_entries(Path(transcript))
    except Exception:
        return 0
    try:
        save_improntas(scope.data_dir, cwd, entries)
    except Exception:
        pass
    try:
        live_turn(scope.name, qdir, entries)
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
