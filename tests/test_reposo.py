"""Reposo de Qualia: sin experiencias, las emociones negativas pierden carga.

reposo.reposar(emociones, transcurrido) es una función pura. El servidor guarda la hora UTC de la
última experiencia en qualia_reposo.json ({"ultima": ISO, "entradas": n}), aplica el reposo una vez justo antes de
vivir la siguiente y las lecturas (herramientas y hook) lo muestran sin escribir nada. Baja la
carga, no la lección: no toca el diario, la procedencia ni las decisiones."""
import copy
import importlib
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "hooks" / "agix_context.py"
NEGATIVAS = {"tristeza", "miedo", "enojo", "ira", "frustracion", "culpa", "ansiedad",
             "remordimiento", "verguenza", "asco", "desesperanza"}
# estado real de referencia (2026-12-17, tras la fase 1)
REFERENCIA = {"alegría": 0.39, "miedo": 0.22, "curiosidad": 0.10, "sorpresa": 0.10, "tristeza": 0.10}
MIEDOSO = {"alegría": 0.39, "miedo": 0.6}
NOCHE = timedelta(hours=10)
# REFERENCIA tras 10 h, calculada a mano (factor 0,5^2,5 = 0,177; miedo y tristeza caen al suelo).
# No sale de reposar(): el control no puede depender de lo que se está probando.
DESCANSADA = {**REFERENCIA, "miedo": 0.05, "tristeza": 0.05}


@pytest.fixture()
def reposo(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    return importlib.import_module("reposo")


def horas(h):
    return timedelta(hours=h)


# --------------------------------------------------------------------------- función pura


def test_las_negativas_son_las_de_siempre(reposo):
    assert reposo.NEGATIVE_EMOTIONS == NEGATIVAS


def test_el_servidor_usa_las_del_modulo(reposo, server):
    assert server.NEGATIVE_EMOTIONS is reposo.NEGATIVE_EMOTIONS


@pytest.mark.parametrize("transcurrido", [timedelta(0), timedelta(minutes=29, seconds=59),
                                          -timedelta(seconds=1), -horas(8)])
def test_antes_de_media_hora_o_con_tiempo_negativo_no_cambia(reposo, transcurrido):
    assert reposo.reposar({"miedo": 0.8, "alegría": 0.4}, transcurrido) == {"miedo": 0.8, "alegría": 0.4}


@pytest.mark.parametrize("transcurrido, factor", [
    (timedelta(minutes=30), 0.5 ** 0.125),  # desde los 30 min cuenta todo el tiempo
    (horas(1), 0.840896),
    (horas(4), 0.5),
    (horas(8), 0.25),
])
def test_media_vida_de_cuatro_horas(reposo, transcurrido, factor):
    assert reposo.reposar({"miedo": 0.8}, transcurrido)["miedo"] == pytest.approx(0.8 * factor)


def test_el_suelo_y_las_que_ya_estan_por_debajo(reposo):
    antes = {"miedo": 0.2, "tristeza": 0.05, "asco": 0.03, "ira": 0.0}
    assert reposo.reposar(antes, horas(24)) == {"miedo": 0.05, "tristeza": 0.05, "asco": 0.03, "ira": 0.0}


def test_compara_sin_tildes_ni_mayusculas_y_conserva_la_clave(reposo):
    out = reposo.reposar({"Frustración": 0.8, "MIEDO": 0.8, "vergüenza": 0.8}, horas(4))
    assert out == {"Frustración": pytest.approx(0.4), "MIEDO": pytest.approx(0.4),
                   "vergüenza": pytest.approx(0.4)}


def test_las_demas_ni_se_tocan_ni_se_crean(reposo):
    antes = {"alegría": 0.9, "curiosidad": 0.5, "sorpresa": 0.2, "nostalgia": 0.7}
    assert reposo.reposar(antes, horas(24)) == antes
    assert reposo.reposar({}, horas(24)) == {}


@pytest.mark.parametrize("transcurrido", [timedelta(0), horas(8)])
def test_devuelve_otro_diccionario_sin_modificar_el_de_entrada(reposo, transcurrido):
    antes = {"miedo": 0.8, "alegría": 0.4}
    copia = copy.deepcopy(antes)
    out = reposo.reposar(antes, transcurrido)
    assert out is not antes and antes == copia


def test_reposo_solo_usa_la_biblioteca_estandar(reposo):
    codigo = ("import json, sys\n"
              "sys.path.insert(0, sys.argv[1])\n"
              "from datetime import timedelta\n"
              "import reposo\n"
              "reposo.reposar({'miedo': 0.5}, timedelta(hours=1))\n"
              "print(json.dumps(sorted({m.split('.')[0] for m in sys.modules})))\n")
    out = subprocess.run([sys.executable, "-c", codigo, str(ROOT)], capture_output=True, text=True,
                         timeout=60)
    assert out.returncode == 0, out.stderr
    assert not set(json.loads(out.stdout)) & {"agix", "numpy", "server", "mcp", "pydantic"}


# --------------------------------------------------------------------------- integración


def _archivo(server) -> Path:
    return server.QUALIA_DIR / "qualia_reposo.json"


def _marcar(server, momento: datetime) -> None:
    marca = {"ultima": momento.isoformat(), "entradas": len(server._spirit.diario())}
    _archivo(server).write_text(json.dumps(marca), encoding="utf-8")


def _preparar(server, emociones, hace=None, modo_desconexion=False):
    """Qualia recién creada con ese estado y, si se indica, la última experiencia `hace` tiempo."""
    server.agix_qualia_configure(reset=True)
    server._spirit.estado_emocional.emociones = dict(emociones)
    server._spirit.modo_desconexion = modo_desconexion
    with server.storage.lock(server.QUALIA_DIR):
        server._save_spirit()
    _archivo(server).unlink(missing_ok=True)
    if hace is not None:
        _marcar(server, datetime.now(timezone.utc) - hace)


def _disco(server) -> dict:
    """Los archivos de la Qualia tal como están."""
    return {p.name: p.read_bytes() for p in server.QUALIA_DIR.glob("qualia_*") if p.is_file()}


def _emociones_guardadas(server) -> dict:
    estado = json.loads(server.QUALIA_STATE_PATH.read_text(encoding="utf-8"))
    return next(json.loads(e["resultado"]) for e in estado["experiencias"] if e["entrada"] == "emociones")


def _vivir(server, veces=1):
    for _ in range(veces):
        out = server.agix_qualia_experience("algo bueno", 0.3, "alegría")
    return out


def _esperadas(server, veces=1, estado=DESCANSADA):
    """Control: ese estado puesto a mano y sin archivo de reposo."""
    _preparar(server, estado)
    return _vivir(server, veces)["emotions"]


def test_cada_experiencia_guarda_la_hora_en_utc(server):
    antes = datetime.now(timezone.utc)
    _vivir(server)
    marca = datetime.fromisoformat(json.loads(_archivo(server).read_text(encoding="utf-8"))["ultima"])
    assert marca.utcoffset() == timedelta(0)
    assert antes <= marca <= datetime.now(timezone.utc)


def test_el_estado_se_ve_descansado_y_leer_no_escribe(server):
    _preparar(server, REFERENCIA, hace=horas(4))
    antes = _disco(server)
    lecturas = [server.agix_qualia_state() for _ in range(10)]
    for estado in (lecturas[0], lecturas[-1]):
        assert estado["emotions"]["miedo"] == pytest.approx(0.11, abs=1e-3)
        assert estado["emotions"]["tristeza"] == pytest.approx(0.05, abs=1e-3)
        assert estado["emotions"]["alegría"] == pytest.approx(0.39)
        balance, activacion = server.affect_balance(estado["emotions"])
        assert (estado["balance"], estado["arousal"]) == (
            pytest.approx(balance, abs=1e-3), pytest.approx(activacion, abs=1e-3))
    assert _disco(server) == antes
    assert _emociones_guardadas(server) == REFERENCIA


def test_el_tono_del_estado_es_el_descansado(server):
    _preparar(server, MIEDOSO, hace=horas(8))
    estado = server.agix_qualia_state()
    assert (estado["tone"], estado["meta"]["affective_tone"]) == ("alegría", "alegría")


def test_el_autorretrato_se_ve_descansado_sin_escribir(server):
    _preparar(server, MIEDOSO, hace=horas(8))
    antes = _disco(server)
    retrato = server.agix_identity_portrait()
    assert retrato["affect"]["emotions"]["miedo"] == pytest.approx(0.15, abs=1e-3)
    assert retrato["affect"]["tone"] == "alegría"
    assert "mi tono es alegría" in retrato["synthesis"]
    assert _disco(server) == antes


def test_configure_muestra_descansado_sin_guardar_el_reposo_ni_cambiar_la_hora(server):
    _preparar(server, MIEDOSO, hace=horas(8))
    marca = _archivo(server).read_bytes()
    for _ in range(3):
        out = server.agix_qualia_configure(decay=0.9)
    assert out["emotions"]["miedo"] == pytest.approx(0.15, abs=1e-3)
    assert out["tone"] == "alegría"
    assert _emociones_guardadas(server) == MIEDOSO
    assert _archivo(server).read_bytes() == marca


def test_reset_borra_la_hora(server):
    _vivir(server)
    _marcar(server, datetime.now(timezone.utc) - horas(8))
    server.agix_qualia_configure(reset=True)
    assert not _archivo(server).exists()


def test_leer_no_recalcula_el_modo(server):
    _preparar(server, MIEDOSO, hace=horas(8), modo_desconexion=True)
    assert server.agix_qualia_state()["mode"] == "desconexion"


def test_la_experiencia_parte_del_estado_descansado(server):
    esperadas = _esperadas(server)
    _preparar(server, REFERENCIA, hace=NOCHE)
    out = _vivir(server)
    assert out["emotions"] == pytest.approx(esperadas, abs=1e-3)
    assert _emociones_guardadas(server) == pytest.approx(esperadas, abs=1e-3)


def test_dos_experiencias_seguidas_reposan_una_sola_vez(server):
    esperadas = _esperadas(server, veces=2)
    _preparar(server, REFERENCIA, hace=NOCHE)
    assert _vivir(server, 2)["emotions"] == pytest.approx(esperadas, abs=1e-3)


def test_dos_procesos_a_la_vez_reposan_una_sola_vez(server):
    esperadas = _esperadas(server, veces=2)
    _preparar(server, REFERENCIA, hace=NOCHE)
    codigo = ("import sys\n"
              "sys.path.insert(0, sys.argv[1])\n"
              "import server\n"
              "server.agix_qualia_experience('algo bueno', 0.3, 'alegría')\n")
    procesos = [subprocess.Popen([sys.executable, "-c", codigo, str(ROOT)], env=dict(os.environ),
                                 stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) for _ in range(2)]
    for p in procesos:
        _, err = p.communicate(timeout=120)
        assert p.returncode == 0, err.decode("utf-8", "replace")
    assert _emociones_guardadas(server) == pytest.approx(esperadas, abs=1e-3)


def test_el_reposo_no_anade_al_diario_ni_a_la_procedencia_ni_crea_decisiones(server):
    _preparar(server, REFERENCIA, hace=NOCHE)
    server.agix_qualia_state()
    _vivir(server)
    assert server.agix_qualia_state()["diary_total"] == 1
    assert len(json.loads(server.QUALIA_PROVENANCE.read_text(encoding="utf-8"))) == 1
    assert server._metacog.logic.registro_reflexivo == []


def test_tras_una_noche_una_alegria_no_lleva_a_desconexion(server):
    _preparar(server, REFERENCIA, hace=NOCHE)
    assert _vivir(server)["mode"] != "desconexion"


DANADOS = {"ausente": None, "roto": "{", "no es objeto": '"x"', "sin clave": '{"entradas": 0}',
           "numero": '{"ultima": 5, "entradas": 0}', "ilegible": '{"ultima": "ayer", "entradas": 0}',
           "futura": "FUTURA"}


@pytest.mark.parametrize("contenido", DANADOS.values(), ids=DANADOS.keys())
def test_sin_hora_fiable_no_hay_reposo_y_la_experiencia_la_repone(server, contenido):
    esperadas = _esperadas(server, estado=REFERENCIA)
    _preparar(server, REFERENCIA)
    if contenido == "FUTURA":
        _marcar(server, datetime.now(timezone.utc) + horas(8))
    elif contenido is not None:
        _archivo(server).write_text(contenido, encoding="utf-8")
    assert server.agix_qualia_state()["emotions"] == pytest.approx(REFERENCIA)
    assert _vivir(server)["emotions"] == pytest.approx(esperadas, abs=1e-3)
    marca = datetime.fromisoformat(json.loads(_archivo(server).read_text(encoding="utf-8"))["ultima"])
    assert marca <= datetime.now(timezone.utc)


# --------------------------------------------------------------------------- hook de contexto


def _contexto_del_hook() -> str:
    proc = subprocess.run([sys.executable, str(HOOK), "session"], input="{}", capture_output=True,
                          text=True, encoding="utf-8",
                          env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=30)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)["hookSpecificOutput"]["additionalContext"]


def _tono_del_hook(texto: str | None = None) -> str:
    texto = _contexto_del_hook() if texto is None else texto
    return texto.split("Tono emocional de Qualia: ")[1].split(".")[0]


def test_el_hook_y_el_servidor_dan_el_mismo_tono_sin_escribir(server):
    _preparar(server, MIEDOSO, hace=horas(8))
    antes = _disco(server)
    tonos = {_tono_del_hook() for _ in range(3)}
    assert tonos == {"alegría"} == {server.agix_qualia_state()["tone"]}
    assert _disco(server) == antes


@pytest.mark.parametrize("contenido", ["{", '{"ultima": "ayer", "entradas": 0}'])
def test_el_hook_con_la_hora_danada_no_reposa_ni_falla(server, contenido):
    _preparar(server, MIEDOSO)
    _archivo(server).write_text(contenido, encoding="utf-8")
    assert _tono_del_hook() == "miedo"


# --------------------------------------------------------------------------- historial y modelos

FACTOR_NOCHE = 0.5 ** 2.5  # 10 h


def _a_mano(emociones):
    """El descanso de una noche calculado aquí, sin reposar()."""
    return {k: max(0.05, v * FACTOR_NOCHE) if k in NEGATIVAS and v > 0.05 else v
            for k, v in emociones.items()}


def _emociones(server) -> dict:
    return dict(server._spirit.estado_emocional.emociones)


def _historial(server) -> list:
    return [v.tolist() for v in server._spirit._historial_vectores]


def _vector(server, emociones) -> list:
    return [emociones.get(e, 0.0) for e in server._spirit.emotion_order]


def _con_experiencias(server, *emociones) -> None:
    server.agix_qualia_configure(reset=True)
    for i, emocion in enumerate(emociones or ("miedo", "alegría", "miedo")):
        server.agix_qualia_experience(f"suceso {i}", 0.7, emocion)


def _restaurar(server, disco) -> None:
    for nombre, contenido in disco.items():
        (server.QUALIA_DIR / nombre).write_bytes(contenido)
    server._seen.pop(server.QUALIA_STATE_PATH, None)  # la siguiente herramienta relee el disco
    with server.storage.lock(server.QUALIA_DIR):
        server._sync_qualia()


def _poner_descansado_a_mano(server) -> None:
    """Control: el estado ya descansado, con el historial [descansado], y sin archivo de reposo."""
    descansado = _a_mano(_emociones(server))
    server._spirit.estado_emocional.emociones = descansado
    server._spirit._historial_vectores = [server.np.array(_vector(server, descansado), dtype=float)]
    with server.storage.lock(server.QUALIA_DIR):
        server._save_spirit()
    _archivo(server).unlink(missing_ok=True)


def _modelos(server) -> dict:
    datos = json.loads(server.QUALIA_MODELS.read_text(encoding="utf-8"))
    return {"w": datos["plasticidad"]["weights"], "rnn": datos["rnn"]["params"],
            "historial": datos["rnn"]["history"]}


def test_la_hora_lleva_las_entradas_del_diario(server):
    server.agix_qualia_configure(reset=True)
    for n in (1, 2):
        _vivir(server)
        assert json.loads(_archivo(server).read_text(encoding="utf-8"))["entradas"] == n


def test_tras_una_noche_el_historial_es_el_descansado_y_el_nuevo(server):
    _con_experiencias(server)
    antes = _emociones(server)
    assert len(_historial(server)) == 3 and antes["miedo"] > 0.2
    _marcar(server, datetime.now(timezone.utc) - NOCHE)
    _vivir(server)
    historial = _historial(server)
    assert len(historial) == 2
    assert historial[0] == pytest.approx(_vector(server, _a_mano(antes)), abs=1e-4)
    assert historial[1] == pytest.approx(_vector(server, _emociones(server)))
    assert _modelos(server)["historial"] == historial


@pytest.mark.parametrize("pausa", [timedelta(minutes=5), NOCHE], ids=["corta", "sin nada que calmar"])
def test_una_pausa_que_no_calma_nada_conserva_el_historial(server, pausa):
    _preparar(server, {"alegría": 0.4, "curiosidad": 0.3})
    _vivir(server, 3)
    antes = _historial(server)
    assert len(antes) == 3 and not NEGATIVAS & set(_emociones(server))
    _marcar(server, datetime.now(timezone.utc) - pausa)
    _vivir(server)
    assert _historial(server)[:3] == antes and len(_historial(server)) == 4


def test_los_pesos_son_los_de_partir_del_estado_ya_descansado(server):
    _con_experiencias(server)
    inicio = _disco(server)
    _marcar(server, datetime.now(timezone.utc) - NOCHE)
    _vivir(server)
    con_reposo = _modelos(server)

    _restaurar(server, inicio)
    _poner_descansado_a_mano(server)
    _vivir(server)
    control = _modelos(server)

    for i, fila in enumerate(control["w"]):
        assert con_reposo["w"][i] == pytest.approx(fila, abs=1e-4)
    assert con_reposo["rnn"].keys() == control["rnn"].keys()
    for nombre, valor in control["rnn"].items():
        assert server.np.array(con_reposo["rnn"][nombre]) == pytest.approx(
            server.np.array(valor), abs=1e-6), nombre


# --------------------------------------------------------------------------- lecturas


def test_meta_evaluate_da_el_tono_descansado_sin_tocar_la_qualia(server):
    _preparar(server, MIEDOSO, hace=horas(8))
    antes = _disco(server)
    informe = server.agix_meta_evaluate({"metas": [], "historial": []}, "algo", {"exito": True})
    assert informe["affective_tone"] == "alegría"
    assert _disco(server) == antes
    assert _emociones(server) == MIEDOSO


def test_la_prediccion_es_la_de_haber_reposado_y_leer_no_cambia_la_memoria(server):
    _con_experiencias(server)
    inicio = _disco(server)
    emociones, historial = _emociones(server), _historial(server)
    sin_descansar = server.agix_qualia_state()["predicted_next"]
    _marcar(server, datetime.now(timezone.utc) - NOCHE)
    prediccion = server.agix_qualia_state()["predicted_next"]
    server.agix_identity_portrait()
    server.agix_meta_evaluate({"metas": [], "historial": []}, "algo", {"exito": True})
    assert (_emociones(server), _historial(server)) == (emociones, historial)

    _restaurar(server, inicio)
    _poner_descansado_a_mano(server)
    control = server.agix_qualia_state()["predicted_next"]
    assert prediccion == pytest.approx(control, abs=1e-3)
    assert prediccion != pytest.approx(sin_descansar, abs=1e-2)


def test_configure_deja_la_memoria_sin_descansar(server):
    _preparar(server, MIEDOSO, hace=horas(8))
    server.agix_qualia_configure(decay=0.9)
    assert _emociones(server) == MIEDOSO


def test_una_excepcion_al_leer_deja_el_espiritu_como_estaba(server, monkeypatch):
    _con_experiencias(server)
    _marcar(server, datetime.now(timezone.utc) - NOCHE)
    emociones, historial = _emociones(server), _historial(server)

    def romper():
        raise RuntimeError("sin predicción")

    monkeypatch.setattr(server._spirit, "predecir_futuro", romper)
    with pytest.raises(Exception, match="sin predicción"):
        server.agix_qualia_state()
    assert (_emociones(server), _historial(server)) == (emociones, historial)


def test_una_experiencia_que_falla_no_deja_el_reposo_aplicado_dos_veces(server, monkeypatch):
    _preparar(server, MIEDOSO, hace=horas(4))

    def romper(*args):
        raise RuntimeError("no se pudo vivir")

    monkeypatch.setattr(server._spirit, "experimentar", romper)
    with pytest.raises(Exception, match="no se pudo vivir"):
        _vivir(server)
    assert server.agix_qualia_state()["emotions"]["miedo"] == pytest.approx(0.3, abs=1e-3)


# --------------------------------------------------------------------------- validez de la marca

UNA_ENTRADA = [("algo", "miedo", 0.1)]


def _con_marca(server, entradas, momento=None):
    """MIEDOSO con una entrada en el diario y una marca de hace 8 h (entradas=... la omite)."""
    _preparar(server, MIEDOSO)
    server._spirit.recuerdos = list(UNA_ENTRADA)
    with server.storage.lock(server.QUALIA_DIR):
        server._save_spirit()
    momento = momento or (datetime.now(timezone.utc) - horas(8)).isoformat()
    marca = {"ultima": momento} if entradas is ... else {"ultima": momento, "entradas": entradas}
    _archivo(server).write_text(json.dumps(marca), encoding="utf-8")


def test_con_las_entradas_del_diario_si_reposa(server):
    _con_marca(server, 1)
    assert server.agix_qualia_state()["tone"] == "alegría" == _tono_del_hook()


@pytest.mark.parametrize("entradas", [..., True, 1.0, "1", None, 0, 2],
                         ids=["ausente", "true", "decimal", "texto", "nulo", "de menos", "de más"])
def test_sin_las_entradas_del_diario_no_hay_reposo(server, entradas):
    _con_marca(server, entradas)
    assert server.agix_qualia_state()["emotions"] == pytest.approx(MIEDOSO)
    assert _tono_del_hook() == "miedo"


def test_una_hora_sin_zona_no_reposa(server):
    sin_zona = (datetime.now(timezone.utc) - horas(8)).replace(tzinfo=None).isoformat()
    _con_marca(server, 1, momento=sin_zona)
    assert server.agix_qualia_state()["emotions"] == pytest.approx(MIEDOSO)
    assert _tono_del_hook() == "miedo"


# --------------------------------------------------------------------------- fallos al escribir


def _miedo(server):
    return server.agix_qualia_experience("susto", 0.8, "miedo")


def test_si_no_se_puede_guardar_la_hora_se_avisa_y_no_se_reposa_de_mas(server, monkeypatch, caplog):
    _preparar(server, DESCANSADA)
    _miedo(server)
    esperadas = _miedo(server)["emotions"]
    assert esperadas["miedo"] > 0.3  # un segundo reposo se notaría

    _preparar(server, REFERENCIA, hace=NOCHE)
    real = server.storage.write_json

    def sin_marca(path, *args, **kwargs):
        if Path(path).name == "qualia_reposo.json":
            raise OSError("disco lleno")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(server.storage, "write_json", sin_marca)
    _miedo(server)
    assert "reposo" in caplog.text and "disco lleno" in caplog.text
    assert _miedo(server)["emotions"] == pytest.approx(esperadas, abs=1e-3)
    assert _emociones_guardadas(server) == pytest.approx(esperadas, abs=1e-3)


def test_si_no_se_guarda_el_estado_no_se_cambia_la_hora(server, monkeypatch):
    _preparar(server, REFERENCIA, hace=NOCHE)
    marca = _archivo(server).read_bytes()
    real = server.storage.write_text

    def sin_estado(path, *args, **kwargs):
        if Path(path) == server.QUALIA_STATE_PATH:
            raise OSError("disco lleno")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(server.storage, "write_text", sin_estado)
    _vivir(server)
    assert _archivo(server).read_bytes() == marca


# --------------------------------------------------------------------------- modo


@pytest.mark.parametrize("hace, modo", [(None, "desconexion"), (NOCHE, "normal")],
                         ids=["sin reposo", "tras una noche"])
def test_una_noche_y_algo_bueno_sacan_de_la_desconexion(server, hace, modo):
    _preparar(server, {"miedo": 0.8, "tristeza": 0.7, "alegría": 0.2}, hace=hace,
              modo_desconexion=True)
    assert server.agix_qualia_experience("algo bueno", 0.6, "alegría")["mode"] == modo


# --------------------------------------------------------------------------- otra sesión, aviso


def test_otra_sesion_vive_antes_del_bloqueo_y_se_reposa_una_sola_vez(server, monkeypatch):
    """Otro proyecto no comparte el bloqueo de la memoria, solo el de la Qualia: puede vivir justo
    antes de que esta sesión lo consiga. La marca hay que leerla ya con el bloqueo tomado."""
    _preparar(server, DESCANSADA)
    _miedo(server)
    esperadas = _miedo(server)["emotions"]
    assert esperadas["miedo"] > 0.3  # un segundo reposo se notaría

    _preparar(server, REFERENCIA, hace=NOCHE)
    inicio = _disco(server)
    with server.qualia_origin("otro-proyecto"):
        _miedo(server)
    de_la_otra = _disco(server)  # estado, modelos, procedencia y marca al día
    _restaurar(server, inicio)

    real = server.storage.lock
    pendiente = [True]

    def con_la_otra_delante(carpeta, *args, **kwargs):
        if pendiente and Path(carpeta) == server.QUALIA_DIR:
            pendiente.clear()
            for nombre, contenido in de_la_otra.items():
                (server.QUALIA_DIR / nombre).write_bytes(contenido)
            despues = server._seen[server.QUALIA_STATE_PATH] + 1_000_000_000
            os.utime(server.QUALIA_STATE_PATH, ns=(despues, despues))
        return real(carpeta, *args, **kwargs)

    monkeypatch.setattr(server.storage, "lock", con_la_otra_delante)
    # sin la envoltura de la herramienta: esa toma antes el bloqueo de la carpeta de datos
    server.agix_qualia_experience.__wrapped__("susto", 0.8, "miedo")

    assert not pendiente
    assert _emociones_guardadas(server) == pytest.approx(esperadas, abs=1e-3)
    procedencia = json.loads(server.QUALIA_PROVENANCE.read_text(encoding="utf-8"))
    assert procedencia == ["otro-proyecto", server.SCOPE.name]


def test_el_hook_avisa_una_vez_de_la_marca_rota_y_da_el_tono_sin_reposo(server):
    _preparar(server, MIEDOSO)
    _archivo(server).write_text("{", encoding="utf-8")
    antes = _disco(server)
    texto = _contexto_del_hook()
    assert texto.count("qualia_reposo.json") == 1
    assert "Avisos:" in texto and "JSON roto" in texto
    assert _tono_del_hook(texto) == "miedo"
    assert _disco(server) == antes


@pytest.mark.parametrize("contenido", [None, '{"ultima": "ayer", "entradas": 0}'],
                         ids=["ausente", "hora ilegible"])
def test_el_hook_no_avisa_si_la_marca_no_esta_rota(server, contenido):
    _preparar(server, MIEDOSO)
    if contenido is not None:
        _archivo(server).write_text(contenido, encoding="utf-8")
    assert "qualia_reposo.json" not in _contexto_del_hook()
