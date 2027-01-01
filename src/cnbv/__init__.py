"""Datos públicos de la CNBV: información financiera, emisoras, normatividad, padrón y sanciones."""

from cnbv._version import __version__
from cnbv.cliente import CNBV
from cnbv.configuracion import Configuracion
from cnbv.errores import (
    DatosNoSincronizados,
    ErrorCNBV,
    FormatoInesperado,
    FuenteNoDisponible,
    LimiteExcedido,
    NoEncontrado,
    ParametroInvalido,
)

__all__ = [
    "CNBV",
    "Configuracion",
    "DatosNoSincronizados",
    "ErrorCNBV",
    "FormatoInesperado",
    "FuenteNoDisponible",
    "LimiteExcedido",
    "NoEncontrado",
    "ParametroInvalido",
    "__version__",
]
