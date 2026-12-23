"""Huellas emocionales: qué dejó cada meta y cada módulo en las decisiones registradas.

huellas.calcular(decisiones, cur, ahora) es una función pura sobre la lista "decisions" de
metacognicion.json y las marcas de curacion.json. No lee archivos, no usa AGIX y no cambia la
Qualia. Las prácticas de una decisión (context["practicas"]) salen de un catálogo cerrado."""
import copy
import importlib
import json
import random
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
AHORA = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
CATALOGO = ["test_primero", "mutacion", "reproducir_fallo", "medir_antes", "pasos_pequenos",
            "buscar_antes", "preguntar_usuario", "copia_seguridad"]
CLAVES = {"tipo", "asunto", "emocion", "intensidad", "causa", "practicas"}
NADA = {"retired": {}, "lessons": {}, "corrections": {}}


@pytest.fixture()
def huellas(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    return importlib.import_module("huellas")


def dec(dias, exito, meta="estabilidad", modulos=None, practicas=None):
    """Decisión con el formato de metacognicion.json, tomada hace `dias` días."""
    contexto = {}
    if meta is not None:
        contexto["goal"] = meta
    if modulos is not None:
        contexto["active_modules"] = modulos
    if practicas is not None:
        contexto["practicas"] = practicas
    return {"contexto": contexto, "accion": "acción",
            "resultado": {"exito": exito, "leccion": "lección"},
            "timestamp": (AHORA - timedelta(days=dias)).isoformat()}


def did(decision):
    return f"d:{decision['timestamp']}"


def resumen(lista):
    return sorted((h["tipo"], h["asunto"], h["emocion"], round(h["intensidad"], 3)) for h in lista)


def meta(emocion, intensidad, asunto="estabilidad"):
    return ("meta", asunto, emocion, intensidad)


# --------------------------------------------------------------------------- las reglas, fila a fila


def test_ultimo_resultado_fallo_es_miedo(huellas):
    fallo = dec(0, False, practicas=["medir_antes"])
    assert huellas.calcular([fallo], NADA, AHORA) == [
        {"tipo": "meta", "asunto": "estabilidad", "emocion": "miedo", "intensidad": 0.6,
         "causa": did(fallo), "practicas": ["medir_antes"]}]


def test_dos_fallos_seguidos_son_tristeza_y_no_miedo(huellas):
    primero, segundo = dec(0.001, False), dec(0, False)
    [h] = huellas.calcular([primero, segundo], NADA, AHORA)
    assert (h["emocion"], h["causa"]) == ("tristeza", did(segundo))
    assert h["intensidad"] == pytest.approx(0.8)


def test_tres_fallos_seguidos_siguen_siendo_una_sola_tristeza(huellas):
    decisiones = [dec(d, False) for d in (0.002, 0.001, 0)]
    assert resumen(huellas.calcular(decisiones, NADA, AHORA)) == [meta("tristeza", 0.8)]


def test_fallo_repetido_por_fusion_cuenta_como_dos(huellas):
    antiguo, queda = dec(0.001, False), dec(0, False)
    cur = {**NADA, "retired": {did(antiguo): {"reason": "dup", "merged_into": did(queda)}}}
    [h] = huellas.calcular([antiguo, queda], cur, AHORA)
    assert (h["emocion"], h["causa"]) == ("tristeza", did(queda))


def test_acierto_justo_despues_de_un_fallo_es_sorpresa(huellas):
    fallo, acierto = dec(0.001, False), dec(0, True, practicas=["test_primero"])
    [h] = huellas.calcular([fallo, acierto], NADA, AHORA)
    assert (h["emocion"], h["causa"], h["practicas"]) == ("sorpresa", did(acierto), ["test_primero"])
    assert h["intensidad"] == pytest.approx(0.5)


def test_acierto_en_otro_caso_es_alegria(huellas):
    assert resumen(huellas.calcular([dec(0, True)], NADA, AHORA)) == [meta("alegría", 0.3)]
    dos = [dec(0.001, True), dec(0, True)]
    assert resumen(huellas.calcular(dos, NADA, AHORA)) == [meta("alegría", 0.3)]
    # el fallo ya quedó atrás: solo la primera vez tras él es sorpresa
    tres = [dec(0.002, False), dec(0.001, True), dec(0, True)]
    assert resumen(huellas.calcular(tres, NADA, AHORA)) == [meta("alegría", 0.3)]


def test_solo_pendiente_es_solo_curiosidad(huellas):
    pendiente = dec(0, None, practicas=["buscar_antes"])
    [h] = huellas.calcular([pendiente], NADA, AHORA)
    assert (h["emocion"], h["causa"], h["practicas"]) == ("curiosidad", did(pendiente), ["buscar_antes"])
    assert h["intensidad"] == pytest.approx(0.4)


def test_varias_pendientes_dan_una_curiosidad_con_la_mas_reciente(huellas):
    antigua, reciente = dec(3, None), dec(0, None)
    [h] = huellas.calcular([reciente, antigua], NADA, AHORA)
    assert h["causa"] == did(reciente)


def test_un_pendiente_no_borra_el_miedo(huellas):
    fallo, pendiente = dec(0.001, False), dec(0, None)
    lista = huellas.calcular([fallo, pendiente], NADA, AHORA)
    assert resumen(lista) == sorted([meta("miedo", 0.6), meta("curiosidad", 0.4)])
    assert {h["emocion"]: h["causa"] for h in lista} == {"miedo": did(fallo), "curiosidad": did(pendiente)}


def test_un_pendiente_en_medio_no_rompe_la_racha(huellas):
    fallos = [dec(0.002, False), dec(0.001, None), dec(0, False)]
    assert meta("tristeza", 0.8) in resumen(huellas.calcular(fallos, NADA, AHORA))
    acierto = [dec(0.002, False), dec(0.001, None), dec(0, True)]
    assert meta("sorpresa", 0.5) in resumen(huellas.calcular(acierto, NADA, AHORA))


def test_el_miedo_desaparece_tras_un_acierto_sin_afectar_a_otro_asunto(huellas):
    decisiones = [dec(0.003, False, meta="a"), dec(0.002, False, meta="b"), dec(0, True, meta="a")]
    assert resumen(huellas.calcular(decisiones, NADA, AHORA)) == sorted(
        [meta("sorpresa", 0.5, "a"), meta("miedo", 0.6, "b")])


# --------------------------------------------------------------------------- asuntos


def test_metas_y_modulos_son_asuntos_distintos(huellas):
    lista = huellas.calcular([dec(0, False, meta="server", modulos=["server"])], NADA, AHORA)
    assert resumen(lista) == [("meta", "server", "miedo", 0.6), ("modulo", "server", "miedo", 0.6)]


def test_modulos_con_las_reglas_de_module_name(huellas):
    antiguo = dec(0.001, False, meta=None, modulos=["server.py", "tests\\test_x.py"])
    nuevo = dec(0, False, meta=None, modulos=[" server ", "tests/test_y.py"])
    assert resumen(huellas.calcular([antiguo, nuevo], NADA, AHORA)) == [
        ("modulo", "server", "tristeza", 0.8), ("modulo", "tests", "tristeza", 0.8)]


def test_un_modulo_repetido_en_una_decision_cuenta_una_vez(huellas):
    decision = dec(0, False, meta=None, modulos=["server.py", "server"])
    assert resumen(huellas.calcular([decision], NADA, AHORA)) == [("modulo", "server", "miedo", 0.6)]


def test_sin_meta_ni_modulos_no_hay_huella_pero_otras_si(huellas):
    decisiones = [dec(0.001, False, meta=None), dec(0, True)]
    assert resumen(huellas.calcular(decisiones, NADA, AHORA)) == [meta("alegría", 0.3)]


# --------------------------------------------------------------------------- vida media y orden


@pytest.mark.parametrize("exito, base", [(False, 0.6), (True, 0.3), (None, 0.4)])
def test_a_treinta_dias_queda_la_mitad(huellas, exito, base):
    [h] = huellas.calcular([dec(30, exito)], NADA, AHORA)
    assert h["intensidad"] == pytest.approx(base / 2)


def test_umbral_de_una_decima(huellas):
    # 0,6 · 0,5^(d/30) = 0,1 en d = 30·log2(6) = 77,549 días
    [h] = huellas.calcular([dec(77.5, False)], NADA, AHORA)
    assert 0.1 <= h["intensidad"] < 0.101
    assert huellas.calcular([dec(77.6, False)], NADA, AHORA) == []


def test_un_fallo_olvidado_sigue_marcando_la_racha(huellas):
    """La regla mira los resultados; el decaimiento solo mira la fecha de la causa."""
    decisiones = [dec(400, False), dec(0, True)]
    assert resumen(huellas.calcular(decisiones, NADA, AHORA)) == [meta("sorpresa", 0.5)]


def test_una_fecha_futura_no_infla_la_intensidad(huellas):
    [h] = huellas.calcular([dec(-2, False)], NADA, AHORA)
    assert h["intensidad"] == pytest.approx(0.6)


def test_ordena_por_fecha_real_con_zonas_distintas_o_sin_zona(huellas):
    fallo = {**dec(0, False), "timestamp": "2026-12-23T09:00:00+00:00"}
    acierto = {**dec(0, True), "timestamp": "2026-12-23T08:30:00-01:00"}  # 09:30 UTC: como texto iría antes
    [h] = huellas.calcular([acierto, fallo], NADA, AHORA)
    assert h["emocion"] == "sorpresa"
    sin_zona = {**dec(0, True), "timestamp": "2026-12-23T09:30:00"}  # sin zona = UTC
    [h] = huellas.calcular([sin_zona, fallo], NADA, AHORA)
    assert h["emocion"] == "sorpresa"


def test_orden_por_intensidad_descendente(huellas):
    decisiones = [dec(0, True, meta="a"), dec(0, False, meta="b"), dec(0, None, meta="c"),
                  dec(60, False, meta="d")]
    lista = huellas.calcular(decisiones, NADA, AHORA)
    assert [h["asunto"] for h in lista] == ["b", "c", "a", "d"]


def test_no_depende_del_orden_de_entrada_ni_con_empates(huellas):
    base = dec(1, False, meta="z", modulos=["server", "curation", "hooks"])
    decisiones = [base, dec(1.5, True, meta="a"), dec(2, False, meta="m"), dec(3, False, meta="z"),
                  dec(4, None, meta="a")]
    esperado = huellas.calcular(decisiones, NADA, AHORA)
    assert len(esperado) == 7
    azar = random.Random(7)
    for _ in range(20):
        otra = decisiones[:]
        azar.shuffle(otra)
        assert huellas.calcular(otra, NADA, AHORA) == esperado


def test_no_modifica_sus_argumentos_ni_comparte_listas(huellas):
    decisiones = [dec(1, False, modulos=["server.py"], practicas=["mutacion"]),
                  dec(0, False, modulos=["server"])]
    cur = {**NADA, "retired": {"d:otra": {"reason": "x", "merged_into": None}}}
    antes = copy.deepcopy((decisiones, cur))
    lista = huellas.calcular(decisiones[:1], cur, AHORA)
    lista[0]["practicas"].append("cambiado")
    huellas.calcular(decisiones, cur, AHORA)
    assert (decisiones, cur) == antes


# --------------------------------------------------------------------------- curación y corrupción


def test_retirada_por_obsoleta_no_cuenta(huellas):
    primero, segundo = dec(0.001, False), dec(0, False)
    cur = {**NADA, "retired": {did(segundo): {"reason": "obsoleta", "merged_into": None}}}
    [h] = huellas.calcular([primero, segundo], cur, AHORA)
    assert (h["emocion"], h["causa"]) == ("miedo", did(primero))


def test_la_fusionada_no_cuenta_por_si_misma(huellas):
    """El acierto fusionado es posterior, pero no tapa el fallo: cuenta solo la que queda."""
    queda, fallo, fusionada = dec(0.002, True), dec(0.001, False), dec(0, True)
    cur = {**NADA, "retired": {did(fusionada): {"reason": "dup", "merged_into": did(queda)}}}
    [h] = huellas.calcular([queda, fallo, fusionada], cur, AHORA)
    assert (h["emocion"], h["causa"]) == ("miedo", did(fallo))


def fusiones(*pares):
    """Marcas de curación: cada par es (fusionada, en la que queda)."""
    return {**NADA, "retired": {did(a): {"reason": "dup", "merged_into": did(b)} for a, b in pares}}


@pytest.mark.parametrize("resultado", [True, None], ids=["acierto", "pendiente"])
def test_solo_los_fallos_fusionados_alargan_la_racha(huellas, resultado):
    fusionada, queda = dec(0.001, resultado), dec(0, False)
    lista = huellas.calcular([fusionada, queda], fusiones((fusionada, queda)), AHORA)
    assert resumen(lista) == [meta("miedo", 0.6)]


def test_fallos_fusionados_en_cadena_son_tristeza_con_la_que_queda(huellas):
    a, b, c = dec(0.002, False), dec(0.001, False), dec(0, False)
    [h] = huellas.calcular([a, b, c], fusiones((a, b), (b, c)), AHORA)
    assert (h["emocion"], h["causa"]) == ("tristeza", did(c))


def test_un_fallo_fusionado_a_traves_de_un_acierto_tambien_cuenta(huellas):
    """A (fallo) en B (acierto) y B en C (fallo): sin seguir la cadena, C estaría solo."""
    a, b, c = dec(0.002, False), dec(0.001, True), dec(0, False)
    [h] = huellas.calcular([a, b, c], fusiones((a, b), (b, c)), AHORA)
    assert (h["emocion"], h["causa"]) == ("tristeza", did(c))


def test_una_practica_repetida_sale_una_vez_en_orden(huellas):
    decision = dec(0, False, practicas=["mutacion", "test_primero", "mutacion", "test_primero"])
    [h] = huellas.calcular([decision], NADA, AHORA)
    assert h["practicas"] == ["mutacion", "test_primero"]


@pytest.mark.parametrize("corrupta", [
    None, "texto", 7, [], {},
    {"contexto": {"goal": "estabilidad"}, "resultado": {"exito": True}},
    {"contexto": {"goal": "estabilidad"}, "resultado": {"exito": True}, "timestamp": "ayer"},
    {"contexto": {"goal": "estabilidad"}, "resultado": {"exito": True}, "timestamp": 12},
    {"contexto": {"goal": "estabilidad"}, "timestamp": "2026-12-23T11:00:00+00:00"},
    {"contexto": {"goal": "estabilidad"}, "resultado": "bien", "timestamp": "2026-12-23T11:00:00+00:00"},
    {"contexto": "x", "resultado": {"exito": True}, "timestamp": "2026-12-23T11:00:00+00:00"},
    {"contexto": {"goal": ["a"], "active_modules": "server"}, "resultado": {"exito": True},
     "timestamp": "2026-12-23T11:00:00+00:00"},
    {"contexto": {"goal": "", "active_modules": [3, "", None]}, "resultado": {"exito": True},
     "timestamp": "2026-12-23T11:00:00+00:00"},
])
def test_un_registro_corrupto_se_omite(huellas, corrupta):
    fallo = dec(1, False)
    assert huellas.calcular([corrupta, fallo], NADA, AHORA) == huellas.calcular([fallo], NADA, AHORA)
    assert len(huellas.calcular([fallo], NADA, AHORA)) == 1


def test_sin_la_clave_exito_cuenta_como_fallo(huellas):
    """Igual que curation.is_pending: un registro antiguo sin "exito" no está pendiente."""
    antiguo = {**dec(0, True), "resultado": {"leccion": "antigua"}}
    assert resumen(huellas.calcular([antiguo], NADA, AHORA)) == [meta("miedo", 0.6)]


@pytest.mark.parametrize("guardado, visto", [
    ("mutacion", []),
    ({"mutacion": 1}, []),
    (["mutacion", "magia", 3, None, ["x"]], ["mutacion"]),
])
def test_practicas_corruptas_en_disco_no_pasan_a_la_huella(huellas, guardado, visto):
    [h] = huellas.calcular([dec(0, False, practicas=guardado)], NADA, AHORA)
    assert h["practicas"] == visto


def test_lista_vacia(huellas):
    assert huellas.calcular([], NADA, AHORA) == []


def test_solo_usa_la_biblioteca_estandar(huellas):
    """En un proceso aparte: ni AGIX, ni numpy, ni server, ni el SDK de MCP (lo usará el hook)."""
    codigo = (
        "import json, sys\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "from datetime import datetime, timezone\n"
        "import huellas\n"
        "d = {'contexto': {'goal': 'g', 'active_modules': ['a.py']}, 'resultado': {'exito': False},\n"
        "     'timestamp': '2026-12-23T11:00:00+00:00'}\n"
        "huellas.calcular([d], {'retired': {}}, datetime(2026, 12, 23, 12, tzinfo=timezone.utc))\n"
        "print(json.dumps(sorted({m.split('.')[0] for m in sys.modules})))\n")
    out = subprocess.run([sys.executable, "-c", codigo, str(ROOT)], capture_output=True, text=True,
                         timeout=60)
    assert out.returncode == 0, out.stderr
    cargados = set(json.loads(out.stdout))
    assert not cargados & {"agix", "numpy", "server", "mcp", "pydantic"}


# --------------------------------------------------------------------------- con el registro real


def _calcular(huellas, server):
    ahora = datetime.now(timezone.utc)
    return huellas.calcular(server._metacog.logic.registro_reflexivo, server._cur, ahora)


def test_retirar_y_corregir_el_resultado_cambian_la_huella(huellas, server):
    def registrar(exito):
        r = server.agix_decision_record("a", exito, goal="estabilidad", modules=["server.py"])
        return f"d:{r['recorded']['timestamp']}"

    def emociones():
        return sorted((h["tipo"], h["emocion"]) for h in _calcular(huellas, server))

    primero, segundo = registrar(False), registrar(False)
    assert emociones() == [("meta", "tristeza"), ("modulo", "tristeza")]
    server.agix_memory_retire([segundo], "obsoleta")
    assert emociones() == [("meta", "miedo"), ("modulo", "miedo")]
    server.agix_outcome_update(primero, True, "se comprobó")
    assert emociones() == [("meta", "alegría"), ("modulo", "alegría")]
    server.agix_memory_retire([segundo], restore=True)
    assert emociones() == [("meta", "miedo"), ("modulo", "miedo")]


# --------------------------------------------------------------------------- prácticas al registrar


def test_practicas_validas_se_guardan(server):
    r = server.agix_decision_record("a", True, context={"practicas": CATALOGO, "otra": 1})
    assert r["recorded"]["contexto"]["practicas"] == CATALOGO
    guardado = json.loads(server.METACOG_FILE.read_text(encoding="utf-8"))
    assert guardado["decisions"][-1]["contexto"] == {"practicas": CATALOGO, "otra": 1}


def test_lista_de_practicas_vacia_es_valida(server):
    r = server.agix_decision_record("a", True, context={"practicas": []})
    assert r["recorded"]["contexto"]["practicas"] == []


def test_sin_practicas_todo_sigue_igual(server):
    r = server.agix_decision_record("a", True, goal="g")
    assert r["recorded"]["contexto"] == {"goal": "g"}


@pytest.mark.parametrize("practicas", [
    ["magia"], ["mutacion", "magia"], ["Mutacion"], [3], [["mutacion"]],
    "mutacion", {"mutacion": True}, 3, None,
])
def test_practicas_no_validas_son_un_error_y_no_guardan_nada(server, practicas):
    server.agix_decision_record("previa", True)
    antes = server.METACOG_FILE.read_bytes()
    with pytest.raises(ValueError) as error:
        server.agix_decision_record("a", True, context={"practicas": practicas}, modules=["server"])
    for valida in CATALOGO:
        assert valida in str(error.value)
    assert server.METACOG_FILE.read_bytes() == antes
    assert len(server._metacog.logic.registro_reflexivo) == 1
    assert server._metacog.self_organization.active_modules == []
