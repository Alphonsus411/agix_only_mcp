import importlib
import inspect
import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session", autouse=True)
def _esquemas_de_herramientas_una_vez_por_sesion():
    """El fixture `server` reimporta server.py en cada test, y cada reimportación registraba de
    nuevo las 42 herramientas: el SDK de MCP genera con pydantic el modelo y el esquema JSON de
    cada una (~140 ms de los ~200 que cuesta reimportar, medido en Windows). Son siempre los
    mismos, porque server.py no cambia durante la sesión: se generan una vez y en las
    reimportaciones se reutilizan, cambiando solo la función, que sí es nueva en cada una.

    La clave incluye la firma y el docstring, así que una herramienta distinta nunca reutiliza el
    esquema de otra. Solo afecta a los tests que importan server.py dentro de pytest; los que lo
    arrancan como proceso aparte (prueba de humo por stdio) registran las herramientas como
    siempre. test_tool_schema_cache.py comprueba que el resultado es idéntico al del SDK."""
    from mcp.server.mcpserver.tools.base import Tool

    original = Tool.__dict__["from_function"]
    generar = original.__func__
    cache: dict = {}

    def from_function(cls, fn, *args, **kwargs):
        clave = (fn.__module__, fn.__qualname__, str(inspect.signature(fn)), fn.__doc__,
                 repr(args), repr(sorted(kwargs.items())))
        tool = cache.get(clave)
        if tool is None:
            tool = cache[clave] = generar(cls, fn, *args, **kwargs)
            return tool
        return tool.model_copy(update={"fn": fn})

    from_function.generar_sin_cache = generar  # para comparar en test_tool_schema_cache.py
    Tool.from_function = classmethod(from_function)
    try:
        yield cache
    finally:
        Tool.from_function = original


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
