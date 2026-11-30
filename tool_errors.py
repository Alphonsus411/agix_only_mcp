"""Traducción de las excepciones de las herramientas a errores que el cliente puede leer.

El SDK de MCP solo lleva el texto de la excepción al cliente si es un ToolError; cualquier otra
excepción se considera un fallo interno y el cliente recibe únicamente "Error executing tool
<nombre>". Aquí se decide qué ve el cliente:

- Error esperado (InputError del propio servidor: validación, ids desconocidos, estado inválido;
  y memoria ocupada): ToolInputError con el motivo concreto. Es a la vez ToolError y ValueError,
  así el código y los tests que ya esperan ValueError siguen funcionando.
- Excepción inesperada (incluido cualquier ValueError que no sea InputError): ToolError con el tipo y una descripción breve. El traceback completo lo
  escribe quien llama (server._tool) en el stderr del servidor, nunca va al cliente.

Todo texto que sale hacia el cliente pasa por clean(): se retiran rutas del sistema y valores o
nombres de variables de entorno sensibles (tokens, claves, contraseñas).
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
from pathlib import Path

from mcp.server.mcpserver.exceptions import ToolError

MAX_EXPECTED = 600     # caracteres de un mensaje de error esperado
MAX_UNEXPECTED = 200   # descripción breve de una excepción inesperada

_SECRET_NAME = re.compile(r"TOKEN|SECRET|PASSW|API_?KEY|CREDENTIAL|PRIVATE_?KEY|AUTH", re.I)
# Nombres de variables sensibles escritos en el texto (p. ej. el aviso de AGIX_API_TOKEN).
_SECRET_NAME_IN_TEXT = re.compile(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)*_"
                                  r"(?:TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY|KEY|CREDENTIALS?)\b")
_WIN_PATH = re.compile(r"(?<![\w])(?:[A-Za-z]:[\\/]|\\\\)[^\s'\"<>|,;)\]}]*")
_POSIX_PATH = re.compile(r"(?<![\w:.])/(?:home|Users|tmp|var|etc|opt|usr|root|mnt|private|srv|proc)"
                         r"(?:/[^\s'\"<>|,;)\]}]*)?")


class InputError(ValueError):
    """Fallo de entrada que el propio servidor detecta y sabe explicar (argumento inválido, id
    desconocido, estado no permitido). Es lo único que se trata como error esperado: cualquier
    otro ValueError (JSONDecodeError, LinAlgError, UnicodeDecodeError...) viene de una librería o
    de datos corruptos y se trata como inesperado, con traceback en el log."""


class ToolInputError(ToolError, ValueError):
    """Fallo esperado de una herramienta: el mensaje llega tal cual (limpio) al cliente."""


def _known_dirs() -> list[tuple[str, str]]:
    """Carpetas conocidas del sistema y su forma abreviada, de más larga a más corta."""
    pairs: list[tuple[str, str]] = []

    def add(path, label):
        if path:
            text = str(path)
            if len(text) > 3:
                pairs.append((text, label))

    for var in ("AGIX_MCP_DATA", "AGIX_MCP_HOME"):
        add(os.environ.get(var), "<datos>")
    for prefix in {sys.prefix, sys.exec_prefix, getattr(sys, "base_prefix", None)}:
        add(prefix, "<python>")
    add(tempfile.gettempdir(), "<tmp>")
    add(Path.home(), "~")
    try:
        add(os.getcwd(), ".")
    except OSError:
        pass
    return sorted(pairs, key=lambda p: len(p[0]), reverse=True)


def _short_path(match: re.Match) -> str:
    base = re.split(r"[\\/]", match.group(0).rstrip("\\/"))[-1]
    return f"<ruta>/{base}" if base else "<ruta>"


def clean(text: str, limit: int = MAX_EXPECTED) -> str:
    """Quita rutas del sistema, secretos y variables sensibles; una sola línea y longitud acotada."""
    text = str(text)
    # 1. valores de variables sensibles (si aparecen tal cual en el texto)
    for name, value in os.environ.items():
        if len(value) >= 4 and _SECRET_NAME.search(name):
            text = text.replace(value, "[oculto]")
    # 2. carpetas conocidas del sistema, con cualquier tipo de barra y sin distinguir mayúsculas
    for path, label in _known_dirs():
        variants = {path, path.replace("\\", "/"), path.replace("/", "\\")}
        for v in variants:
            text = re.sub(re.escape(v), label, text, flags=re.I)
    # 3. cualquier otra ruta absoluta que quede
    text = _WIN_PATH.sub(_short_path, text)
    text = _POSIX_PATH.sub(_short_path, text)
    # 4. nombres de variables sensibles
    text = _SECRET_NAME_IN_TEXT.sub("[variable de entorno]", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def expected(message: str) -> ToolInputError:
    """Error esperado con un mensaje ya redactado para el cliente."""
    return ToolInputError(clean(message))


def convert(exc: BaseException) -> tuple[ToolError, bool]:
    """Traduce una excepción de una herramienta. Devuelve (error para el cliente, es_inesperada).

    El que llama debe registrar el traceback en stderr cuando es_inesperada sea True.
    """
    if isinstance(exc, ToolError):
        return exc, False
    if isinstance(exc, InputError):
        detail = clean(str(exc)) or "valor no válido"
        return ToolInputError(detail), False
    detail = clean(str(exc), MAX_UNEXPECTED)
    kind = type(exc).__name__
    text = f"{kind}: {detail}" if detail else kind
    return ToolError(f"Error inesperado del servidor ({text}). No parece un fallo de tus "
                     f"argumentos; el detalle completo está en el log del servidor."), True
