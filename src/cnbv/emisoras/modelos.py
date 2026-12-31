"""Respuestas del dominio de emisoras."""

from __future__ import annotations

from datetime import date, datetime

from pydantic import Field

from cnbv.documentos import FragmentoTexto
from cnbv.modelos import Fuente, Modelo, Pagina


class Emisora(Modelo):
    id: str = Field(description="Identificador interno de la CNBV")
    clave: str = Field(description="Clave de cotización o de pizarra, sin serie")
    nombre: str
    en_registro: bool = Field(description="Si aparece en el Registro Nacional de Valores")
    publica_envios: bool = Field(description="Si se pueden consultar sus eventos, reportes y avisos")


class ListaEmisoras(Modelo):
    emisoras: list[Emisora]
    pagina: Pagina
    fuente: Fuente


class Inscripcion(Modelo):
    instrumento: str
    matricula: str | None
    estatus: str
    fecha: date | None = Field(None, description="Fecha de inscripción en el Registro Nacional de Valores")


class FichaEmisora(Modelo):
    emisora: Emisora
    denominacion: str
    folio_rnv: str | None
    sector: str | None
    ramo: str | None
    subramo: str | None
    inscripciones: list[Inscripcion]
    fuente: Fuente


class Valor(Modelo):
    emisora: str
    clave_emisora: str | None
    programa: str = Field(description="Tipo de instrumento o programa de colocación")
    estatus: str
    fecha: date | None


class ListaValores(Modelo):
    valores: list[Valor]
    pagina: Pagina
    fuente: Fuente


class Envio(Modelo):
    id: str
    fecha: datetime | None = Field(description="Recepción en la CNBV, hora del centro de México")
    clave_emisora: str
    asunto: str


class ListaEnvios(Modelo):
    envios: list[Envio]
    pagina: Pagina
    fuente: Fuente


class DetalleEnvio(Envio):
    emisora: str
    tipo: str = Field(description="Eventos relevantes, información trimestral, etc.")
    documento: str
    periodicidad: str | None = None
    archivo: str | None = Field(None, description="Nombre del archivo adjunto")
    es_xbrl: bool = Field(description="Si el adjunto trae datos estructurados que se pueden leer como estados")
    fuente: Fuente


class ColumnaEstado(Modelo):
    inicio: date | None = Field(None, description="Null si la columna es un saldo a la fecha `fin`")
    fin: date
    dimensiones: dict[str, str] = Field({}, description="Desglose, por ejemplo componente del capital")


class RenglonEstado(Modelo):
    concepto: str
    etiqueta: str
    nivel: int
    unidad: str | None = None
    valores: list[int | float | str | None] = Field(
        description="Uno por columna, en el mismo orden. Vacío si el renglón es solo un encabezado"
    )


class EstadoFinanciero(Modelo):
    clave: str
    titulo: str
    columnas: list[ColumnaEstado]
    renglones: list[RenglonEstado]
    columnas_totales: int = Field(description="Columnas que tiene el estado completo")
    siguiente_columna: int | None = Field(
        None, description="Valor de `desde_columna` con que continúa; null si ya están todas"
    )
    renglones_en_cero: int = Field(0, description="Conceptos omitidos porque la emisora los reportó en cero")
    columnas_en_cero: int = Field(0, description="Columnas omitidas porque todo lo reportado en ellas es cero")
    texto_recortado: bool = Field(False, description="Si se cortó algún texto; completo está en el texto del envío")


class EstadoDisponible(Modelo):
    clave: str
    titulo: str
    hechos: int = Field(description="Datos que trae el reporte en este estado")


class ReporteXBRL(Modelo):
    envio: DetalleEnvio
    entidad: str = Field(description="Clave de la emisora dentro del reporte")
    fecha_cierre: date | None = Field(None, description="Cierre del periodo que se reporta")
    moneda: str | None = None
    taxonomia: str
    disponibles: list[EstadoDisponible]
    estados: list[EstadoFinanciero]


class SeccionEnvio(Modelo):
    parte: int = Field(description="Parte en que empieza")
    titulo: str


class ContenidoEnvio(Modelo):
    envio: DetalleEnvio
    contenido: FragmentoTexto
    indice: list[SeccionEnvio] = Field(
        [], description="Notas y documentos de un reporte XBRL. Solo viene al leer desde la primera parte"
    )
