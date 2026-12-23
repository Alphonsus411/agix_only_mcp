"""Huellas emocionales: qué dejó cada meta y cada módulo en las decisiones registradas.

calcular() es una función pura sobre la lista "decisions" de metacognicion.json y las marcas de
curacion.json: no lee ni escribe nada y no cambia la Qualia. Las huellas aconsejan; no bloquean.

Solo biblioteca estándar (lo usará el hook).

Reglas, por asunto y en orden de fecha, con los resultados (las pendientes no cortan la racha):
- el último es un fallo                      → miedo 0,6
- dos o más fallos seguidos                  → tristeza 0,8 (en lugar de miedo)
- acierto justo después de un fallo          → sorpresa 0,5
- cualquier otro acierto                     → alegría 0,3
- además, si hay alguna pendiente            → curiosidad 0,4, en huella aparte
Las retiradas y fusionadas no cuentan por sí mismas; las fusionadas cuyo resultado es un fallo
alargan la racha de la que queda. La intensidad se reduce a la mitad cada VIDA_MEDIA_DIAS desde la
fecha de la decisión que causa la huella, y por debajo de UMBRAL no hay huella."""
from __future__ import annotations

from datetime import datetime, timezone

import curation
import modulos

PRACTICAS = ("test_primero", "mutacion", "reproducir_fallo", "medir_antes", "pasos_pequenos",
             "buscar_antes", "preguntar_usuario", "copia_seguridad")
MIEDO, TRISTEZA, SORPRESA, ALEGRIA, CURIOSIDAD = 0.6, 0.8, 0.5, 0.3, 0.4
FALLOS_PARA_TRISTEZA = 2
VIDA_MEDIA_DIAS = 30
UMBRAL = 0.1


def _practicas(valor) -> list[str]:
    """Las del catálogo, sin repetir y en su orden; lo demás (datos corruptos) se descarta."""
    if not isinstance(valor, list):
        return []
    return list(dict.fromkeys(p for p in valor if isinstance(p, str) and p in PRACTICAS))


def _leer(decision) -> dict | None:
    """Los campos que se usan de una decisión, o None si el registro está corrupto."""
    if not isinstance(decision, dict):
        return None
    marca, resultado = decision.get("timestamp"), decision.get("resultado")
    contexto = decision.get("contexto")
    if not isinstance(marca, str) or not isinstance(resultado, dict) or not isinstance(contexto, dict):
        return None
    try:
        fecha = datetime.fromisoformat(marca)
    except ValueError:
        return None
    if fecha.tzinfo is None:  # sin zona: UTC, como las guarda AGIX
        fecha = fecha.replace(tzinfo=timezone.utc)
    exito = None if curation.is_pending(resultado) else bool(resultado.get("exito"))
    return {"id": curation.decision_id(marca), "fecha": fecha, "exito": exito, "contexto": contexto}


def _asuntos(contexto: dict) -> list[tuple[str, str]]:
    """(tipo, asunto) de una decisión, sin repetidos."""
    asuntos = []
    meta = contexto.get("goal")
    if isinstance(meta, str) and meta:
        asuntos.append(("meta", meta))
    nombres = contexto.get("active_modules")
    for nombre in nombres if isinstance(nombres, list) else []:
        try:
            asuntos.append(("modulo", modulos.nombre_canonico(nombre)))
        except ValueError:
            continue
    return list(dict.fromkeys(asuntos))


def _fallos_fusionados(entry_id: str, fusionadas: dict, por_id: dict) -> int:
    """Fallos entre las fusionadas en entry_id, también a través de otras fusionadas. No hace falta
    vigilar ciclos: cada una se fusionó en una sola y la de partida en ninguna."""
    total = 0
    for hija in fusionadas.get(entry_id, []):
        registro = por_id.get(hija)
        total += bool(registro and registro["exito"] is False)
        total += _fallos_fusionados(hija, fusionadas, por_id)
    return total


def _sentir(resultados: list[dict], fusionadas: dict, por_id: dict) -> tuple[str, float]:
    """Emoción y base de una lista no vacía de decisiones con resultado, en orden de fecha."""
    if resultados[-1]["exito"]:
        if len(resultados) > 1 and not resultados[-2]["exito"]:
            return "sorpresa", SORPRESA
        return "alegría", ALEGRIA
    racha = 0
    for registro in reversed(resultados):
        if registro["exito"]:
            break
        racha += 1 + _fallos_fusionados(registro["id"], fusionadas, por_id)
    if racha >= FALLOS_PARA_TRISTEZA:
        return "tristeza", TRISTEZA
    return "miedo", MIEDO


def calcular(decisiones: list, cur: dict, ahora: datetime) -> list[dict]:
    """Huellas de las decisiones a fecha `ahora` (con zona), de más a menos intensa.

    Cada una es {"tipo": "meta" | "modulo", "asunto", "emocion", "intensidad", "causa": id d:…,
    "practicas": las de la decisión causa}. No modifica sus argumentos."""
    retiradas = cur.get("retired", {})
    fusionadas: dict[str, list[str]] = {}
    for hija, info in retiradas.items():
        if isinstance(info, dict) and isinstance(info.get("merged_into"), str):
            fusionadas.setdefault(info["merged_into"], []).append(hija)

    registros = []
    por_id = {}
    for decision in decisiones:
        registro = _leer(decision)
        if registro:
            registros.append(registro)
            por_id[registro["id"]] = registro

    historias: dict[tuple[str, str], list[dict]] = {}
    for registro in sorted(registros, key=lambda r: (r["fecha"], r["id"])):
        if registro["id"] in retiradas:
            continue
        for asunto in _asuntos(registro["contexto"]):
            historias.setdefault(asunto, []).append(registro)

    huellas = []

    def anotar(tipo: str, asunto: str, emocion: str, base: float, causa: dict) -> None:
        dias = max(0.0, (ahora - causa["fecha"]).total_seconds() / 86400)
        intensidad = base * 0.5 ** (dias / VIDA_MEDIA_DIAS)
        if intensidad >= UMBRAL:
            huellas.append({"tipo": tipo, "asunto": asunto, "emocion": emocion,
                            "intensidad": intensidad, "causa": causa["id"],
                            "practicas": _practicas(causa["contexto"].get("practicas"))})

    for (tipo, asunto), historia in historias.items():
        resultados = [r for r in historia if r["exito"] is not None]
        if resultados:
            anotar(tipo, asunto, *_sentir(resultados, fusionadas, por_id), resultados[-1])
        pendientes = [r for r in historia if r["exito"] is None]
        if pendientes:
            anotar(tipo, asunto, "curiosidad", CURIOSIDAD, pendientes[-1])

    return sorted(huellas, key=lambda h: (-h["intensidad"], h["tipo"], h["asunto"], h["emocion"]))
