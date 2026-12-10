"""Resultado pendiente: `success` obligatorio pero nullable, las pendientes fuera de todos los
porcentajes y agix_outcome_update para fijar o cambiar el resultado después.

Una decisión o un episodio con success=None es «pendiente»: su resultado aún no se conoce. AGIX
1.11.1 (que no se modifica) contaría un registro sin "exito" como fallo, así que el MCP debe
sacarlas de todo cálculo antes de llamarla. Estos tests fijan el comportamiento observable.
"""
import json

import pytest


# --------------------------------------------------------------------------- ayudas


def _tool(server, nombre):
    return next(t for t in server.server._tool_manager.list_tools() if t.name == nombre)


def _tipos(propiedad) -> set[str]:
    """Tipos JSON de una propiedad del esquema (con o sin anyOf)."""
    if "anyOf" in propiedad:
        return {t for p in propiedad["anyOf"] for t in _tipos(p)}
    return {propiedad.get("type")}


def _id_decision(server, accion) -> str:
    filas = [r for r in server.agix_metacognition_state(recent=100)["recent"] if r["action"] == accion]
    assert len(filas) == 1, filas
    return filas[0]["id"]


def _id_episodio(server, situacion) -> str:
    eps = [e for e in server.agix_memory_recent(n=100)["recent"] if e["entrada"] == situacion]
    assert len(eps) == 1, eps
    return eps[0]["id"]


def _curacion(server) -> dict:
    ruta = server.DATA_DIR / "curacion.json"
    if not ruta.exists():  # nada se ha curado todavía
        return {"retired": {}, "lessons": {}, "corrections": {}}
    return json.loads(ruta.read_text(encoding="utf-8"))


def _cambios(server, entrada_id, campo) -> list[dict]:
    return [c for c in _curacion(server)["corrections"].get(entrada_id, []) if c.get("field") == campo]


def _cambios_de_exito(server, entrada_id) -> list[dict]:
    return _cambios(server, entrada_id, "success")


def _registro(server, did):
    return next(e for e in server._metacog.logic.registro_reflexivo
                if server.curation.decision_id(e.get("timestamp")) == did)


def _mezcla(server):
    """Una decisión acertada, una fallida y una pendiente, todas de la misma meta."""
    server.agix_decision_record("probar antes de subir", True, goal="calidad")
    server.agix_decision_record("subir sin probar", False, goal="calidad")
    server.agix_decision_record("esperar la revisión del PR", None, goal="calidad",
                                lesson="resultado pendiente")


# --------------------------------------------------------------------------- esquema


@pytest.mark.parametrize("nombre", ["agix_decision_record", "agix_memory_record"])
def test_success_es_obligatorio_pero_admite_null(server, nombre):
    esquema = _tool(server, nombre).parameters
    assert "success" in esquema["required"]  # sin valor por defecto: hay que decidirlo al registrar
    assert _tipos(esquema["properties"]["success"]) == {"boolean", "null"}


def test_outcome_update_esta_en_el_catalogo_con_el_contrato_pedido(server):
    esquema = _tool(server, "agix_outcome_update").parameters
    assert {"id", "success", "reason"} <= set(esquema["required"])
    assert not {"lesson", "outcome"} & set(esquema["required"])
    assert _tipos(esquema["properties"]["success"]) == {"boolean", "null"}
    assert "lesson" in esquema["properties"] and "outcome" in esquema["properties"]
    assert 40 <= len(_tool(server, "agix_outcome_update").description) <= 600


# --------------------------------------------------------------------------- registrar pendientes


def test_una_decision_pendiente_se_registra_sin_resultado_y_no_cuenta(server):
    r = server.agix_decision_record("esperar la revisión del PR", None, goal="calidad")
    assert r["recorded"]["resultado"].get("exito") is None
    assert r["coherence"] is None  # sin decisiones con resultado no hay porcentaje, no 0 %
    estado = server.agix_metacognition_state()
    assert estado["coherence"] is None
    assert estado["recent"][0]["success"] is None


def test_la_coherencia_deja_fuera_a_las_pendientes(server):
    server.agix_decision_record("probar antes de subir", True)
    server.agix_decision_record("subir sin probar", False)
    r = server.agix_decision_record("esperar la revisión del PR", None)
    assert r["coherence"] == pytest.approx(1 / 2)  # AGIX la contaría como fallo: 1/3
    assert server.agix_metacognition_state()["coherence"] == pytest.approx(1 / 2)


def test_un_episodio_pendiente_se_registra_y_no_cuenta_en_el_balance(server):
    server.agix_memory_record("S1", "D1", "O1", True)
    server.agix_memory_record("S2", "D2", "O2", False)
    stored = server.agix_memory_record("S3", "D3", "aún no se sabe", None)["stored"]
    assert stored["exito"] is None
    recientes = server.agix_memory_recent(n=10)
    assert recientes["success_rate"] == pytest.approx(0.5)  # 1 de 2 con resultado
    assert [e["exito"] for e in recientes["recent"]] == [True, False, None]


def test_solo_pendientes_no_dan_porcentaje_ni_dividen_por_cero(server):
    server.agix_memory_record("S1", "D1", "O1", None)
    assert server.agix_memory_recent()["success_rate"] is None
    server.agix_decision_record("a", None, goal="meta")
    estado = server.agix_metacognition_state()
    assert estado["coherence"] is None
    assert estado["by_goal"].get("meta", {}).get("success_rate") is None


def test_la_linea_temporal_excluye_pendientes_del_porcentaje_y_las_marca(server):
    server.agix_memory_record("S1", "D1", "O1", True)
    server.agix_memory_record("S2", "D2", "O2", False)
    server.agix_memory_record("S3", "D3", "O3", None)
    t = server.agix_memory_timeline("2000-01-01")
    assert t["count"] == 3
    assert t["success_rate"] == pytest.approx(0.5)
    assert "⏳" in json.dumps(t, ensure_ascii=False)


@pytest.mark.parametrize("solo", [True, False])
def test_los_filtros_por_exito_no_traen_pendientes(server, solo):
    server.agix_memory_record("S1", "D1", "O1", True)
    server.agix_memory_record("S2", "D2", "O2", False)
    server.agix_memory_record("S3", "D3", "O3", None)
    esperado = "S1" if solo else "S2"
    assert [e["entrada"] for e in server.agix_memory_timeline("2000-01-01", only_success=solo)["episodes"]] == [esperado]
    encontrados = server.agix_memory_search("S1 S2 S3 D1 D2 D3 O1 O2 O3", n=10, only_success=solo)["results"]
    assert [e["entrada"] for e in encontrados] == [esperado]


# --------------------------------------------------------------------------- revisión de decisiones


def test_la_revision_cuenta_solo_decisiones_con_resultado_y_lista_las_pendientes(server):
    _mezcla(server)
    r = server.agix_decision_review()
    assert (r["successes"], r["errors"]) == (1, 1)
    assert "Revisión de 2 decisiones" in r["summary"]  # al DecisionReviewer solo llegan las resueltas
    assert [p["action"] for p in r["pending"]] == ["esperar la revisión del PR"]
    assert r["pending"][0]["id"] == _id_decision(server, "esperar la revisión del PR")
    assert "⏳" in json.dumps(r, ensure_ascii=False)
    assert r["by_goal"]["calidad"] == {"successes": 1, "errors": 1, "success_rate": 0.5}
    assert "esperar la revisión del PR" not in r["by_action"]


def test_la_revision_guardada_en_la_autonarrativa_tampoco_cuenta_pendientes(server):
    _mezcla(server)
    r = server.agix_decision_review(store_in_narrative=True)
    assert (r["successes"], r["errors"]) == (1, 1)
    assert "Revisión de 2 decisiones" in r["summary"]
    guardado = server.agix_narrative_query("revision decisiones aciertos errores", top=1)["results"][0]
    assert guardado["text"].startswith("Revisión de 2 decisiones")


def test_dos_pendientes_de_la_misma_accion_no_son_un_error_repetido(server):
    server.agix_decision_record("desplegar el viernes", None)
    server.agix_decision_record("desplegar el viernes", None)
    assert server.agix_decision_review()["repeated_errors"] == []
    server.agix_decision_record("desplegar el viernes", False)
    assert server.agix_decision_review()["repeated_errors"] == []  # un solo fallo real
    server.agix_decision_record("desplegar el viernes", False)
    assert server.agix_decision_review()["repeated_errors"] == ["desplegar el viernes"]


def test_una_meta_solo_con_pendientes_no_rompe_la_revision(server):
    server.agix_decision_record("a", True, goal="calidad")
    server.agix_decision_record("b", None, goal="solo pendientes")
    r = server.agix_decision_review()
    assert r["by_goal"].get("solo pendientes", {}).get("success_rate") is None
    assert r["by_goal"]["calidad"]["success_rate"] == 1.0


# --------------------------------------------------------------------------- todas las superficies


def test_todas_las_superficies_dan_el_mismo_porcentaje(server):
    """Coherencia de la metacognición, de Qualia y del autorretrato: la de las decisiones con
    resultado (1 de 2), con una meta que solo tiene pendientes (antes: división por cero)."""
    _mezcla(server)
    server.agix_decision_record("c", None, goal="solo pendientes")
    assert server.agix_metacognition_state()["coherence"] == pytest.approx(0.5)
    assert server.agix_qualia_state()["meta"]["coherence"] == pytest.approx(0.5)
    retrato = server.agix_identity_portrait()
    assert retrato["metacognition"]["coherence"] == pytest.approx(0.5)
    assert "50%" in retrato["synthesis"]
    assert "de mis 4 decisiones" not in retrato["synthesis"]  # no cuenta las pendientes
    r = server.agix_decision_record("d", True)
    assert r["coherence"] == pytest.approx(2 / 3, abs=1e-3)  # el servidor redondea a 4 decimales


def test_meta_evaluate_comparte_historial_sin_contar_pendientes(server):
    server.agix_decision_record("algo que salió bien", True)
    server.agix_decision_record("algo sin resultado aún", None)
    r = server.agix_meta_evaluate({"metas": [], "historial": []}, "otra acción",
                                  {"exito": True, "impacto": {"pro_vida": 0.8, "no_dano": 0.9, "respeto": 0.8}})
    assert r["coherence"] == 1.0  # 2 de 2 con resultado; con la pendiente como fallo, 2/3


# --------------------------------------------------------------------------- agix_outcome_update


def test_fijar_el_resultado_de_una_decision_pendiente_la_hace_contar(server):
    server.agix_decision_record("probar antes de subir", True)
    server.agix_decision_record("esperar la revisión del PR", None, goal="calidad")
    did = _id_decision(server, "esperar la revisión del PR")
    timestamp = _registro(server, did)["timestamp"]

    out = server.agix_outcome_update(did, True, reason="el PR se fusionó en main")
    assert out["id"] == did and out["success"] is True
    assert server.agix_metacognition_state()["coherence"] == 1.0
    assert server.agix_decision_review()["by_goal"]["calidad"]["successes"] == 1
    # El cambio se escribe en el propio registro y no cambia su marca de tiempo (que es su id).
    assert _registro(server, did)["resultado"]["exito"] is True
    assert _registro(server, did)["timestamp"] == timestamp
    server.agix_outcome_update(did, False, reason="se revirtió al día siguiente")  # el id sigue valiendo
    assert server.agix_metacognition_state()["coherence"] == pytest.approx(1 / 2)


def test_se_puede_pasar_a_pendiente_y_cambiar_entre_true_y_false(server):
    server.agix_decision_record("a", True)
    server.agix_decision_record("b", True)
    did = _id_decision(server, "b")
    server.agix_outcome_update(did, False, reason="falló en producción")
    assert server.agix_metacognition_state()["coherence"] == pytest.approx(1 / 2)
    server.agix_outcome_update(did, True, reason="era un falso positivo")
    assert server.agix_metacognition_state()["coherence"] == 1.0
    server.agix_outcome_update(did, None, reason="no se pudo verificar")  # bool → pendiente
    assert server.agix_metacognition_state()["coherence"] == 1.0  # solo cuenta la «a»
    fila = next(r for r in server.agix_metacognition_state()["recent"] if r["id"] == did)
    assert fila["success"] is None
    assert _registro(server, did)["resultado"].get("exito") is None
    assert [p["id"] for p in server.agix_decision_review()["pending"]] == [did]


def test_reabrir_como_pendiente_saca_la_decision_de_los_aciertos_de_la_revision(server):
    server.agix_decision_record("red de Qualia diferida", True, goal="estabilidad",
                                lesson="RESULTADO PENDIENTE: no se ha construido nada")
    did = _id_decision(server, "red de Qualia diferida")
    assert server.agix_decision_review()["successes"] == 1
    server.agix_outcome_update(did, None, reason="el resultado aún no se conoce")
    r = server.agix_decision_review()
    assert (r["successes"], r["errors"]) == (0, 0)
    assert r["by_goal"].get("estabilidad", {}).get("success_rate") is None
    assert [p["id"] for p in r["pending"]] == [did]


def test_fijar_el_resultado_de_un_episodio_pendiente(server):
    server.agix_memory_record("S1", "D1", "O1", True)
    server.agix_memory_record("S2", "D2", "aún no se sabe", None)
    eid = _id_episodio(server, "S2")
    server.agix_outcome_update(eid, False, reason="el despliegue falló", outcome="falló el despliegue")
    recientes = server.agix_memory_recent()
    assert recientes["success_rate"] == pytest.approx(0.5)
    assert recientes["recent"][-1]["exito"] is False
    assert recientes["recent"][-1]["resultado"] == "falló el despliegue"
    assert recientes["recent"][-1]["id"] == eid  # el id sigue valiendo
    server.agix_outcome_update(eid, None, reason="en realidad no se verificó")
    assert server.agix_memory_recent()["success_rate"] == 1.0


def test_la_leccion_opcional_sustituye_la_de_la_decision(server):
    server.agix_decision_record("esperar la revisión del PR", None, lesson="resultado pendiente")
    did = _id_decision(server, "esperar la revisión del PR")
    server.agix_outcome_update(did, True, reason="fusionado", lesson="el PR se fusionó en main")
    lecciones = [r["lesson"] for r in server.agix_decision_review()["recorded_lessons"]]
    assert lecciones == ["el PR se fusionó en main"]


def test_cada_cambio_de_success_queda_en_curacion_json(server):
    server.agix_decision_record("esperar la revisión del PR", None)
    did = _id_decision(server, "esperar la revisión del PR")
    server.agix_outcome_update(did, True, reason="fusionado en main")
    server.agix_outcome_update(did, False, reason="revertido")
    server.agix_outcome_update(did, None, reason="el revert se anuló, a la espera")
    cambios = _cambios_de_exito(server, did)
    assert [(c["from"], c["to"], c["reason"]) for c in cambios] == [
        (None, True, "fusionado en main"), (True, False, "revertido"),
        (False, None, "el revert se anuló, a la espera")]
    assert all(c["field"] == "success" and c["at"] for c in cambios)


def test_el_cambio_de_un_episodio_tambien_queda_en_curacion_json(server):
    server.agix_memory_record("S1", "D1", "O1", None)
    eid = _id_episodio(server, "S1")
    server.agix_outcome_update(eid, True, reason="comprobado")
    [cambio] = _cambios_de_exito(server, eid)
    assert (cambio["from"], cambio["to"], cambio["reason"]) == (None, True, "comprobado")


def test_los_cambios_de_leccion_no_se_confunden_con_los_de_success(server):
    server.agix_decision_record("a", None, lesson="resultado pendiente")
    did = _id_decision(server, "a")
    server.agix_lesson_correct(did, "otra lección", reason="matiz")
    assert _cambios_de_exito(server, did) == []
    server.agix_outcome_update(did, True, reason="confirmado")
    assert len(_cambios_de_exito(server, did)) == 1
    assert len(_curacion(server)["corrections"][did]) >= 2  # la corrección de la lección sigue ahí


def test_el_resultado_fijado_sobrevive_a_un_reinicio(server, restart):
    server.agix_decision_record("probar antes de subir", True)
    server.agix_decision_record("esperar la revisión del PR", None)
    server.agix_memory_record("S1", "D1", "O1", None)
    did = _id_decision(server, "esperar la revisión del PR")
    eid = _id_episodio(server, "S1")
    antes = server.agix_metacognition_state()
    assert antes["coherence"] == 1.0  # pendiente antes y después de reiniciar
    s2 = restart(server)
    assert [r["success"] for r in s2.agix_metacognition_state()["recent"]] == [True, None]
    assert s2.agix_memory_recent()["success_rate"] is None
    s2.agix_outcome_update(did, False, reason="falló")
    s2.agix_outcome_update(eid, True, reason="bien")
    s3 = restart(s2)
    assert s3.agix_metacognition_state()["coherence"] == pytest.approx(1 / 2)
    assert s3.agix_memory_recent()["success_rate"] == 1.0
    assert len(_cambios_de_exito(s3, did)) == 1 and len(_cambios_de_exito(s3, eid)) == 1


# --------------------------------------------------------------------------- errores de entrada


@pytest.mark.parametrize("motivo", ["", "   "])
def test_outcome_update_exige_motivo(server, motivo):
    server.agix_decision_record("a", None)
    did = _id_decision(server, "a")
    with pytest.raises(ValueError, match="reason|motivo"):  # ToolInputError es un ValueError
        server.agix_outcome_update(did, True, reason=motivo)
    assert _cambios_de_exito(server, did) == []
    assert _registro(server, did)["resultado"].get("exito") is None  # no cambió nada


@pytest.mark.parametrize("ident", ["d:no-existe", "e:no-existe", "x:1", "", "sin-prefijo"])
def test_outcome_update_rechaza_ids_desconocidos(server, ident):
    server.agix_decision_record("a", None)
    with pytest.raises(ValueError, match="[Ii]d"):
        server.agix_outcome_update(ident, True, reason="prueba")


def test_outcome_update_rechaza_las_entradas_de_la_autonarrativa(server):
    """Las experiencias de la autonarrativa (n:...) no tienen resultado."""
    server.agix_narrative_store("Prioricé la estabilidad", values=["calidad"])
    nid = server.agix_narrative_query("estabilidad", top=1)["results"][0]["entry_id"]
    with pytest.raises(ValueError, match="n:|autonarrativa"):
        server.agix_outcome_update(nid, True, reason="prueba")


def test_la_leccion_es_solo_de_decisiones_y_el_outcome_solo_de_episodios(server):
    server.agix_decision_record("a", None)
    server.agix_memory_record("S1", "D1", "O1", None)
    did, eid = _id_decision(server, "a"), _id_episodio(server, "S1")
    with pytest.raises(ValueError, match="lesson"):
        server.agix_outcome_update(eid, True, reason="prueba", lesson="no aplica a un episodio")
    with pytest.raises(ValueError, match="outcome"):
        server.agix_outcome_update(did, True, reason="prueba", outcome="no aplica a una decisión")
    assert _cambios_de_exito(server, did) == [] and _cambios_de_exito(server, eid) == []


# --------------------------------------------------------------------------- mismo valor: no hace nada


def test_el_mismo_valor_se_acepta_sin_hacer_nada_ni_escribir_en_corrections(server):
    server.agix_decision_record("a", True)
    server.agix_decision_record("b", None)
    a, b = _id_decision(server, "a"), _id_decision(server, "b")
    antes = _curacion(server)
    out_a = server.agix_outcome_update(a, True, reason="comprobado otra vez")
    out_b = server.agix_outcome_update(b, None, reason="sigue sin saberse")
    assert out_a["changed"] is False and out_a["success"] is True
    assert out_b["changed"] is False and out_b["success"] is None
    assert _curacion(server) == antes
    assert _cambios_de_exito(server, a) == [] and _cambios_de_exito(server, b) == []
    assert server.agix_metacognition_state()["coherence"] == 1.0


def test_el_mismo_valor_en_un_episodio_tampoco_escribe(server):
    server.agix_memory_record("S1", "D1", "O1", False)
    eid = _id_episodio(server, "S1")
    antes = _curacion(server)
    out = server.agix_outcome_update(eid, False, reason="comprobado otra vez")
    assert out["changed"] is False
    assert _curacion(server) == antes


def test_un_cambio_real_devuelve_changed_true(server):
    server.agix_decision_record("a", None)
    out = server.agix_outcome_update(_id_decision(server, "a"), True, reason="fusionado")
    assert out["changed"] is True


def test_si_solo_cambia_la_leccion_se_aplica_la_leccion_y_no_hay_cambio_de_success(server):
    server.agix_decision_record("a", True, lesson="L1")
    did = _id_decision(server, "a")
    out = server.agix_outcome_update(did, True, reason="matiz", lesson="L2")
    assert out["changed"] is True and out["success"] is True
    assert _cambios_de_exito(server, did) == []
    [cambio] = _cambios(server, did, "lesson")
    assert (cambio["to"], cambio["reason"]) == ("L2", "matiz")
    assert [r["lesson"] for r in server.agix_decision_review()["recorded_lessons"]] == ["L2"]
    # La misma lección otra vez: no hay nada que cambiar.
    otra = server.agix_outcome_update(did, True, reason="matiz", lesson="L2")
    assert otra["changed"] is False
    assert len(_cambios(server, did, "lesson")) == 1


def test_si_solo_cambia_el_outcome_se_aplica_el_outcome(server):
    server.agix_memory_record("S1", "D1", "texto original", True)
    eid = _id_episodio(server, "S1")
    out = server.agix_outcome_update(eid, True, reason="matiz", outcome="texto nuevo")
    assert out["changed"] is True
    assert _cambios_de_exito(server, eid) == []
    assert server.agix_memory_recent()["recent"][-1]["resultado"] == "texto nuevo"
    assert server.agix_outcome_update(eid, True, reason="matiz", outcome="texto nuevo")["changed"] is False
    assert len(_cambios(server, eid, "outcome")) == 1


# --------------------------------------------------------------------------- retiradas y fusionadas


def test_se_puede_cambiar_el_resultado_de_una_entrada_retirada_y_queda_en_corrections(server):
    server.agix_decision_record("a", None)
    server.agix_memory_record("S1", "D1", "O1", None)
    did, eid = _id_decision(server, "a"), _id_episodio(server, "S1")
    server.agix_memory_retire([did, eid], reason="obsoletas")
    assert server.agix_outcome_update(did, False, reason="se supo después")["changed"] is True
    assert server.agix_outcome_update(eid, True, reason="se supo después")["changed"] is True
    assert [(c["from"], c["to"]) for c in _cambios_de_exito(server, did)] == [(None, False)]
    assert [(c["from"], c["to"]) for c in _cambios_de_exito(server, eid)] == [(None, True)]
    assert {did, eid} <= set(_curacion(server)["retired"])  # siguen retiradas


def test_se_puede_cambiar_el_resultado_de_una_entrada_fusionada(server):
    server.agix_decision_record("desplegar el viernes", None, lesson="sin margen para revertir")
    server.agix_decision_record("desplegar el viernes", None, lesson="otra vez sin margen")
    ids = [r["id"] for r in server.agix_metacognition_state(recent=100)["recent"]]
    server.agix_memory_merge(keep=ids[1], merge=[ids[0]])
    assert server.agix_outcome_update(ids[0], False, reason="falló")["changed"] is True
    assert _curacion(server)["retired"][ids[0]]["merged_into"] == ids[1]
    assert [(c["from"], c["to"]) for c in _cambios_de_exito(server, ids[0])] == [(None, False)]


# --------------------------------------------------------------------------- qué va a corrections


def test_el_texto_anterior_del_outcome_va_a_corrections_con_field_outcome(server):
    server.agix_memory_record("S1", "D1", "texto original", None)
    eid = _id_episodio(server, "S1")
    server.agix_outcome_update(eid, True, reason="confirmado", outcome="texto nuevo")
    [cambio] = _cambios(server, eid, "outcome")
    assert (cambio["from"], cambio["to"], cambio["reason"]) == ("texto original", "texto nuevo", "confirmado")
    assert cambio["at"]
    assert server.agix_memory_recent()["recent"][-1]["resultado"] == "texto nuevo"
    # Sucesivos cambios encadenan el texto anterior.
    server.agix_outcome_update(eid, True, reason="otra vez", outcome="texto final")
    assert [(c["from"], c["to"]) for c in _cambios(server, eid, "outcome")] == [
        ("texto original", "texto nuevo"), ("texto nuevo", "texto final")]


def test_success_y_lesson_o_outcome_son_entradas_separadas_de_corrections(server):
    server.agix_decision_record("a", None, lesson="resultado pendiente")
    server.agix_memory_record("S1", "D1", "O1", None)
    did, eid = _id_decision(server, "a"), _id_episodio(server, "S1")
    server.agix_outcome_update(did, True, reason="fusionado", lesson="el PR se fusionó")
    server.agix_outcome_update(eid, True, reason="comprobado", outcome="O2")
    campos = {i: sorted(c.get("field") for c in _curacion(server)["corrections"][i]) for i in (did, eid)}
    assert campos == {did: ["lesson", "success"], eid: ["outcome", "success"]}
    [de_leccion] = _cambios(server, did, "lesson")
    assert de_leccion["to"] == "el PR se fusionó" and de_leccion["reason"] == "fusionado"
    [de_exito] = _cambios_de_exito(server, did)
    assert (de_exito["from"], de_exito["to"]) == (None, True)


def test_lesson_correct_tambien_anota_el_campo_lesson(server):
    server.agix_decision_record("a", True, lesson="L1")
    did = _id_decision(server, "a")
    server.agix_lesson_correct(did, "L2", reason="matiz")
    [cambio] = _cambios(server, did, "lesson")
    assert (cambio["to"], cambio["reason"]) == ("L2", "matiz")


# --------------------------------------------------------------------------- _memory_evidence


def test_un_episodio_pendiente_no_cuenta_como_fallo_ni_resta_en_la_deliberacion(server):
    """agix_resolve_internal_conflict usa _memory_evidence: antes, un episodio sin resultado era
    un fallo y la voz respaldada por él perdía puntos."""
    server.agix_memory_record("probar con cola de mensajes", "montar la cola", "aún no se sabe", None)
    r = server.agix_resolve_internal_conflict([
        {"text": "usar cola", "weight": 0.5, "memory": "cola de mensajes"},
        {"text": "llamada directa", "weight": 0.5}])
    ev = r["evidence"]["usar cola"]
    assert ev["failures"] == 0 and ev["successes"] == 0 and ev["outcome"] == 0.0
    assert r["scores"]["usar cola"] == r["scores"]["llamada directa"] == 0.5
    assert r["resolved"] is False  # sin ventaja: el conflicto sigue abierto


def test_los_pendientes_no_diluyen_el_balance_de_los_episodios_con_resultado(server):
    server.agix_memory_record("probar con cola de mensajes", "montar la cola", "funcionó", True)
    server.agix_memory_record("probar con cola de mensajes", "ajustar la cola", "falló", False)
    server.agix_memory_record("probar con cola de mensajes", "escalar la cola", "sin medir", None)
    server.agix_memory_record("probar con cola de mensajes", "monitorizar la cola", "sin medir", None)
    ev = server.agix_resolve_internal_conflict([
        {"text": "usar cola", "weight": 0.5, "memory": "cola de mensajes"},
        {"text": "otra", "weight": 0.4}])["evidence"]["usar cola"]
    assert (ev["successes"], ev["failures"], ev["outcome"]) == (1, 1, 0.0)  # 2 de 4 con resultado
    server.agix_memory_record("probar con cola de mensajes", "cerrar la cola", "ya funciona", True)
    ev = server.agix_resolve_internal_conflict([
        {"text": "usar cola", "weight": 0.5, "memory": "cola de mensajes"},
        {"text": "otra", "weight": 0.4}])["evidence"]["usar cola"]
    assert (ev["successes"], ev["failures"]) == (2, 1)
    assert ev["outcome"] == pytest.approx(1 / 3, abs=1e-3)  # el servidor redondea a 4 decimales


def test_fijar_el_resultado_de_un_episodio_cambia_su_peso_en_la_deliberacion(server):
    server.agix_memory_record("probar con cola de mensajes", "montar la cola", "aún no se sabe", None)
    eid = _id_episodio(server, "probar con cola de mensajes")
    voces = [{"text": "usar cola", "weight": 0.5, "memory": "cola de mensajes"},
             {"text": "llamada directa", "weight": 0.5}]
    assert server.agix_resolve_internal_conflict(voces)["scores"]["usar cola"] == 0.5
    server.agix_outcome_update(eid, False, reason="la cola perdió mensajes")
    assert server.agix_resolve_internal_conflict(voces)["scores"]["usar cola"] < 0.5
