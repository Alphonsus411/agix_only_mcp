"""Fase 1 de la hoja de ruta de Qualia: que el estado deje de aplanarse.

La plasticidad de AGIX sustituye cada emoción por una mezcla de todas (la matriz W normalizada por
filas, aplicada entera). Con una W que ya ha acumulado co-activaciones, las emociones nunca vividas
no bajan de ~0,10 y la dominante apenas se distingue de la segunda. MixedEmotionalPlasticity mezcla
solo una parte: (1 − α)·e + α·norm(W)·e, con α = PLASTICITY_MIX = 0,1 (decisión del usuario, medida
con las últimas 100 entradas del diario real). La W guardada sigue siendo la acumulación hebbiana de
AGIX, en bruto: nunca se normaliza ni se reescribe.
"""
import importlib
import json

import numpy as np
import pytest

from agix.learning.plasticity import HebbianPlasticity
from agix.qualia.neuro_plastic import EmotionalPlasticity
from agix.qualia.spirit import QualiaSpirit

ORDEN = ["alegría", "curiosidad", "tristeza", "miedo", "sorpresa"]
# Estado y W de una Qualia que ya ha vivido mucho: diagonal > 1 (la W en bruto crece sin límite) y
# co-activaciones fuera de la diagonal, como en la Qualia real (diagonal 1,04–1,25, fuera ≤ 0,19).
ESTADO = {"alegría": 0.2483, "curiosidad": 0.1465, "tristeza": 0.1383, "miedo": 0.163, "sorpresa": 0.139}
W_ACUMULADA = np.diag([1.25, 1.06, 1.04, 1.17, 1.04]) + 0.12 * (1 - np.eye(5))


def _plasticidad(server, pesos, orden):
    p = server.MixedEmotionalPlasticity()
    n = len(orden)
    p.emotion_order = list(orden)
    p.model = HebbianPlasticity(n, n, learning_rate=p.learning_rate)
    p.model.weights = np.array(pesos, dtype=float)
    return p


def _qualia_aplanada(server):
    """Pone la Qualia del servidor en un estado ya vivido (emociones y W) y lo guarda."""
    sp = server._spirit
    sp.estado_emocional.emociones = dict(ESTADO)
    n = len(ORDEN)
    sp.plasticidad.emotion_order = list(ORDEN)
    sp.plasticidad.model = HebbianPlasticity(n, n, learning_rate=sp.plasticidad.learning_rate)
    sp.plasticidad.model.weights = W_ACUMULADA.copy()
    with server.storage.lock(server.QUALIA_DIR):
        server._save_spirit()


def _vivir(server, serie):
    for emocion, carga in serie:
        server.agix_qualia_experience("serie", carga, emocion)
    return server._spirit.estado_emocional.emociones


# --------------------------------------------------------------- norm(W)


def test_la_mezcla_es_un_decimo_y_no_se_configura(server):
    assert server.PLASTICITY_MIX == 0.1
    params = server.agix_qualia_configure.__code__.co_varnames[:server.agix_qualia_configure.__code__.co_argcount]
    assert not any("mix" in p or "alpha" in p or "alfa" in p for p in params)


def test_norm_w_cada_fila_suma_uno(server):
    p = _plasticidad(server, [[2, 1, 1], [0, 1, 0], [1, 1, 2]], ["a", "b", "c"])
    norm = p.norm_weights()
    assert norm.sum(axis=1) == pytest.approx([1.0, 1.0, 1.0])
    assert norm == pytest.approx(np.array([[0.5, 0.25, 0.25], [0, 1, 0], [0.25, 0.25, 0.5]]))


def test_norm_w_fila_de_ceros_es_la_identidad(server):
    p = _plasticidad(server, [[0, 0, 0], [1, 3, 0], [0, 0, 0]], ["a", "b", "c"])
    norm = p.norm_weights()
    assert np.isfinite(norm).all()
    assert norm[0].tolist() == [1.0, 0.0, 0.0]
    assert norm[2].tolist() == [0.0, 0.0, 1.0]
    assert norm[1] == pytest.approx([0.25, 0.75, 0.0])


def test_norm_w_ignora_la_escala(server):
    base = [[2, 1, 1], [0, 1, 0], [1, 1, 2]]
    a = _plasticidad(server, base, ["a", "b", "c"]).norm_weights()
    b = _plasticidad(server, 7 * np.array(base), ["a", "b", "c"]).norm_weights()
    assert b == pytest.approx(a)


def test_norm_w_trata_los_pesos_negativos_como_cero(server):
    # sin recortar, la fila 0 sumaría 2 y daría (1,5; −0,5)
    p = _plasticidad(server, [[3, -1], [2, 2]], ["a", "b"])
    assert p.norm_weights() == pytest.approx(np.array([[1.0, 0.0], [0.5, 0.5]]))


# --------------------------------------------------------------- adjust


def test_adjust_calculado_a_mano_con_alfa_un_decimo(server):
    # norm(W) = [[.5, .25, .25], [0, 1, 0], [.25, .25, .5]];  e = (.8, .4, 0)
    # norm(W)·e = (.5, .4, .3)  →  .9·e + .1·norm(W)·e = (.77, .40, .03)
    p = _plasticidad(server, [[2, 1, 1], [0, 1, 0], [1, 1, 2]], ["a", "b", "c"])
    r = p.adjust({"a": 0.8, "b": 0.4, "c": 0.0})
    assert r == pytest.approx({"a": 0.77, "b": 0.40, "c": 0.03})
    assert list(r) == ["a", "b", "c"] and all(type(v) is float for v in r.values())


def test_adjust_conserva_las_emociones_que_el_modelo_no_conoce(server):
    p = _plasticidad(server, [[2, 1, 1], [0, 1, 0], [1, 1, 2]], ["a", "b", "c"])
    r = p.adjust({"a": 0.8, "sorpresa": 0.4})
    assert r["sorpresa"] == 0.4
    assert r["a"] == pytest.approx(0.9 * 0.8 + 0.1 * 0.5 * 0.8)


def test_adjust_sin_modelo_o_sin_emociones_devuelve_lo_mismo(server):
    p = server.MixedEmotionalPlasticity()
    assert p.adjust({"alegría": 0.3}) == {"alegría": 0.3}
    p = _plasticidad(server, np.eye(2), ["a", "b"])
    assert p.adjust({}) == {}


def test_adjust_con_w_diagonal_devuelve_e(server):
    p = _plasticidad(server, np.diag([2.0, 3.0, 1.0]), ["a", "b", "c"])
    e = {"a": 0.8, "b": 0.4, "c": 0.0}
    assert p.adjust(e) == pytest.approx(e)


def test_adjust_recorta_a_cero_y_uno(server):
    p = _plasticidad(server, np.diag([2.0, 3.0, 1.0]), ["a", "b", "c"])
    r = p.adjust({"a": 1.5, "b": -0.2, "c": 0.5})
    assert r == pytest.approx({"a": 1.0, "b": 0.0, "c": 0.5})


def test_adjust_no_toca_la_w(server):
    pesos = [[2, 1, 1], [0, 1, 0], [1, 1, 2]]
    p = _plasticidad(server, pesos, ["a", "b", "c"])
    p.norm_weights()
    p.adjust({"a": 0.8, "b": 0.4, "c": 0.0})
    assert p.model.weights.tolist() == np.array(pesos, dtype=float).tolist()


# --------------------------------------------------------------- series sobre una Qualia en carpeta temporal


def test_las_emociones_nunca_vividas_caen_a_menos_de_la_mitad(server):
    _qualia_aplanada(server)
    inicial = server._spirit.estado_emocional.emociones["tristeza"]
    # Experiencias que nunca incluyen «tristeza», con cargas como las de la serie real (media 0,435,
    # entre 0,25 y 0,8): alternas 0,45 / 0,40. Medido: con la mezcla baja de la mitad en la entrada
    # 11 (límite: 20); con la plasticidad de AGIX no baja en 30 (se queda en ~0,135).
    entrada_bajo_la_mitad = None
    for n in range(1, 21):
        emociones = _vivir(server, [("alegría", 0.45) if n % 2 else ("miedo", 0.40)])
        if emociones["tristeza"] < 0.5 * inicial:
            entrada_bajo_la_mitad = n
            break
    assert entrada_bajo_la_mitad is not None


def test_veinte_experiencias_de_una_emocion_la_hacen_dominar_con_contraste(server):
    _qualia_aplanada(server)
    emociones = _vivir(server, [("tristeza", 0.5)] * 20)
    primera, segunda = sorted(emociones.values(), reverse=True)[:2]
    assert max(emociones, key=emociones.get) == "tristeza"
    assert primera >= 5 * segunda


# --------------------------------------------------------------- la W guardada


def test_la_w_guardada_es_la_acumulacion_hebbiana_de_agix_sin_normalizar(server, monkeypatch):
    vistos = []
    original = server.MixedEmotionalPlasticity.update

    def espiar(self, emociones):
        vistos.append(dict(emociones))
        original(self, emociones)

    monkeypatch.setattr(server.MixedEmotionalPlasticity, "update", espiar)
    _vivir(server, [("alegría", 0.8), ("miedo", 0.6), ("tristeza", 0.5), ("curiosidad", 0.7)] * 3)
    assert len(vistos) == 12

    referencia = EmotionalPlasticity()  # la de AGIX, alimentada con los mismos estados
    for v in vistos:
        referencia.update(v)
    guardada = json.loads((server.QUALIA_DIR / "qualia_modelos.json").read_text(encoding="utf-8"))["plasticidad"]
    assert guardada["order"] == referencia.emotion_order
    assert guardada["weights"] == referencia.model.weights.tolist()  # exacta, sin normalizar
    w = np.array(guardada["weights"])
    assert np.diag(w).max() > 1.0
    assert not np.allclose(w.sum(axis=1), 1.0)


# --------------------------------------------------------------- dónde se instala la subclase


def test_new_spirit_instala_la_subclase_conservando_el_learning_rate(server):
    sp = server._new_spirit(server._load_qualia_config())
    assert isinstance(sp.plasticidad, server.MixedEmotionalPlasticity)
    assert sp.plasticidad.learning_rate == EmotionalPlasticity().learning_rate
    sin = server._new_spirit({**server._load_qualia_config(), "plasticidad": False})
    assert sin.plasticidad is None


def test_con_mezcla_conserva_la_w_el_orden_y_el_learning_rate_de_la_que_sustituye(server):
    sp = QualiaSpirit("Otra", plasticidad=True)
    sp.plasticidad.learning_rate = 0.05
    sp.plasticidad.emotion_order = ["a", "b"]
    sp.plasticidad.model = HebbianPlasticity(2, 2, learning_rate=0.05)
    sp.plasticidad.model.weights = np.array([[1.5, 0.2], [0.1, 1.2]])
    server._with_mixed_plasticity(sp)
    assert isinstance(sp.plasticidad, server.MixedEmotionalPlasticity)
    assert sp.plasticidad.learning_rate == 0.05
    assert sp.plasticidad.emotion_order == ["a", "b"]
    assert sp.plasticidad.model.weights.tolist() == [[1.5, 0.2], [0.1, 1.2]]
    server._with_mixed_plasticity(sp)  # idempotente: la misma instancia
    sin = QualiaSpirit("Sin", plasticidad=False)
    server._with_mixed_plasticity(sin)
    assert sin.plasticidad is None


def test_configure_plasticity_true_instala_la_subclase(server):
    server.agix_qualia_configure(plasticity=False)
    assert server._spirit.plasticidad is None
    server.agix_qualia_configure(plasticity=True)
    assert isinstance(server._spirit.plasticidad, server.MixedEmotionalPlasticity)


def test_load_models_deja_la_subclase_con_la_w_guardada(server):
    _vivir(server, [("alegría", 0.8), ("miedo", 0.6), ("tristeza", 0.5)])
    guardada = json.loads((server.QUALIA_DIR / "qualia_modelos.json").read_text(encoding="utf-8"))["plasticidad"]
    sp = QualiaSpirit("Otra", plasticidad=True)  # con la plasticidad de AGIX
    assert type(sp.plasticidad) is EmotionalPlasticity
    server._load_models(sp)
    assert isinstance(sp.plasticidad, server.MixedEmotionalPlasticity)
    assert sp.plasticidad.emotion_order == guardada["order"]
    assert sp.plasticidad.model.weights.tolist() == guardada["weights"]
    assert sp.plasticidad.learning_rate == EmotionalPlasticity().learning_rate


def test_recargar_desde_disco_deja_la_subclase_y_la_misma_w(server):
    _vivir(server, [("alegría", 0.8), ("miedo", 0.6), ("tristeza", 0.5)])
    antes = server._spirit.plasticidad.model.weights.tolist()
    s2 = importlib.reload(server)
    assert isinstance(s2._spirit.plasticidad, s2.MixedEmotionalPlasticity)
    assert s2._spirit.plasticidad.model.weights.tolist() == antes


# --------------------------------------------------------------- sin reset ni migración


def test_un_estado_guardado_con_el_codigo_anterior_se_carga_tal_cual_y_leer_no_escribe(server):
    # Estado «anterior»: vivido con la plasticidad de AGIX, sin mezcla.
    sp = server._spirit
    sp.plasticidad = EmotionalPlasticity()
    with server._quiet():
        for evento, carga, emocion in [("a", 0.8, "alegría"), ("b", 0.6, "miedo"), ("c", 0.5, "tristeza")]:
            sp.experimentar(evento, carga, emocion)
    with server.storage.lock(server.QUALIA_DIR):
        server._save_spirit()
    emociones = dict(sp.estado_emocional.emociones)
    pesos = sp.plasticidad.model.weights.tolist()
    nombres = ("qualia_estado.json", "qualia_modelos.json")
    antes = {n: ((server.QUALIA_DIR / n).read_bytes(), (server.QUALIA_DIR / n).stat().st_mtime_ns) for n in nombres}

    s2 = importlib.reload(server)  # reinicio con el código nuevo
    estado = s2.agix_qualia_state()

    # las mismas emociones, sin tocar, hasta la primera experiencia (la herramienta las redondea a 4)
    assert s2._spirit.estado_emocional.emociones == emociones
    assert estado["emotions"] == {k: round(v, 4) for k, v in emociones.items()}
    assert isinstance(s2._spirit.plasticidad, s2.MixedEmotionalPlasticity)
    assert s2._spirit.plasticidad.model.weights.tolist() == pesos
    despues = {n: ((s2.QUALIA_DIR / n).read_bytes(), (s2.QUALIA_DIR / n).stat().st_mtime_ns) for n in nombres}
    assert despues == antes  # ni un byte escrito al cargar y leer
