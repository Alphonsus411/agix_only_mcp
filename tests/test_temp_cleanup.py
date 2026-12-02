"""Los tests no dejan carpetas en el directorio temporal del sistema.

Antes se quedaba una por cada test con servidor: en un PC se acumularon más de 19.000 en %TEMP%
y la suite iba cada vez más lenta. Aquí se ejecuta una tanda pequeña de tests en otro proceso,
con el directorio temporal apuntando a una carpeta propia, y se comprueba que queda vacía de
carpetas de AGIX. La tanda cubre cada forma de crear servidores en los tests: el fixture server
(también con restart), los dos fixtures arrancar de las pruebas de SQLite (uno con la autonarrativa
desactivada) y el hook sin datos.
"""
import os
import subprocess
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent
TANDA = [
    "test_server_time.py",  # server y restart
    "test_sqlite_resilience.py::test_el_servidor_sigue_funcionando_y_guarda_nuevas_experiencias",
    "test_sqlite_file_resilience.py::"
    "test_base_con_bytes_basura_se_aparta_y_se_restaura_la_ultima_copia_valida",
    # Con la autonarrativa desactivada, _narrative es un sustituto que lanza con cualquier
    # atributo: la limpieza no debe romperse ahí.
    "test_sqlite_file_resilience.py::test_el_resto_del_mcp_funciona_con_la_autonarrativa_desactivada",
    "test_hooks.py::test_sin_datos_no_imprime_nada",
]


def test_una_tanda_de_tests_no_deja_carpetas_en_temp(tmp_path):
    temp = tmp_path / "temp"
    temp.mkdir()
    env = dict(os.environ, TMP=str(temp), TEMP=str(temp), TMPDIR=str(temp))
    env.pop("AGIX_MCP_DATA", None)
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
         "--basetemp", str(tmp_path / "basetemp"), *[str(TESTS / t) for t in TANDA]],
        cwd=TESTS.parent, env=env, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=300)
    assert proc.returncode == 0, proc.stdout[-3000:] + proc.stderr[-2000:]
    assert "7 passed" in proc.stdout, proc.stdout[-1000:]
    restos = sorted(p.name for p in temp.iterdir() if p.name.startswith("agix"))
    assert restos == []
