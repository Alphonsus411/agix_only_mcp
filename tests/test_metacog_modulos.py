"""Módulos de la metacognición: nombres normalizados, sin repetidos y sin la puntuación de
auto-organización (AGIX la calcula por dentro, pero no mide nada y deja de exponerse).

Caso real: metacognicion.json tenía 79 entradas de módulos con 22 distintas (server / server.py,
storage / storage.py, tests/test_ci_local.py...). El disco no se reescribe: las entradas antiguas
se normalizan solo en la vista."""
import json

import pytest

PUNTUACION = ("self_organization", "self_organization_score", "module_complexity",
              "interdependency", "temporal_coherence")


@pytest.mark.parametrize("crudo, esperado", [
    ("server.py", "server"),
    ("tests/test_ci_local.py", "tests"),
    ("hooks\\agix_stop.py", "hooks"),
    (" server ", "server"),
    ("storage", "storage"),
    ("README.md", "README.md"),
    ("agix-mcp", "agix-mcp"),
    ("git", "git"),
])
def test_module_name_normaliza(server, crudo, esperado):
    assert server._module_name(crudo) == esperado


@pytest.mark.parametrize("crudo", ["", "   ", ".py", "/", None, 3, ["server"]])
def test_module_name_rechaza_vacios_y_no_texto(server, crudo):
    with pytest.raises(ValueError):
        server._module_name(crudo)


def test_registro_normaliza_y_quita_repetidos(server):
    server.agix_decision_record("a", True, modules=["server.py", "server", "tests/test_x.py"])
    assert server.agix_metacognition_state()["modules"] == ["server", "tests"]
    # lo que recibe y guarda AGIX ya va normalizado
    assert server._metacog.self_organization.active_modules == ["server", "tests"]
    guardado = json.loads(server.METACOG_FILE.read_text(encoding="utf-8"))
    assert guardado["active_modules"] == ["server", "tests"]
    evento = guardado["decisions"][-1]
    assert evento["contexto"]["active_modules"] == ["server", "tests"]


def test_modulos_de_varias_decisiones_sin_repetidos_y_ordenados(server):
    server.agix_decision_record("a", True, modules=["storage.py", "server.py"])
    server.agix_decision_record("b", True, modules=["server", "tests/test_x.py", "storage"])
    assert server.agix_metacognition_state()["modules"] == ["server", "storage", "tests"]


def test_dependencias_se_normalizan_sin_repetidos(server):
    server.agix_decision_record("a", True, dependencies={"installer.py": ["hooks/x.py", "hooks"]})
    assert server.agix_metacognition_state()["dependencies"] == {"installer": ["hooks"]}
    # lo que recibe y guarda AGIX ya va normalizado (claves y valores)
    assert server._metacog.self_organization.dependencies == {"installer": ["hooks"]}
    guardado = json.loads(server.METACOG_FILE.read_text(encoding="utf-8"))
    assert guardado["dependencies"] == {"installer": ["hooks"]}


def test_dependencias_de_varias_decisiones_se_unen_ordenadas(server):
    server.agix_decision_record("a", True, dependencies={"server.py": ["storage.py", "hooks/a.py"]})
    server.agix_decision_record("b", True, dependencies={"server": ["storage", "tests/t.py"],
                                                          "hooks\\x.py": ["storage"]})
    assert server.agix_metacognition_state()["dependencies"] == {
        "hooks": ["storage"], "server": ["hooks", "storage", "tests"]}


@pytest.mark.parametrize("modulos", [[""], ["  "], ["server", ""], [".py"]])
def test_modulos_vacios_son_un_error_y_no_registran(server, modulos):
    with pytest.raises(ValueError):
        server.agix_decision_record("a", True, modules=modulos)
    assert server.agix_metacognition_state()["total_decisions"] == 0
    assert not server.METACOG_FILE.exists()


@pytest.mark.parametrize("dependencias", [{"": ["hooks"]}, {"installer": [""]}, {"installer": ["  "]},
                                          {"  ": ["hooks"]}])
def test_dependencias_vacias_son_un_error_y_no_registran(server, dependencias):
    with pytest.raises(ValueError):
        server.agix_decision_record("a", True, dependencies=dependencias)
    assert server.agix_metacognition_state()["total_decisions"] == 0
    assert not server.METACOG_FILE.exists()


def _datos_antiguos(server):
    """metacognicion.json como lo dejaba el servidor anterior: repetidos, .py y rutas."""
    datos = {
        "decisions": [],
        "active_modules": ["server", "server.py", "storage.py", "storage", "tests/test_ci_local.py",
                           "tests/test_x.py", "hooks\\agix_stop.py", "server", "README.md", "", "  "],
        "dependencies": {"installer.py": ["hooks/x.py", "hooks", "hooks"], "installer": ["storage.py"]},
        "activation_times": [1.0, 2.0, 3.0],
        "last_review": None,
    }
    # con sangría: el servidor guarda compacto, así que cualquier reescritura cambiaría los bytes
    server.METACOG_FILE.write_bytes(json.dumps(datos, ensure_ascii=False, indent=2).encode("utf-8"))
    return server.METACOG_FILE.read_bytes()


def test_datos_antiguos_se_ven_normalizados_y_el_disco_no_cambia(server, restart):
    antes = _datos_antiguos(server)
    s2 = restart(server)
    assert s2.METACOG_FILE.read_bytes() == antes  # cargar tampoco reescribe
    estado = s2.agix_metacognition_state()
    assert estado["modules"] == ["README.md", "hooks", "server", "storage", "tests"]
    assert estado["dependencies"] == {"installer": ["hooks", "storage"]}
    assert s2.METACOG_FILE.read_bytes() == antes
    assert s2.agix_qualia_state()["introspection"]["modules"] == estado["modules"]
    assert s2.METACOG_FILE.read_bytes() == antes  # las lecturas no escriben


def test_una_decision_nueva_no_reescribe_las_entradas_antiguas(server, restart):
    _datos_antiguos(server)
    s2 = restart(server)
    s2.agix_decision_record("nueva", True, modules=["tests/test_y.py"])
    guardado = json.loads(s2.METACOG_FILE.read_text(encoding="utf-8"))
    assert guardado["active_modules"][:11] == [
        "server", "server.py", "storage.py", "storage", "tests/test_ci_local.py",
        "tests/test_x.py", "hooks\\agix_stop.py", "server", "README.md", "", "  "]
    assert guardado["active_modules"][11:] == ["tests"]
    assert s2.agix_metacognition_state()["modules"] == ["README.md", "hooks", "server", "storage", "tests"]


def test_ninguna_salida_lleva_la_puntuacion_ni_sus_componentes(server):
    r = server.agix_decision_record("a", True, modules=["qualia", "memory"],
                                    dependencies={"qualia": ["memory"]})
    estado = server.agix_metacognition_state()
    qualia = server.agix_qualia_state()
    retrato = server.agix_identity_portrait()
    for nombre, salida in (("decision_record", r), ("metacognition_state", estado),
                           ("qualia_state", qualia), ("identity_portrait", retrato)):
        volcado = json.dumps(salida, ensure_ascii=False)
        for clave in PUNTUACION:
            assert clave not in volcado, f"{clave} sigue en {nombre}"
    assert qualia["introspection"]["modules"] == estado["modules"] == ["memory", "qualia"]
    assert estado["dependencies"] == {"qualia": ["memory"]}
    assert set(r) == {"recorded", "coherence", "total_decisions"}
