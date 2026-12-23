"""Nombre canónico de un módulo de la metacognición.

Sin dependencias: lo usan server.py (que convierte el ValueError en InputError) y huellas.py."""
from __future__ import annotations

from typing import Any


def nombre_canonico(name: Any) -> str:
    """Sin espacios en los extremos, "\\" como "/", solo el primer componente de una ruta y sin el
    sufijo ".py" (server.py y tests/test_x.py → server y tests). Lo demás se deja tal cual
    (README.md, agix-mcp, git). Vacío o no texto → ValueError."""
    if not isinstance(name, str):
        raise ValueError(f"Nombre de módulo no válido: se esperaba texto y llegó {type(name).__name__}.")
    out = name.strip().replace("\\", "/")
    if "/" in out:
        out = out.split("/", 1)[0]
    out = out.removesuffix(".py")
    if not out:
        raise ValueError(f"Nombre de módulo vacío: {name!r}.")
    return out
