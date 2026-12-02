"""Qué tests son lentos (marca slow) y que la tanda rápida, pytest -m "not slow", los deja fuera.

La lista es explícita a propósito, como el catálogo de herramientas de la prueba de humo: salen de
medir en Windows los tests que tardan ~1 s o más. Marcar o desmarcar uno exige actualizarla.
"""
from pathlib import Path

import pytest

LENTOS = {
    "test_storage_lock_scope.py::"
    "test_el_servidor_arranca_con_el_bloqueo_ocupado_y_completa_el_arranque_despues",
    "test_storage_lock_scope.py::"
    "test_una_herramienta_que_escribe_retiene_el_bloqueo_y_otra_sesion_recibe_el_error_transitorio",
    "test_storage_lock_scope.py::"
    "test_el_servidor_arranca_con_la_qualia_global_ocupada_y_la_prepara_despues",
    "test_storage_lock_scope.py::test_dos_procesos_que_escriben_a_la_vez_dejan_la_memoria_consistente",
    "test_storage_lock_scope.py::test_una_herramienta_de_solo_lectura_en_memoria_no_retiene_el_bloqueo",
    "test_storage_lock_scope.py::"
    "test_una_llamada_pura_lenta_no_impide_arrancar_ni_usar_la_memoria_a_otra_sesion",
    "test_storage_lock_scope.py::test_storage_lock_lee_el_plazo_al_llamar",
    "test_storage_lock_scope.py::test_el_arranque_sin_bloqueo_ocupado_no_aplaza_nada",
    "test_storage_lock_scope.py::test_dentro_de_una_sesion_las_llamadas_siguen_ejecutandose_de_una_en_una",
    "test_storage.py::test_dos_sesiones_no_se_pisan",
    "test_storage.py::test_registros_simultaneos_no_se_pierden_ni_comparten_id",
    "test_decisions_fagi_nash_ontology.py::test_nash_peor_caso_permitido_responde_dentro_del_margen",
    "test_sqlite_file_resilience.py::test_base_truncada_se_restaura_igual",
    "test_hooks.py::test_stop_limita_la_frecuencia_y_se_puede_desactivar",
    "test_hooks.py::test_stop_registra_turnos_con_cambios",
    "test_hooks.py::test_base_ocupada_se_distingue_de_danada",
    "test_server_limits.py::test_simulate_peor_caso_permitido_es_rapido",
}
# Además, toda la prueba de humo por stdio (pytestmark en el módulo).
MODULOS_LENTOS = {"test_stdio_smoke.py"}


def test_la_marca_slow_esta_registrada(pytestconfig):
    """Sin registrar, pytest solo avisa (PytestUnknownMarkWarning) y una errata en la marca
    pasaría desapercibida."""
    assert any(m.startswith("slow:") for m in pytestconfig.getini("markers"))


def test_los_lentos_son_exactamente_los_medidos(coleccion, pytestconfig):
    if any(".py" in arg for arg in pytestconfig.args):
        pytest.skip("solo se comprueba al recoger la suite completa (sin elegir archivos)")
    lentos, todos = coleccion
    # La colección se guarda antes de que -m / -k deseleccionen: tiene que estar entera también
    # con pytest -m "not slow".
    archivos = {nodo.split("::")[0] for nodo in todos}
    assert archivos == {p.name for p in Path(__file__).parent.glob("test_*.py")}
    de_modulos = {nodo for nodo in todos if nodo.split("::")[0] in MODULOS_LENTOS}
    assert de_modulos, "la prueba de humo por stdio no tiene tests"
    assert lentos == LENTOS | de_modulos
