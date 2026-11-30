import importlib
import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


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
