"""Periodos: por dentro son enteros AAAAMM; por fuera, texto «AAAA-MM»."""

from __future__ import annotations

import re

from cnbv.errores import ParametroInvalido

_FORMATO = re.compile(r"^(\d{4})(?:-?(\d{2}))?(?:-?\d{2})?$")


def leer_periodo(texto: str | int, *, fin: bool = False) -> int:
    """Acepta «2026-10», «202610», «2026-10-31» o «2026».

    Un año solo es enero si abre el rango, o diciembre si lo cierra (`fin=True`).
    """
    hallado = _FORMATO.match(str(texto).strip())
    ano, mes = (int(hallado[1]), int(hallado[2] or (12 if fin else 1))) if hallado else (0, 0)
    if not 1900 <= ano <= 2100 or not 1 <= mes <= 12:
        raise ParametroInvalido(f"Periodo inválido: {texto!r}.", sugerencia="Usa AAAA-MM, por ejemplo 2026-10.")
    return ano * 100 + mes


def escribir_periodo(periodo: int) -> str:
    return f"{periodo // 100}-{periodo % 100:02d}"
