"""Argumentos inválidos que antes llegaban al cliente como "Error inesperado del servidor" (porque el
error nacía en una librería o en un KeyError/IndexError/TypeError) y ahora se validan en el punto
de entrada: el cliente recibe un error de argumentos con qué argumento, qué valor y qué se espera.

Un fallo interno equivalente (el mismo tipo de excepción, pero sin que la entrada sea la causa) debe
seguir siendo inesperado, con traceback en el log: no se amplió la captura general de _tool.
"""
import asyncio
import logging

import pytest
from mcp import Client


def call(server, name, args):
    async def run():
        async with Client(server.server) as client:
            return await client.call_tool(name, args)
    return asyncio.run(run())


def text_of(result) -> str:
    return " ".join(getattr(c, "text", "") for c in result.content)


# ------------------------------------------------------------------ entradas de ejemplo válidas

def fuzzy(**over):
    args = {"inputs": {"riesgo": {"value": 7, "range": [0, 10]}, "beneficio": {"value": 3, "range": [0, 10]}},
            "output": {"name": "prioridad", "range": [0, 10]},
            "rules": [{"if": {"riesgo": "alto", "beneficio": "bajo"}, "then": "bajo"},
                      {"if": {"riesgo": "bajo", "beneficio": "alto"}, "then": "alto"}]}
    args.update(over)
    return args


def fuzzy_riesgo(**spec):
    """Solo la entrada 'riesgo', con la regla 'riesgo alto -> alto'."""
    return fuzzy(inputs={"riesgo": spec}, rules=[{"if": {"riesgo": "alto"}, "then": "alto"}])


OPCION = {"nombre": "A", "simetría": 0.5, "coherencia": 0.5, "emotividad": 0.5}
ACCION = {"pro_vida": 0.8, "no_dano": 0.9, "respeto": 0.7}
FAGI = {"task_scores": [0.5], "adaptability_scores": [0.5], "transfer_scores": [0.5]}
CONTEXTO = {"metas": [], "historial": []}
HIPOTESIS = [{"text": "a", "weight": 0.6}, {"text": "b", "weight": 0.4}]

# (herramienta, argumentos, fragmentos que debe contener el mensaje)
CASOS = {
    # ---- agix_fuzzy_infer
    "fuzzy: range de un elemento": (
        "agix_fuzzy_infer", fuzzy_riesgo(value=7, range=[0]),
        ["'range' de la entrada 'riesgo'", "[mínimo, máximo]", "[0]"]),
    "fuzzy: range vacío": (
        "agix_fuzzy_infer", fuzzy_riesgo(value=7, range=[]),
        ["'range' de la entrada 'riesgo'", "[mínimo, máximo]"]),
    "fuzzy: range invertido": (
        "agix_fuzzy_infer", fuzzy_riesgo(value=7, range=[10, 0]),
        ["'range' de la entrada 'riesgo'", "invertido", "[0, 10]"]),
    "fuzzy: entrada sin value": (
        "agix_fuzzy_infer", fuzzy_riesgo(range=[0, 10]),
        ["Falta 'value'", "'riesgo'"]),
    "fuzzy: salida sin name": (
        "agix_fuzzy_infer", fuzzy(output={"range": [0, 10]}),
        ["Falta 'name' en output", "prioridad"]),
    "fuzzy: range de salida de un elemento": (
        "agix_fuzzy_infer", fuzzy(output={"name": "p", "range": [5]}),
        ["'range' de la salida (output)", "[mínimo, máximo]"]),
    "fuzzy: range de salida invertido": (
        "agix_fuzzy_infer", fuzzy(output={"name": "p", "range": [10, 0]}),
        ["'range' de la salida (output)", "invertido"]),
    "fuzzy: sin reglas": (
        "agix_fuzzy_infer", fuzzy(rules=[]),
        ["'rules' necesita al menos una regla"]),
    "fuzzy: regla sin if": (
        "agix_fuzzy_infer", fuzzy(rules=[{"then": "bajo"}]),
        ["La regla 0 (rules)", "'if' y 'then'"]),
    "fuzzy: regla sin then": (
        "agix_fuzzy_infer", fuzzy(rules=[{"if": {"riesgo": "alto"}}]),
        ["La regla 0 (rules)", "'if' y 'then'"]),
    "fuzzy: if vacío": (
        "agix_fuzzy_infer", fuzzy(rules=[{"if": {}, "then": "bajo"}]),
        ["'if' de la regla 0 (rules)", "no vacío"]),
    "fuzzy: if no es un objeto": (
        "agix_fuzzy_infer", fuzzy(rules=[{"if": "riesgo", "then": "bajo"}]),
        ["'if' de la regla 0 (rules)", "'riesgo'"]),
    "fuzzy: entrada que ninguna regla usa": (
        "agix_fuzzy_infer",
        fuzzy(rules=[{"if": {"riesgo": "alto"}, "then": "bajo", "op": "xor"}]),
        ["no aparecen en ninguna regla", "beneficio"]),
    "fuzzy: ninguna regla se activa": (
        "agix_fuzzy_infer",
        fuzzy(inputs={"riesgo": {"value": 5, "range": [0, 10]}, "beneficio": {"value": 5, "range": [0, 10]}},
              rules=[{"if": {"riesgo": "alto", "beneficio": "alto"}, "then": "alto"}]),
        ["No se pudo calcular la salida 'prioridad'", "ninguna regla se activó", "'value'"]),
    "fuzzy: valor extremo sin regla activa": (
        "agix_fuzzy_infer",
        fuzzy(inputs={"riesgo": {"value": 0, "range": [0, 10]}, "beneficio": {"value": 0, "range": [0, 10]}},
              rules=[{"if": {"riesgo": "alto", "beneficio": "alto"}, "then": "alto"}]),
        ["No se pudo calcular la salida", "ninguna regla se activó"]),
    "fuzzy: rangos enormes": (
        "agix_fuzzy_infer", fuzzy_riesgo(value=1, range=[0, 1e300]),
        ["No se pudo calcular la salida", "rangos son demasiado grandes"]),
    # ---- agix_aesthetic_decide
    "estética: criterio de texto": (
        "agix_aesthetic_decide", {"options": [{**OPCION, "simetría": "alta"}]},
        ["'simetría' de la opción 0 (options)", "número", "'alta'"]),
    "estética: criterio nulo": (
        "agix_aesthetic_decide", {"options": [{**OPCION, "coherencia": None}]},
        ["'coherencia' de la opción 0 (options)", "número", "None"]),
    "estética: criterio no numérico en la segunda opción": (
        "agix_aesthetic_decide", {"options": [OPCION, {**OPCION, "emotividad": "mucha"}]},
        ["'emotividad' de la opción 1 (options)", "'mucha'"]),
    # ---- agix_emotion_update
    "emoción: peso con cuatro valores": (
        "agix_emotion_update", {"events": {"amenaza": 1}, "weights": {"amenaza": [0.1, 0.2, 0.3, 0.4]}},
        ["weights['amenaza']", "3 valores", "placer, activación, dominancia", "recibidos 4"]),
    # ---- agix_ethics_judge
    "ética: utilitarian weights no es un objeto": (
        "agix_ethics_judge", {"action": ACCION, "frameworks": [{"type": "utilitarian", "weights": "x"}]},
        ["'weights' del marco 'utilitarian' (frameworks[0])", "{clave: número}", "'x'"]),
    "ética: utilitarian weights con un valor de texto": (
        "agix_ethics_judge",
        {"action": ACCION, "frameworks": [{"type": "utilitarian", "weights": {"no_dano": "mucho"}}]},
        ["'weights' del marco 'utilitarian'", "clave 'no_dano'", "'mucho'"]),
    "ética: deontological rules no es un objeto": (
        "agix_ethics_judge", {"action": ACCION, "frameworks": [{"type": "deontological", "rules": "x"}]},
        ["'rules' del marco 'deontological' (frameworks[0])", "{clave: número}"]),
    "ética: deontological rules con un valor de texto": (
        "agix_ethics_judge",
        {"action": ACCION, "frameworks": [{"type": "deontological", "rules": {"no_dano": "alto"}}]},
        ["'rules' del marco 'deontological'", "clave 'no_dano'", "'alto'"]),
    # ---- agix_intention_evaluate
    "intención: history con texto": (
        "agix_intention_evaluate", {"history": [{"etica": 0.5, "motivacion": 0.5}, {"etica": "x", "motivacion": "y"}]},
        ["'etica' del elemento 1 de 'history'", "número", "'x'"]),
    # ---- agix_meta_evaluate
    "meta: impacto no es un objeto": (
        "agix_meta_evaluate",
        {"context": CONTEXTO, "action": "a", "result": {"exito": True, "impacto": "x"}},
        ["'impacto' de 'result'", "objeto", "'x'"]),
    "meta: historial no es una lista": (
        "agix_meta_evaluate",
        {"context": {"metas": [], "historial": 5}, "action": "a", "result": {"exito": True}},
        ["'historial' de 'context'", "lista", "5"]),
    # ---- agix_memory_timeline
    "timeline: end en el último día del calendario": (
        "agix_memory_timeline", {"start": "2026-01-01", "end": "9999-12-31"},
        ["'end'", "'9999-12-31'", "último día"]),
    # ---- agix_nash_equilibria
    "nash: matriz vacía": (
        "agix_nash_equilibria", {"row_payoffs": []},
        ["row_payoffs debe ser una matriz no vacía"]),
    "nash: matriz irregular": (
        "agix_nash_equilibria", {"row_payoffs": [[1, 2], [3]]},
        ["row_payoffs debe ser rectangular", "fila 1 tiene 1", "fila 0 tiene 2"]),
    "nash: col_payoffs de otra forma": (
        "agix_nash_equilibria", {"row_payoffs": [[1, 2], [3, 4]], "col_payoffs": [[1, 2, 3], [4, 5, 6]]},
        ["col_payoffs debe tener la misma forma que row_payoffs (2×2)", "2×3"]),
    "nash: col_payoffs vacía": (
        "agix_nash_equilibria", {"row_payoffs": [[1, 2], [3, 4]], "col_payoffs": []},
        ["col_payoffs debe ser una matriz no vacía"]),
    "nash: col_payoffs irregular": (
        "agix_nash_equilibria", {"row_payoffs": [[1, 2], [3, 4]], "col_payoffs": [[1], [2, 3]]},
        ["col_payoffs debe ser rectangular"]),
    # ---- agix_resolve_internal_conflict
    "conflicto: hipótesis sin text": (
        "agix_resolve_internal_conflict", {"hypotheses": [{"weight": 0.5}, {"text": "b", "weight": 0.4}]},
        ["Falta 'text' en la hipótesis 0 (hypotheses)"]),
    "conflicto: memory que no es texto": (
        "agix_resolve_internal_conflict",
        {"hypotheses": [{"text": "a", "weight": 0.5, "memory": 5}, {"text": "b", "weight": 0.4}]},
        ["'memory' de la hipótesis 0 (hypotheses)", "texto", "5"]),
    # ---- agix_simulate_agent
    "simulación: seed negativa": (
        "agix_simulate_agent", {"episodes": 1, "max_steps": 2, "seed": -5},
        ["seed debe estar entre 0 y 4294967295", "-5"]),
    "simulación: seed demasiado grande": (
        "agix_simulate_agent", {"episodes": 1, "max_steps": 2, "seed": 10 ** 12},
        ["seed debe estar entre 0 y 4294967295", str(10 ** 12)]),
}


@pytest.mark.parametrize("caso", list(CASOS))
def test_argumento_invalido_llega_como_error_de_argumentos_con_el_motivo(server, caplog, caso):
    tool, args, fragmentos = CASOS[caso]
    with caplog.at_level(logging.ERROR, logger="agix-mcp"):
        r = call(server, tool, args)
    msg = text_of(r)
    assert r.is_error, msg
    assert "Error inesperado del servidor" not in msg, msg
    for fragmento in fragmentos:
        assert fragmento in msg, f"falta {fragmento!r} en: {msg}"
    assert not [x for x in caplog.records if x.exc_info], "un error de argumentos no debe dejar traceback"


# ------------------------------------------------------------------ la causa se conserva

def test_el_error_conserva_la_excepcion_de_la_libreria_como_causa(server, monkeypatch):
    """Cuando se captura una excepción concreta de la librería, se relanza 'from e'."""
    import skfuzzy.control as ctrl
    causa = ValueError("Crisp output cannot be calculated, likely because the system is undefined")

    def compute(self):
        raise causa
    monkeypatch.setattr(ctrl.ControlSystemSimulation, "compute", compute)
    with pytest.raises(ValueError) as info:  # ToolInputError, que es a la vez ToolError y ValueError
        server.agix_fuzzy_infer(**fuzzy())
    entrada = info.value.__cause__            # el InputError del servidor...
    assert isinstance(entrada, server.InputError)
    assert entrada.__cause__ is causa         # ...que conserva la excepción de la librería
    assert "ninguna regla se activó" in str(info.value)


def test_crisp_output_de_scikit_fuzzy_se_convierte_en_error_de_argumentos(server, monkeypatch):
    """La excepción de scikit-fuzzy de versiones que sí la lanzan en compute()."""
    import skfuzzy.control as ctrl

    def compute(self):
        raise ValueError("Crisp output cannot be calculated, likely because the system is undefined")
    monkeypatch.setattr(ctrl.ControlSystemSimulation, "compute", compute)
    r = call(server, "agix_fuzzy_infer", fuzzy())
    assert r.is_error and "Error inesperado" not in text_of(r)
    assert "No se pudo calcular la salida 'prioridad'" in text_of(r)


# ------------------------------------------------------------------ lo interno sigue siendo inesperado

def _inesperado(r, tipo):
    msg = text_of(r)
    assert r.is_error
    assert "Error inesperado del servidor" in msg and tipo in msg, msg
    assert "Traceback" not in msg
    return msg


@pytest.mark.parametrize("exc", [KeyError("interno"), IndexError("interno"), TypeError("interno"),
                                 AttributeError("interno")])
def test_un_fallo_interno_con_entrada_valida_sigue_siendo_inesperado(server, monkeypatch, caplog, exc):
    """El mismo tipo de excepción que ahora se convierte para entradas inválidas, pero con una entrada
    válida y el fallo en datos internos, no se disfraza de error de argumentos."""
    def boom(_obj):
        raise exc
    monkeypatch.setattr(server, "_plain", boom)
    with caplog.at_level(logging.ERROR, logger="agix-mcp"):
        r = call(server, "agix_fuzzy_infer", fuzzy())
    _inesperado(r, type(exc).__name__)
    assert any(x.exc_info and x.exc_info[1] is exc for x in caplog.records), "falta el traceback en el log"


def test_un_keyerror_dentro_de_compute_no_se_convierte(server, monkeypatch, caplog):
    """Solo se captura el KeyError de la búsqueda de la salida, no cualquier KeyError de la llamada."""
    import skfuzzy.control as ctrl
    exc = KeyError("otra-cosa")

    def compute(self):
        raise exc
    monkeypatch.setattr(ctrl.ControlSystemSimulation, "compute", compute)
    with caplog.at_level(logging.ERROR, logger="agix-mcp"):
        r = call(server, "agix_fuzzy_infer", fuzzy())
    _inesperado(r, "KeyError")
    assert any(x.exc_info and x.exc_info[1] is exc for x in caplog.records)


def test_un_valueerror_de_scikit_fuzzy_distinto_de_crisp_sigue_siendo_inesperado(server, monkeypatch, caplog):
    import skfuzzy.control as ctrl
    exc = ValueError("otro problema de la librería")

    def compute(self):
        raise exc
    monkeypatch.setattr(ctrl.ControlSystemSimulation, "compute", compute)
    with caplog.at_level(logging.ERROR, logger="agix-mcp"):
        r = call(server, "agix_fuzzy_infer", fuzzy())
    _inesperado(r, "ValueError")
    assert any(x.exc_info and x.exc_info[1] is exc for x in caplog.records)


def test_un_indexerror_interno_en_nash_con_entrada_valida_sigue_siendo_inesperado(server, monkeypatch, caplog):
    exc = IndexError("interno")

    def boom(_obj):
        raise exc
    monkeypatch.setattr(server, "_plain", boom)
    with caplog.at_level(logging.ERROR, logger="agix-mcp"):
        r = call(server, "agix_nash_equilibria", {"row_payoffs": [[3, 0], [5, 1]], "col_payoffs": [[3, 5], [0, 1]]})
    _inesperado(r, "IndexError")
    assert any(x.exc_info and x.exc_info[1] is exc for x in caplog.records)


def test_las_entradas_validas_siguen_funcionando(server):
    ejemplos = [
        ("agix_fuzzy_infer", fuzzy()),
        ("agix_aesthetic_decide", {"options": [OPCION, {**OPCION, "nombre": "B"}]}),
        ("agix_emotion_update", {"events": {"amenaza": 1}, "weights": {"amenaza": [-0.4, 0.6, -0.3]}}),
        ("agix_ethics_judge", {"action": ACCION, "frameworks": [
            {"type": "utilitarian", "weights": {"no_dano": 2}}, {"type": "deontological", "rules": {"no_dano": 0.5}}]}),
        ("agix_intention_evaluate", {"history": [{"etica": 0.5, "motivacion": 0.5}]}),
        ("agix_meta_evaluate", {"context": CONTEXTO, "action": "a",
                                "result": {"exito": True, "impacto": {"pro_vida": 0.8, "no_dano": 0.9, "respeto": 0.7}}}),
        ("agix_nash_equilibria", {"row_payoffs": [[3, 0], [5, 1]], "col_payoffs": [[3, 5], [0, 1]]}),
        ("agix_nash_equilibria", {"row_payoffs": [[1, -1], [-1, 1]]}),
        ("agix_resolve_internal_conflict", {"hypotheses": HIPOTESIS}),
        ("agix_simulate_agent", {"episodes": 1, "max_steps": 2, "seed": 2 ** 32 - 1}),
        ("agix_memory_timeline", {"start": "2026-01-01", "end": "9999-12-30"}),
    ]
    for tool, args in ejemplos:
        r = call(server, tool, args)
        assert not r.is_error, f"{tool}: {text_of(r)}"
