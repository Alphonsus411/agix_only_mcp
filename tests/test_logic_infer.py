"""agix_logic_infer: la negación por fallo se evalúa por estratos (el predicado negado se completa
antes de usarlo), los ciclos a través de una negación se rechazan y fixed_point es exacto.
Los errores de entrada llegan como ToolInputError (un ValueError) porque el registro de
herramientas convierte InputError, como en el resto de la suite."""
import pytest


def facts_of(out, pred):
    return sorted(d["fact"] for d in out["derived"] if d["fact"].startswith(pred + "("))


DEPS = ["depende(server, storage)", "depende(storage, sqlite)", "depende(hooks, storage)",
        "depende(ci_local, tests)", "cambiado(sqlite)",
        *[f"modulo({m})" for m in ("server", "storage", "sqlite", "hooks", "ci_local", "tests")]]
DEP_RULES = ["depende(X,Y), cambiado(Y) -> afectado(X)",
             "modulo(X), no afectado(X), no cambiado(X) -> seguro(X)"]


# --------------------------------------------------------------- el fallo

def test_negacion_espera_a_que_el_predicado_negado_este_completo(server):
    out = server.agix_logic_infer(DEPS, rules=DEP_RULES, transitive=["depende"])
    assert facts_of(out, "afectado") == ["afectado(hooks)", "afectado(server)", "afectado(storage)"]
    assert facts_of(out, "seguro") == ["seguro(ci_local)", "seguro(tests)"]
    assert out["fixed_point"] is True


def test_ningun_hecho_es_a_la_vez_afectado_y_seguro(server):
    out = server.agix_logic_infer(DEPS, rules=DEP_RULES, transitive=["depende"])
    afectados = {f[len("afectado("):-1] for f in facts_of(out, "afectado")}
    seguros = {f[len("seguro("):-1] for f in facts_of(out, "seguro")}
    assert not afectados & seguros


def test_negacion_encadenada_en_tres_niveles(server):
    # c depende de no b, b de no a: tres estratos
    out = server.agix_logic_infer(["x(1)", "x(2)", "base(1)"],
                rules=["x(X), base(X) -> a(X)", "x(X), no a(X) -> b(X)", "x(X), no b(X) -> c(X)"])
    assert facts_of(out, "a") == ["a(1)"]
    assert facts_of(out, "b") == ["b(2)"]
    assert facts_of(out, "c") == ["c(1)"]


def test_el_orden_de_las_reglas_no_cambia_el_resultado(server):
    a = server.agix_logic_infer(DEPS, rules=DEP_RULES, transitive=["depende"])
    b = server.agix_logic_infer(DEPS, rules=list(reversed(DEP_RULES)), transitive=["depende"])
    assert {d["fact"] for d in a["derived"]} == {d["fact"] for d in b["derived"]}


def test_consulta_negada_tras_la_negacion(server):
    out = server.agix_logic_infer(DEPS, rules=DEP_RULES, transitive=["depende"],
                                  query="no seguro(storage)")
    assert out["holds"] is True


def test_regla_con_dos_conclusiones_en_estratos_distintos(server):
    # h2 sube de estrato por otra regla con negación; h1 no. Las dos conclusiones deben compartir
    # estrato: si la regla fuera con h2 (la primera), "no h1(X)" se evaluaría con h1 incompleto.
    out = server.agix_logic_infer(["n(1)", "base(1)"],
                rules=["n(X), base(X) -> z(X)", "n(X), no z(X) -> h2(X)",
                       "n(X) -> h2(X), h1(X)", "n(X), no h1(X) -> libre(X)"])
    assert facts_of(out, "h1") == ["h1(1)"]
    assert facts_of(out, "libre") == []


# --------------------------------------------------------------- ciclos y límites

def test_ciclo_a_traves_de_una_negacion_se_rechaza(server):
    with pytest.raises(ValueError, match="ciclo"):
        server.agix_logic_infer(["n(1)"], rules=["n(X), no q(X) -> p(X)", "p(X) -> q(X)"])


def test_negacion_de_si_mismo_se_rechaza(server):
    with pytest.raises(ValueError, match="ciclo"):
        server.agix_logic_infer(["n(1)"], rules=["n(X), no p(X) -> p(X)"])


def test_recursion_positiva_sigue_permitida(server):
    out = server.agix_logic_infer(["e(a,b)", "e(b,c)", "e(c,d)"],
                                  rules=["e(X,Y) -> r(X,Y)", "r(X,Y), e(Y,Z) -> r(X,Z)"])
    assert "r(a, d)" in facts_of(out, "r")
    assert out["fixed_point"] is True


def test_limite_de_iteraciones_no_evalua_negaciones_sobre_un_estrato_incompleto(server):
    cadena = [f"e({i},{i + 1})" for i in range(10)] + ["n(0)"]
    out = server.agix_logic_infer(cadena, rules=["e(X,Y), e(Y,Z) -> e(X,Z)",
                                                 "n(X), no e(X,9) -> lejos(X)"],
                                  max_iterations=2)
    assert out["fixed_point"] is False
    assert facts_of(out, "lejos") == []  # con e incompleto, "no e(0,9)" no se puede afirmar


def test_punto_fijo_alcanzado_justo_en_el_limite_es_punto_fijo(server):
    # ronda 1 deduce q(a); ronda 2 no deduce nada: es punto fijo aunque coincida con el límite
    out = server.agix_logic_infer(["p(a)"], rules=["p(X) -> q(X)"], max_iterations=2)
    assert out["iterations"] == 2
    assert out["fixed_point"] is True


# --------------------------------------------------------------- lo que no cambia

def test_sin_negacion_el_resultado_es_el_de_siempre(server):
    out = server.agix_logic_infer(["padre(ana,juan)", "padre(juan,maria)"],
                rules=["padre(X,Y), padre(Y,Z) -> abuelo(X,Z)"], query="abuelo(ana, Q)")
    assert out["answers"] == [{"fact": "abuelo(ana, maria)", "binding": {"Q": "maria"}}]
    assert out["iterations"] == 2 and out["fixed_point"] is True


def test_simetrica_y_transitiva(server):
    out = server.agix_logic_infer(["amigo(ana,luis)", "conectado(a,b)", "conectado(b,c)"],
                symmetric=["amigo"], transitive=["conectado"])
    assert "amigo(luis, ana)" in facts_of(out, "amigo")
    assert "conectado(a, c)" in facts_of(out, "conectado")


def test_variable_solo_en_la_negacion_sigue_rechazada(server):
    with pytest.raises(ValueError):
        server.agix_logic_infer(["n(1)"], rules=["n(X), no q(Y) -> p(X)"])


def test_tildes_en_predicados_y_constantes(server):
    out = server.agix_logic_infer(["módulo(acción)", "módulo(señal)", "roto(señal)"],
                rules=["módulo(X), no roto(X) -> útil(X)"])
    assert facts_of(out, "útil") == ["útil(acción)"]
