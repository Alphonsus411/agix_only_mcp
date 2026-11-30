"""Los errores de las herramientas llegan al cliente con isError y el motivo concreto."""
import asyncio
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
