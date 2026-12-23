"""Consejos: lo que las huellas dicen sobre lo que un mensaje nombra.

aconsejar() es una función pura: no lee ni escribe nada. Parte de huellas.calcular y devuelve como
mucho MAX_CONSEJOS. Orientan: no obligan ni bloquean.

Solo biblioteca estándar y sin nada de Claude Code (lo usa el hook; después, también el servidor).

Reglas:
- Un asunto está nombrado si el texto trae el módulo como palabra o ruta (nunca dentro de otra) o
  todas las palabras significativas de la meta (las de curation.tokens: sin tildes ni mayúsculas).
- La curiosidad pide además tema: MINIMO_TEMA palabras distintas en común con la acción pendiente,
  sin contar las del asunto.
- La alegría no aconseja. Una causa, un consejo (el del módulo antes que el de la meta) y como
  mucho una curiosidad. El orden es el de las huellas: de más a menos intensa."""
from __future__ import annotations

import re
from datetime import datetime

import curation
import huellas

MAX_CONSEJOS = 2
MAX_TEXTO = 250  # caben dos, con su título, en el bloque del hook
MAX_ASUNTO = 30
MINIMO_TEMA = 2

CONDUCTAS = {
    "miedo": "falló la última vez; comprueba primero, avanza en pasos pequeños y ten vuelta atrás.",
    "tristeza": "varios fallos seguidos; no repitas el enfoque, propón otro.",
    "curiosidad": "sigue sin resultado; busca el dato que falta antes de darlo por hecho.",
}


def recortar(texto: str, hueco: int) -> str:
    """En una línea (sin caracteres de control) y sin pasar de `hueco`, sin partir palabras: la que
    por sí sola no cabe se omite. Lo que se quita se marca con «…»."""
    palabras = "".join(c if c.isprintable() else " " for c in texto).split()
    entero = " ".join(palabras)
    if len(entero) <= hueco:
        return entero
    salida = ""
    for palabra in palabras:
        if len(palabra) >= hueco:
            continue
        junto = f"{salida} {palabra}" if salida else palabra
        if len(junto) >= hueco:  # sitio para «…»
            break
        salida = junto
    return f"{salida}…" if salida else ""


def _sanear(cur) -> dict:
    """curacion.json puede venir con otra forma; huellas y curation esperan estas dos."""
    cur = cur if isinstance(cur, dict) else {}
    retiradas, lecciones = cur.get("retired"), cur.get("lessons")
    return {"retired": retiradas if isinstance(retiradas, dict) else {},
            "lessons": {k: v for k, v in lecciones.items() if isinstance(v, str) and v}
            if isinstance(lecciones, dict) else {}}


def _cadena(valor) -> str:
    return valor if isinstance(valor, str) else ""


def _nombrado(huella: dict, texto: str, palabras: set[str]) -> bool:
    if huella["tipo"] == "modulo":
        patron = rf"(?<![\w-]){re.escape(huella['asunto'])}(?![\w-])"
        return re.search(patron, texto, re.IGNORECASE) is not None
    meta = curation.tokens(huella["asunto"])
    return bool(meta) and meta <= palabras


def _con_tema(huella: dict, decision: dict, palabras: set[str]) -> bool:
    """El texto habla de lo que queda pendiente, no solo del asunto."""
    comunes = palabras & curation.tokens(_cadena(decision.get("accion")))
    return len(comunes - curation.tokens(huella["asunto"])) >= MINIMO_TEMA


def _redactar(huella: dict, decision: dict, cur: dict) -> str:
    emocion = huella["emocion"]
    if emocion == "sorpresa":
        practicas = ", ".join(huella["practicas"])
        conducta = (f"repite lo que funcionó: {practicas}." if practicas
                    else "repite lo que funcionó; revisa qué cambió respecto al fallo.")
    else:
        conducta = CONDUCTAS[emocion]
    fecha = datetime.fromisoformat(decision["timestamp"]).date().isoformat()
    accion = recortar(_cadena(decision.get("accion")), MAX_TEXTO) or "decisión sin descripción"
    leccion = recortar(_cadena(curation.lesson(cur, huella["causa"],
                                               decision["resultado"].get("leccion"))), MAX_TEXTO)
    inicio = f"{recortar(huella['asunto'], MAX_ASUNTO)}: {conducta} Causa ({fecha}): «"
    medio, fin = ("». Lección: «", "».") if leccion else ("", "».")
    libre = MAX_TEXTO - len(inicio) - len(medio) - len(fin)
    # A medias; lo que una de las dos no gasta es de la otra.
    accion = recortar(accion, max(libre // 2, libre - len(leccion)))
    leccion = recortar(leccion, libre - len(accion))
    return f"{inicio}{accion}{medio}{leccion}{fin}"


def aconsejar(texto: str, decisiones: list, cur: dict, ahora: datetime) -> list[dict]:
    """Como mucho MAX_CONSEJOS sobre lo que `texto` nombra, a fecha `ahora` (con zona).

    Cada uno es {"tipo", "asunto", "emocion", "intensidad", "causa": id d:…, "texto"}. No modifica
    sus argumentos."""
    if not isinstance(texto, str) or not isinstance(decisiones, list):
        return []
    cur = _sanear(cur)
    palabras = curation.tokens(texto)
    por_id = {curation.decision_id(d.get("timestamp")): d for d in decisiones
              if isinstance(d, dict) and isinstance(d.get("resultado"), dict)
              and isinstance(d.get("contexto"), dict)}

    candidatas = []
    for huella in huellas.calcular(decisiones, cur, ahora):
        if huella["emocion"] == "alegría" or not _nombrado(huella, texto, palabras):
            continue
        if huella["emocion"] == "curiosidad" and not _con_tema(huella, por_id[huella["causa"]], palabras):
            continue
        candidatas.append(huella)

    de_modulo = {h["causa"] for h in candidatas if h["tipo"] == "modulo"}
    consejos: list[dict] = []
    for huella in candidatas:
        if huella["tipo"] == "meta" and huella["causa"] in de_modulo:
            continue
        if any(c["causa"] == huella["causa"] or c["emocion"] == huella["emocion"] == "curiosidad"
               for c in consejos):
            continue
        consejos.append({**{k: huella[k] for k in ("tipo", "asunto", "emocion", "intensidad", "causa")},
                         "texto": _redactar(huella, por_id[huella["causa"]], cur)})
        if len(consejos) == MAX_CONSEJOS:
            break
    return consejos
