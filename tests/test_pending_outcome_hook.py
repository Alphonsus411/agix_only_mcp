"""Resultado pendiente en el hook de contexto: fuera del porcentaje, sin contar como error repetido
y marcado con ⏳. El hook lee el registro tal como lo deja el servidor (metacognicion.json,
memoria.json y curacion.json), como lo lanza Claude Code: subproceso + stdin JSON."""
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "hooks" / "agix_context.py"


def _run(mode: str, payload: dict | None = None):
    proc = subprocess.run([sys.executable, str(SCRIPT), mode], input=json.dumps(payload or {}),
                          capture_output=True, text=True, encoding="utf-8", env=dict(os.environ),
                          timeout=30)
    assert proc.returncode == 0, proc.stderr
    if not proc.stdout.strip():
        return ""
    return json.loads(proc.stdout)["hookSpecificOutput"]["additionalContext"]


def _id_decision(server, accion) -> str:
    return next(r["id"] for r in server.agix_metacognition_state(recent=100)["recent"]
                if r["action"] == accion)


def test_la_coherencia_del_hook_deja_fuera_a_las_pendientes(server):
    server.agix_decision_record("probar antes de subir", True)
    server.agix_decision_record("subir sin probar", False)
    server.agix_decision_record("esperar la revisión del PR", None)
    ctx = _run("session")
    assert "Coherencia: 1/2 decisiones acertadas (50%)" in ctx  # con la pendiente como fallo: 1/3
    assert "⏳" in ctx and "esperar la revisión del PR" in ctx


def test_solo_pendientes_no_dan_porcentaje_ni_rompen_el_hook(server):
    server.agix_decision_record("esperar la revisión del PR", None, lesson="resultado pendiente")
    ctx = _run("session")  # _run exige código de salida 0: sin dividir por cero
    assert "⏳" in ctx
    assert "0/0" not in ctx and "%" not in ctx and "nan" not in ctx.lower()


def test_dos_pendientes_de_la_misma_accion_no_son_errores_repetidos(server):
    server.agix_decision_record("desplegar el viernes", None)
    server.agix_decision_record("desplegar el viernes", None)
    assert "Errores repetidos" not in _run("session")
    server.agix_decision_record("desplegar el viernes", False)
    server.agix_decision_record("desplegar el viernes", False)
    assert "Errores repetidos (evitar): desplegar el viernes" in _run("session")


def test_las_lecciones_recientes_marcan_la_pendiente(server):
    server.agix_decision_record("probar antes de subir", True, lesson="detecta fallos pronto")
    server.agix_decision_record("esperar la revisión del PR", None, lesson="resultado pendiente")
    ctx = _run("session")
    assert "- ⏳ esperar la revisión del PR: resultado pendiente" in ctx
    assert "- ✓ probar antes de subir: detecta fallos pronto" in ctx
    assert "✗ esperar la revisión del PR" not in ctx


def test_fijar_el_resultado_se_ve_en_el_hook(server):
    server.agix_decision_record("probar antes de subir", True)
    server.agix_decision_record("esperar la revisión del PR", None)
    did = _id_decision(server, "esperar la revisión del PR")
    assert "Coherencia: 1/1 decisiones acertadas (100%)" in _run("session")
    server.agix_outcome_update(did, False, reason="el PR se cerró sin fusionar")
    ctx = _run("session")
    assert "Coherencia: 1/2 decisiones acertadas (50%)" in ctx
    assert "⏳" not in ctx
    server.agix_outcome_update(did, None, reason="se reabrió")
    assert "Coherencia: 1/1 decisiones acertadas (100%)" in _run("session")


def test_el_hook_cuenta_todo_el_historial_y_la_revision_solo_lo_vigente(server):
    """Decisión de diseño: una decisión retirada sigue en la coherencia del hook (36/40 frente a
    35/39 de la revisión) y las pendientes quedan fuera de las dos."""
    server.agix_decision_record("probar antes de subir", True)
    server.agix_decision_record("subir sin probar", False)
    server.agix_decision_record("esperar la revisión del PR", None)
    server.agix_memory_retire([_id_decision(server, "subir sin probar")], reason="obsoleta")
    assert "Coherencia: 1/2 decisiones acertadas (50%)" in _run("session")
    r = server.agix_decision_review()
    assert (r["successes"], r["errors"]) == (1, 0)


def test_los_recuerdos_del_prompt_marcan_decisiones_y_episodios_pendientes(server):
    server.agix_decision_record("migrar el indexador vectorial a Azure", None,
                                lesson="resultado pendiente de la migración")
    server.agix_memory_record("migración del indexador vectorial en Azure", "esperar la validación",
                              "aún no se sabe si funciona", None)
    ctx = _run("prompt", {"prompt": "Seguimos con la migración del indexador vectorial en Azure"})
    assert "[decisión ⏳] migrar el indexador vectorial a Azure" in ctx
    assert "[episodio ⏳] migración del indexador vectorial en Azure" in ctx
    assert "✗" not in ctx
