"""Respuestas del dominio de normatividad."""

from __future__ import annotations

from datetime import date, datetime

from pydantic import Field

from cnbv.modelos import Fuente, Modelo, Pagina

_SIN_REFERENCIA = "Reformas marcadas en el texto que la norma no explica en su tabla de referencias"


class Norma(Modelo):
    id: str = Field(description="norma-N, reforma-N o anexo-N")
    titulo: str
    siglas: str | None = Field(None, description="Nombre corto con que se conoce, por ejemplo CUB o LMV")
    tipo: str
    fecha: date | None = Field(None, description="Publicación original en el Diario Oficial de la Federación")
    sectores: list[str] = []
    reformas: int = Field(0, description="Resoluciones modificatorias que la CNBV enlaza")
    anexos: int = 0
    indexada: bool = Field(description="Si su texto ya está en este equipo")
    url: str


class ListaNormas(Modelo):
    normas: list[Norma]
    pagina: Pagina
    fuente: Fuente


class Reforma(Modelo):
    id: str
    titulo: str
    fecha: date | None = None
    url: str


class Division(Modelo):
    """Un título, capítulo o sección, y los artículos que abarca."""

    ruta: str
    primero: str
    ultimo: str
    articulos: int


class DetalleNorma(Modelo):
    norma: Norma
    reformas: list[Reforma] = Field(description="De la más reciente a la más antigua")
    anexos: list[Reforma]
    indice: list[Division] = Field(description="Vacío si el texto todavía no se descarga")
    fuente: Fuente


class Hallazgo(Modelo):
    """Un pasaje que responde a la búsqueda."""

    documento: str
    titulo: str
    seccion: str = Field(description="Artículo, numeral o página")
    clave: str = Field(description="Con esta clave se lee la sección completa")
    ruta: str = Field(description="Título, capítulo y sección donde está")
    pagina: int = Field(description="Página del PDF")
    extracto: str
    palabras_ausentes: list[str] = Field(description="Palabras de la consulta que esta sección no tiene")
    ultima_reforma: date | None = Field(None, description="Última reforma que tocó esa sección, si está marcada")
    version: date | None = Field(None, description="Última reforma incorporada al documento, o su publicación")
    url: str


class ResultadoBusqueda(Modelo):
    consulta: str
    hallazgos: list[Hallazgo]
    pagina: Pagina
    normas_pendientes: int = Field(0, description="Normas nuevas o reformadas que faltan en el índice local")
    notas: list[str] = []
    fuente: Fuente


class Cambio(Modelo):
    """Una reforma que tocó una sección."""

    marca: int = Field(description="Número con que el texto señala los párrafos afectados")
    descripcion: str
    fecha: date | None = Field(None, description="Publicación en el Diario Oficial de la Federación")


class TextoNorma(Modelo):
    documento: str
    titulo: str
    seccion: str
    ruta: str
    pagina_inicial: int
    pagina_final: int
    texto: str
    siguiente: int | None = Field(None, description="Valor de `desde` para seguir leyendo; null si ya terminó")
    seccion_anterior: str | None = None
    seccion_siguiente: str | None = None
    cambios: list[Cambio] = Field(description="Reformas que tocaron esta sección")
    marcas_sin_referencia: list[int] = Field([], description=_SIN_REFERENCIA)
    version: date | None = None
    fuente: Fuente


class HistorialNorma(Modelo):
    documento: str
    titulo: str
    seccion: str | None = None
    cambios: list[Cambio] = Field(description="Reformas marcadas en el texto, de la más reciente a la más antigua")
    marcas_sin_referencia: list[int] = Field([], description=_SIN_REFERENCIA)
    reformas: list[Reforma] = Field(description="Resoluciones modificatorias publicadas por la CNBV")
    fuente: Fuente


class EstadoIndice(Modelo):
    documentos: int
    secciones: int
    pasajes: int
    normas_publicadas: int
    bytes_en_disco: int
    actualizado: datetime | None = None
    fallidas: list[str] = Field([], description="Normas que no se pudieron descargar o leer en esta sincronización")
