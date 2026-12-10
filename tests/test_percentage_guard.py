"""Salvaguarda: ningún porcentaje se calcula saltándose el filtro de las pendientes.

AGIX 1.11.1 cuenta un resultado sin "exito" como fallo. Por eso la coherencia solo sale de
`_self_assess()` y las revisiones de decisiones solo de `_review_decisions()`, que son las que
sacan antes las pendientes del registro. Si alguien vuelve a llamar a AGIX directamente desde una
herramienta, una decisión pendiente bajaría la coherencia sin que ningún otro test lo note en esa
ruta nueva.

Cada llamada de AGIX que calcula una coherencia o revisa decisiones tiene su envoltorio:
  - `_self_assess()`: _metacog.self_assess y _metacog.logic.evaluar_coherencia (la primera llama
    a la segunda);
  - `_meta_evaluate()`: _meta.meta_evaluate (comparte el registro y calcula su propia coherencia);
  - `_review_decisions()`: DecisionReviewer y _metacog.review_decisions.

Los nombres de las funciones permitidas están en PERMITIDAS: si se renombran en server.py,
se cambian aquí a propósito.
"""
import ast
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1] / "server.py"

# llamada prohibida -> funciones de server.py donde sí puede estar
PERMITIDAS = {
    "_metacog.self_assess": {"_self_assess"},
    "_metacog.logic.evaluar_coherencia": {"_self_assess"},
    "_meta.meta_evaluate": {"_meta_evaluate"},
    "DecisionReviewer": {"_review_decisions"},
    # El gestor de AGIX crea un DecisionReviewer por dentro (agix_decision_review con
    # store_in_narrative): tiene el mismo riesgo.
    "_metacog.review_decisions": {"_review_decisions"},
}


def _nombre(func: ast.expr) -> str | None:
    partes = []
    while isinstance(func, ast.Attribute):
        partes.append(func.attr)
        func = func.value
    if isinstance(func, ast.Name):
        partes.append(func.id)
        return ".".join(reversed(partes))
    return None


def llamadas_fuera_de_su_sitio(codigo: str) -> list[tuple[int, str, str]]:
    """(línea, llamada, función que la contiene) de cada llamada prohibida fuera de PERMITIDAS."""
    arbol = ast.parse(codigo)
    encontradas = []

    def visitar(nodo, funcion):
        if isinstance(nodo, (ast.FunctionDef, ast.AsyncFunctionDef)):
            funcion = nodo.name
        if isinstance(nodo, ast.Call):
            nombre = _nombre(nodo.func)
            if nombre in PERMITIDAS and funcion not in PERMITIDAS[nombre]:
                encontradas.append((nodo.lineno, nombre, funcion or "<módulo>"))
        for hijo in ast.iter_child_nodes(nodo):
            visitar(hijo, funcion)

    visitar(arbol, None)
    return encontradas


def test_server_solo_llama_a_agix_desde_las_funciones_que_filtran_las_pendientes():
    fuera = llamadas_fuera_de_su_sitio(SERVER.read_text(encoding="utf-8"))
    assert fuera == [], "\n".join(f"server.py:{n}: {c}( dentro de {f}" for n, c, f in fuera)


def test_las_funciones_permitidas_existen_en_server():
    definidas = {n.name for n in ast.walk(ast.parse(SERVER.read_text(encoding="utf-8")))
                 if isinstance(n, ast.FunctionDef)}
    for llamada, funciones in PERMITIDAS.items():
        assert funciones <= definidas, (llamada, funciones - definidas)


# --- el propio detector -------------------------------------------------------------------


def test_el_detector_encuentra_las_cinco_llamadas_en_una_herramienta():
    codigo = (
        "def agix_nueva():\n"
        "    a = _metacog.self_assess()\n"
        "    b = DecisionReviewer(_metacog.logic, x).review(5)\n"
        "    c = _metacog.review_decisions(5)\n"
        "    d = _metacog.logic.evaluar_coherencia()\n"
        "    e = _meta.meta_evaluate(ctx, 'a', {})\n"
    )
    assert llamadas_fuera_de_su_sitio(codigo) == [
        (2, "_metacog.self_assess", "agix_nueva"), (3, "DecisionReviewer", "agix_nueva"),
        (4, "_metacog.review_decisions", "agix_nueva"),
        (5, "_metacog.logic.evaluar_coherencia", "agix_nueva"),
        (6, "_meta.meta_evaluate", "agix_nueva")]


def test_el_detector_permite_las_llamadas_en_sus_funciones():
    codigo = (
        "def _self_assess():\n"
        "    _metacog.logic.evaluar_coherencia()\n"
        "    return _metacog.self_assess()\n"
        "def _meta_evaluate(c, a, r):\n"
        "    return _meta.meta_evaluate(c, a, r)\n"
        "def _review_decisions():\n"
        "    DecisionReviewer(a, b)\n"
        "    _metacog.review_decisions(3)\n"
    )
    assert llamadas_fuera_de_su_sitio(codigo) == []


def test_cada_envoltorio_solo_vale_para_su_llamada():
    """El envoltorio de la revisión no puede calcular coherencias, ni al revés."""
    codigo = (
        "def _review_decisions():\n"
        "    _metacog.self_assess()\n"
        "    _meta.meta_evaluate(c, a, r)\n"
        "def _self_assess():\n"
        "    DecisionReviewer(a, b)\n"
        "def _meta_evaluate(c, a, r):\n"
        "    _metacog.logic.evaluar_coherencia()\n"
    )
    assert [(c, f) for _, c, f in llamadas_fuera_de_su_sitio(codigo)] == [
        ("_metacog.self_assess", "_review_decisions"), ("_meta.meta_evaluate", "_review_decisions"),
        ("DecisionReviewer", "_self_assess"), ("_metacog.logic.evaluar_coherencia", "_meta_evaluate")]


def test_el_detector_ve_las_llamadas_en_funciones_anidadas_y_en_el_modulo():
    codigo = (
        "def _self_assess():\n"
        "    def interna():\n"
        "        return DecisionReviewer(a, b)\n"
        "_metacog.self_assess()\n"
    )
    assert llamadas_fuera_de_su_sitio(codigo) == [
        (3, "DecisionReviewer", "interna"), (4, "_metacog.self_assess", "<módulo>")]


def test_el_detector_no_confunde_otros_metodos_ni_nombres_parecidos():
    codigo = (
        "def f():\n"
        "    otro.self_assess()\n"
        "    _metacog.self_assess_extra()\n"
        "    MiDecisionReviewer()\n"
        "    x = DecisionReviewer\n"
    )
    assert llamadas_fuera_de_su_sitio(codigo) == []
