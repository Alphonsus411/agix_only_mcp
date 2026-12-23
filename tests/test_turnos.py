"""Emoción del turno e improntas de la sesión, a partir de las entradas del transcript.

turnos.py (solo biblioteca estándar, funciones puras):
  emocion(entradas)            -> "miedo" | "alegría" | None, del último turno
  improntas(entradas, raiz)    -> sucesos de toda la sesión: {id, tipo, herramienta, modulo,
                                  programa, fecha}
  acumular(estado, sucesos)    -> contenido nuevo de improntas.json: {"improntas", "vistos"}
El hook Stop hace la lectura y la escritura."""
import copy
import importlib
import itertools
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STOP = ROOT / "hooks" / "agix_stop.py"
CONTEXTO = ROOT / "hooks" / "agix_context.py"
INICIO = datetime(2026, 12, 23, 9, 0, tzinfo=timezone.utc)

RECHAZO = "The user doesn't want to proceed with this tool use. The tool use was rejected."
PERMISO = "Permission to use Bash with command x has been denied."
SIN_RESPUESTA = "Tool permission request failed: AbortError: Stream closed"
USO_MALO = "<tool_use_error>String to replace not found in file.</tool_use_error>"
MARCA = "[Request interrupted by user]"
MARCA_HERRAMIENTA = "[Request interrupted by user for tool use]"
ROJO = "F.\n=========== 1 failed, 3 passed in 2.10s ==========="
ROJO_CORTO = "1 failed, 932 passed, 9 skipped, 1 warning in 161.26s (0:02:41)"
VERDE = "933 passed, 9 skipped, 1 warning in 161.26s (0:02:41)"


@pytest.fixture()
def turnos(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    return importlib.import_module("turnos")


class Sesion:
    """Entradas como las de un transcript real, con id, uuid y fecha propios."""

    def __init__(self, texto="haz algo"):
        self.filas: list[dict] = []
        self._n = itertools.count()
        self.prompt(texto)

    def _fila(self, tipo, contenido, **campos):
        n = next(self._n)
        fila = {"type": tipo, "uuid": f"u{n}", "timestamp": self.fecha(n),
                "message": {"role": tipo, "content": contenido}, **campos}
        self.filas.append(fila)
        return fila

    @staticmethod
    def fecha(n):
        return (INICIO + timedelta(seconds=n)).isoformat().replace("+00:00", "Z")

    def prompt(self, texto="sigue"):
        self._fila("user", texto)
        return self

    def texto(self, texto="hecho"):
        self._fila("assistant", [{"type": "text", "text": texto}])
        return self

    def usa(self, nombre, entrada=None, salida="ok", error=False, **campos):
        ident = f"toolu_{next(self._n)}"
        self._fila("assistant", [{"type": "tool_use", "id": ident, "name": nombre, "input": entrada or {}}])
        self._fila("user", [{"type": "tool_result", "tool_use_id": ident, "content": salida,
                             "is_error": error}], **campos)
        return self

    @property
    def ultimo_id(self):
        for fila in reversed(self.filas):
            for bloque in fila["message"]["content"] if isinstance(fila["message"]["content"], list) else []:
                if bloque.get("type") == "tool_result":
                    return bloque["tool_use_id"]
        raise AssertionError("sin herramientas")

    def bash(self, orden, salida="ok", error=False, **campos):
        return self.usa("Bash", {"command": orden}, salida, error, **campos)

    def falla(self, orden, codigo=1, salida=""):
        return self.bash(orden, f"Exit code {codigo}\n{salida}", True)

    def edita(self, ruta="server.py", salida="ok", error=False, nombre="Edit", **campos):
        return self.usa(nombre, {"file_path": ruta}, salida, error, **campos)

    def rechaza(self, nombre="Bash", entrada=None, **campos):
        campos.setdefault("toolDenialKind", "user-rejected")
        return self.usa(nombre, entrada or {"command": "git push"}, RECHAZO, True, **campos)

    def deniega(self, orden="git push", fuente="config", **campos):
        return self.bash(orden, PERMISO, True, toolDenialKind="permission-rule",
                         permissionDecision={"decision": "reject", "source": fuente}, **campos)

    def sin_respuesta(self):
        return self.bash("git push", SIN_RESPUESTA, True, toolDenialKind="permission-rule",
                         toolDenialUnanswered="stream-closed",
                         permissionDecision={"decision": "reject", "source": "config"})

    def marca(self, texto=MARCA):
        self._fila("user", [{"type": "text", "text": texto}])
        return self


def tipos(sucesos):
    return [s["tipo"] for s in sucesos]


# --------------------------------------------------------------------------- emoción del turno


CASOS_EMOCION = {
    "acierto": (lambda s: s.edita(), "alegría"),
    "fallo": (lambda s: s.edita(error=True), "miedo"),
    "solo_lectura": (lambda s: s.usa("Read").usa("Grep"), None),
    "error_de_lectura_no_cuenta": (lambda s: s.usa("Read", error=True).edita(), "alegría"),
    "fallo_resuelto_mismo_archivo": (lambda s: s.edita("a.py", error=True).edita("a.py"), "alegría"),
    "fallo_en_otro_archivo": (lambda s: s.edita("a.py", error=True).edita("b.py"), "miedo"),
    "otra_herramienta_no_resuelve": (
        lambda s: s.edita("a.py", error=True).edita("a.py", nombre="Write"), "miedo"),
    "acierto_antes_no_resuelve": (lambda s: s.edita("a.py").edita("a.py", error=True), "miedo"),
    "mismo_programa": (lambda s: s.falla("git push").bash("cd repo && git status"), "miedo"),
    "mismo_subcomando": (lambda s: s.falla("git push").bash("cd repo && git push -u origin x"), "alegría"),
    "gh_otro_segundo_subcomando": (lambda s: s.falla("gh pr create").bash("gh pr view 3"), "miedo"),
    "gh_mismos_dos": (lambda s: s.falla("gh pr create").bash("gh pr create --fill"), "alegría"),
    "python_otro_script": (lambda s: s.falla("python a.py").bash("python b.py"), "miedo"),
    "python_mismo_script": (lambda s: s.falla("python a.py").bash(".venv/Scripts/python.exe a.py -v"), "alegría"),
    "python_otro_modulo": (lambda s: s.falla("python -m venv x").bash("python -m pip list"), "miedo"),
    "python_mismo_modulo": (lambda s: s.falla("python -m venv x").bash("python -I -m venv y"), "alegría"),
    "git_con_opcion_global": (lambda s: s.falla("git -C x push").bash("git push"), "alegría"),
    "git_con_configuracion": (lambda s: s.falla("git -c a.b=1 push").bash("git push"), "alegría"),
    "npm_otro_subcomando": (lambda s: s.falla("npm ci").bash("npm test"), "miedo"),
    "pip_mismo_subcomando": (lambda s: s.falla("pip install x").bash("pip -q install y"), "alegría"),
    "tubo_entre_comillas": (lambda s: s.falla('grep -E "a|b" x.py').edita(), "alegría"),
    "pytest_verde_y_falla_lo_siguiente": (
        lambda s: s.falla("pytest -q && git push", salida=VERDE), "miedo"),
    "otro_programa": (lambda s: s.falla("git push").bash("npm test"), "miedo"),
    "dos_programas_fuera_de_la_lista": (lambda s: s.falla("make all").bash("ls"), "miedo"),
    "mismo_fuera_de_la_lista": (lambda s: s.falla("make all").bash("make all"), "alegría"),
    "todo_rechazado": (lambda s: s.rechaza().rechaza("Edit", {"file_path": "a.py"}), None),
    "rechazo_y_luego_exito": (lambda s: s.rechaza().edita(), "alegría"),
    "permiso": (lambda s: s.deniega(), None),
    "permiso_user_reject": (lambda s: s.deniega(fuente="user_reject"), None),
    "sin_respuesta": (lambda s: s.sin_respuesta(), None),
    "herramienta_interrumpida": (lambda s: s.bash("sleep 9", MARCA_HERRAMIENTA, True), None),
    "tool_use_error_solo": (lambda s: s.edita(salida=USO_MALO, error=True), None),
    "tool_use_error_y_acierto": (lambda s: s.edita("a.py", USO_MALO, True).edita("b.py"), "alegría"),
    "fallo_y_solo_tool_use_error": (
        lambda s: s.edita("a.py", error=True).edita("a.py", USO_MALO, True), "miedo"),
    "grep_sin_coincidencias": (lambda s: s.falla("grep -n x a.py").edita(), "alegría"),
    "grep_tras_cd": (lambda s: s.falla("cd repo && grep x a.py"), None),
    "grep_en_tuberia": (lambda s: s.falla("cat a.py | grep x"), None),
    "rg": (lambda s: s.falla("rg x"), None),
    "diff": (lambda s: s.falla("diff a b"), None),
    "test": (lambda s: s.falla("test -f a"), None),
    "grep_codigo_2_si_es_fallo": (lambda s: s.falla("grep x nada", codigo=2), "miedo"),
    "otro_programa_codigo_1": (lambda s: s.falla("make all"), "miedo"),
    "pytest_rojo": (lambda s: s.edita().falla("pytest -q", salida=ROJO), None),
    "pytest_rojo_sin_is_error": (lambda s: s.edita().bash("pytest -q | tail -3", ROJO_CORTO), None),
    "python_m_pytest": (lambda s: s.bash(".venv/Scripts/python -m pytest -q", ROJO_CORTO), None),
    "errores_de_pytest": (lambda s: s.edita().bash("pytest", "2 errors in 0.40s"), None),
    "ci_local_rojo": (
        lambda s: s.edita().bash("python ci_local.py --wsl", "- Resultado: ❌ FALLO"), None),
    "ci_local_rojo_recortado": (
        lambda s: s.edita().bash("python ci_local.py | tail -20", f"{VERDE}\n{ROJO_CORTO}\n{VERDE}"), None),
    "rojo_gana_a_un_fallo": (
        lambda s: s.edita("a.py", error=True).bash("pytest", ROJO_CORTO), None),
    "rojo_y_luego_verde": (
        lambda s: s.falla("pytest -q", salida=ROJO).bash("pytest -q", VERDE), "alegría"),
    "verde_y_luego_rojo": (lambda s: s.bash("pytest", VERDE).bash("pytest | tail", ROJO_CORTO), None),
    "ci_local_verde": (
        lambda s: s.falla("pytest", salida=ROJO).bash("python ci_local.py", "- Resultado: ✅ TODO EN VERDE"),
        "alegría"),
    "salida_sin_resumen_no_es_la_ultima": (
        lambda s: s.bash("pytest", ROJO_CORTO).bash("pytest | head -2", "....\n...."), None),
    "resumen_citado_por_otra_orden": (lambda s: s.bash("cat informe.txt", ROJO_CORTO), "alegría"),
    "pytest_citado_como_argumento": (lambda s: s.bash("grep -rn pytest log", ROJO_CORTO), "alegría"),
    "pytest_que_no_llega_a_resumen_es_fallo": (lambda s: s.falla("pytest --no-existe", codigo=4), "miedo"),
    "salida_correcta_que_cita_un_rechazo": (lambda s: s.bash("cat log", f"{RECHAZO}\n{MARCA}"), "alegría"),
    "error_que_cita_un_rechazo": (lambda s: s.falla("make all", salida=RECHAZO), "miedo"),
}


@pytest.mark.parametrize("caso", CASOS_EMOCION)
def test_emocion_del_turno(turnos, caso):
    construir, esperada = CASOS_EMOCION[caso]
    sesion = Sesion()
    construir(sesion)
    assert turnos.emocion(sesion.texto().filas) == esperada


def test_sin_saber_el_archivo_un_acierto_no_resuelve(turnos):
    parche = "mcp__pycharm__apply_patch"
    sesion = Sesion().usa(parche, {"patch": "a"}, error=True).usa(parche, {"patch": "b"})
    assert turnos.emocion(sesion.filas) == "miedo"


ENVOLTORIOS = ["timeout 600", "timeout -k 5 60", "timeout --signal=KILL 5", "time", "time -p", "env A=1",
               "env -u B A=1", "nohup", "sudo", "sudo -u root", "sudo timeout 5 env A=1"]


@pytest.mark.parametrize("envoltorio", ENVOLTORIOS)
def test_el_programa_va_detras_del_envoltorio(turnos, tmp_path, envoltorio):
    fallo = Sesion().falla(f"{envoltorio} git push").bash("git push")
    assert turnos.emocion(fallo.filas) == "alegría"
    rechazo = Sesion().rechaza("Bash", {"command": f"{envoltorio} git push"})
    assert [s["programa"] for s in turnos.improntas(rechazo.filas, tmp_path)] == ["git"]


@pytest.mark.parametrize("orden", [
    "timeout 600 python -m pytest -q", "(cd x && pytest)", "( cd x && pytest )", "(cd x && python -m pytest)",
    "(python ci_local.py)", "time (pytest -q)", "nohup pytest"])
def test_pytest_envuelto_en_rojo(turnos, tmp_path, orden):
    sesion = Sesion().edita().bash(orden, ROJO_CORTO)
    assert turnos.emocion(sesion.filas) is None
    assert tipos(turnos.improntas(sesion.filas, tmp_path)) == ["rojo"]


def test_el_parentesis_final_no_entra_en_el_subcomando(turnos):
    assert turnos.emocion(Sesion().falla("(cd x && git push)").bash("git push").filas) == "alegría"


@pytest.mark.parametrize("orden", [
    "timeout", "timeout 5", "timeout -k", "time", "env", "env A=1", "nohup", "sudo -u root", "()", "( )"])
def test_un_envoltorio_sin_orden_no_rompe(turnos, tmp_path, orden):
    assert turnos.emocion(Sesion().falla(orden).filas) == "miedo"
    rechazo = Sesion().rechaza("Bash", {"command": orden})
    assert [s["programa"] for s in turnos.improntas(rechazo.filas, tmp_path)] == ["otro"]


def test_emocion_solo_del_ultimo_turno(turnos):
    sesion = Sesion().edita(error=True).prompt().edita("otro.py")
    assert turnos.emocion(sesion.filas) == "alegría"


def test_emocion_con_contenido_en_lista_y_entradas_raras(turnos):
    sesion = Sesion().falla("make")
    sesion.filas[-1]["message"]["content"][0]["content"] = [{"type": "text", "text": "Exit code 1\nx"}]
    basura = [None, 7, "x", {}, {"type": "user"}, {"type": "assistant", "message": {"content": None}}]
    assert turnos.emocion(basura + sesion.filas + basura) == "miedo"


# --------------------------------------------------------------------------- improntas: cada tipo


def test_un_rechazo_lleva_todos_sus_campos(turnos, tmp_path):
    sesion = Sesion().rechaza("Edit", {"file_path": str(tmp_path / "hooks" / "agix_stop.py")})
    [s] = turnos.improntas(sesion.filas, tmp_path)
    assert s == {"id": sesion.ultimo_id, "tipo": "rechazo", "herramienta": "Edit", "modulo": "hooks",
                 "programa": None, "fecha": sesion.filas[-1]["timestamp"]}


@pytest.mark.parametrize("construir,tipo", [
    (lambda s: s.rechaza(), "rechazo"),
    (lambda s: s.deniega(), "permiso"),
    (lambda s: s.deniega(fuente="user_reject"), "rechazo"),
    (lambda s: s.bash("x", "denied by your permission", True,
                      permissionDecision={"decision": "reject", "source": "user_reject"}), "rechazo"),
    (lambda s: s.bash("git push", MARCA_HERRAMIENTA, True), "interrupcion"),
    (lambda s: s.rechaza("Read", {"file_path": "a.py"}), "rechazo"),  # aunque no modifique
    (lambda s: s.bash("git push", RECHAZO, True), "rechazo"),          # sin campos: el texto
    (lambda s: s.bash("git push", PERMISO, True), "permiso"),
    (lambda s: s.bash("git push", RECHAZO, True, toolDenialKind="permission-rule"), "permiso"),
], ids=["rechazo", "permiso", "user_reject", "solo_source", "interrumpida", "lectura",
        "texto_rechazo", "texto_permiso", "el_campo_manda"])
def test_tipo_de_impronta(turnos, tmp_path, construir, tipo):
    sesion = Sesion()
    construir(sesion)
    assert tipos(turnos.improntas(sesion.filas, tmp_path)) == [tipo]


@pytest.mark.parametrize("construir", [
    lambda s: s.sin_respuesta(),
    lambda s: s.bash("git push", SIN_RESPUESTA, True),
    lambda s: s.edita(salida=USO_MALO, error=True),
    lambda s: s.falla("make all"),
    lambda s: s.edita(),
    lambda s: s.bash("cat log", f"{RECHAZO}\n{PERMISO}\n{MARCA}"),
    lambda s: s.falla("make", salida=f"{RECHAZO}\n{MARCA}"),
    lambda s: s.prompt(f"¿qué significa «{MARCA}»?").texto(f"{MARCA} y {RECHAZO}"),
    lambda s: s.bash("cat informe", ROJO_CORTO),
], ids=["stream_closed", "stream_closed_texto", "tool_use_error", "fallo", "acierto", "salida_que_cita",
        "error_que_cita", "mensajes_que_citan", "resumen_citado"])
def test_lo_que_no_deja_impronta(turnos, tmp_path, construir):
    sesion = Sesion()
    construir(sesion)
    assert turnos.improntas(sesion.filas, tmp_path) == []


def test_el_rechazo_y_su_marca_son_una_sola_impronta(turnos, tmp_path):
    sesion = Sesion().rechaza().marca(MARCA_HERRAMIENTA)
    assert tipos(turnos.improntas(sesion.filas, tmp_path)) == ["rechazo"]


def test_marca_tras_user_reject_tampoco_suma(turnos, tmp_path):
    sesion = Sesion().deniega(fuente="user_reject").marca()
    assert tipos(turnos.improntas(sesion.filas, tmp_path)) == ["rechazo"]


def test_marca_sin_rechazo_es_interrupcion_con_el_uuid(turnos, tmp_path):
    sesion = Sesion().texto("pensando").marca()
    [s] = turnos.improntas(sesion.filas, tmp_path)
    assert (s["tipo"], s["id"], s["herramienta"], s["modulo"], s["programa"]) == (
        "interrupcion", sesion.filas[-1]["uuid"], None, None, None)


def test_si_tras_el_rechazo_se_sigue_trabajando_la_marca_es_interrupcion(turnos, tmp_path):
    sesion = Sesion().rechaza().edita().texto().marca()
    assert tipos(turnos.improntas(sesion.filas, tmp_path)) == ["rechazo", "interrupcion"]


def test_herramienta_interrumpida_y_su_marca_son_una(turnos, tmp_path):
    sesion = Sesion().bash("git push", MARCA_HERRAMIENTA, True)
    ident = sesion.ultimo_id
    sesion.marca(MARCA_HERRAMIENTA)
    [s] = turnos.improntas(sesion.filas, tmp_path)
    assert (s["id"], s["herramienta"], s["programa"]) == (ident, "Bash", "git")


def test_los_rechazos_de_turnos_anteriores_interrumpidos_se_cuentan(turnos, tmp_path):
    sesion = Sesion().rechaza().marca(MARCA_HERRAMIENTA).prompt().rechaza().marca(MARCA_HERRAMIENTA)
    sesion.prompt().edita()
    assert tipos(turnos.improntas(sesion.filas, tmp_path)) == ["rechazo", "rechazo"]


def test_rojo_uno_por_turno_con_el_id_de_la_ultima_llamada(turnos, tmp_path):
    sesion = Sesion().bash("pytest", ROJO_CORTO).bash("cd x && python -m pytest | tail", ROJO_CORTO)
    primero = sesion.ultimo_id
    sesion.prompt().bash("python ci_local.py --wsl", "- Resultado: ❌ FALLO")
    segundo = sesion.ultimo_id
    lista = turnos.improntas(sesion.filas, tmp_path)
    assert [(s["tipo"], s["id"], s["programa"], s["modulo"]) for s in lista] == [
        ("rojo", primero, "pytest", None), ("rojo", segundo, "python", None)]


def test_turno_que_acaba_en_verde_no_deja_rojo(turnos, tmp_path):
    sesion = Sesion().bash("pytest", ROJO_CORTO).bash("pytest", VERDE).prompt().falla("pytest", salida=ROJO)
    assert [s["id"] for s in turnos.improntas(sesion.filas, tmp_path)] == [sesion.ultimo_id]


def test_las_entradas_api_request_blob_se_ignoran(turnos, tmp_path):
    sesion = Sesion().rechaza().texto().marca()
    copias = [{**copy.deepcopy(f), "type": "api-request-blob", "uuid": f"copia-{f['uuid']}"}
              for f in sesion.filas]
    esperado = turnos.improntas(sesion.filas, tmp_path)
    assert turnos.improntas(sesion.filas + copias, tmp_path) == esperado != []
    assert turnos.emocion(Sesion().edita().filas + copias) == "alegría"


# --------------------------------------------------------------------------- módulo y programa


@pytest.mark.parametrize("ruta,modulo", [
    ("server.py", "server"),
    ("hooks/agix_stop.py", "hooks"),
    ("tests\\test_x.py", "tests"),
    ("README.md", "README.md"),
    ("{raiz}/src/clave.py", "src"),
    ("{raiz}/../otro/x.py", None),
    ("/etc/passwd", None),
    ("../fuera.py", None),
    ("", None),
])
def test_modulo_relativo_al_proyecto(turnos, tmp_path, ruta, modulo):
    raiz = tmp_path / "proyecto"
    raiz.mkdir()
    sesion = Sesion().rechaza("Edit", {"file_path": ruta.format(raiz=raiz.as_posix())})
    assert [s["modulo"] for s in turnos.improntas(sesion.filas, raiz)] == [modulo]


@pytest.mark.parametrize("herramienta,orden,programa", [
    ("Bash", "git push", "git"),
    ("Bash", "cd repo && gh pr create", "gh"),
    ("Bash", "A=1 python x.py", "python"),
    ("Bash", ".venv/Scripts/python.exe x.py", "python"),
    ("Bash", "python -m pytest -q", "pytest"),
    ("Bash", "pytest", "pytest"),
    ("Bash", "pip install x", "pip"),
    ("Bash", "npm ci", "npm"),
    ("Bash", "rm -rf build", "rm"),
    ("PowerShell", "del x.txt", "del"),
    ("Bash", "curl -s http://x", "otro"),
    ("Bash", "", "otro"),
    ("PowerShell", "Remove-Item x", "otro"),
])
def test_programa_de_una_lista_cerrada(turnos, tmp_path, herramienta, orden, programa):
    sesion = Sesion().rechaza(herramienta, {"command": orden})
    assert [s["programa"] for s in turnos.improntas(sesion.filas, tmp_path)] == [programa]


# --------------------------------------------------------------------------- acumular


def suceso(n, tipo="rechazo", herramienta="Bash", modulo=None, programa="git", dia=None):
    fecha = (INICIO + timedelta(days=n if dia is None else dia)).isoformat()
    return {"id": f"id{n}", "tipo": tipo, "herramienta": herramienta, "modulo": modulo,
            "programa": programa, "fecha": fecha}


CAMPOS = {"tipo", "herramienta", "modulo", "programa", "veces", "primera", "ultima"}


def test_agrupa_y_guarda_solo_esos_campos(turnos):
    sucesos = [suceso(1, dia=5), suceso(2, dia=2), suceso(3, tipo="permiso"), suceso(4, programa="gh"),
               suceso(5, modulo="server", programa=None, herramienta="Edit")]
    estado = turnos.acumular({}, sucesos)
    assert set(estado) == {"improntas", "vistos"}
    assert estado["vistos"] == ["id1", "id2", "id3", "id4", "id5"]
    assert len(estado["improntas"]) == 4 and all(set(i) == CAMPOS for i in estado["improntas"])
    grupo = next(i for i in estado["improntas"] if i["veces"] == 2)
    assert (grupo["primera"], grupo["ultima"]) == (sucesos[1]["fecha"], sucesos[0]["fecha"])


def test_un_id_ya_visto_no_suma(turnos):
    estado = turnos.acumular({}, [suceso(1)])
    otra = turnos.acumular(estado, [suceso(1), suceso(2), suceso(2)])
    assert [i["veces"] for i in otra["improntas"]] == [2] and otra["vistos"] == ["id1", "id2"]


def test_vistos_guarda_los_ultimos_mil(turnos):
    estado = turnos.acumular({}, [suceso(n, dia=0) for n in range(1005)])
    assert len(estado["vistos"]) == 1000
    assert (estado["vistos"][0], estado["vistos"][-1]) == ("id5", "id1004")
    assert estado["improntas"][0]["veces"] == 1005


def test_con_mil_vistos_entra_el_nuevo_y_sale_el_mas_antiguo(turnos):
    lleno = {"improntas": [], "vistos": [f"v{n}" for n in range(1000)]}
    vistos = turnos.acumular(lleno, [suceso(1)])["vistos"]
    assert vistos == [f"v{n}" for n in range(1, 1000)] + ["id1"]


def test_acumular_no_modifica_sus_argumentos(turnos):
    estado = turnos.acumular({}, [suceso(1)])
    sucesos = [suceso(2)]
    antes = copy.deepcopy((estado, sucesos))
    turnos.acumular(estado, sucesos)
    assert (estado, sucesos) == antes


@pytest.mark.parametrize("roto", [
    None, [], 7, {"improntas": 5, "vistos": "x"},
    {"improntas": [None, 3, {"tipo": "rechazo"}], "vistos": [1, None]}])
def test_acumular_sobre_algo_con_otra_forma(turnos, roto):
    estado = turnos.acumular(roto, [suceso(1)])
    assert [i["veces"] for i in estado["improntas"] if i.get("programa") == "git"] == [1]
    assert all(set(i) == CAMPOS for i in estado["improntas"]) and "id1" in estado["vistos"]


def test_solo_usa_la_biblioteca_estandar(turnos):
    codigo = (
        "import json, sys\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "antes = set(sys.modules)\n"
        "import turnos\n"
        "turnos.emocion([]); turnos.improntas([], '.'); turnos.acumular({}, [])\n"
        "nuevos = {m.split('.')[0] for m in set(sys.modules) - antes}\n"
        "print(json.dumps(sorted(nuevos - set(sys.stdlib_module_names))))\n")
    proc = subprocess.run([sys.executable, "-c", codigo, str(ROOT)], capture_output=True,
                          text=True, encoding="utf-8", timeout=30)
    assert proc.returncode == 0, proc.stderr
    assert set(json.loads(proc.stdout)) <= {"turnos", "modulos", "memory_scope"}


# --------------------------------------------------------------------------- hook (subproceso)


@pytest.fixture()
def lugar(carpeta_temporal):
    """(datos, proyecto): memoria fijada con AGIX_MCP_DATA y carpeta del proyecto del evento."""
    proyecto = carpeta_temporal.crear("agix-turnos-proyecto-")
    (proyecto / ".git").mkdir()
    return carpeta_temporal.crear("agix-turnos-datos-"), proyecto


def _transcript(proyecto, sesion, nombre="transcript.jsonl", extra=""):
    path = proyecto / nombre
    path.write_text("\n".join(json.dumps(f, ensure_ascii=False) for f in sesion.filas) + extra,
                    encoding="utf-8")
    return path


def _entorno(datos, **extra):
    env = {k: v for k, v in os.environ.items()
           if k not in ("AGIX_STOP_HOOK", "AGIX_MCP_REQUIRE_SCOPE", "AGIX_MCP_DEFAULT")}
    env.update({"PYTHONDONTWRITEBYTECODE": "1", **extra})
    if datos is not None:
        env["AGIX_MCP_DATA"] = str(datos)
    return env


def _lanzar(script, transcript, proyecto, env):
    proc = subprocess.Popen([sys.executable, str(script)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env=env)
    proc.stdin.write(json.dumps({"transcript_path": str(transcript), "cwd": str(proyecto)}).encode("utf-8"))
    proc.stdin.close()
    return proc


def _esperar(proc):
    salida, error = proc.stdout.read(), proc.stderr.read()
    assert proc.wait(timeout=60) == 0 and salida == b"", error


def _stop(lugar, sesion, script=STOP, **env):
    datos, proyecto = lugar
    _esperar(_lanzar(script, _transcript(proyecto, sesion), proyecto, _entorno(datos, **env)))


def _guardado(carpeta):
    path = Path(carpeta) / "improntas.json"
    assert path.is_file(), "el hook no guardó improntas.json"
    try:
        datos = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        datos = None
    assert isinstance(datos, dict) and isinstance(datos.get("improntas"), list), "improntas.json sin rehacer"
    return datos


def _veces(carpeta):
    return {(i["tipo"], i["programa"]): i["veces"] for i in _guardado(carpeta)["improntas"]}


def _diario(carpeta):
    """[(emoción, carga)] de las experiencias vividas."""
    path = Path(carpeta) / "qualia_estado.json"
    if not path.exists():
        return []
    registros = {e["entrada"]: e["resultado"] for e in
                 json.loads(path.read_text(encoding="utf-8")).get("experiencias", [])}
    return [(fila[1], fila[2]) for fila in json.loads(registros.get("diario") or "[]")]


@pytest.mark.parametrize("construir,emociones", [
    (lambda s: s.edita(), ["alegría"]),
    (lambda s: s.edita("a.py", error=True).edita("a.py"), ["alegría"]),
    (lambda s: s.edita("a.py", error=True).edita("b.py"), ["miedo"]),
    (lambda s: s.rechaza(), []),
    (lambda s: s.edita().bash("pytest | tail -1", ROJO_CORTO), []),
    (lambda s: s.edita(salida=USO_MALO, error=True).edita("b.py"), ["alegría"]),
], ids=["acierto", "resuelto", "otro_archivo", "todo_rechazado", "rojo", "tool_use_error"])
def test_hook_vive_la_emocion_del_turno(lugar, construir, emociones):
    sesion = Sesion()
    construir(sesion)
    _stop(lugar, sesion.texto())
    assert [e for e, _ in _diario(lugar[0])] == emociones


def test_hook_la_carga_no_cambia(lugar):
    _stop(lugar, Sesion().edita().edita().falla("grep x y").texto())
    assert _diario(lugar[0]) == [("alegría", 0.35)]


def test_hook_guarda_improntas_aunque_no_haya_emocion(lugar):
    """Turno sin herramientas que modifiquen, con un rechazo en un turno anterior."""
    sesion = Sesion().rechaza().marca(MARCA_HERRAMIENTA).prompt().usa("Read")
    _stop(lugar, sesion.texto())
    assert _veces(lugar[0]) == {("rechazo", "git"): 1}
    assert _diario(lugar[0]) == []


def test_hook_dos_veces_no_suma_ni_dentro_ni_fuera_de_los_60_s(lugar):
    sesion = Sesion().rechaza().edita().texto()
    _stop(lugar, sesion)
    _stop(lugar, sesion)
    (lugar[0] / ".stop_hook.json").unlink(missing_ok=True)
    _stop(lugar, sesion)
    assert _veces(lugar[0]) == {("rechazo", "git"): 1}


def test_hook_dentro_de_los_60_s_guarda_lo_nuevo(lugar):
    sesion = Sesion().edita().texto()
    _stop(lugar, sesion)
    sesion.prompt().rechaza().edita().texto()
    _stop(lugar, sesion)
    assert len(_diario(lugar[0])) == 1  # el límite sigue valiendo para la emoción
    assert _veces(lugar[0]) == {("rechazo", "git"): 1}


def test_hook_varios_a_la_vez_no_pierden_cuentas(lugar):
    datos, proyecto = lugar
    procesos = []
    for n in range(8):
        sesion = Sesion().rechaza("Read", {"file_path": "a.py"})
        for fila in sesion.filas:
            for bloque in fila["message"]["content"] if isinstance(fila["message"]["content"], list) else []:
                for clave in ("id", "tool_use_id"):
                    if clave in bloque:
                        bloque[clave] += f"-{n}"
        transcript = _transcript(proyecto, sesion, f"t{n}.jsonl")
        procesos.append(_lanzar(STOP, transcript, proyecto, _entorno(datos)))
    for proc in procesos:
        _esperar(proc)
    assert [i["veces"] for i in _guardado(datos)["improntas"]] == [8]


def test_hook_escribe_dentro_del_bloqueo_de_la_memoria(lugar, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    storage = importlib.import_module("storage")
    datos, proyecto = lugar
    transcript = _transcript(proyecto, Sesion().rechaza("Read", {"file_path": "a.py"}))
    with storage.lock(datos):
        proc = _lanzar(STOP, transcript, proyecto, _entorno(datos))
        time.sleep(2)
        assert proc.poll() is None and not (datos / "improntas.json").exists()
    _esperar(proc)
    assert _veces(datos) == {("rechazo", None): 1}


def test_hook_guarda_en_la_memoria_del_proyecto_y_no_en_la_qualia(carpeta_temporal):
    casa = carpeta_temporal.crear("agix-turnos-casa-")
    proyecto = carpeta_temporal.crear("agix-turnos-proyecto-")
    (proyecto / ".agix.json").write_text('{"memoria": "uno"}', encoding="utf-8")
    env = _entorno(None, AGIX_MCP_HOME=str(casa))
    env.pop("AGIX_MCP_DATA", None)
    sesion = Sesion().rechaza("Edit", {"file_path": str(proyecto / "hooks" / "x.py")})
    _esperar(_lanzar(STOP, _transcript(proyecto, sesion), proyecto, env))
    [impronta] = _guardado(casa / "proyectos" / "uno")["improntas"]
    assert impronta["modulo"] == "hooks"
    assert not (casa / "qualia" / "improntas.json").exists()


@pytest.mark.parametrize("apagado", ["memoria_off", "AGIX_STOP_HOOK"])
def test_hook_desactivado_no_guarda_nada(carpeta_temporal, apagado):
    casa = carpeta_temporal.crear("agix-turnos-casa-")
    proyecto = carpeta_temporal.crear("agix-turnos-proyecto-")
    env = _entorno(None, AGIX_MCP_HOME=str(casa))
    env.pop("AGIX_MCP_DATA", None)
    if apagado == "memoria_off":
        (proyecto / ".agix.json").write_text('{"memoria": "off"}', encoding="utf-8")
    else:
        env["AGIX_STOP_HOOK"] = "0"
    sesion = Sesion().rechaza().edita().texto()
    _esperar(_lanzar(STOP, _transcript(proyecto, sesion), proyecto, env))
    assert not list(casa.rglob("*")) and not list(proyecto.rglob("improntas.json"))
    # control: sin apagar, el mismo evento sí se guarda
    env.pop("AGIX_STOP_HOOK", None)
    (proyecto / ".agix.json").write_text('{"memoria": "uno"}', encoding="utf-8")
    _esperar(_lanzar(STOP, proyecto / "transcript.jsonl", proyecto, env))
    assert _guardado(casa / "proyectos" / "uno")["improntas"]


def test_hook_si_no_puede_guardar_improntas_vive_la_emocion(lugar):
    (lugar[0] / "improntas.json").mkdir()
    _stop(lugar, Sesion().rechaza().edita("a.py", error=True).texto())
    assert [e for e, _ in _diario(lugar[0])] == ["miedo"]
    (lugar[0] / "improntas.json").rmdir()
    (lugar[0] / ".stop_hook.json").unlink(missing_ok=True)
    _stop(lugar, Sesion().rechaza().edita().texto())
    assert _veces(lugar[0]) == {("rechazo", "git"): 1}  # control: con la ruta libre, guarda


def test_hook_si_falla_la_emocion_guarda_las_improntas(lugar, carpeta_temporal):
    copia = carpeta_temporal.crear("agix-turnos-roto-")
    (copia / "hooks").mkdir()
    for script in (ROOT / "hooks").glob("*.py"):
        shutil.copy(script, copia / "hooks" / script.name)
    for modulo in ROOT.glob("*.py"):
        shutil.copy(modulo, copia / modulo.name)
    (copia / "server.py").write_text("raise RuntimeError('roto')\n", encoding="utf-8")
    _stop(lugar, Sesion().rechaza().edita().texto(), script=copia / "hooks" / "agix_stop.py")
    assert _veces(lugar[0]) == {("rechazo", "git"): 1}


SECRETOS = ["SECRETO_orden", "SECRETO_ruta", "SECRETO_motivo", "SECRETO_mensaje", "SECRETO_fuera",
            "SECRETO_salida", "hunter2secreto"]


def test_hook_no_guarda_comandos_rutas_textos_ni_motivos(lugar):
    datos, proyecto = lugar
    sesion = Sesion("SECRETO_mensaje password=hunter2secreto")
    sesion.rechaza("Bash", {"command": "curl -H SECRETO_orden https://x", "description": "SECRETO_motivo"})
    sesion.filas[-1]["message"]["content"][0]["content"] = f"{RECHAZO} The user said: SECRETO_motivo"
    sesion.rechaza("Edit", {"file_path": str(proyecto / "src" / "SECRETO_ruta.py")})
    sesion.rechaza("Edit", {"file_path": "/SECRETO_fuera/x.py"})
    sesion.deniega("git push SECRETO_orden").falla("pytest SECRETO_orden", salida="SECRETO_salida\n" + ROJO)
    _stop(lugar, sesion.texto("SECRETO_mensaje"))
    crudo = (datos / "improntas.json").read_text(encoding="utf-8") if (datos / "improntas.json").exists() else ""
    assert "rojo" in crudo and "src" in crudo
    for secreto in SECRETOS:
        assert secreto not in crudo, secreto


@pytest.mark.parametrize("contenido", [
    b"{roto", b"\xff\xfe", b"[1, 2]", b'{"improntas": 5}', b"null",
    b'{"improntas": [{"tipo": "rechazo"}], "vistos": []}'])
def test_hook_con_improntas_danadas_no_pierde_el_original(lugar, contenido):
    datos = lugar[0]
    (datos / "improntas.json").write_bytes(contenido)
    _stop(lugar, Sesion().rechaza().texto())
    assert _veces(datos) == {("rechazo", "git"): 1}
    [apartado] = datos.glob("improntas.json.corrupto-*")
    assert apartado.read_bytes() == contenido


def test_hook_con_lineas_rotas_y_salida_recortada(lugar):
    datos, proyecto = lugar
    sesion = Sesion().rechaza().bash("pytest | tail -1", f"…recortado\n{ROJO_CORTO}")
    path = _transcript(proyecto, sesion, extra='\n{roto\n[1]\n"x"\n{"type": "user", "message": ')
    _esperar(_lanzar(STOP, path, proyecto, _entorno(datos)))
    assert _veces(datos) == {("rechazo", "git"): 1, ("rojo", "pytest"): 1}


def test_las_improntas_no_cambian_porcentajes_huellas_ni_consejos(lugar):
    datos, proyecto = lugar
    ahora = datetime.now(timezone.utc).isoformat()
    (datos / "metacognicion.json").write_text(json.dumps({"decisions": [
        {"timestamp": ahora, "accion": "tocar el hook", "contexto": {"active_modules": ["hooks"]},
         "resultado": {"exito": False, "leccion": "l"}}]}), encoding="utf-8")
    (datos / "memoria.json").write_text(json.dumps({"experiencias": [
        {"entrada": "e", "decision": "d", "resultado": "r", "exito": True, "timestamp": ahora}]}),
        encoding="utf-8")

    def contexto():
        return [subprocess.run([sys.executable, str(CONTEXTO), modo],
                               input=json.dumps({"prompt": "revisa hooks", "cwd": str(proyecto)}).encode(),
                               capture_output=True, env=_entorno(datos), timeout=30).stdout
                for modo in ("session", "prompt")]

    ficheros = ("metacognicion.json", "memoria.json")
    antes = [(datos / f).read_bytes() for f in ficheros], contexto()
    _stop(lugar, Sesion().rechaza("Edit", {"file_path": str(proyecto / "hooks" / "x.py")}).texto())
    assert _guardado(datos)["improntas"]
    assert ([(datos / f).read_bytes() for f in ficheros], contexto()) == antes


def test_hook_un_turno_sin_emocion_no_gasta_los_60_s(lugar):
    sesion = Sesion().rechaza().texto()
    _stop(lugar, sesion)
    sesion.prompt().edita().texto()
    _stop(lugar, sesion)
    assert [e for e, _ in _diario(lugar[0])] == ["alegría"]


def test_hook_sin_sucesos_no_crea_improntas(lugar):
    _stop(lugar, Sesion().edita().texto())
    assert [e for e, _ in _diario(lugar[0])] == ["alegría"]
    assert not (lugar[0] / "improntas.json").exists()


def test_hook_sin_sucesos_nuevos_no_reescribe_improntas(lugar):
    sesion = Sesion().rechaza().texto()
    _stop(lugar, sesion)
    path = lugar[0] / "improntas.json"
    assert path.is_file(), "el hook no guardó improntas.json"
    antes = path.read_bytes(), path.stat().st_mtime_ns
    time.sleep(0.1)
    _stop(lugar, sesion.prompt().edita().texto())
    assert (path.read_bytes(), path.stat().st_mtime_ns) == antes


def test_hook_un_separador_unicode_no_parte_la_linea(lugar):
    sesion = Sesion().rechaza()
    sesion.filas[-1]["message"]["content"][0]["content"] = f"{RECHAZO}\u2028motivo\u2029\x85fin"
    _stop(lugar, sesion.texto("antes\u2028después"))
    assert _veces(lugar[0]) == {("rechazo", "git"): 1}


def test_hook_lee_dentro_del_bloqueo(lugar, monkeypatch):
    """Otra sesión guarda mientras el hook espera el bloqueo: su cuenta no se pierde."""
    monkeypatch.syspath_prepend(str(ROOT))
    storage = importlib.import_module("storage")
    datos, proyecto = lugar
    transcript = _transcript(proyecto, Sesion().rechaza("Read", {"file_path": "a.py"}))
    ajena = {"tipo": "permiso", "herramienta": "Bash", "modulo": None, "programa": "gh", "veces": 3,
             "primera": None, "ultima": None}
    with storage.lock(datos):
        proc = _lanzar(STOP, transcript, proyecto, _entorno(datos))
        time.sleep(2)
        storage.write_json(datos / "improntas.json", {"improntas": [ajena], "vistos": ["de-otra"]})
    _esperar(proc)
    assert _veces(datos) == {("permiso", "gh"): 3, ("rechazo", None): 1}


def test_hook_suelta_el_bloqueo_antes_de_importar_server(lugar, carpeta_temporal):
    """Copia del hook con un server.py que, al importarse, prueba a tomar el bloqueo de la memoria."""
    copia = carpeta_temporal.crear("agix-turnos-orden-")
    (copia / "hooks").mkdir()
    for script in (ROOT / "hooks").glob("*.py"):
        shutil.copy(script, copia / "hooks" / script.name)
    for modulo in ROOT.glob("*.py"):
        shutil.copy(modulo, copia / modulo.name)
    marca = lugar[0] / "bloqueo.txt"
    (copia / "server.py").write_text(
        "import subprocess, sys\n"
        "codigo = ('import sys; sys.path.insert(0, sys.argv[1]); import storage\\n'\n"
        "          'with storage.lock(sys.argv[2], timeout=0.5): pass')\n"
        f"libre = subprocess.run([sys.executable, '-c', codigo, {str(copia)!r}, {str(lugar[0])!r}],\n"
        "                        capture_output=True).returncode == 0\n"
        f"open({str(marca)!r}, 'w').write('libre' if libre else 'ocupado')\n", encoding="utf-8")
    _stop(lugar, Sesion().rechaza().edita().texto(), script=copia / "hooks" / "agix_stop.py")
    assert marca.is_file() and marca.read_text() == "libre"
    assert _veces(lugar[0]) == {("rechazo", "git"): 1}
