"""El caché de esquemas de herramientas de conftest.py (_esquemas_de_herramientas_una_vez_por_sesion)
no cambia lo que registra el servidor: mismas herramientas, mismos esquemas que generaría el SDK,
y cada reimportación con sus propias funciones."""
import inspect

from mcp.server.mcpserver.tools.base import Tool

N_HERRAMIENTAS = 42  # el catálogo exacto está en test_stdio_smoke.py


def _registradas(mod) -> dict:
    return {t.name: t for t in mod.server._tool_manager.list_tools()}


def _publico(tool: Tool) -> dict:
    return {"name": tool.name, "title": tool.title, "description": tool.description,
            "parameters": tool.parameters, "output_schema": tool.output_schema,
            "is_async": tool.is_async, "context_kwarg": tool.context_kwarg,
            "annotations": tool.annotations, "meta": tool.meta}


def test_esquemas_identicos_a_los_del_sdk_y_funciones_de_esta_importacion(
        server, restart, _esquemas_de_herramientas_una_vez_por_sesion):
    cache = _esquemas_de_herramientas_una_vez_por_sesion
    generar = Tool.from_function.__func__.generar_sin_cache
    for vuelta in range(2):  # la segunda, tras reimportar: ya sale todo del caché
        if vuelta:
            server = restart(server)
        tools = _registradas(server)
        assert len(tools) == N_HERRAMIENTAS
        for name, tool in tools.items():
            # La función registrada es la de esta importación (no la de una anterior).
            assert tool.fn is getattr(server, name), name
            esperado = generar(Tool, tool.fn)
            # El servidor quita los "title" del esquema (test_tool_schemas.py); el resto, igual.
            esperado.parameters = server._schema_without_titles(esperado.parameters)
            esperado.description = inspect.cleandoc(esperado.description)  # test_tool_descriptions.py
            assert _publico(tool) == _publico(esperado), name
    # Una entrada por herramienta: las reimportaciones reutilizan, no añaden.
    assert len(cache) == N_HERRAMIENTAS


def test_una_llamada_por_el_sdk_ejecuta_la_funcion_nueva(server, restart, monkeypatch, tmp_path):
    """Tras reimportar con otra carpeta de datos, una llamada que pasa por el SDK (validación y
    ejecución) llega a la función nueva: informa de la carpeta nueva, no de la anterior."""
    import anyio

    anterior = str(server.DATA_DIR)
    monkeypatch.setenv("AGIX_MCP_DATA", str(tmp_path))
    nuevo = restart(server)
    tool = nuevo.server._tool_manager.get_tool("agix_memory_scope")
    resultado = anyio.run(tool.run, {}, None)
    assert resultado["data_dir"] == str(nuevo.DATA_DIR) != anterior
