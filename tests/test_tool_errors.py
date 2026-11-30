"""Los errores de las herramientas llegan al cliente con isError y el motivo concreto."""
import asyncio
import json
import logging
import os

import pytest
from mcp import Client

import tool_errors


def call(server, name, args):
    """Llama a una herramienta por el despachador real del SDK (en memoria) y devuelve el resultado."""
    async def run():
        async with Client(server.server) as client:
            return await client.call_tool(name, args)
    return asyncio.run(run())


def text_of(result):
    return " ".join(getattr(c, "text", "") for c in result.content)


# ----------------------------------------------------------------- esperados

def test_error_de_validacion_nombra_el_argumento(server):
    r = call(server, "agix_harmony", {"goals_vs_actions": "mucho",
                                      "emotions_vs_actions": 0.5, "identity_vs_actions": 0.5})
    assert r.is_error
    assert "goals_vs_actions" in text_of(r)


def test_id_desconocido_dice_que_argumento_y_donde_buscarlo(server):
    r = call(server, "agix_memory_retire", {"ids": ["e:no-existe"], "reason": "prueba"})
    msg = text_of(r)
    assert r.is_error
    assert "Ids desconocidos" in msg and "'ids'" in msg and "e:no-existe" in msg
    assert "agix_memory_search" in msg                       # accionable: de dónde sacar ids
    assert msg != "Error executing tool agix_memory_retire"  # ya no es el mensaje genérico


def test_id_desconocido_en_correccion_y_fusion(server):
    r = call(server, "agix_lesson_correct", {"id": "d:2020-01-01T00:00:00", "lesson": "x", "reason": "y"})
    assert r.is_error and "'id'" in text_of(r) and "d:2020-01-01T00:00:00" in text_of(r)
    r = call(server, "agix_memory_merge", {"keep": "e:a", "merge": ["e:b"]})
    assert r.is_error and "'keep'/'merge'" in text_of(r)


def test_valor_fuera_de_rango_indica_el_rango(server):
    r = call(server, "agix_qualia_configure", {"decay": 5})
    assert r.is_error
    assert "decay" in text_of(r) and "(0, 1]" in text_of(r)


def test_termino_difuso_invalido_lista_los_validos(server):
    r = call(server, "agix_fuzzy_infer", {
        "inputs": {"riesgo": {"value": 7, "range": [0, 10]}},
        "output": {"name": "prioridad", "range": [0, 10]},
        "rules": [{"if": {"riesgo": "alto"}, "then": "alta"}]})
    msg = text_of(r)
    assert r.is_error and "'then'" in msg and "alta" in msg
    assert "bajo" in msg and "medio" in msg and "alto" in msg


def test_memoria_ocupada_es_un_error_esperado_y_reintentable(server, monkeypatch):
    def busy():
        raise server.storage.StorageBusy("lock")
    monkeypatch.setattr(server, "_sync", busy)
    r = call(server, "agix_memory_recent", {"n": 1})
    msg = text_of(r)
    assert r.is_error
    assert "transitorio" in msg and "reintenta la misma llamada" in msg and "en uso" in msg
    assert "argumentos" in msg  # deja claro que no hay que cambiar los argumentos


def test_llamada_correcta_no_es_error(server):
    r = call(server, "agix_memory_scope", {})
    assert not r.is_error


def test_llamada_directa_sigue_lanzando_value_error(server):
    """Compatibilidad: quien llama a la función (tests, otros módulos) sigue viendo un ValueError."""
    with pytest.raises(ValueError, match="Ids desconocidos"):
        server.agix_memory_retire(["e:no-existe"], reason="prueba")


# --------------------------------------------------------------- inesperados

def test_excepcion_inesperada_da_tipo_y_descripcion_sin_secretos_ni_rutas(server, monkeypatch, tmp_path, caplog):
    secret = "s3cr3t-valor-1234"
    monkeypatch.setenv("AGIX_API_TOKEN", secret)
    leaked = tmp_path / "datos" / "privado.json"

    def boom():
        raise RuntimeError(f"fallo leyendo {leaked} con AGIX_API_TOKEN={secret}")
    monkeypatch.setattr(server, "_sync", boom)

    with caplog.at_level(logging.ERROR, logger="agix-mcp"):
        r = call(server, "agix_memory_recent", {"n": 1})

    msg = text_of(r)
    assert r.is_error
    assert "RuntimeError" in msg and "inesperado" in msg
    assert secret not in msg and "AGIX_API_TOKEN" not in msg
    assert str(tmp_path) not in msg and str(leaked) not in msg
    assert "Traceback" not in msg
    # el traceback completo (con el texto original) solo queda en el log del servidor
    rec = [x for x in caplog.records if x.exc_info]
    assert rec and rec[0].exc_info[0] is RuntimeError


# ------------------------------------------------------------------- clean()

def test_clean_quita_rutas_de_windows_y_posix():
    out = tool_errors.clean(r"no existe C:\Users\ana\proyecto\datos\x.json y /home/ana/.cache/y.db")
    assert "ana" not in out and "C:\\" not in out and "/home" not in out
    assert "x.json" in out and "y.db" in out


def test_clean_oculta_valores_y_nombres_de_variables_sensibles(monkeypatch):
    monkeypatch.setenv("MI_CLAVE_SECRET", "abcd1234efgh")
    out = tool_errors.clean("valor abcd1234efgh y MI_CLAVE_SECRET y AGIX_API_TOKEN")
    assert "abcd1234efgh" not in out and "MI_CLAVE_SECRET" not in out and "AGIX_API_TOKEN" not in out


def test_clean_abrevia_la_carpeta_personal_y_acota_la_longitud():
    home = os.path.expanduser("~")
    assert home not in tool_errors.clean(f"error en {home}\\algo")
    long = tool_errors.clean("x" * 5000)
    assert len(long) <= tool_errors.MAX_EXPECTED
    assert "\n" not in tool_errors.clean("a\nb\n\nc")


def test_clean_no_toca_un_id_ni_un_mensaje_normal():
    msg = "Ids desconocidos en 'ids': ['e:2026-11-30T08:31:23.836538+00:00']"
    assert tool_errors.clean(msg) == msg


BS = chr(92)  # barra invertida, sin depender de escapes en el fuente


@pytest.mark.parametrize("ident", [
    "d:2020-01-01T00:00:00",                  # forma de unidad de disco (d:) pero es un id
    "e:no-existe",
    "e:2026-11-30T08:31:40.836538+00:00",
    "n:abc123",
    "d:",                                     # unidad sin nada detrás
    "c:foo",                                  # letra de unidad seguida de texto, sin barra
    "e:con" + BS + "barra" + BS + "invertida",                # barras invertidas dentro del id
    "e:a" + BS + "b",
    "d:2020" + BS + "01" + BS + "01",
])
def test_clean_no_altera_ids_aunque_parezcan_rutas(ident):
    msg = f"Ids desconocidos en 'ids': [{ident!r}]. Usa los 'id' que devuelven las búsquedas"
    out = tool_errors.clean(msg)
    assert out == msg
    assert tool_errors.clean(ident) == ident


@pytest.mark.parametrize("ident", ["e:no-existe", "d:2020-01-01T00:00:00", "e:con" + BS + "barra"])
def test_el_id_llega_intacto_al_cliente(server, ident):
    r = call(server, "agix_memory_retire", {"ids": [ident], "reason": "prueba"})
    assert r.is_error and ident in text_of(r).replace(BS * 2, BS)


def test_clean_sigue_quitando_rutas_reales_junto_a_ids():
    out = tool_errors.clean(r"id 'd:2020-01-01T00:00:00' no está en C:\Users\ana\datos\memoria.json")
    assert "'d:2020-01-01T00:00:00'" in out
    assert "ana" not in out and "memoria.json" in out


# ------------------------------- argumentos del usuario: ValueError -> InputError (esperado)

def _es_error_de_argumentos(r, *pistas):
    msg = text_of(r)
    assert r.is_error, msg
    assert "inesperado" not in msg, msg          # no es un fallo del servidor
    for pista in pistas:
        assert pista in msg, msg
    return msg


FUZZY_OK = {"inputs": {"riesgo": {"value": 7, "range": [0, 10]}},
            "output": {"name": "prioridad", "range": [0, 10]},
            "rules": [{"if": {"riesgo": "alto"}, "then": "alto"}]}


def _fuzzy(**cambios):
    import copy
    a = copy.deepcopy(FUZZY_OK)
    for ruta, valor in cambios.items():
        d = a
        *claves, ultima = ruta.split("__")
        for k in claves:
            d = d[k]
        d[ultima] = valor
    return a


def test_timeline_start_no_iso_es_error_de_argumentos(server):
    r = call(server, "agix_memory_timeline", {"start": "no-es-fecha"})
    _es_error_de_argumentos(r, "'start'", "ISO 8601", "2026-11-30T08:00:00", "no-es-fecha")


def test_timeline_end_no_iso_es_error_de_argumentos(server):
    r = call(server, "agix_memory_timeline", {"start": "2020-01-01", "end": "mañana"})
    _es_error_de_argumentos(r, "'end'", "ISO 8601", "mañana")


def test_timeline_con_fechas_validas_no_falla(server):
    r = call(server, "agix_memory_timeline", {"start": "2020-01-01", "end": "2030-12-31T23:59:59"})
    assert not r.is_error


def test_fuzzy_valor_de_entrada_no_numerico(server):
    r = call(server, "agix_fuzzy_infer", _fuzzy(inputs__riesgo__value="abc"))
    _es_error_de_argumentos(r, "'value'", "'riesgo'", "número", "abc")


def test_fuzzy_rango_de_entrada_no_numerico(server):
    r = call(server, "agix_fuzzy_infer", _fuzzy(inputs__riesgo__range=["a", 10]))
    _es_error_de_argumentos(r, "range[0]", "'riesgo'", "número")


def test_fuzzy_rango_de_salida_no_numerico(server):
    r = call(server, "agix_fuzzy_infer", _fuzzy(output__range=[0, "diez"]))
    _es_error_de_argumentos(r, "range[1]", "salida", "diez")


def test_fuzzy_valido_sigue_funcionando(server):
    assert not call(server, "agix_fuzzy_infer", FUZZY_OK).is_error


def test_hipotesis_con_peso_no_numerico(server):
    r = call(server, "agix_resolve_internal_conflict",
             {"hypotheses": [{"text": "A", "weight": "mucho"}, {"text": "B", "weight": 0.3}]})
    _es_error_de_argumentos(r, "'weight'", "hipótesis 0", "mucho")


def test_hipotesis_validas_siguen_funcionando(server):
    r = call(server, "agix_resolve_internal_conflict",
             {"hypotheses": [{"text": "A", "weight": 0.6}, {"text": "B"}]})
    assert not r.is_error


def test_el_error_de_argumentos_conserva_la_causa(server):
    """raise InputError(...) from e: la excepción original queda encadenada para depurar."""
    with pytest.raises(tool_errors.InputError) as info:
        server._as_float("abc", "'x'")
    assert isinstance(info.value.__cause__, ValueError)


# --------------------------- cualquier otro ValueError sigue siendo inesperado (con traceback)

def _es_inesperado(r, tipo):
    msg = text_of(r)
    assert r.is_error
    assert "Error inesperado del servidor" in msg and tipo in msg, msg
    assert "Traceback" not in msg
    return msg


def test_convert_solo_trata_como_esperado_a_inputerror():
    assert tool_errors.convert(tool_errors.InputError("x"))[1] is False
    assert tool_errors.convert(ValueError("de una libreria"))[1] is True


@pytest.mark.parametrize("make", [
    lambda: __import__("json").JSONDecodeError("Expecting value", "doc", 0),
    lambda: __import__("numpy").linalg.LinAlgError("Singular matrix"),
    lambda: UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"),
    lambda: ValueError("operands could not be broadcast together"),
])
def test_valueerror_de_libreria_es_inesperado_y_deja_traceback(server, monkeypatch, caplog, make):
    exc = make()

    def boom():
        raise exc
    monkeypatch.setattr(server, "_sync", boom)
    with caplog.at_level(logging.ERROR, logger="agix-mcp"):
        r = call(server, "agix_memory_recent", {"n": 1})
    _es_inesperado(r, type(exc).__name__)
    assert any(x.exc_info and x.exc_info[1] is exc for x in caplog.records)


def test_bytes_no_utf8_en_la_memoria_se_apartan_y_no_dan_error_inesperado(server, caplog):
    """Antes: UnicodeDecodeError fuera del try de read_json -> "Error inesperado" en cada llamada.
    Ahora sigue el camino del JSON roto: cuarentena (bytes intactos), valor por defecto y aviso."""
    storage = server.storage
    storage.problems.clear()
    raw = b"\xff\xfe\x00{\x80 corrupto"
    server.MEMORY_PATH.write_bytes(raw)
    with caplog.at_level(logging.WARNING, logger="agix-mcp.storage"):
        r = call(server, "agix_memory_recent", {"n": 1})
    assert not r.is_error, text_of(r)
    assert "inesperado" not in text_of(r)
    apartados = list(server.DATA_DIR.glob("memoria.json.corrupto-*"))
    assert len(apartados) == 1 and apartados[0].read_bytes() == raw
    # el usuario se entera: motivo y nombre de la copia en storage_problems de agix_memory_scope
    scope = json.loads(text_of(call(server, "agix_memory_scope", {})))
    problemas = " ".join(scope["storage_problems"])
    assert "memoria.json" in problemas and "UTF-8" in problemas and str(apartados[0]) in problemas
    assert "bytes intactos" in problemas and "backups" in problemas
    assert any(x.levelno == logging.WARNING for x in caplog.records)
    # y la herramienta sigue funcionando con la memoria vacía, sin repetir el aviso
    assert not call(server, "agix_memory_record", {"situation": "s", "decision": "d",
                                                   "outcome": "o", "success": True}).is_error
    assert len(" ".join(json.loads(text_of(call(server, "agix_memory_scope", {})))["storage_problems"])) == len(problemas)


def test_memoria_utf8_con_bom_se_lee_sin_cuarentena_y_se_reescribe_sin_bom(server):
    """El Bloc de notas deja UTF-8 con BOM: es un fichero válido, no debe apartarse."""
    storage = server.storage
    assert not call(server, "agix_memory_record", {"situation": "con ñ", "decision": "d",
                                                   "outcome": "o", "success": True}).is_error
    contenido = server.MEMORY_PATH.read_bytes()
    assert not contenido.startswith(b"\xef\xbb\xbf")
    storage.problems.clear()
    server.MEMORY_PATH.write_bytes(b"\xef\xbb\xbf" + contenido)          # como lo dejaría el Bloc de notas
    r = call(server, "agix_memory_recent", {"n": 5})
    assert not r.is_error, text_of(r)
    assert json.loads(text_of(r))["total"] == 1                              # se leyó el episodio
    assert not list(server.DATA_DIR.glob("*.corrupto-*")) and storage.problems == []
    assert not call(server, "agix_memory_record", {"situation": "otro", "decision": "d",
                                                   "outcome": "o", "success": True}).is_error
    assert not server.MEMORY_PATH.read_bytes().startswith(b"\xef\xbb\xbf")  # siempre sin BOM


def test_json_mal_formado_se_aparta_y_el_servidor_sigue(server):
    """Contraste: un JSON roto (texto) lo aparta storage.read_json y la herramienta funciona."""
    server.MEMORY_PATH.write_text("{esto no es json", encoding="utf-8")
    assert not call(server, "agix_memory_recent", {"n": 1}).is_error
