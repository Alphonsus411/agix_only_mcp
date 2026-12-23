"""Emoción de un turno e improntas de una sesión, a partir de las entradas del transcript.

Solo biblioteca estándar y funciones puras (una excepción: resolver las rutas de módulo consulta
el sistema de ficheros). La lectura y la escritura las hace hooks/agix_stop.py.

Cada marca o error se reconoce por su sitio en el registro (campos de la entrada, resultado con
is_error, o un mensaje de usuario que ES la marca): un texto que solo los cita no cuenta. Los campos
(toolDenialKind, permissionDecision, toolDenialUnanswered) mandan; el texto, solo si faltan.
"""
from __future__ import annotations

import os
import re

import modulos

MUTATING = {"Edit", "Write", "NotebookEdit", "Bash", "PowerShell"}
MUTATING_SUFFIXES = ("apply_patch", "create_new_file", "execute_terminal_command", "edit_notebook",
                     "rename_refactoring", "reformat_file")
PROGRAMAS = ("git", "gh", "python", "pytest", "pip", "npm", "rm", "del")
SIN_FALLO_CON_1 = ("grep", "rg", "diff", "test")
MAX_VISTOS = 1000
CAMPOS = ("tipo", "herramienta", "modulo", "programa", "veces", "primera", "ultima")
GRUPO = CAMPOS[:4]

MARCAS = ("[Request interrupted by user]", "[Request interrupted by user for tool use]")
TEXTO_INTERRUPCION = "[Request interrupted by user"
TEXTO_RECHAZO = "The user doesn't want to proceed with this tool use"
TEXTO_PERMISO = "Permission to use "
TEXTOS_BLOQUEO = ("<tool_use_error>", "Tool permission request failed:")

# Subcomando: cuántas palabras lo forman y qué opciones globales se llevan el argumento siguiente.
SUBCOMANDOS = {
    "git": (1, ("-C", "-c", "--git-dir", "--work-tree", "--namespace")),
    "gh": (2, ("-R", "--repo")),
    "npm": (1, ("--prefix", "-w", "--workspace")),
    "pip": (1, ("--python", "--log", "--cache-dir", "--proxy", "--timeout", "--retries")),
}

# Órdenes que ejecutan otra: opciones que se llevan el argumento siguiente y argumentos fijos propios.
ENVOLTORIOS = {
    "timeout": (("-k", "--kill-after", "-s", "--signal"), 1),  # el fijo es la duración
    "time": (("-f", "--format", "-o", "--output"), 0),
    "env": (("-u", "--unset", "-C", "--chdir"), 0),
    "nohup": ((), 0),
    "sudo": (("-u", "--user", "-g", "--group", "-h", "--host", "-p", "--prompt", "-C", "-D", "-r", "-t", "-T",
              "-U"), 0),
}

# Una palabra puede llevar trozos entre comillas; dentro de ellas, | ; && no separan.
TROZOS = re.compile(r"""(&&|\|\||[;|\n])|((?:"(?:\\.|[^"\\])*"|'[^']*'|[^\s"';|&]|&(?!&)|["'])+)""")
ASIGNACION = re.compile(r"^(\$env:)?[A-Za-z_]\w*=")
RESUMEN = re.compile(r"^=*[ \t]*((?:\d+ [a-z]+(?:, )?)+) in \d+(?:\.\d+)?s", re.M)
CI_LOCAL = re.compile(r"^[-*# \t]*Resultado:.*?\b(FALLO|VERDE)\b", re.M)


# --------------------------------------------------------------------------- entradas


def bloques(entrada: dict) -> list[dict]:
    mensaje = entrada.get("message")
    contenido = mensaje.get("content") if isinstance(mensaje, dict) else None
    if isinstance(contenido, str):
        return [{"type": "text", "text": contenido}]
    return [b for b in contenido if isinstance(b, dict)] if isinstance(contenido, list) else []


def conversacion(entradas: list) -> list[dict]:
    """Solo los mensajes: fuera las copias (api-request-blob) y los avisos del sistema."""
    return [e for e in entradas if isinstance(e, dict) and e.get("type") in ("user", "assistant")]


def es_mensaje_real(entrada: dict) -> bool:
    """Mensaje del usuario (no un resultado de herramienta)."""
    if entrada.get("type") != "user" or entrada.get("isMeta"):
        return False
    contenido = bloques(entrada)
    return bool(contenido) and not any(b.get("type") == "tool_result" for b in contenido)


def _es_marca(entrada: dict) -> bool:
    contenido = bloques(entrada)
    return (entrada.get("type") == "user" and len(contenido) == 1
            and contenido[0].get("type") == "text" and contenido[0].get("text") in MARCAS)


def turnos(entradas: list) -> list[list[dict]]:
    salida: list[list[dict]] = [[]]
    for entrada in conversacion(entradas):
        if es_mensaje_real(entrada):
            salida.append([])
        salida[-1].append(entrada)
    return salida


def _texto(contenido) -> str:
    if isinstance(contenido, str):
        return contenido
    if not isinstance(contenido, list):
        return ""
    return "\n".join(str(b.get("text", "")) for b in contenido if isinstance(b, dict))


# --------------------------------------------------------------------------- órdenes de shell


def modifica(nombre: str) -> bool:
    return nombre in MUTATING or nombre.endswith(MUTATING_SUFFIXES)


def _es_shell(nombre: str) -> bool:
    return nombre in ("Bash", "PowerShell") or nombre.endswith("execute_terminal_command")


def _nombre(token: str) -> str:
    return re.split(r"[\\/]", token.strip("\"'"))[-1].lower().removesuffix(".exe")


def _sin_cierre(token: str) -> str:
    """Sin los paréntesis o llaves que cierran una subshell: «pytest)» es «pytest»; «$(date)», no."""
    for abre, cierra in ("()", "{}"):
        while token.endswith(cierra) and token.count(cierra) > token.count(abre):
            token = token[:-1]
    return token


def _sin_envoltorios(tokens: list[str]) -> list[str]:
    """El tramo desde la orden que de verdad se ejecuta; vacío si no hay ninguna."""
    tokens = [t for t in map(_sin_cierre, tokens) if t]
    while tokens:
        tokens[0] = tokens[0].lstrip("({")
        if tokens[0] in ("", "&") or ASIGNACION.match(tokens[0]):
            tokens.pop(0)
            continue
        if _nombre(tokens[0]) not in ENVOLTORIOS:
            break
        con_valor, fijos = ENVOLTORIOS[_nombre(tokens.pop(0))]
        while tokens and tokens[0].startswith("-"):
            if tokens.pop(0) in con_valor:
                del tokens[:1]
        del tokens[:fijos]
    return tokens


def _programa(tokens: list[str]) -> tuple[str, list[str]]:
    """(programa, argumentos) de un tramo sin tuberías ni separadores."""
    tokens = _sin_envoltorios(tokens)
    if not tokens or tokens[0].startswith(("#", "$")):
        return "", []
    nombre = _nombre(tokens[0])
    args = [t.strip("\"'") for t in tokens[1:]]
    if nombre == "py" or re.fullmatch(r"pythonw?[\d.]*", nombre):
        if args[:2] == ["-m", "pytest"]:
            return "pytest", args[2:]
        return "python", args
    if re.fullmatch(r"pip[\d.]*", nombre):
        return "pip", args
    return nombre, args


def _tramos(orden: str) -> list[tuple[str, list[str]]]:
    tramos: list[list[str]] = [[]]
    for separador, palabra in TROZOS.findall(orden):
        if separador:
            tramos.append([])
        else:
            tramos[-1].append(palabra)
    return [p for p in map(_programa, tramos) if p[0]]


def _principal(orden: str) -> tuple[str, list[str]]:
    """El primer programa que no solo prepara el entorno."""
    for programa, args in _tramos(orden):
        if programa not in ("cd", "export", "set"):
            return programa, args
    return "", []


def _clave(orden: str) -> tuple:
    """Qué intentaba la orden. Solo vive en memoria, para saber si un acierto resuelve un fallo."""
    programa, args = _principal(orden)
    resto = iter(args)
    if programa == "python":
        for arg in resto:
            if arg == "-m":
                return programa, "-m", next(resto, "")
            if arg in ("-c", "-"):
                return programa, arg
            if arg in ("-X", "-W"):
                next(resto, None)
            elif not arg.startswith("-"):
                return programa, os.path.normpath(arg).replace("\\", "/")
        return (programa,)
    if programa in SUBCOMANDOS:
        cuantas, con_valor = SUBCOMANDOS[programa]
        palabras: list[str] = []
        for arg in resto:
            if arg in con_valor:
                next(resto, None)
            elif not arg.startswith("-"):
                palabras.append(arg)
                if len(palabras) == cuantas:
                    break
        return (programa, *palabras)
    return (programa,)


def _pruebas(orden: str) -> str | None:
    """"pytest" o "python" (ci_local.py) si la orden ejecuta las pruebas; None si no."""
    for programa, args in _tramos(orden):
        if programa == "pytest":
            return "pytest"
        script = next((a for a in args if not a.startswith("-")), "") if programa == "python" else programa
        if re.split(r"[\\/]", script)[-1] == "ci_local.py":
            return "python"
    return None


def _veredicto(salida: str) -> str | None:
    """"rojo", "verde" o None si la salida no trae resumen (recortada, por ejemplo)."""
    informe = CI_LOCAL.findall(salida)
    if informe:
        return "rojo" if "FALLO" in informe else "verde"
    resumenes = RESUMEN.findall(salida)
    if any(re.search(r"\d+ (failed|errors?)\b", r) for r in resumenes):
        return "rojo"
    return "verde" if any("passed" in r for r in resumenes) else None


# --------------------------------------------------------------------------- llamadas


def _denegacion(entrada: dict, salida: str) -> str | None:
    """"rechazo", "permiso", "interrupcion" o "bloqueo" para un resultado con error; None: otro."""
    if entrada.get("toolDenialUnanswered"):
        return "bloqueo"
    tipo = entrada.get("toolDenialKind")
    decision = entrada.get("permissionDecision")
    decision = decision if isinstance(decision, dict) else {}
    if tipo == "user-rejected" or decision.get("source") == "user_reject":
        return "rechazo"
    if tipo == "permission-rule" or decision.get("decision") == "reject":
        return "permiso"
    if salida.startswith(TEXTOS_BLOQUEO):
        return "bloqueo"
    if salida.startswith(TEXTO_INTERRUPCION):
        return "interrupcion"
    if salida.startswith(TEXTO_RECHAZO):
        return "rechazo"
    if salida.startswith(TEXTO_PERMISO) and "has been denied" in salida:
        return "permiso"
    return None


def _llamadas(mensajes: list[dict]) -> list[dict]:
    """Cada herramienta con su resultado, en el orden en que llegaron los resultados."""
    usos: dict = {}
    salida = []
    for entrada in mensajes:
        for bloque in bloques(entrada):
            if bloque.get("type") == "tool_use":
                usos[str(bloque.get("id"))] = bloque
                continue
            ident = str(bloque.get("tool_use_id"))
            if bloque.get("type") != "tool_result" or ident not in usos:
                continue
            nombre = str(usos[ident].get("name", ""))
            datos = usos[ident].get("input")
            datos = datos if isinstance(datos, dict) else {}
            texto = _texto(bloque.get("content"))
            error = bool(bloque.get("is_error"))
            orden = str(datos.get("command", "")) if _es_shell(nombre) else ""
            pruebas = _pruebas(orden) if orden else None
            salida.append({
                "id": ident, "nombre": nombre, "datos": datos, "texto": texto, "error": error,
                "orden": orden, "pruebas": pruebas,
                "veredicto": _veredicto(texto) if pruebas else None,
                "denegacion": _denegacion(entrada, texto) if error else None,
                "fecha": entrada.get("timestamp"),
            })
    return salida


def _rojo(llamadas: list[dict]) -> dict | None:
    """La última ejecución reconocible de las pruebas, si acabó en rojo."""
    vistas = [c for c in llamadas if c["veredicto"]]
    return vistas[-1] if vistas and vistas[-1]["veredicto"] == "rojo" else None


def _ruta(datos: dict) -> str | None:
    for clave in ("file_path", "notebook_path", "path", "pathInProject"):
        if isinstance(datos.get(clave), str) and datos[clave]:
            return datos[clave]
    return None


def _objetivo(llamada: dict) -> tuple:
    """Sobre qué actuó: un fallo solo lo resuelve un acierto con el mismo objetivo."""
    if llamada["orden"]:
        return llamada["nombre"], _clave(llamada["orden"])
    ruta = _ruta(llamada["datos"])
    if ruta is None:  # sin saber sobre qué era, nada lo resuelve
        return llamada["nombre"], None, llamada["id"]
    return llamada["nombre"], os.path.normcase(os.path.normpath(ruta))


def _es_fallo(llamada: dict) -> bool:
    if not llamada["error"] or llamada["denegacion"] or llamada["veredicto"] == "rojo":
        return False
    if llamada["orden"] and re.match(r"Exit code 1(?!\d)", llamada["texto"]):
        tramos = _tramos(llamada["orden"])
        if tramos and tramos[-1][0] in SIN_FALLO_CON_1:
            return False
    return True


def _emocion(llamadas: list[dict]) -> str | None:
    if _rojo(llamadas):
        return None
    pendientes: list[tuple] = []
    aciertos = 0
    for llamada in llamadas:
        if not modifica(llamada["nombre"]):
            continue
        if not llamada["error"]:
            aciertos += 1
            resuelto = _objetivo(llamada)
            pendientes = [p for p in pendientes if p != resuelto]
        elif _es_fallo(llamada):
            pendientes.append(_objetivo(llamada))
    return "miedo" if pendientes else "alegría" if aciertos else None


def emocion(entradas: list) -> str | None:
    """"miedo", "alegría" o None para el último turno."""
    return _emocion(_llamadas(turnos(entradas)[-1]))


def ultimo_turno(entradas: list) -> dict:
    """Lo que el hook necesita del último turno: emoción, cuántas herramientas que modifican se
    usaron y el último texto del asistente."""
    turno = turnos(entradas)[-1]
    usadas = 0
    texto = ""
    for entrada in turno:
        for bloque in bloques(entrada):
            if bloque.get("type") == "tool_use" and modifica(str(bloque.get("name", ""))):
                usadas += 1
            elif bloque.get("type") == "text" and entrada.get("type") == "assistant":
                texto = str(bloque.get("text", "")).strip() or texto
    return {"mutating": usadas, "emotion": _emocion(_llamadas(turno)), "text": texto}


# --------------------------------------------------------------------------- improntas


def _modulo(datos: dict, raiz) -> str | None:
    """Primer nivel de la ruta dentro del proyecto; None si no hay archivo o está fuera."""
    ruta = _ruta(datos)
    if ruta is None or ruta.startswith("~"):
        return None
    try:
        base = os.path.realpath(str(raiz))
        entera = os.path.realpath(os.path.join(base, ruta.replace("\\", "/")))
        if not os.path.normcase(entera).startswith(os.path.normcase(base).rstrip(os.sep) + os.sep):
            return None
        return modulos.nombre_canonico(os.path.relpath(entera, base))
    except (OSError, ValueError):
        return None


def _programa_de_lista(llamada: dict) -> str | None:
    if not _es_shell(llamada["nombre"]):
        return None
    programa = _principal(llamada["orden"])[0]
    return programa if programa in PROGRAMAS else "otro"


def _suceso(llamada: dict, tipo: str, raiz) -> dict:
    return {"id": llamada["id"], "tipo": tipo, "herramienta": llamada["nombre"],
            "modulo": _modulo(llamada["datos"], raiz), "programa": _programa_de_lista(llamada),
            "fecha": llamada["fecha"]}


def improntas(entradas: list, raiz) -> list[dict]:
    """Rechazos, permisos denegados, interrupciones y turnos en rojo de toda la sesión."""
    mensajes = conversacion(entradas)
    llamadas = {c["id"]: c for c in _llamadas(mensajes)}
    sucesos = []
    cubre_la_marca = False  # el resultado anterior ya contó este corte
    for entrada in mensajes:
        if _es_marca(entrada):
            if not cubre_la_marca:
                sucesos.append({"id": entrada.get("uuid"), "tipo": "interrupcion", "herramienta": None,
                                "modulo": None, "programa": None, "fecha": entrada.get("timestamp")})
            cubre_la_marca = False
            continue
        if entrada.get("isMeta"):
            continue
        resultados = [llamadas.get(str(b.get("tool_use_id"))) for b in bloques(entrada)
                      if b.get("type") == "tool_result"]
        for llamada in resultados:
            if llamada and llamada["denegacion"] in ("rechazo", "permiso", "interrupcion"):
                sucesos.append(_suceso(llamada, llamada["denegacion"], raiz))
        cubre_la_marca = any(c and c["denegacion"] in ("rechazo", "interrupcion") for c in resultados)
    for turno in turnos(entradas):
        llamada = _rojo(_llamadas(turno))
        if llamada:
            sucesos.append({**_suceso(llamada, "rojo", raiz), "modulo": None,
                            "programa": llamada["pruebas"]})
    return sucesos


def _grupo_valido(grupo) -> bool:
    return (isinstance(grupo, dict) and set(grupo) == set(CAMPOS)
            and isinstance(grupo["veces"], int) and isinstance(grupo["tipo"], str)
            and all(grupo[c] is None or isinstance(grupo[c], str)
                    for c in ("herramienta", "modulo", "programa", "primera", "ultima")))


def valido(estado) -> bool:
    """Si el contenido de improntas.json tiene la forma que este módulo escribe."""
    return (isinstance(estado, dict) and set(estado) == {"improntas", "vistos"}
            and isinstance(estado["improntas"], list) and all(map(_grupo_valido, estado["improntas"]))
            and isinstance(estado["vistos"], list) and all(isinstance(v, str) for v in estado["vistos"]))


def acumular(estado, sucesos: list[dict]) -> dict:
    """improntas.json tras sumar los sucesos cuyo id no está visto. No modifica sus argumentos."""
    estado = estado if isinstance(estado, dict) else {}
    anteriores = estado.get("improntas")
    grupos = {tuple(g[c] for c in GRUPO): dict(g)
              for g in (anteriores if isinstance(anteriores, list) else []) if _grupo_valido(g)}
    previos = estado.get("vistos")
    vistos = [v for v in previos if isinstance(v, str)] if isinstance(previos, list) else []
    conocidos = set(vistos)
    for suceso in sucesos:
        ident = suceso["id"]
        if not isinstance(ident, str) or ident in conocidos:
            continue
        conocidos.add(ident)
        vistos.append(ident)
        clave = tuple(suceso[c] for c in GRUPO)
        grupo = grupos.setdefault(clave, dict(zip(CAMPOS, (*clave, 0, None, None))))
        grupo["veces"] += 1
        fechas = [f for f in (grupo["primera"], grupo["ultima"], suceso["fecha"]) if isinstance(f, str)]
        if fechas:
            grupo["primera"], grupo["ultima"] = min(fechas), max(fechas)
    return {"improntas": list(grupos.values()), "vistos": vistos[-MAX_VISTOS:]}
