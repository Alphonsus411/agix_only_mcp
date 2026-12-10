"""Las descripciones de las herramientas, que Claude recibe en cada sesión: cortas y sin sangría.

Criterio: qué hace la herramienta, cómo llamarla bien y qué restricciones evitan errores. Las
fórmulas y el porqué de cada decisión van en un comentario "Detalles" en el código, que Claude no
recibe. Si una herramienta nueva o un cambio no caben en los topes, se acorta la descripción o
se revisa el tope a propósito, no por accidente.
"""
import inspect
import re

TOPE_POR_HERRAMIENTA = 600
TOPE_TOTAL = 14_500  # 14.375 con agix_outcome_update (13.514 al fijarlo en el #15, antes 17.539)
TOPE_INSTRUCCIONES = 1_400  # 1.066 al fijarlo (antes, 3.132), más la línea de la memoria activa


def _descripciones(server) -> dict[str, str]:
    return {t.name: t.description or "" for t in server.server._tool_manager.list_tools()}


def test_ninguna_descripcion_pasa_del_tope(server):
    largas = {n: len(d) for n, d in _descripciones(server).items() if len(d) > TOPE_POR_HERRAMIENTA}
    assert largas == {}


def test_el_total_no_pasa_del_presupuesto(server):
    assert sum(len(d) for d in _descripciones(server).values()) <= TOPE_TOTAL


def test_todas_tienen_descripcion_y_sin_sangria(server):
    """La sangría del docstring no llega a Claude: son espacios que solo ocupan contexto."""
    for nombre, descripcion in _descripciones(server).items():
        assert len(descripcion) >= 40, nombre
        assert descripcion == inspect.cleandoc(descripcion), nombre

def test_las_instrucciones_no_repiten_el_catalogo(server):
    """Las instrucciones del servidor solo llevan lo que cruza varias herramientas: el catálogo ya
    llega con la lista de herramientas."""
    assert len(server.INSTRUCTIONS) <= TOPE_INSTRUCCIONES


def test_las_instrucciones_solo_nombran_herramientas_que_existen(server):
    """Un nombre que ya no existe (renombrada o quitada) confundiría a Claude."""
    nombres = set(_descripciones(server))
    for mencion in set(re.findall(r"agix_[a-z_]+", server.INSTRUCTIONS)):
        if mencion.endswith("_"):  # prefijo, p. ej. agix_qualia_*
            assert any(n.startswith(mencion) for n in nombres), mencion
        else:
            assert mencion in nombres, mencion
