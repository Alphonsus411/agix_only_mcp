"""Los esquemas de parámetros que Claude recibe con la lista de herramientas: sin los "title" que
añade pydantic (solo repetían el nombre del parámetro) y sin perder nada más."""
import json

from mcp.server.mcpserver.tools.base import Tool


def _titulos(schema, ruta="") -> list[str]:
    """Rutas de las claves "title" que son anotaciones del esquema (no nombres de parámetros)."""
    encontrados = []
    if isinstance(schema, dict):
        for clave, valor in schema.items():
            if clave == "title":
                encontrados.append(ruta or "/")
            elif clave in ("properties", "$defs", "definitions", "patternProperties"):
                for nombre, sub in valor.items():
                    encontrados += _titulos(sub, f"{ruta}/{clave}/{nombre}")
            elif clave not in ("default", "const", "enum", "examples"):
                encontrados += _titulos(valor, f"{ruta}/{clave}")
    elif isinstance(schema, list):
        for i, item in enumerate(schema):
            encontrados += _titulos(item, f"{ruta}/{i}")
    return encontrados


def test_ninguna_herramienta_publica_titulos_en_su_esquema(server):
    tools = server.server._tool_manager.list_tools()
    assert len(tools) == 43
    con_titulos = {t.name: _titulos(t.parameters) for t in tools if _titulos(t.parameters)}
    assert con_titulos == {}


def test_solo_se_quitan_los_titulos(server):
    """Respecto al esquema que genera el SDK, la única diferencia son los "title": mismos
    parámetros, tipos, descripciones, valores por defecto y obligatorios."""
    generar = getattr(Tool.from_function.__func__, "generar_sin_cache", Tool.from_function.__func__)
    quitados = 0
    for tool in server.server._tool_manager.list_tools():
        original = generar(Tool, tool.fn).parameters
        quitados += len(_titulos(original))
        assert tool.parameters == _sin_titulos_de_referencia(original), tool.name
    assert quitados > 43  # el SDK sí los genera: si dejara de hacerlo, este test no probaría nada


def _sin_titulos_de_referencia(schema):
    """Implementación independiente de la del servidor, vía JSON, para comparar."""
    texto = json.dumps(schema)
    datos = json.loads(texto)

    def limpiar(s, nombres=False):
        if isinstance(s, list):
            return [limpiar(x) for x in s]
        if not isinstance(s, dict):
            return s
        if nombres:
            return {k: limpiar(v) for k, v in s.items()}
        return {k: (v if k in ("default", "const", "enum", "examples")
                    else limpiar(v, k in ("properties", "$defs", "definitions", "patternProperties")))
                for k, v in s.items() if k != "title"}

    return limpiar(datos)


def test_un_parametro_llamado_title_y_los_datos_se_conservan(server):
    """También las descripciones de los parámetros: hoy ninguna herramienta las publica en el
    esquema (van en el docstring), pero si se añaden no deben perderse."""
    esquema = {
        "type": "object", "title": "fArguments",
        "properties": {
            "title": {"type": "string", "title": "Title", "description": "Se conserva."},
            "opciones": {"type": "object", "title": "Opciones",
                         "default": {"title": "dato, no anotación"},
                         "examples": [{"title": "también dato"}]},
            "modo": {"enum": ["title", "otro"], "title": "Modo"},
        },
        "$defs": {"title": {"type": "object", "title": "Sub",
                            "properties": {"x": {"type": "integer", "title": "X"}}}},
        "required": ["title"],
    }
    assert server._schema_without_titles(esquema) == {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "Se conserva."},
            "opciones": {"type": "object", "default": {"title": "dato, no anotación"},
                         "examples": [{"title": "también dato"}]},
            "modo": {"enum": ["title", "otro"]},
        },
        "$defs": {"title": {"type": "object", "properties": {"x": {"type": "integer"}}}},
        "required": ["title"],
    }
