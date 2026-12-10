import gc
import importlib
import inspect
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session", autouse=True)
def _esquemas_de_herramientas_una_vez_por_sesion():
    """El fixture `server` reimporta server.py en cada test, y cada reimportación registraba de
    nuevo las 43 herramientas: el SDK de MCP genera con pydantic el modelo y el esquema JSON de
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
            tool = generar(cls, fn, *args, **kwargs)
            # Sin la función: si el caché la guardara, retendría hasta el final de la sesión el
            # primer server.py importado, con su base SQLite abierta (en Windows no se podría
            # borrar su carpeta temporal).
            cache[clave] = tool.model_copy(update={"fn": None})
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
def carpeta_temporal():
    """Crea carpetas en el directorio temporal del sistema y las borra al terminar el test.

    Antes, cada test con servidor dejaba la suya: en un PC se acumularon más de 19.000 en %TEMP%
    y la suite iba cada vez más lenta. Un server.py importado mantiene abierta su base SQLite, y
    en Windows eso impide borrar la carpeta: quien importe el servidor lo apunta con soltar() y
    aquí se cierran sus conexiones antes de borrar (los fixtures que dependen de este terminan
    antes que él). test_temp_cleanup.py comprueba que no queda ninguna."""
    temporales = _Temporales()
    yield temporales
    temporales.borrar()


class _Temporales:
    def __init__(self):
        self.carpetas: list[Path] = []
        self.servidores: list = []

    def crear(self, prefix: str) -> Path:
        carpeta = Path(tempfile.mkdtemp(prefix=prefix))
        self.carpetas.append(carpeta)
        return carpeta

    def soltar(self, mod) -> None:
        """Apunta un server.py importado: al terminar se cierran sus bases SQLite. El test aún
        lo tiene referenciado cuando terminan los fixtures, así que no basta con recogerlo."""
        if mod is not None:
            self.servidores.append(mod)

    def borrar(self) -> None:
        for mod in self.servidores:
            for obj in (getattr(mod, "_narrative", None),
                        getattr(getattr(mod, "_metacog", None), "autonarrative", None)):
                try:
                    # Con la autonarrativa desactivada, _narrative es un sustituto que lanza
                    # InputError con cualquier atributo (getattr con valor por defecto solo
                    # cubre AttributeError).
                    conn = getattr(obj, "conn", None)
                    if conn is not None:
                        conn.close()
                except Exception:
                    pass
        self.servidores.clear()
        gc.collect()  # conexiones de importaciones anteriores (restart) que ya no usa nadie
        for carpeta in self.carpetas:
            shutil.rmtree(carpeta, ignore_errors=True)


@pytest.fixture()
def server(monkeypatch, carpeta_temporal):
    """Importa server.py con un directorio de datos temporal y propio (se borra al terminar)."""
    data = str(carpeta_temporal.crear("agixmcp-test-"))
    monkeypatch.setenv("AGIX_MCP_DATA", data)
    monkeypatch.syspath_prepend(str(ROOT))
    cwd = os.getcwd()
    sys.modules.pop("server", None)
    mod = importlib.import_module("server")
    yield mod
    os.chdir(cwd)
    carpeta_temporal.soltar(mod)
    carpeta_temporal.soltar(sys.modules.pop("server", None))  # por si el test lo reimportó


@pytest.fixture()
def restart():
    """Simula un reinicio del servidor MCP con el mismo directorio de datos."""
    return importlib.reload
