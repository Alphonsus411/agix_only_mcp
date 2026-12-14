"""fagi_index (weights como dict), nash_equilibria (tope de tamaño) y ontology_query (corte del
bucle de profundidad cuando la frontera se vacía)."""
import asyncio
import logging
import time

import pytest
from mcp import Client


def call(server, name, args):
    async def run():
        async with Client(server.server) as client:
            return await client.call_tool(name, args)
    return asyncio.run(run())


def text_of(result) -> str:
    return " ".join(getattr(c, "text", "") for c in result.content)


def listed_tool(server, name):
    async def run():
        async with Client(server.server) as client:
            return (await client.list_tools()).tools
    return next(t for t in asyncio.run(run()) if t.name == name)


# ================================================================== agix_fagi_index

SCORES = {"task_scores": [1.0, 1.0], "adaptability_scores": [0.0], "transfer_scores": [0.0]}


def fagi(**over):
    return {**SCORES, **over}


def test_fagi_esquema_declara_weights_como_objeto_de_numeros(server):
    schema = listed_tool(server, "agix_fagi_index").input_schema["properties"]["weights"]
    ramas = schema.get("anyOf", [schema])
    objeto = next(r for r in ramas if r.get("type") == "object")
    assert objeto["additionalProperties"]["type"] == "number"
    assert not any(r.get("type") == "array" for r in ramas)


def test_fagi_descripcion_explica_las_tres_claves(server):
    desc = listed_tool(server, "agix_fagi_index").description
    for clave in ("task", "adaptability", "transfer"):
        assert clave in desc


def test_fagi_sin_weights_usa_los_pesos_por_defecto(server):
    assert server.agix_fagi_index(**SCORES)["fagi_index"] == 0.33


def test_fagi_con_weights_los_aplica_normalizados(server):
    assert server.agix_fagi_index(**fagi(weights={"task": 1, "adaptability": 0, "transfer": 0}))["fagi_index"] == 1.0
    # 2:1:1 sobre tareas=1, resto=0 -> 0.5; sin normalizar saldría 2.0 (fuera de 0..1)
    assert server.agix_fagi_index(**fagi(weights={"task": 2, "adaptability": 1, "transfer": 1}))["fagi_index"] == 0.5
    assert server.agix_fagi_index(**fagi(weights={"task": 0.5, "adaptability": 0.3, "transfer": 0.2}))["fagi_index"] == 0.5


def test_fagi_acepta_pesos_con_ceros_si_la_suma_es_positiva(server):
    r = server.agix_fagi_index(**fagi(weights={"task": 0, "adaptability": 0, "transfer": 3}))
    assert r["fagi_index"] == 0.0


FAGI_INVALIDOS = {
    # los tres primeros los rechaza el esquema (pydantic del SDK) y ya nombran el argumento
    "lista": ([0.5, 0.3, 0.2], ["weights", "valid dictionary"]),
    "lista_vacia": ([], ["weights", "valid dictionary"]),
    "texto": ({"task": "uno", "adaptability": 1, "transfer": 1}, ["weights.task", "valid number", "uno"]),
    "nulo": ({"task": None, "adaptability": 1, "transfer": 1}, ["weights.task", "valid number"]),
    "falta_una": ({"task": 1, "adaptability": 1}, ["faltan transfer"]),
    "vacio": ({}, ["faltan task, adaptability, transfer"]),
    "sobra_una": ({"task": 1, "adaptability": 1, "transfer": 1, "extra": 1}, ["sobran 'extra'"]),
    "clave_mal_escrita": ({"tasks": 1, "adaptability": 1, "transfer": 1}, ["faltan task", "sobran 'tasks'"]),
    "negativo": ({"task": -0.1, "adaptability": 1, "transfer": 1}, ["weights['task']", "no negativo", "-0.1"]),
    "suma_cero": ({"task": 0, "adaptability": 0, "transfer": 0}, ["sumar cero", "mayor que 0"]),
}


@pytest.mark.parametrize("caso", sorted(FAGI_INVALIDOS))
def test_fagi_weights_invalidos_dan_error_de_argumentos_accionable(server, caplog, caso):
    weights, fragmentos = FAGI_INVALIDOS[caso]
    with caplog.at_level(logging.ERROR, logger="agix-mcp"):
        r = call(server, "agix_fagi_index", fagi(weights=weights))
    msg = text_of(r)
    assert r.is_error, msg
    assert "Error inesperado del servidor" not in msg, msg
    for f in fragmentos:
        assert f in msg, f"falta {f!r} en: {msg}"
    assert not [x for x in caplog.records if x.exc_info]


def test_fagi_el_mensaje_incluye_un_ejemplo_valido(server):
    msg = text_of(call(server, "agix_fagi_index", fagi(weights={"task": 1})))
    assert '{"task": 0.5, "adaptability": 0.3, "transfer": 0.2}' in msg


@pytest.mark.parametrize("weights, fragmento", [
    ([0.5, 0.3, 0.2], "weights debe ser un objeto"),   # sin pasar por el esquema del SDK
    ({"task": "uno", "adaptability": 1, "transfer": 1}, "weights['task'] debe ser un número"),
    ({"task": True, "adaptability": 1, "transfer": 1}, "weights['task'] debe ser un número"),
    ({"task": None, "adaptability": 1, "transfer": 1}, "weights['task'] debe ser un número"),
])
def test_fagi_la_validacion_propia_cubre_lo_que_el_esquema_dejaria_pasar(server, weights, fragmento):
    with pytest.raises(ValueError) as e:
        server.agix_fagi_index(**fagi(weights=weights))
    assert fragmento in str(e.value)


def test_fagi_valor_no_finito_es_error_de_argumentos(server):
    with pytest.raises(ValueError, match=r"weights\['task'\]"):
        server.agix_fagi_index(**fagi(weights={"task": float("inf"), "adaptability": 1, "transfer": 1}))
    with pytest.raises(ValueError, match=r"weights\['task'\]"):
        server.agix_fagi_index(**fagi(weights={"task": float("nan"), "adaptability": 1, "transfer": 1}))


# ================================================================== agix_nash_equilibria

def igual(f, c):
    return [[1] * c for _ in range(f)]


def test_nash_tope_documentado_en_la_descripcion(server):
    assert "13" in listed_tool(server, "agix_nash_equilibria").description


# Margen de CPU: el peor caso permitido tarda ~0,5 s en una máquina normal (~1-2 s con la suite
# entera, importar nashpy incluido). Es 3× lo que tarda dentro de la suite, para no hacer el test
# intermitente: solo detecta regresiones de ~3× o más. Los tests de abajo garantizan que nada más
# grande llega a nashpy.
# Se mide la CPU del proceso (time.process_time), no el reloj: lo que se vigila es que nashpy no
# se dispare. La espera de disco o antivirus (p. ej. al importar nashpy por primera vez en un venv
# recién creado, medida en 6-9 s de reloj con ~1,8 s de CPU) no cuenta. Por eso este test YA NO
# mide el tiempo de respuesta en frío que ve el cliente.
NASH_PEOR_CASO_MAX_S = 6.0


@pytest.fixture()
def nashpy_prohibido(monkeypatch):
    """nashpy.Game falla al instante: si una entrada por encima del tope llegara a la librería,
    el test falla por aserción en milisegundos en vez de colgarse minutos."""
    import nashpy

    def boom(*a, **kw):
        raise AssertionError("se ha llegado a nashpy.Game con una entrada que debía rechazarse antes")

    monkeypatch.setattr(nashpy, "Game", boom)


def test_nash_peor_caso_permitido_responde_dentro_del_margen(server):
    """Pagos todos iguales (el peor caso de nashpy), al tope: 6×7 y 1×12.

    Mide CPU del proceso (time.process_time), no reloj: vigila que nashpy no se dispare; la espera
    de disco o antivirus no cuenta."""
    for f, c in ((6, 7), (7, 6), (1, 12)):
        assert f + c == server.NASH_MAX_STRATEGIES
        t = time.process_time()
        r = server.agix_nash_equilibria(igual(f, c), igual(f, c))
        dt = time.process_time() - t
        assert dt < NASH_PEOR_CASO_MAX_S, f"{f}×{c}: {dt:.2f} s de CPU"
        assert r["count"] > 0


@pytest.mark.parametrize("f, c", [(7, 7), (2, 12), (1, 13), (12, 12), (1, 500), (40, 40), (14, 1)])
def test_nash_por_encima_del_tope_se_rechaza_al_instante_con_el_motivo(server, nashpy_prohibido, f, c):
    t = time.perf_counter()
    r = call(server, "agix_nash_equilibria", {"row_payoffs": igual(f, c), "col_payoffs": igual(f, c)})
    dt = time.perf_counter() - t
    msg = text_of(r)
    assert r.is_error, msg
    assert "Error inesperado del servidor" not in msg, msg
    for frag in (f"{f}×{c}", f"filas + columnas = {f + c}", "máximo 13", "exponencialmente", "Reduce"):
        assert frag in msg, f"falta {frag!r} en: {msg}"
    assert dt < 1.0, f"el rechazo tardó {dt:.2f} s"


def test_nash_el_tope_tambien_aplica_sin_col_payoffs(server, nashpy_prohibido):
    with pytest.raises(ValueError, match="máximo 13"):
        server.agix_nash_equilibria(igual(8, 8))


def test_nash_la_forma_invalida_se_comprueba_antes_que_el_tope(server, nashpy_prohibido):
    with pytest.raises(ValueError, match="rectangular"):
        server.agix_nash_equilibria([[1] * 10, [1] * 9])


def test_nash_juegos_normales_siguen_dando_los_mismos_equilibrios(server):
    dilema = server.agix_nash_equilibria([[3, 0], [5, 1]], [[3, 5], [0, 1]])
    assert dilema["count"] == 1 and dilema["equilibria"][0]["row_strategy"] == [0.0, 1.0]
    monedas = server.agix_nash_equilibria([[1, -1], [-1, 1]])
    assert monedas["count"] == 1 and monedas["zero_sum"] is True
    assert monedas["equilibria"][0]["row_strategy"] == [0.5, 0.5]


# ================================================================== agix_ontology_query

def referencia_antigua(server, concept, relation, depth):
    """El bucle de profundidad TAL COMO ERA antes del cambio (sin cortar con la frontera vacía)."""
    chain, frontier, seen = [], [concept], {concept}
    for level in range(1, depth + 1):
        nxt = []
        for name in frontier:
            node = server._ontology.get_concept(name)
            for t in (node.relations.get(relation, []) if node else []):
                if t not in seen:
                    seen.add(t)
                    nxt.append(t)
                    chain.append({"concept": t, "level": level})
        frontier = nxt
    return chain


def construir(server):
    add = server.agix_ontology_add
    add("perro", {"patas": "4", "ladra": "si"}, {"es_un": ["mamifero"], "vive_en": ["casa"]})
    add("mamifero", {"sangre": "caliente"}, {"es_un": ["animal"]})
    add("animal", {"vivo": "si"}, {"es_un": ["ser", "organismo"]})
    add("ser", {"existe": "si"}, {"es_un": ["cosa"]})
    add("organismo", {"celulas": "si"}, {"es_un": ["cosa", "animal"]})  # ciclo animal<->organismo
    add("cosa", {}, {})
    add("casa", {"techo": "si"}, {"parte_de": ["calle"]})
    add("solo", {}, {})


@pytest.mark.parametrize("concept, relation", [
    ("perro", "es_un"), ("perro", "vive_en"), ("mamifero", "es_un"), ("animal", "es_un"),
    ("organismo", "es_un"), ("cosa", "es_un"), ("solo", "es_un"), ("perro", "relacion_inexistente"),
    ("casa", "parte_de"),
])
@pytest.mark.parametrize("depth", [0, 1, 2, 3, 4, 5, 10, 100, 1000])
def test_ontology_el_resultado_no_cambia_con_profundidades_normales(server, concept, relation, depth):
    construir(server)
    esperado = referencia_antigua(server, concept, relation, depth)
    r = server.agix_ontology_query(concept=concept, relation=relation, depth=depth)
    assert r["closure"]["reachable"] == esperado
    heredados = {}
    for item in esperado:
        for k, v in server._ontology.get_concept(item["concept"]).attributes.items():
            heredados.setdefault(k, v)
    propios = server._ontology.get_concept(concept).attributes
    assert r["inherited_attributes"] == {k: v for k, v in heredados.items() if k not in propios}


def test_ontology_depth_negativo_y_cero_siguen_dando_cadena_vacia(server):
    construir(server)
    for depth in (-5, 0):
        assert server.agix_ontology_query(concept="perro", relation="es_un", depth=depth)["closure"]["reachable"] == []


def test_ontology_la_cadena_de_ejemplo_tiene_los_niveles_esperados(server):
    construir(server)
    r = server.agix_ontology_query(concept="perro", relation="es_un", depth=10)
    assert r["closure"]["reachable"] == [
        {"concept": "mamifero", "level": 1}, {"concept": "animal", "level": 2},
        {"concept": "ser", "level": 3}, {"concept": "organismo", "level": 3},
        {"concept": "cosa", "level": 4}]
    assert r["inherited_attributes"] == {"sangre": "caliente", "vivo": "si", "existe": "si", "celulas": "si"}


def test_ontology_depth_limita_los_niveles_cuando_si_hay_frontera(server):
    construir(server)
    r = server.agix_ontology_query(concept="perro", relation="es_un", depth=2)
    assert [x["concept"] for x in r["closure"]["reachable"]] == ["mamifero", "animal"]


@pytest.mark.parametrize("concept", ["perro", "solo", "organismo"])
def test_ontology_depth_enorme_responde_al_instante(server, concept):
    """10**7 vueltas vacías tardaban ~1,5 s: si vuelve el bucle ciego, este test falla sin colgarse."""
    construir(server)
    t = time.perf_counter()
    r = server.agix_ontology_query(concept=concept, relation="es_un", depth=10**7)
    dt = time.perf_counter() - t
    assert dt < 0.5, f"depth=10**7 tardó {dt:.2f} s"
    assert r["closure"]["reachable"] == referencia_antigua(server, concept, "es_un", 50)


def test_ontology_depth_de_10_elevado_a_18_no_cuelga(server):
    """Con el bucle ciego esto no terminaría nunca: se vigila con un hilo y un plazo."""
    import threading
    construir(server)
    out = {}

    def run():
        out["r"] = server.agix_ontology_query(concept="perro", relation="es_un", depth=10**18)

    hilo = threading.Thread(target=run, daemon=True)
    t = time.perf_counter()
    hilo.start()
    hilo.join(timeout=2.0)
    if hilo.is_alive():
        # Si el bucle ciego volviera, el hilo seguiría girando con el bloqueo de storage tomado y
        # colgaría el resto de la suite: se le inyecta una excepción para liberarlo antes de fallar.
        import ctypes
        ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(hilo.ident), ctypes.py_object(KeyboardInterrupt))
        hilo.join(timeout=5.0)
        pytest.fail("agix_ontology_query con depth=10**18 sigue ejecutándose tras 2 s"
                    + (" (y no se pudo detener el hilo)" if hilo.is_alive() else ""))
    assert time.perf_counter() - t < 1.0
    assert out["r"]["closure"]["reachable"] == referencia_antigua(server, "perro", "es_un", 50)


def test_ontology_depth_enorme_por_el_despachador_real(server):
    construir(server)
    t = time.perf_counter()
    r = call(server, "agix_ontology_query", {"concept": "perro", "relation": "es_un", "depth": 10**7})
    assert not r.is_error, text_of(r)
    assert time.perf_counter() - t < 0.5
