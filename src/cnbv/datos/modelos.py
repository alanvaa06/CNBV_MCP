"""Respuestas del dominio de datos."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

from pydantic import Field

from cnbv.modelos import Fuente, Modelo, Pagina

if TYPE_CHECKING:
    from pandas import DataFrame


def _marco(filas: list[dict[str, Any]], columnas: list[str], fuente: Fuente, notas: list[str]) -> DataFrame:
    """DataFrame con su procedencia en `attrs`. Pandas es opcional: solo se importa aquí."""
    from pandas import DataFrame, PeriodIndex

    marco = DataFrame(filas, columns=columnas)
    if "periodo" in columnas:
        marco["periodo"] = PeriodIndex(marco["periodo"], freq="M")
    marco.attrs = {"fuente": fuente.model_dump(mode="json"), "notas": notas}
    return marco


class ConjuntoResumen(Modelo):
    id: str
    titulo: str
    descripcion: str
    familia: str = Field(description="analisis, series, reporte, credito, reclamaciones o genero")
    tipo: Literal["series", "tabla"] = Field(
        description="«series»: concepto × institución × periodo. «tabla»: se consulta agrupando dimensiones"
    )
    sector: str | None = None
    periodicidad: str
    descarga_mb: float = Field(description="Tamaño aproximado de la descarga")
    en_disco: bool = Field(description="Si ya se puede consultar")
    periodo_inicial: str | None = None
    periodo_final: str | None = None


class TemaConjunto(Modelo):
    tema: str
    conceptos: int
    unidad: str
    naturaleza: str


class DescripcionCampo(Modelo):
    nombre: str
    descripcion: str
    unidad: str | None = None


class ConjuntoDetalle(ConjuntoResumen):
    notas: list[str] = []
    tipos_saldo: dict[str, str] = Field({}, description="Clave → descripción oficial")
    tipo_saldo_omision: str | None = None
    temas: list[TemaConjunto] = []
    dimensiones: list[DescripcionCampo] = []
    medidas: list[DescripcionCampo] = []
    renglones: int | None = None
    conflictos: int | None = Field(None, description="Claves con valores contradictorios en la fuente")
    advertencias: list[str] = []
    fuentes: list[Fuente] = []


class Concepto(Modelo):
    id: str
    descripcion: str
    ruta: str = Field(description="Posición en el catálogo: conceptos que lo contienen, separados por «›»")
    tema: str
    unidad: str = Field(description="pesos, número, % o proporción (1 = 100 %)")
    naturaleza: str = Field(
        description="saldo, acumulado_en_el_ejercicio (suma desde enero), movimiento (lo del periodo), insumo,"
        " existencia, indicador o segun_tipo_de_saldo (el tipo de saldo dice si es saldo o movimiento)"
    )
    primer_periodo: str | None = None
    ultimo_periodo: str | None = Field(None, description="Nulo si está en el catálogo pero nunca trae valores")


class Institucion(Modelo):
    id: str = Field(description="Clave CASFIM de seis dígitos, o clave corta si es un agregado")
    nombre: str
    es_agregado: bool = Field(description="Total del sector o de un grupo de instituciones")
    primer_periodo: str | None = Field(None, description="Primer periodo con datos; null si no hay ninguno")
    ultimo_periodo: str | None = Field(None, description="Último periodo con datos. Uno viejo indica que ya no reporta")


class ListaConceptos(Modelo):
    conjunto: str
    conceptos: list[Concepto]
    pagina: Pagina


class ListaInstituciones(Modelo):
    conjunto: str
    instituciones: list[Institucion]
    pagina: Pagina


class Punto(Modelo):
    periodo: str
    valor: float | None
    publicados: list[float] | None = Field(
        None,
        description="Valores que la fuente publica para la misma clave. Si `valor` es null, se contradicen; si no,"
        " son un desglose y `valor` es su total",
    )


class Serie(Modelo):
    concepto: Concepto
    institucion: Institucion
    tipo_saldo: str | None = None
    dimensiones: dict[str, str] = {}
    transformacion: Literal["flujo_mensual"] | None = Field(
        None, description="«flujo_mensual»: cada valor es lo ocurrido desde el periodo anterior, no desde enero"
    )
    puntos: list[Punto]
    faltantes: list[str] = Field([], description="Periodos del rango que la fuente publicó sin dato para esta serie")


class ResultadoSeries(Modelo):
    conjunto: str
    series: list[Serie]
    sin_datos: list[str] = Field(
        [], description="Combinaciones pedidas sin datos en el rango, con el último periodo en que los hubo"
    )
    notas: list[str] = []
    fuente: Fuente

    def a_pandas(self) -> DataFrame:
        """Un renglón por periodo y serie. Los periodos sin dato aparecen con valor nulo, no se omiten."""
        dimensiones = list(dict.fromkeys(d for s in self.series for d in s.dimensiones))
        filas = [
            {
                "periodo": periodo,
                "institucion": s.institucion.nombre,
                "clave_institucion": s.institucion.id,
                "concepto": s.concepto.descripcion,
                "clave_concepto": s.concepto.id,
                **s.dimensiones,
                "valor": valor,
                "unidad": s.concepto.unidad,
            }
            for s in self.series
            for periodo, valor in sorted([(p.periodo, p.valor) for p in s.puntos] + [(p, None) for p in s.faltantes])
        ]
        columnas = ["periodo", "institucion", "clave_institucion", "concepto", "clave_concepto", *dimensiones]
        return _marco(filas, [*columnas, "valor", "unidad"], self.fuente, self.notas)


class PosicionInstitucion(Modelo):
    lugar: int
    institucion: Institucion
    valor: float
    dimensiones: dict[str, str] = Field({}, description="A qué valor de cada dimensión corresponde la cifra")


class Comparacion(Modelo):
    conjunto: str
    concepto: Concepto
    periodo: str
    tipo_saldo: str | None = None
    dimensiones: dict[str, str] = Field({}, description="Filtros aplicados")
    instituciones: list[PosicionInstitucion]
    agregados: list[PosicionInstitucion] = Field([], description="Totales que publica la CNBV; no compiten por lugar")
    con_dato: int = Field(description="Instituciones con dato en el periodo")
    sin_dato: int = Field(description="Instituciones del catálogo que no aparecen en el periodo")
    notas: list[str] = []
    fuente: Fuente


class ResultadoTabla(Modelo):
    conjunto: str
    columnas: list[DescripcionCampo]
    filas: list[dict[str, Any]]
    filtros: dict[str, list[str]] = Field({}, description="Filtros aplicados, con los valores exactos de la fuente")
    pagina: Pagina
    notas: list[str] = []
    fuente: Fuente

    def a_pandas(self) -> DataFrame:
        """Los renglones de esta página."""
        return _marco(self.filas, [c.nombre for c in self.columnas], self.fuente, self.notas)


class EstadoSincronizacion(Modelo):
    id: str
    actualizado: bool = Field(description="Si se descargó una versión nueva")
    renglones: int
    periodo_inicial: str
    periodo_final: str
    sincronizado: datetime
    advertencias: list[str] = []
