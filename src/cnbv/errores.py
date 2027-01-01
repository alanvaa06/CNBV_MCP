"""Errores del paquete.

Las tres interfaces (Python, REST y MCP) comparten esta jerarquía. Cada error lleva un código estable, un
mensaje y una sugerencia: qué puede intentar quien llamó, sea persona o modelo.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar


class ErrorCNBV(Exception):
    """Base de todos los errores anticipados."""

    codigo: ClassVar[str] = "error_cnbv"
    estado_http: ClassVar[int] = 500

    def __init__(
        self, mensaje: str, *, sugerencia: str | None = None, detalles: Mapping[str, Any] | None = None
    ) -> None:
        super().__init__(mensaje)
        self.mensaje = mensaje
        self.sugerencia = sugerencia
        self.detalles = dict(detalles or {})

    def __str__(self) -> str:
        return f"{self.mensaje} {self.sugerencia}" if self.sugerencia else self.mensaje


class ParametroInvalido(ErrorCNBV):
    """Un argumento no tiene sentido o no existe en el catálogo."""

    codigo = "parametro_invalido"
    estado_http = 422


class NoEncontrado(ErrorCNBV):
    """El recurso pedido no existe en la fuente."""

    codigo = "no_encontrado"
    estado_http = 404


class DatosNoSincronizados(ErrorCNBV):
    """El conjunto existe, pero todavía no se descarga a este equipo."""

    codigo = "datos_no_sincronizados"
    estado_http = 409


class LimiteExcedido(ErrorCNBV):
    """La operación rebasa un tope de tamaño."""

    codigo = "limite_excedido"
    estado_http = 413


class FuenteNoDisponible(ErrorCNBV):
    """La CNBV no respondió, o respondió con un error."""

    codigo = "fuente_no_disponible"
    estado_http = 503


class FormatoInesperado(ErrorCNBV):
    """La fuente respondió, pero cambió de estructura. Requiere actualizar el paquete."""

    codigo = "formato_inesperado"
    estado_http = 502
