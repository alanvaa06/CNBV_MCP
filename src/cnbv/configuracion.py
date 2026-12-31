"""Configuración. Se lee del entorno una sola vez, al construir el cliente."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from cnbv.errores import ParametroInvalido


def _numero(nombre: str, omision: float) -> float:
    texto = os.environ.get(nombre)
    if texto is None:
        return omision
    try:
        valor = float(texto)
    except ValueError:
        valor = -1
    if valor < 0:
        raise ParametroInvalido(f"{nombre}={texto!r} no es un número válido.")
    return valor


@dataclass(frozen=True, slots=True)
class Configuracion:
    """Ajustes del cliente. Cada campo se puede fijar con la variable de entorno indicada."""

    directorio: Path = field(default_factory=lambda: Path(os.environ.get("CNBV_DIRECTORIO", "~/.cnbv")).expanduser())
    """`CNBV_DIRECTORIO`: dónde se guardan datos, documentos y caché."""

    tiempo_espera: float = field(default_factory=lambda: _numero("CNBV_TIEMPO_ESPERA", 60))
    """`CNBV_TIEMPO_ESPERA`: segundos sin recibir datos antes de abandonar una solicitud."""

    solicitudes_por_segundo: float = field(default_factory=lambda: _numero("CNBV_SOLICITUDES_POR_SEGUNDO", 8))
    """`CNBV_SOLICITUDES_POR_SEGUNDO`: ritmo máximo contra cada servidor de la CNBV."""

    descarga_automatica_mb: float = field(default_factory=lambda: _numero("CNBV_DESCARGA_AUTOMATICA_MB", 25))
    """`CNBV_DESCARGA_AUTOMATICA_MB`: al consultar un conjunto que no está en disco, se descarga solo si pesa
    hasta este tamaño; los mayores se piden con `sincronizar`. Con 0 nunca se descarga sin pedirlo."""

    certificados_extra: Path | None = field(
        default_factory=lambda: Path(p) if (p := os.environ.get("CNBV_CERTIFICADOS")) else None
    )
    """`CNBV_CERTIFICADOS`: archivo PEM adicional, por si la CNBV cambia de autoridad certificadora."""
