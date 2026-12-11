"""Privacidad del diario de Qualia: cada entrada recuerda de qué memoria viene y agix_qualia_state
solo enseña completas las del proyecto actual (qualia_procedencia.json, lista paralela al diario)."""
import json
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import memory_scope  # noqa: E402
import storage  # noqa: E402
from test_hooks import STOP, _transcript  # noqa: E402
from test_qualia_global import _project, server_in  # noqa: E402,F401  (server_in es un fixture)

PROCEDENCIA = "qualia_procedencia.json"


def _archivo(tmp_path) -> Path:
    return tmp_path / "home" / "qualia" / PROCEDENCIA


def _nombre(proyecto: Path) -> str:
    return memory_scope.resolve(proyecto, {}).name


def _vive(srv, *textos, emocion="alegría", carga=0.5):  # la del hook (build_experience), con tilde
    for texto in textos:
        srv.agix_qualia_experience(texto, carga, emocion)


def _eventos(estado) -> list:
    # (el diario antiguo eran listas [evento, emoción, carga]: se lee igual para que un fallo
    # enseñe lo que se filtra en vez de un TypeError)
    return [e["event"] if isinstance(e, dict) else e[0] for e in estado["diary"]]


def _como_antiguo(tmp_path):
    """Deja la Qualia como estaba antes de este cambio: diario sin archivo de procedencia."""
    _archivo(tmp_path).unlink(missing_ok=True)


# --------------------------------------------------------------------------- la vista


def test_entrada_de_otra_memoria_sale_sin_texto_ni_nombre(server_in, tmp_path):
    srv_a = server_in(_project(tmp_path, "a"))
    nombre_a = srv_a.SCOPE.name
    _vive(srv_a, "secreto del cliente zafiro", emocion="miedo", carga=0.7)

    estado = server_in(_project(tmp_path, "b")).agix_qualia_state()

    volcado = json.dumps(estado, ensure_ascii=False)
    assert "zafiro" not in volcado
    assert nombre_a not in volcado
    (entrada,) = estado["diary"]
    assert entrada == {"event": None, "emotion": "miedo", "charge": pytest.approx(0.7),
                       "origin": "otro proyecto"}


def test_las_entradas_propias_salen_completas_y_se_cuentan(server_in, tmp_path):
    _vive(server_in(_project(tmp_path, "a")), "de A")
    srv_b = server_in(_project(tmp_path, "b"))
    _vive(srv_b, "propio uno", emocion="curiosidad", carga=0.4)
    _vive(srv_b, "propio dos", emocion="alegría", carga=0.6)

    estado = srv_b.agix_qualia_state()
    assert _eventos(estado) == [None, "propio uno", "propio dos"]  # mismo orden del diario
    assert estado["diary_total"] == 3
    assert estado.get("diary_this_project") == 2
    uno = estado["diary"][1]
    assert (uno["emotion"], uno["charge"], uno["origin"]) == ("curiosidad", pytest.approx(0.4), "este proyecto")

    ultimas = srv_b.agix_qualia_state(diary_entries=2)  # los recuentos son del diario entero
    assert _eventos(ultimas) == ["propio uno", "propio dos"]
    assert (ultimas["diary_total"], ultimas.get("diary_this_project")) == (3, 2)


@pytest.mark.parametrize("pedidas", [0, -1, -5])
def test_diary_entries_cero_o_negativo_no_devuelve_entradas_pero_cuenta_todo(server_in, tmp_path, pedidas):
    """Antes, diary[-0:] devolvía el diario entero y un negativo se saltaba las primeras entradas."""
    _vive(server_in(_project(tmp_path, "a")), "de A")
    srv_b = server_in(_project(tmp_path, "b"))
    _vive(srv_b, "propio uno", "propio dos")

    estado = srv_b.agix_qualia_state(diary_entries=pedidas)

    assert estado["diary"] == []
    assert (estado["diary_total"], estado.get("diary_this_project")) == (3, 2)


def test_el_disco_conserva_el_texto_y_solo_se_anonimiza_la_salida(server_in, tmp_path):
    _vive(server_in(_project(tmp_path, "a")), "secreto del cliente zafiro")
    server_in(_project(tmp_path, "b")).agix_qualia_state()
    guardado = (tmp_path / "home" / "qualia" / "qualia_estado.json").read_text(encoding="utf-8")
    assert "secreto del cliente zafiro" in guardado


# --------------------------------------------------------------------------- migración


def _antiguo_visto_desde_b(server_in, tmp_path, plantilla: str):
    """Una entrada antigua (sin archivo de procedencia) con ese texto, vista desde B."""
    pa, pb = _project(tmp_path, "a"), _project(tmp_path, "b")
    texto = plantilla.format(a=_nombre(pa), b=_nombre(pb))
    _vive(server_in(pb), texto)
    _como_antiguo(tmp_path)
    estado = server_in(pb).agix_qualia_state()
    return texto, estado, _nombre(pa)


@pytest.mark.parametrize("plantilla", ["Turno en {b}: hecho en B"])
def test_migracion_asigna_la_entrada_con_prefijo_exacto_a_su_memoria(server_in, tmp_path, plantilla):
    texto, estado, _ = _antiguo_visto_desde_b(server_in, tmp_path, plantilla)
    assert _eventos(estado) == [texto]


@pytest.mark.parametrize("plantilla", [
    "Turno en {a}: secreto de A",   # de otra memoria
    "texto sin prefijo",            # desconocida
    "Turno en {b} sin los dos puntos",  # parecido, pero no exacto
    "Turno en {b}x: nombre más largo",
    "turno en {b}: minúsculas",
    "Turno en : sin nombre",
])
def test_migracion_deja_anonimo_lo_que_no_es_de_este_proyecto(server_in, tmp_path, plantilla):
    texto, estado, nombre_a = _antiguo_visto_desde_b(server_in, tmp_path, plantilla)
    assert _eventos(estado) == [None]
    volcado = json.dumps(estado, ensure_ascii=False)
    assert nombre_a not in volcado and texto not in volcado


def test_la_migracion_guarda_el_nombre_y_cada_memoria_ve_lo_suyo(server_in, tmp_path):
    pa, pb = _project(tmp_path, "a"), _project(tmp_path, "b")
    na, nb = _nombre(pa), _nombre(pb)
    _vive(server_in(pb), f"Turno en {nb}: de B", f"Turno en {na}: secreto de A", "sin prefijo")
    _como_antiguo(tmp_path)

    assert _eventos(server_in(pb).agix_qualia_state()) == [f"Turno en {nb}: de B", None, None]
    assert json.loads(_archivo(tmp_path).read_text(encoding="utf-8")) == [nb, na, None]

    desde_a = server_in(pa).agix_qualia_state()  # ya migrada: A recupera lo suyo
    assert _eventos(desde_a) == [None, f"Turno en {na}: secreto de A", None]
    assert nb not in json.dumps(desde_a, ensure_ascii=False)


def test_tras_migrar_la_procedencia_sale_del_scope_y_no_del_texto(server_in, tmp_path):
    pa, pb = _project(tmp_path, "a"), _project(tmp_path, "b")
    na, nb = _nombre(pa), _nombre(pb)
    _vive(server_in(pb), f"Turno en {na}: viejo de A")
    _como_antiguo(tmp_path)
    srv_b = server_in(pb)
    _vive(srv_b, f"Turno en {na}: nuevo, escrito desde B")  # el texto dice A, pero lo vive B

    assert _eventos(srv_b.agix_qualia_state()) == [None, f"Turno en {na}: nuevo, escrito desde B"]
    assert json.loads(_archivo(tmp_path).read_text(encoding="utf-8")) == [na, nb]
    desde_a = server_in(pa).agix_qualia_state()
    assert _eventos(desde_a) == [f"Turno en {na}: viejo de A", None]


# --------------------------------------------------------------------------- procedencia desalineada


@pytest.mark.parametrize("contenido, propias, final, avisa", [
    ('["{b}"]', [True, False, False], ["{b}", None, None], True),           # más corta
    # más larga: algo vació el diario sin pasar por el MCP; no se sabe qué es de quién: todo anónimo
    ('["{b}","{b}","{b}","{b}","{b}","{b}","{b}"]', [False] * 3, [None] * 3, True),
    ("{esto no es json", [False] * 3, [None] * 3, True),                    # JSON roto
    ('{"a": 1}', [False] * 3, [None] * 3, True),                            # otro tipo
    ('"texto"', [False] * 3, [None] * 3, True),
    ("[1, {}, true]", [False] * 3, [None] * 3, True),                       # elementos de otro tipo
])
def test_procedencia_desalineada_no_rompe_y_lo_que_falta_es_anonimo(
        server_in, tmp_path, caplog, contenido, propias, final, avisa):
    srv = server_in(_project(tmp_path, "b"))
    nb = srv.SCOPE.name
    textos = ["uno", "dos", "tres"]
    _vive(srv, *textos)
    _archivo(tmp_path).write_text(contenido.replace("{b}", nb), encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="agix-mcp"):
        estado = srv.agix_qualia_state()
    assert _eventos(estado) == [t if propia else None for t, propia in zip(textos, propias)]
    assert estado["diary_total"] == 3
    assert (estado.get("diary_this_project") == sum(propias))
    assert avisa == any("procedencia" in r.getMessage().lower() for r in caplog.records)

    _vive(srv, "cuatro")  # y la herramienta sigue funcionando, con la lista ya alineada
    assert json.loads(_archivo(tmp_path).read_text(encoding="utf-8")) == [
        x.replace("{b}", nb) if x else None for x in final] + [nb]
    assert _eventos(srv.agix_qualia_state())[-1] == "cuatro"


def test_diario_vaciado_por_fuera_no_hereda_la_procedencia_de_las_entradas_antiguas(server_in, tmp_path):
    """Un servidor con el código viejo hace reset (no toca la procedencia) y registra una entrada
    sin procedencia: la lista queda más larga que el diario. Recortarla daría a esa entrada la
    procedencia de las antiguas y A vería su texto."""
    srv_a = server_in(_project(tmp_path, "a"))
    na = srv_a.SCOPE.name
    _vive(srv_a, "de A")
    srv_b = server_in(_project(tmp_path, "b"))
    nb = srv_b.SCOPE.name
    _vive(srv_b, "de B")
    antigua = _archivo(tmp_path).read_text(encoding="utf-8")
    assert json.loads(antigua) == [na, nb]

    # Lo que deja el servidor viejo: diario vaciado y una entrada suya, con la procedencia intacta.
    srv_b.agix_qualia_configure(reset=True)
    _vive(srv_b, "secreto escrito por el servidor viejo")
    _archivo(tmp_path).write_text(antigua, encoding="utf-8")

    _vive(srv_b, "nuevo de B")  # ya con el código nuevo

    desde_a = server_in(_project(tmp_path, "a")).agix_qualia_state()
    assert _eventos(desde_a) == [None, None]
    volcado = json.dumps(desde_a, ensure_ascii=False)
    assert "secreto" not in volcado and "nuevo de B" not in volcado and nb not in volcado
    assert json.loads(_archivo(tmp_path).read_text(encoding="utf-8")) == [None, nb]
    assert _eventos(server_in(_project(tmp_path, "b")).agix_qualia_state()) == [None, "nuevo de B"]


def test_con_procedencia_ilegible_la_experiencia_nueva_tampoco_falla(server_in, tmp_path):
    srv = server_in(_project(tmp_path, "b"))
    _vive(srv, "uno")
    _archivo(tmp_path).write_bytes(b"\xff\xfe\x00 no es utf-8")
    _vive(srv, "dos")
    assert _eventos(srv.agix_qualia_state()) == [None, "dos"]


# --------------------------------------------------------------------------- reset


def test_reset_vacia_la_procedencia_a_la_vez_que_el_diario(server_in, tmp_path):
    srv_a = server_in(_project(tmp_path, "a"))
    _vive(srv_a, "uno", "dos")
    assert len(json.loads(_archivo(tmp_path).read_text(encoding="utf-8"))) == 2

    srv_a.agix_qualia_configure(reset=True)

    assert json.loads(_archivo(tmp_path).read_text(encoding="utf-8")) == []
    assert srv_a.agix_qualia_state()["diary_total"] == 0
    srv_b = server_in(_project(tmp_path, "b"))  # el reset es global: desde B también
    _vive(srv_b, "nuevo")
    assert json.loads(_archivo(tmp_path).read_text(encoding="utf-8")) == [srv_b.SCOPE.name]


# --------------------------------------------------------------------------- dos sesiones y bloqueo


def test_dos_sesiones_alternando_mantienen_la_procedencia_alineada(server_in, tmp_path, monkeypatch):
    srv_a = server_in(_project(tmp_path, "a"))
    _vive(srv_a, "a1")
    srv_b = server_in(_project(tmp_path, "b"))
    _vive(srv_b, "b1")
    monkeypatch.chdir(srv_a.DATA_DIR)  # cada servidor real es un proceso; aquí se devuelve el cwd
    _vive(srv_a, "a2")                 # A venía de antes: debe recargar la Qualia de B
    monkeypatch.chdir(srv_b.DATA_DIR)
    _vive(srv_b, "b2")
    monkeypatch.chdir(srv_a.DATA_DIR)
    _vive(srv_a, "a3")

    na, nb = srv_a.SCOPE.name, srv_b.SCOPE.name
    assert json.loads(_archivo(tmp_path).read_text(encoding="utf-8")) == [na, nb, na, nb, na]
    monkeypatch.chdir(srv_a.DATA_DIR)
    assert _eventos(srv_a.agix_qualia_state()) == ["a1", None, "a2", None, "a3"]
    monkeypatch.chdir(srv_b.DATA_DIR)
    assert _eventos(srv_b.agix_qualia_state()) == [None, "b1", None, "b2", None]


def test_la_procedencia_se_escribe_atomica_y_con_el_bloqueo_de_la_qualia(server_in, tmp_path, monkeypatch):
    srv = server_in(_project(tmp_path, "a"))
    original = storage.write_json
    con_bloqueo = []

    def espia(path, data, *args, **kwargs):
        if Path(path).name == PROCEDENCIA:
            clave = os.path.normcase(str(Path(srv.QUALIA_DIR).resolve()))
            con_bloqueo.append(bool(storage._local.held.get(clave)))
        return original(path, data, *args, **kwargs)

    monkeypatch.setattr(storage, "write_json", espia)
    _vive(srv, "algo")
    assert con_bloqueo and all(con_bloqueo)


# --------------------------------------------------------------------------- hook


def _entorno_limpio(home: Path) -> dict:
    quitar = {"AGIX_MCP_DATA", "AGIX_MCP_HOME", "CLAUDE_PROJECT_DIR", "AGIX_MCP_DEFAULT",
              "AGIX_MCP_REQUIRE_SCOPE", "AGIX_STOP_HOOK"}
    env = {k: v for k, v in os.environ.items() if k not in quitar}
    # memory_scope.base_dir: AGIX_MCP_HOME o, si no, Path.home() (HOME en POSIX, USERPROFILE en Windows)
    env.update(HOME=str(home), USERPROFILE=str(home))
    return env


def test_hook_atribuye_el_turno_a_la_memoria_del_payload_y_no_a_la_del_proceso(tmp_path):
    """Sin AGIX_MCP_DATA el hook resuelve el scope por el cwd del payload (A) y el servidor que
    importa, por el cwd del proceso (B): la procedencia debe ser la de A."""
    home = tmp_path / "casa"
    home.mkdir()
    pa, pb = _project(tmp_path, "a"), _project(tmp_path, "b")
    na, nb = _nombre(pa), _nombre(pb)
    assert na != nb
    env = _entorno_limpio(home)
    assert "CLAUDE_PROJECT_DIR" not in env and "AGIX_MCP_DATA" not in env and "AGIX_MCP_HOME" not in env
    transcript = _transcript(str(tmp_path), [("Edit", False)], "Cambio hecho en A")

    proc = subprocess.run([sys.executable, str(STOP)], cwd=str(pb), env=env, capture_output=True,
                          text=True, encoding="utf-8", timeout=120,
                          input=json.dumps({"cwd": str(pa), "transcript_path": transcript}))

    assert proc.returncode == 0, proc.stderr
    qualia = home / ".agix-mcp" / "qualia"
    assert (qualia / "qualia_estado.json").exists(), proc.stderr  # el turno se registró en la Qualia
    assert f"Turno en {na}:" in (qualia / "qualia_estado.json").read_text(encoding="utf-8")
    assert json.loads((qualia / PROCEDENCIA).read_text(encoding="utf-8")) == [na]
