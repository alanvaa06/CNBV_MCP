"""Modelos compartidos por todos los dominios."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class Modelo(BaseModel):
    """Base inmutable de las respuestas."""

    model_config = ConfigDict(frozen=True)


class Fuente(Modelo):
    """De dónde salió un dato."""

    nombre: str = Field(description="Publicación o sistema de la CNBV")
    url: str
    actualizado: datetime | None = Field(None, description="Última modificación según la CNBV")
    consultado: datetime | None = Field(None, description="Cuándo se leyó de la CNBV")


class Pagina(Modelo):
    """Posición dentro de un listado."""

    total: int = Field(description="Elementos que cumplen los filtros")
    desplazamiento: int
    devueltos: int
    siguiente: int | None = Field(None, description="Desplazamiento de la página siguiente; null si no hay más")

    @classmethod
    def de(cls, total: int, desplazamiento: int, devueltos: int) -> Pagina:
        fin = desplazamiento + devueltos
        return cls(
            total=total,
            desplazamiento=desplazamiento,
            devueltos=devueltos,
            siguiente=fin if devueltos and fin < total else None,
        )
