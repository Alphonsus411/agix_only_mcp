import importlib
import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# Tests marcados como lentos (los que tardan ~1 s o más, sobre todo porque arrancan procesos reales).
# Para trabajar: pytest -m "not slow". El CI y la comprobación antes de un PR pasan la suite entera.
# test_slow_markers.py fija cuáles son, para que marcar o desmarcar uno no pase desapercibido.
LENTOS_KEY = pytest.StashKey[set]()
TODOS_KEY = pytest.StashKey[set]()


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "slow: tarda ~1 s o más (procesos reales); se excluye con -m 'not slow'")


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config, items):
    # tryfirst: antes de que -m / -k deseleccionen nada, para ver la colección completa.
    config.stash[LENTOS_KEY] = {f"{item.path.name}::{item.name}" for item in items
                                if item.get_closest_marker("slow")}
    config.stash[TODOS_KEY] = {f"{item.path.name}::{item.name}" for item in items}


@pytest.fixture()
def coleccion(request) -> tuple[set, set]:
    """(tests marcados como lentos, todos los tests) de la colección completa de esta ejecución."""
    return request.config.stash[LENTOS_KEY], request.config.stash[TODOS_KEY]


@pytest.fixture(autouse=True)
def _avisos_de_almacenamiento_limpios():
    """storage.problems es estado global del proceso: un test no debe heredar los avisos de otro
    (ni dejar los suyos), o las comprobaciones sobre storage_problems dependen del orden."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    import storage
    storage.problems.clear()
    yield
    storage.problems.clear()


@pytest.fixture()
def server(monkeypatch):
    """Importa server.py con un directorio de datos temporal y propio."""
    data = tempfile.mkdtemp(prefix="agixmcp-test-")
    monkeypatch.setenv("AGIX_MCP_DATA", data)
    monkeypatch.syspath_prepend(str(ROOT))
    cwd = os.getcwd()
    sys.modules.pop("server", None)
    mod = importlib.import_module("server")
    yield mod
    os.chdir(cwd)
    sys.modules.pop("server", None)


@pytest.fixture()
def restart():
    """Simula un reinicio del servidor MCP con el mismo directorio de datos."""
    return importlib.reload
