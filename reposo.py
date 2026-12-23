"""Reposo de Qualia: sin experiencias, las emociones negativas pierden carga.

Solo biblioteca estándar: lo usan server.py y hooks/agix_context.py. No escribe nada: el servidor
guarda qualia_reposo.json ({"ultima": ISO UTC, "entradas": n}) después de cada experiencia."""
from __future__ import annotations

import json
import logging
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger("agix-mcp")

ARCHIVO = "qualia_reposo.json"
NEGATIVE_EMOTIONS = {"tristeza", "miedo", "enojo", "ira", "frustracion", "culpa", "ansiedad",
                     "remordimiento", "verguenza", "asco", "desesperanza"}
UMBRAL = timedelta(minutes=30)  # menos que esto no es una pausa; desde aquí cuenta todo el tiempo
VIDA_MEDIA = timedelta(hours=4)
SUELO = 0.05  # el reposo no baja de aquí (ni sube lo que ya esté por debajo)


def sin_tildes(text: str) -> str:
    """Minúsculas sin tildes, para comparar nombres de emociones."""
    nfkd = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in nfkd if not unicodedata.combining(c))


def reposar(emociones: dict, transcurrido: timedelta) -> dict:
    """Las emociones tras `transcurrido` sin experiencias, en un diccionario nuevo (mismas claves
    y mismo orden). Solo bajan las negativas."""
    out = dict(emociones)
    if transcurrido < UMBRAL:
        return out
    factor = 0.5 ** (transcurrido / VIDA_MEDIA)
    for nombre, valor in out.items():
        if sin_tildes(nombre) in NEGATIVE_EMOTIONS and valor > SUELO:
            out[nombre] = max(SUELO, valor * factor)
    return out


def marca(entradas: int) -> dict:
    """Contenido de ARCHIVO tras vivir una experiencia: ahora, con `entradas` en el diario."""
    return {"ultima": datetime.now(timezone.utc).isoformat(), "entradas": entradas}


def transcurrido(carpeta: Path, entradas: int) -> timedelta:
    """Tiempo desde la última experiencia según la marca de `carpeta`, o cero (sin reposo) si no
    es fiable: falta, no se puede leer, la hora es futura o no tiene zona, o "entradas" no
    coincide con las del diario (alguien vivió experiencias sin actualizar la marca)."""
    nada = timedelta(0)
    try:
        data = json.loads((Path(carpeta) / ARCHIVO).read_text(encoding="utf-8-sig"))
        ultima = datetime.fromisoformat(data["ultima"])
        if ultima.utcoffset() is None:
            raise ValueError("la hora no tiene zona")
    except FileNotFoundError:
        return nada
    except (OSError, ValueError, TypeError, KeyError) as exc:
        log.warning("%s no es válido (%s): no hay reposo", ARCHIVO, type(exc).__name__)
        return nada
    guardadas = data.get("entradas")
    if type(guardadas) is not int or guardadas != entradas:  # type(): True no es 1
        return nada
    return max(datetime.now(timezone.utc) - ultima, nada)
