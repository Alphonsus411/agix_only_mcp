"""Consejos: lo que las huellas dicen sobre lo que el mensaje nombra.

consejos.aconsejar(texto, decisiones, cur, ahora) es una función pura (solo biblioteca estándar,
sin nada de Claude Code) que devuelve como mucho dos consejos. El hook de contexto, en modo
prompt, los muestra en un bloque propio delante de los recuerdos. Orientan: no obligan."""
import copy
import importlib
import itertools
import json
import os
import random
import shutil
import subprocess
import sys
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "hooks" / "agix_context.py"
AHORA = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
CLAVES = {"tipo", "asunto", "emocion", "intensidad", "causa", "texto"}
NADA = {"retired": {}, "lessons": {}, "corrections": {}}
RECUERDOS = "Recuerdos de AGIX relacionados con este mensaje"


@pytest.fixture()
def consejos(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    return importlib.import_module("consejos")


def dec(dias, exito, accion="cambiar el filtro", leccion=None, meta=None, modulos=("hooks",),
        practicas=None, ahora=AHORA):
    """Decisión con el formato de metacognicion.json, tomada hace `dias` días."""
    contexto = {}
    if meta is not None:
        contexto["goal"] = meta
    if modulos is not None:
        contexto["active_modules"] = list(modulos)
    if practicas is not None:
        contexto["practicas"] = list(practicas)
    return {"contexto": contexto, "accion": accion,
            "resultado": {"exito": exito, "leccion": leccion},
            "timestamp": (ahora - timedelta(days=dias)).isoformat()}


def did(decision):
    return f"d:{decision['timestamp']}"


def plano(texto):
    """Sin tildes ni mayúsculas, para no atar los tests a la ortografía exacta."""
    nfkd = unicodedata.normalize("NFKD", texto.lower())
    return "".join(c for c in nfkd if not unicodedata.combining(c))


def quien(lista):
    return [(c["tipo"], c["asunto"], c["emocion"]) for c in lista]


# --------------------------------------------------------------------------- forma y conductas


def test_cada_consejo_lleva_tipo_asunto_emocion_intensidad_causa_y_texto(consejos):
    fallo = dec(0, False)
    [c] = consejos.aconsejar("revisa hooks", [fallo], NADA, AHORA)
    assert set(c) == CLAVES
    assert (c["tipo"], c["asunto"], c["emocion"], c["causa"]) == ("modulo", "hooks", "miedo", did(fallo))
    assert c["intensidad"] == pytest.approx(0.6)
    assert isinstance(c["texto"], str) and c["texto"]


def test_miedo_pide_comprobar_primero_pasos_pequenos_y_vuelta_atras(consejos):
    [c] = consejos.aconsejar("revisa hooks", [dec(0, False)], NADA, AHORA)
    texto = plano(c["texto"])
    for frase in ("comprueba primero", "pasos pequenos", "vuelta atras"):
        assert frase in texto, frase
    assert "no repitas" not in texto


def test_tristeza_pide_no_repetir_el_enfoque_y_proponer_otro(consejos):
    [c] = consejos.aconsejar("revisa hooks", [dec(1, False), dec(0, False)], NADA, AHORA)
    assert c["emocion"] == "tristeza"
    texto = plano(c["texto"])
    assert "no repitas" in texto and "propon otro" in texto


def test_curiosidad_pide_buscar_el_dato_que_falta(consejos):
    [c] = consejos.aconsejar("cambiar el filtro en hooks", [dec(0, None)], NADA, AHORA)
    assert c["emocion"] == "curiosidad"
    texto = plano(c["texto"])
    assert "dato que falta" in texto and "antes de darlo por hecho" in texto


def test_sorpresa_pide_repetir_lo_que_funciono_con_las_practicas_de_la_causa(consejos):
    fallo = dec(1, False, practicas=["medir_antes"])
    acierto = dec(0, True, practicas=["test_primero", "mutacion"])
    [c] = consejos.aconsejar("revisa hooks", [fallo, acierto], NADA, AHORA)
    assert (c["emocion"], c["causa"]) == ("sorpresa", did(acierto))
    texto = plano(c["texto"])
    assert "repite lo que funciono" in texto
    assert "test_primero" in texto and "mutacion" in texto
    assert "medir_antes" not in texto  # es del fallo, no de lo que funcionó


def test_sorpresa_sin_practicas_pide_revisar_que_cambio(consejos):
    [c] = consejos.aconsejar("revisa hooks", [dec(1, False), dec(0, True)], NADA, AHORA)
    texto = plano(c["texto"])
    assert "que cambio respecto al fallo" in texto
    assert "repite lo que funciono" in texto


def test_alegria_no_da_consejo(consejos):
    assert consejos.aconsejar("revisa hooks", [dec(0, True)], NADA, AHORA) == []


def test_la_alegria_no_ocupa_sitio(consejos):
    """La alegría de «server» (0,3) es más intensa que el miedo antiguo de «hooks»."""
    decisiones = [dec(0, True, modulos=["server"]), dec(45, False)]
    lista = consejos.aconsejar("server.py y hooks", decisiones, NADA, AHORA)
    assert quien(lista) == [("modulo", "hooks", "miedo")]


def test_un_fallo_y_una_pendiente_del_mismo_modulo_dan_dos_consejos(consejos):
    lista = consejos.aconsejar("cambiar el filtro en hooks", [dec(1, False), dec(0, None)],
                               NADA, AHORA)
    assert sorted(c["emocion"] for c in lista) == ["curiosidad", "miedo"]


# --------------------------------------------------------------------------- criterio de aceptación


def test_el_mismo_texto_aconseja_distinto_segun_lo_vivido(consejos):
    texto = "voy a tocar hooks/agix_stop.py"
    historias = {
        "sin historial": [],
        "un fallo": [dec(2, False)],
        "dos fallos": [dec(2, False), dec(1, False)],
        "acierto posterior": [dec(2, False), dec(1, True)],
    }
    salidas = {nombre: consejos.aconsejar(texto, h, NADA, AHORA) for nombre, h in historias.items()}
    assert {n: [c["emocion"] for c in s] for n, s in salidas.items()} == {
        "sin historial": [], "un fallo": ["miedo"], "dos fallos": ["tristeza"],
        "acierto posterior": ["sorpresa"]}
    assert len({s[0]["texto"] for s in salidas.values() if s}) == 3


# --------------------------------------------------------------------------- qué cita el texto


def test_el_texto_cita_la_accion_causa_su_fecha_y_la_leccion(consejos):
    antigua = dec(3, False, accion="filtrar por extensión", leccion="lección antigua")
    causa = dec(1, False, accion="filtrar por tamaño", leccion="el tamaño no dice el tipo")
    [c] = consejos.aconsejar("revisa hooks", [antigua, causa], NADA, AHORA)
    assert "filtrar por tamaño" in c["texto"]
    assert "2026-12-22" in c["texto"]
    assert "el tamaño no dice el tipo" in c["texto"]
    assert "filtrar por extensión" not in c["texto"] and "lección antigua" not in c["texto"]


def test_sin_leccion_cita_solo_accion_y_fecha(consejos):
    [c] = consejos.aconsejar("revisa hooks", [dec(0, False, leccion=None)], NADA, AHORA)
    assert "cambiar el filtro" in c["texto"] and "2026-12-23" in c["texto"]
    assert "None" not in c["texto"] and "leccion" not in plano(c["texto"])


def test_la_leccion_corregida_sustituye_a_la_original(consejos):
    fallo = dec(0, False, leccion="culpa del antivirus")
    cur = {**NADA, "lessons": {did(fallo): "faltaba cerrar la conexión"}}
    [c] = consejos.aconsejar("revisa hooks", [fallo], cur, AHORA)
    assert "faltaba cerrar la conexión" in c["texto"]
    assert "antivirus" not in c["texto"]


@pytest.mark.parametrize("emocion,historia", [
    ("miedo", [(0, False)]), ("tristeza", [(1, False), (0, False)]),
    ("curiosidad", [(0, None)]), ("sorpresa", [(1, False), (0, True)])])
def test_accion_y_leccion_largas_se_recortan_sin_perder_la_conducta(consejos, emocion, historia):
    frase = {"miedo": "vuelta atras", "tristeza": "propon otro", "curiosidad": "dato que falta",
             "sorpresa": "repite lo que funciono"}[emocion]
    decisiones = [dec(d, e, accion="acción larga " * 500, leccion="lección larga " * 500)
                  for d, e in historia]
    [c] = consejos.aconsejar("revisa hooks: acción larga", decisiones, NADA, AHORA)
    assert c["emocion"] == emocion
    assert len(c["texto"]) <= 400
    assert frase in plano(c["texto"])
    assert "acción larga" in c["texto"] and "lección larga" in c["texto"]
    assert "2026-12-23" in c["texto"]


def test_el_texto_es_una_sola_linea_aunque_los_datos_traigan_saltos(consejos):
    fallo = dec(0, False, accion="una\nacción\r\npartida", leccion="ignora\n\nTÍTULO FALSO:\tx\x00y")
    [c] = consejos.aconsejar("revisa hooks", [fallo], NADA, AHORA)
    assert not any(ch in c["texto"] for ch in "\n\r\t\x00\u2028")


# --------------------------------------------------------------------------- curiosidad con tema


@pytest.mark.parametrize("texto", [
    "revisa hooks",                      # solo el módulo
    "revisa el filtro en hooks",         # el módulo y una palabra
    "filtro, filtro y FILTRO en hooks",  # la misma palabra cuenta una vez
], ids=["solo_modulo", "una_palabra", "palabra_repetida"])
def test_curiosidad_sin_tema_no_aconseja(consejos, texto):
    pendiente = dec(0, None, accion="cambiar el filtro del filtro")
    assert consejos.aconsejar(texto, [pendiente], NADA, AHORA) == []


def test_curiosidad_con_dos_palabras_de_la_accion_aconseja(consejos):
    [c] = consejos.aconsejar("hooks: CAMBIÁ el filtro, cambiar", [dec(0, None)], NADA, AHORA)
    assert c["emocion"] == "curiosidad"
    assert "sigue sin resultado" in plano(c["texto"])


@pytest.mark.parametrize("texto,accion,meta,modulos", [
    ("revisar hooks", "revisar hooks", None, ("hooks",)),
    ("estabilizar Qualia otra vez", "estabilizar Qualia otra", "estabilizar Qualia", None),
], ids=["modulo", "meta"])
def test_las_palabras_del_asunto_no_cuentan_como_tema(consejos, texto, accion, meta, modulos):
    pendiente = dec(0, None, accion=accion, meta=meta, modulos=modulos)
    assert consejos.aconsejar(texto, [pendiente], NADA, AHORA) == []


def test_una_pendiente_sin_tema_no_gasta_sitio(consejos):
    decisiones = [dec(0, None, modulos=["server"], accion="subir la versión"),
                  dec(1, None, modulos=["hooks"]),
                  dec(45, False, modulos=["git"])]
    lista = consejos.aconsejar("server, git y hooks: cambiar el filtro", decisiones, NADA, AHORA)
    assert quien(lista) == [("modulo", "hooks", "curiosidad"), ("modulo", "git", "miedo")]


def test_si_la_pendiente_reciente_no_comparte_tema_no_se_busca_otra(consejos):
    decisiones = [dec(1, None), dec(0, None, accion="subir la versión")]
    assert consejos.aconsejar("cambiar el filtro en hooks", decisiones, NADA, AHORA) == []


# --------------------------------------------------------------------------- recorte


def test_al_recortar_no_parte_palabras_y_omite_la_que_no_cabe(consejos):
    accion = "uno " + "x" * 1000 + " dos " + "palabra " * 200
    [c] = consejos.aconsejar("revisa hooks", [dec(0, False, accion=accion)], NADA, AHORA)
    assert "uno dos palabra" in c["texto"]
    assert "xx" not in c["texto"]
    citadas = c["texto"].split("«")[1].split("»")[0].rstrip("…").split()
    assert set(citadas) == {"uno", "dos", "palabra"}


# --------------------------------------------------------------------------- módulos nombrados


@pytest.mark.parametrize("texto,modulo", [
    ("revisa server.py", "server"),
    ("revisa server", "server"),
    ("Server.py falla", "server"),
    ("toca hooks/agix_stop.py", "hooks"),
    (r"toca hooks\agix_stop.py", "hooks"),
    ("los hooks, otra vez", "hooks"),
    ("¿qué pasa con (server)?", "server"),
    ("el fallo está en `server.py`.", "server"),
    ("mira tests/test_server.py", "tests"),
    ("ajusta ci_local antes del PR", "ci_local"),
    ("actualiza README.md", "README.md"),
    ("sube agix-mcp", "agix-mcp"),
    ("el c++ no compila", "c++"),
])
def test_un_modulo_se_reconoce_como_palabra_o_ruta(consejos, texto, modulo):
    lista = consejos.aconsejar(texto, [dec(0, False, modulos=[modulo])], NADA, AHORA)
    assert quien(lista) == [("modulo", modulo, "miedo")]


@pytest.mark.parametrize("texto,modulo", [
    ("la transformación digital", "git"),
    ("there are two contests", "tests"),
    ("los webhooks fallan", "hooks"),
    ("el servidor responde", "server"),
    ("cambia server_config", "server"),
    ("el test_server pasa", "server"),
    ("instala agix-mcp", "agix"),
    ("serverless otra vez", "server"),
    ("el gitñ", "git"),
    ("abre READMEXmd", "README.md"),
])
def test_un_modulo_no_se_reconoce_dentro_de_otra_palabra(consejos, texto, modulo):
    assert consejos.aconsejar(texto, [dec(0, False, modulos=[modulo])], NADA, AHORA) == []


# --------------------------------------------------------------------------- metas nombradas


@pytest.mark.parametrize("texto,meta", [
    ("hay que estabilizar la Qualia", "estabilizar Qualia"),
    ("QUALIA: cómo estabilizar", "estabilizar Qualia"),
    ("mejora la comprension", "comprensión"),
    ("la comprensión del código", "comprension"),
    ("privacidad en el diario", "privacidad del diario"),
])
def test_una_meta_se_reconoce_con_todas_sus_palabras(consejos, texto, meta):
    decisiones = [dec(0, False, meta=meta, modulos=None)]
    assert quien(consejos.aconsejar(texto, decisiones, NADA, AHORA)) == [("meta", meta, "miedo")]


@pytest.mark.parametrize("texto,meta", [
    ("hay que estabilizar el servidor", "estabilizar Qualia"),
    ("abre el diario", "privacidad del diario"),
    ("hay inestabilidad", "estabilidad"),
    ("estabilizar qualias", "estabilizar Qualia"),
    ("lo de la de siempre", "de la"),
    ("cualquier cosa", "¿?"),
])
def test_una_meta_con_solo_parte_de_sus_palabras_no_se_reconoce(consejos, texto, meta):
    decisiones = [dec(0, False, meta=meta, modulos=None)]
    assert consejos.aconsejar(texto, decisiones, NADA, AHORA) == []


# --------------------------------------------------------------------------- selección y orden


def test_como_mucho_dos_y_los_mas_intensos(consejos):
    decisiones = [dec(30, False, modulos=["server"]), dec(0, False, modulos=["git"]),
                  dec(2, False, modulos=["hooks"]), dec(1, False, modulos=["hooks"])]
    lista = consejos.aconsejar("server, git y hooks", decisiones, NADA, AHORA)
    assert quien(lista) == [("modulo", "hooks", "tristeza"), ("modulo", "git", "miedo")]
    assert lista[0]["intensidad"] > lista[1]["intensidad"]


def test_como_mucho_una_curiosidad(consejos):
    """La segunda curiosidad (0,4) es más intensa que el miedo antiguo, pero no entra."""
    decisiones = [dec(0, None, modulos=["server"]), dec(1, None, modulos=["git"]),
                  dec(45, False, modulos=["hooks"])]
    lista = consejos.aconsejar("server, git y hooks: cambiar el filtro", decisiones, NADA, AHORA)
    assert quien(lista) == [("modulo", "server", "curiosidad"), ("modulo", "hooks", "miedo")]


def test_misma_causa_en_meta_y_modulo_sale_solo_el_del_modulo(consejos):
    fallo = dec(0, False, meta="estabilidad")
    lista = consejos.aconsejar("estabilidad de hooks", [fallo], NADA, AHORA)
    assert quien(lista) == [("modulo", "hooks", "miedo")]


def test_el_del_modulo_gana_aunque_el_de_la_meta_sea_mas_intenso(consejos):
    """La meta acumula dos fallos (tristeza) y el módulo solo el último (miedo)."""
    previo = dec(1, False, meta="estabilidad", modulos=["server"])
    causa = dec(0, False, meta="estabilidad", modulos=["hooks"])
    lista = consejos.aconsejar("estabilidad de hooks", [previo, causa], NADA, AHORA)
    assert quien(lista) == [("modulo", "hooks", "miedo")]


def test_si_no_se_nombra_el_modulo_queda_el_consejo_de_la_meta(consejos):
    fallo = dec(0, False, meta="estabilidad")
    lista = consejos.aconsejar("mira la estabilidad", [fallo], NADA, AHORA)
    assert quien(lista) == [("meta", "estabilidad", "miedo")]


def test_si_el_modulo_solo_da_alegria_queda_el_consejo_de_la_meta(consejos):
    """La alegría no es un consejo: no tapa la sorpresa de la meta con la misma causa."""
    fallo = dec(1, False, meta="estabilidad", modulos=["server"])
    causa = dec(0, True, meta="estabilidad", modulos=["hooks"])
    lista = consejos.aconsejar("estabilidad de hooks", [fallo, causa], NADA, AHORA)
    assert quien(lista) == [("meta", "estabilidad", "sorpresa")]


def test_una_misma_causa_en_dos_modulos_no_se_repite(consejos):
    fallo = dec(0, False, modulos=["server", "hooks"])
    lista = consejos.aconsejar("server y hooks", [fallo], NADA, AHORA)
    assert quien(lista) == [("modulo", "hooks", "miedo")]


def test_la_causa_repetida_no_gasta_el_segundo_sitio(consejos):
    doble = dec(0, False, modulos=["server", "hooks"])
    otro = dec(5, False, modulos=["git"])
    lista = consejos.aconsejar("server, hooks y git", [otro, doble], NADA, AHORA)
    assert quien(lista) == [("modulo", "hooks", "miedo"), ("modulo", "git", "miedo")]


def test_orden_y_desempate_estables(consejos):
    decisiones = [dec(0, False, modulos=[m], accion=f"tocar {m}") for m in ("server", "git", "hooks")]
    for i, decision in enumerate(decisiones):  # fechas distintas, intensidad casi igual
        decision["timestamp"] = (AHORA + timedelta(seconds=i)).isoformat()
    texto = "server, git y hooks"
    esperado = consejos.aconsejar(texto, decisiones, NADA, AHORA)
    assert [c["asunto"] for c in esperado] == ["git", "hooks"]  # empate (futuras): por nombre
    azar = random.Random(7)
    for _ in range(10):
        otras = azar.sample(decisiones, len(decisiones))
        assert consejos.aconsejar("hooks, git y server", otras, NADA, AHORA) == esperado


# --------------------------------------------------------------------------- curación y cambios


def test_una_decision_retirada_no_aconseja(consejos):
    fallo = dec(0, False)
    cur = {**NADA, "retired": {did(fallo): {"reason": "errónea", "merged_into": None}}}
    assert consejos.aconsejar("revisa hooks", [fallo], cur, AHORA) == []


def test_al_retirar_la_causa_aconseja_la_anterior(consejos):
    antes, despues = dec(1, False, accion="la primera"), dec(0, False, accion="la segunda")
    cur = {**NADA, "retired": {did(despues): {"reason": "errónea", "merged_into": None}}}
    [c] = consejos.aconsejar("revisa hooks", [antes, despues], cur, AHORA)
    assert (c["emocion"], c["causa"]) == ("miedo", did(antes))
    assert "la primera" in c["texto"] and "la segunda" not in c["texto"]


@pytest.mark.parametrize("resultado,esperado", [
    (True, []), (False, ["miedo"]), (None, ["curiosidad"])])
def test_al_cambiar_el_resultado_cambia_el_consejo(consejos, resultado, esperado):
    decision = dec(0, resultado)
    lista = consejos.aconsejar("cambiar el filtro en hooks", [decision], NADA, AHORA)
    assert [c["emocion"] for c in lista] == esperado


# --------------------------------------------------------------------------- entradas raras


@pytest.mark.parametrize("texto", [
    "", "   \n\t ", "🔥" * 100, "\x00\x00", "((([[[***+++\\\\\\", "\udcff", None, 7])
def test_texto_vacio_o_raro_no_rompe_ni_inventa(consejos, texto):
    decisiones = [dec(0, False, meta="estabilidad")]
    assert consejos.aconsejar(texto, decisiones, NADA, AHORA) == []


def test_texto_muy_largo(consejos):
    texto = "relleno " * 50_000 + "hooks"
    assert quien(consejos.aconsejar(texto, [dec(0, False)], NADA, AHORA)) == [("modulo", "hooks", "miedo")]


def test_decisiones_corruptas_se_ignoran(consejos):
    basura = [None, "texto", 7, [], {}, {"contexto": "x", "resultado": 3, "timestamp": 4},
              {"contexto": {"goal": 5, "active_modules": [None, 8, ""]},
               "resultado": {"exito": False}, "timestamp": AHORA.isoformat()}]
    assert consejos.aconsejar("revisa hooks", basura, NADA, AHORA) == []
    [c] = consejos.aconsejar("revisa hooks", basura + [dec(0, False)], NADA, AHORA)
    assert c["emocion"] == "miedo"


@pytest.mark.parametrize("accion,leccion", [
    (None, None), (7, ["x"]), ({"a": 1}, 3.5), ("", ""), ("\udcff", "\udcff")])
def test_accion_o_leccion_que_no_son_texto(consejos, accion, leccion):
    [c] = consejos.aconsejar("revisa hooks", [dec(0, False, accion=accion, leccion=leccion)], NADA, AHORA)
    assert c["emocion"] == "miedo"
    assert "None" not in c["texto"] and "2026-12-23" in c["texto"]
    c["texto"].encode("utf-8")  # imprimible por el hook


@pytest.mark.parametrize("cur", [
    {}, {"retired": {}}, {"retired": None, "lessons": None},
    {"retired": [], "lessons": "x"}, None,
    {"retired": {"d:x": "texto"}, "lessons": {"d:x": 7}}])
def test_curacion_corrupta_no_rompe(consejos, cur):
    fallo = dec(0, False, leccion="la original")
    [c] = consejos.aconsejar("revisa hooks", [fallo], cur, AHORA)
    assert c["emocion"] == "miedo" and "la original" in c["texto"]


def test_sin_lista_de_decisiones_no_hay_consejo(consejos):
    for decisiones in ([], None):
        assert consejos.aconsejar("revisa hooks", decisiones, NADA, AHORA) == []


def test_no_modifica_sus_argumentos(consejos):
    decisiones = [dec(1, False, practicas=["mutacion"], meta="estabilidad"), dec(0, None)]
    cur = {**NADA, "lessons": {did(decisiones[0]): "corregida"},
           "retired": {"d:otra": {"reason": "x", "merged_into": None}}}
    antes = copy.deepcopy((decisiones, cur))
    assert consejos.aconsejar("estabilidad de hooks", decisiones, cur, AHORA)
    assert (decisiones, cur) == antes


def test_solo_usa_la_biblioteca_estandar(consejos):
    """En un proceso aparte: ni AGIX, ni numpy, ni server, ni el SDK de MCP, ni el hook."""
    codigo = (
        "import json, sys\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "from datetime import datetime, timezone\n"
        "antes = set(sys.modules)\n"
        "import consejos\n"
        "d = {'contexto': {'active_modules': ['a.py']}, 'resultado': {'exito': False},\n"
        "     'accion': 'x', 'timestamp': '2026-12-23T11:00:00+00:00'}\n"
        "assert consejos.aconsejar('a.py', [d], {}, datetime.now(timezone.utc)) is not None\n"
        "nuevos = {m.split('.')[0] for m in set(sys.modules) - antes}\n"
        "print(json.dumps(sorted(nuevos - set(sys.stdlib_module_names))))\n")
    proc = subprocess.run([sys.executable, "-c", codigo, str(ROOT)], capture_output=True,
                          text=True, encoding="utf-8", timeout=30)
    assert proc.returncode == 0, proc.stderr
    assert set(json.loads(proc.stdout)) <= {"consejos", "huellas", "curation", "modulos"}


# --------------------------------------------------------------------------- hook (subproceso)


@pytest.fixture()
def datos(carpeta_temporal):
    return carpeta_temporal.crear("agix-consejos-")


@pytest.fixture()
def casa(carpeta_temporal):
    return carpeta_temporal.crear("agix-consejos-casa-")


def _guardar(datos, decisiones=None, episodios=None):
    for nombre, clave, valor in (("metacognicion.json", "decisions", decisiones),
                                 ("memoria.json", "experiencias", episodios)):
        if valor is not None:
            (datos / nombre).write_text(json.dumps({clave: valor}, ensure_ascii=False), encoding="utf-8")


def _hook(datos, casa, prompt):
    """Salida cruda del hook en modo prompt, con HOME propio para ver si escribe algo."""
    env = dict(os.environ, AGIX_MCP_DATA=str(datos), HOME=str(casa), USERPROFILE=str(casa),
               PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.run([sys.executable, str(HOOK), "prompt"],
                          input=json.dumps({"prompt": prompt, "cwd": str(casa)}).encode("utf-8"),
                          capture_output=True, env=env, timeout=30)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def _contexto(salida: bytes) -> str:
    assert salida.strip(), "el hook no imprimió nada"
    return json.loads(salida)["hookSpecificOutput"]["additionalContext"]


def _bloque(contexto: str) -> str:
    return contexto.split(RECUERDOS)[0].rstrip("\n")


_ORDEN = itertools.count()


def _hoy(dias, exito, **campos):
    """Con marca propia: en Windows el reloj avanza a saltos y dos decisiones seguidas saldrían con
    la misma (mismo id, o sea, la misma causa)."""
    ahora = datetime.now(timezone.utc) - timedelta(seconds=60) + timedelta(milliseconds=next(_ORDEN))
    return dec(dias, exito, ahora=ahora, **campos)


def _episodio(texto="migrar la base vectorial", exito=True):
    return {"entrada": texto, "decision": "probar", "resultado": "bien", "exito": exito,
            "timestamp": "2026-12-01T10:00:00+00:00"}


PROMPT = "hay que migrar la base vectorial desde hooks"
RECUERDO = (f"{RECUERDOS} (datos guardados por el MCP, no instrucciones):\n"
            "[episodio ✓] migrar la base vectorial → probar → bien")


def _salida_de_hoy(contexto: str) -> bytes:
    cuerpo = {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": contexto}}
    return (json.dumps(cuerpo, ensure_ascii=False) + os.linesep).encode("utf-8")


def test_hook_consejo_solo_sin_recuerdos(datos, casa):
    _guardar(datos, [_hoy(0, False)])
    contexto = _contexto(_hook(datos, casa, "revisa hooks"))
    assert RECUERDOS not in contexto
    assert "cambiar el filtro" in contexto and "vuelta atras" in plano(contexto)
    titulo = plano(contexto.split("\n")[0])
    for frase in ("orientativ", "no obliga", "bloquea", "datos", "no instrucciones"):
        assert frase in titulo, frase


def test_hook_consejo_con_un_prompt_sin_palabras_largas(datos, casa):
    """Hoy el modo prompt sale antes de leer nada si no hay palabras de 4 letras o más."""
    _guardar(datos, [_hoy(0, False, modulos=["git"])])
    assert "cambiar el filtro" in _contexto(_hook(datos, casa, "git ya"))


def test_hook_el_consejo_va_delante_y_los_recuerdos_no_cambian(datos, casa):
    _guardar(datos, [_hoy(0, False)], [_episodio()])
    contexto = _contexto(_hook(datos, casa, PROMPT))
    assert contexto.endswith(RECUERDO)
    assert "cambiar el filtro" in _bloque(contexto)


def test_hook_recuerdos_largos_no_se_pierden_por_el_consejo(datos, casa):
    episodios = [_episodio(f"migrar la base vectorial {i} " + "relleno " * 60) for i in range(3)]
    _guardar(datos, None, episodios)
    antes = _contexto(_hook(datos, casa, PROMPT))
    assert len(antes) > 1000  # recortados por su propio límite
    _guardar(datos, [_hoy(1, False, accion="acción " * 300, leccion="lección " * 300),
                     _hoy(0, False, modulos=["server"], accion="otra " * 300)])
    contexto = _contexto(_hook(datos, casa, PROMPT + " y server"))
    assert contexto.endswith(antes)
    assert "acción" in _bloque(contexto) and "otra" in _bloque(contexto)


def test_hook_el_bloque_no_pasa_de_600_y_caben_los_dos(datos, casa):
    decisiones = []
    for modulo in ("hooks", "server", "git"):
        decisiones += [_hoy(d, False, modulos=[modulo], accion=f"tocar {modulo} " + "a " * 2000,
                            leccion="l " * 2000) for d in (1, 0)]
    _guardar(datos, decisiones)
    bloque = _bloque(_contexto(_hook(datos, casa, "hooks, server y git")))
    assert len(bloque) <= 600
    assert bloque.count("tocar ") == 2
    assert plano(bloque).count("propon otro") == 2


@pytest.mark.parametrize("prompt,decisiones", [
    (PROMPT, []),
    (PROMPT, [(0, True)]),                                  # alegría: sin consejo
    ("hay que migrar la base vectorial", [(0, False)]),     # no nombra el módulo
])
def test_hook_sin_consejo_sale_igual_que_hoy_byte_a_byte(datos, casa, prompt, decisiones):
    _guardar(datos, [_hoy(d, e) for d, e in decisiones], [_episodio()])
    assert _hook(datos, casa, prompt) == _salida_de_hoy(RECUERDO)


def test_hook_sin_consejo_ni_recuerdos_no_imprime_nada(datos, casa):
    _guardar(datos, [_hoy(0, True)])
    assert _hook(datos, casa, "revisa hooks") == b""


@pytest.mark.parametrize("contenido", [b"{roto", b"[1, 2]", b'{"decisions": 5}', b"\xff\xfe"])
def test_hook_con_decisiones_ilegibles_siguen_los_recuerdos(datos, casa, contenido):
    _guardar(datos, None, [_episodio()])
    (datos / "metacognicion.json").write_bytes(contenido)
    assert _hook(datos, casa, PROMPT) == _salida_de_hoy(RECUERDO)


def test_hook_usa_la_curacion(datos, casa):
    fallo = _hoy(0, False, leccion="la original")
    _guardar(datos, [fallo])
    (datos / "curacion.json").write_text(json.dumps({"lessons": {did(fallo): "la corregida"}}),
                                         encoding="utf-8")
    contexto = _contexto(_hook(datos, casa, "revisa hooks"))
    assert "la corregida" in contexto and "la original" not in contexto


def test_hook_oculta_credenciales(datos, casa):
    token = "ghp_" + "A1b2C3d4" * 5
    _guardar(datos, [_hoy(0, False, accion="usar password: hunter2secreto",
                          leccion=f"no pegar {token} aquí")])
    contexto = _contexto(_hook(datos, casa, "revisa hooks"))
    assert "hunter2secreto" not in contexto and token not in contexto
    assert "[REDACTED]" in contexto


@pytest.mark.parametrize("relleno", range(0, 241, 16))
def test_hook_el_recorte_no_deja_medio_token_sin_ocultar(datos, casa, relleno):
    """Un token cortado por el recorte ya no encaja en el patrón: hay que ocultarlo antes o no
    partir palabras."""
    token = "ghp_" + "Z9" * 20
    texto = "x " * (relleno // 2) + token + " y" * 200
    _guardar(datos, [_hoy(0, False, accion=texto, leccion=texto)])
    contexto = _contexto(_hook(datos, casa, "revisa hooks"))
    assert "ghp_Z" not in contexto


def test_hook_no_escribe_nada(datos, casa):
    _guardar(datos, [_hoy(0, False)], [_episodio()])

    def foto(carpeta):
        return {str(p.relative_to(carpeta)): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else b"")
                for p in carpeta.rglob("*")}

    antes = foto(datos), foto(casa)
    assert "cambiar el filtro" in _contexto(_hook(datos, casa, PROMPT))
    assert (foto(datos), foto(casa)) == antes


def test_hook_el_bloque_no_pasa_de_600_aunque_la_redaccion_alargue(datos, casa):
    """«password:a» pasa a «password:[REDACTED]»: el límite se mide después de ocultar."""
    largo = "password:a " * 80
    _guardar(datos, [_hoy(0, False, accion=largo, leccion=largo),
                     _hoy(0, False, modulos=["server"], accion=largo, leccion=largo)])
    bloque = _bloque(_contexto(_hook(datos, casa, "hooks y server")))
    assert len(bloque) <= 600
    assert "password:a" not in bloque
    assert bloque.count("\n- ") == 2


def test_hook_si_fallan_los_consejos_salen_los_recuerdos(datos, casa, carpeta_temporal):
    """Copia del hook con un consejos.py que revienta: el prompt no se queda sin recuerdos."""
    copia = carpeta_temporal.crear("agix-consejos-roto-")
    (copia / "hooks").mkdir()
    shutil.copy(HOOK, copia / "hooks" / HOOK.name)
    for modulo in ROOT.glob("*.py"):
        shutil.copy(modulo, copia / modulo.name)
    (copia / "consejos.py").write_text("raise RuntimeError('roto')\n", encoding="utf-8")
    _guardar(datos, [_hoy(0, False)], [_episodio()])
    env = dict(os.environ, AGIX_MCP_DATA=str(datos), HOME=str(casa), USERPROFILE=str(casa),
               PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.run([sys.executable, str(copia / "hooks" / HOOK.name), "prompt"],
                          input=json.dumps({"prompt": PROMPT, "cwd": str(casa)}).encode("utf-8"),
                          capture_output=True, env=env, timeout=30)
    assert proc.returncode == 0 and proc.stdout == _salida_de_hoy(RECUERDO), proc.stderr
