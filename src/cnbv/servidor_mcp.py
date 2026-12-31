"""Servidor MCP.

Las respuestas se diseñan para un modelo: lo mismo que devuelve la API, con menos texto repetido. Las series llegan
como listas alineadas a una sola lista de periodos y las tablas como filas; un valor que la CNBV no publicó es un
null en su lugar, nunca una fila que falta.
"""

from __future__ import annotations

import functools
import inspect
import json
import threading
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date
from typing import Annotated, Any, Literal, TypeVar

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CallToolResult, TextContent, ToolAnnotations
from pydantic import Field

from cnbv._version import __version__
from cnbv.cliente import CNBV
from cnbv.datos.modelos import Concepto, ConjuntoDetalle, PosicionInstitucion
from cnbv.emisoras.fondos import ContenidoDocumentoFondo, ListaDocumentosFondo
from cnbv.emisoras.modelos import (
    ContenidoEnvio,
    DetalleEnvio,
    EstadoDisponible,
    EstadoFinanciero,
    FichaEmisora,
    ListaEnvios,
    ListaValores,
)
from cnbv.emisoras.servicio import ESTADOS_PRINCIPALES
from cnbv.errores import DatosNoSincronizados, ErrorCNBV, ParametroInvalido
from cnbv.glosario import ListaTerminos
from cnbv.modelos import Fuente, Modelo, Pagina
from cnbv.normatividad.modelos import Division, ListaNormas, Norma, ResultadoBusqueda, TextoNorma
from cnbv.publicaciones import ContenidoPublicacion, ListaPublicaciones
from cnbv.registro import ListaEntidades, ListaSanciones
from cnbv.sectores import SECTORES

SUPERFICIES = ("datos", "emisoras", "normatividad", "registro", "publicaciones")

_INSTRUCCIONES = """\
Información pública de la CNBV, el regulador bancario y de valores de México.

Datos financieros (bancos, casas de bolsa, SOFIPO, SOCAP, fondos y otros sectores): elige un conjunto con \
buscar_conjuntos y consúltalo con consultar_serie (evolución), comparar_instituciones (posición relativa) o \
consultar_tabla (conjuntos de tipo «tabla»: crédito, captación, reclamaciones). Para balance y resultados de un \
sector, <sector>.series cubre el historial y <sector>.analisis agrega indicadores como el ICAP.
Emisoras de la bolsa: listar_envios y leer_envio para eventos relevantes y reportes; estados_financieros para cifras.
Fondos de inversión: buscar_prospectos y leer_prospecto.
Normatividad: buscar_en_normas encuentra el artículo y leer_norma da su texto completo; cita siempre de leer_norma.

Los nombres se aceptan tal cual («BBVA», «activo total», «CUB»); si hay ambigüedad, el error enumera las opciones.
Al reportar una cifra di su periodo, unidad y fuente. Las cuentas de resultados vienen acumuladas desde enero. \
Un null significa que la CNBV no publicó el dato: dilo así, no lo estimes."""

_PERIODOS_OMISION = 13
"""Un año y el mismo mes del año anterior: alcanza para una variación anual sin llenar el contexto."""
_REFORMAS = 15
_ESPERA_DESCARGA = 40.0
"""Segundos que `descargar_conjunto` espera; muchos clientes cortan una llamada a los 60."""

T = TypeVar("T", bound=Modelo)
Desplazamiento = Annotated[int, Field(ge=0, description="Para ver la página siguiente, el valor de `siguiente`")]
Conjunto = Annotated[str, Field(description="Id del conjunto, por ejemplo banca_multiple.series")]
Desde = Annotated[int, Field(ge=1, description="Para continuar una lectura, el valor de `siguiente`")]
_MAXIMO_ESTADOS = 40_000
"""Caracteres que ocupan, juntos, los estados financieros de una respuesta."""
Caracteres = Annotated[int, Field(ge=500, le=40_000, description="Largo máximo del texto")]
Celda = str | int | float | None


# ─────────────────────────────── respuestas compactas ───────────────────────────────


class ConjuntoCompacto(Modelo):
    id: str
    titulo: str
    tipo: str = Field(description="«series» se consulta con consultar_serie; «tabla», con consultar_tabla")
    hasta: str | None = Field(None, description="Último periodo en disco")
    descarga_mb: float | None = Field(None, description="Falta descargarlo; pesa esto")


class ListaConjuntos(Modelo):
    conjuntos: list[ConjuntoCompacto]
    aviso: str | None = None


class Elemento(Modelo):
    clave: str
    nombre: str
    detalle: str | None = None


class Exploracion(Modelo):
    conjunto: str
    elementos: list[Elemento]
    pagina: Pagina


class SerieCompacta(Modelo):
    concepto: str
    clave_concepto: str
    institucion: str
    clave_institucion: str
    unidad: str
    naturaleza: str
    dimensiones: dict[str, str] = {}
    valores: list[float | None] = Field(description="Uno por periodo, en el orden de `periodos`; null si no hay dato")
    contradictorios: dict[str, list[float]] = Field(
        {}, description="Periodos en que la CNBV publicó valores distintos para la misma clave"
    )


class RespuestaSeries(Modelo):
    conjunto: str
    periodos: list[str]
    series: list[SerieCompacta]
    sin_datos: list[str] = []
    notas: list[str] = []
    fuente: Fuente


class RespuestaComparacion(Modelo):
    conjunto: str
    concepto: str
    unidad: str
    naturaleza: str
    periodo: str
    posiciones: list[tuple[int, str, float]] = Field(description="Lugar, institución y valor")
    agregados: dict[str, float] = Field({}, description="Totales que publica la CNBV")
    con_dato: int
    sin_dato: int
    notas: list[str] = []
    fuente: Fuente


class RespuestaTabla(Modelo):
    conjunto: str
    columnas: list[str] = Field(description="Nombre y unidad de cada columna")
    filas: list[list[Celda]]
    filtros: dict[str, list[str]] = Field({}, description="Valores exactos que se aplicaron")
    pagina: Pagina
    notas: list[str] = []
    fuente: Fuente


class Descarga(Modelo):
    conjunto: str
    estado: Literal["listo", "en_curso"]
    mensaje: str


class EstadoCompacto(Modelo):
    clave: str
    titulo: str
    columnas: list[str] = Field(description="Fecha del saldo, o inicio y fin del periodo")
    filas: list[list[Celda]] = Field(
        description="Concepto (con sangría según su nivel) y un valor por columna. Una fila de un solo elemento es un"
        " encabezado"
    )
    siguiente_columna: int | None = Field(None, description="Valor de `desde_columna` para ver las que faltan")
    omitidos: str | None = Field(None, description="Qué parte del estado no se incluye aquí")


class RespuestaEstados(Modelo):
    emisora: str
    envio: DetalleEnvio
    fecha_cierre: date | None
    moneda: str | None
    estados: list[EstadoCompacto]
    otros_estados: list[EstadoDisponible] = Field(description="Se piden por su clave con `estados`")


class FichaNorma(Modelo):
    norma: Norma
    total_reformas: int
    reformas: list[str] = Field(description="Las más recientes: id, fecha y título")
    anexos: list[str] = Field(description="Id y título; se leen con leer_norma")
    indice: list[str] = Field(description="Títulos y capítulos, con sangría, y los artículos que abarca cada uno")
    aviso: str | None = None
    fuente: Fuente


# ─────────────────────────────── servidor ───────────────────────────────


class Herramientas:
    """Las herramientas, como métodos: así se prueban sin protocolo de por medio."""

    def __init__(self, cnbv: CNBV) -> None:
        self._cnbv = cnbv
        self._descargas: dict[str, Future[Any]] = {}
        self._hilos = ThreadPoolExecutor(2, thread_name_prefix="descarga")
        self._candado = threading.Lock()

    # ── datos ──

    def buscar_conjuntos(
        self,
        texto: Annotated[str | None, Field(description="Tema, por ejemplo «vivienda» o «tarjeta de crédito»")] = None,
        sector: Annotated[str | None, Field(description=f"Uno de: {', '.join(s.id for s in SECTORES)}")] = None,
        familia: Annotated[
            Literal["analisis", "series", "reporte", "credito", "reclamaciones", "genero"] | None,
            Field(
                description="analisis: estados financieros e indicadores; series: historia larga homologada; reporte:"
                " reportes regulatorios; credito: cartera por acreditado; reclamaciones; genero"
            ),
        ] = None,
    ) -> ListaConjuntos:
        """Lista los conjuntos de datos financieros disponibles (balance, resultados, indicadores, crédito, captación,
        reclamaciones). Sin argumentos los devuelve todos. Empieza aquí si no conoces el id del conjunto."""
        hallados = self._cnbv.datos.conjuntos(texto=texto, sector=sector, familia=familia)
        aviso = None
        if not hallados and texto:
            hallados = self._cnbv.datos.conjuntos(sector=sector, familia=familia)
            aviso = f"Ningún título ni descripción menciona «{texto}»; esta es la lista sin ese filtro."
        return ListaConjuntos(
            aviso=aviso,
            conjuntos=[
                ConjuntoCompacto(
                    id=c.id,
                    titulo=c.titulo,
                    tipo=c.tipo,
                    hasta=c.periodo_final,
                    descarga_mb=None if c.en_disco else c.descarga_mb,
                )
                for c in hallados
            ],
        )

    def describir_conjunto(self, conjunto: Conjunto) -> ConjuntoDetalle:
        """Explica un conjunto: periodos, temas, unidades, dimensiones, medidas, notas de interpretación y fuentes."""
        return self._cnbv.datos.conjunto(conjunto)

    def explorar_conjunto(
        self,
        conjunto: Conjunto,
        lista: Annotated[
            str,
            Field(description="conceptos, instituciones, o el nombre de una dimensión de un conjunto de tipo tabla"),
        ],
        texto: Annotated[str | None, Field(description="Palabras que debe contener")] = None,
        limite: Annotated[int, Field(ge=1, le=200)] = 40,
        desplazamiento: Desplazamiento = 0,
    ) -> Exploracion:
        """Busca los conceptos, las instituciones o los valores de una dimensión que tiene un conjunto."""
        datos = self._cnbv.datos
        if lista == "conceptos":
            c = datos.conceptos(conjunto, texto, limite=limite, desplazamiento=desplazamiento)
            elementos = [Elemento(clave=x.id, nombre=x.ruta, detalle=_detalle(x)) for x in c.conceptos]
            return Exploracion(conjunto=c.conjunto, elementos=elementos, pagina=c.pagina)
        if lista == "instituciones":
            i = datos.instituciones(conjunto, texto, limite=limite, desplazamiento=desplazamiento)
            elementos = [
                Elemento(
                    clave=x.id,
                    nombre=x.nombre,
                    detalle=("agregado, " if x.es_agregado else "")
                    + (f"{x.primer_periodo} a {x.ultimo_periodo}" if x.primer_periodo else "sin datos"),
                )
                for x in i.instituciones
            ]
            return Exploracion(conjunto=i.conjunto, elementos=elementos, pagina=i.pagina)
        valores = datos.valores(conjunto, lista, texto)
        pagina = valores[desplazamiento : desplazamiento + limite]
        return Exploracion(
            conjunto=conjunto,
            elementos=[Elemento(clave=v, nombre=v) for v in pagina],
            pagina=Pagina.de(len(valores), desplazamiento, len(pagina)),
        )

    def consultar_serie(
        self,
        conjunto: Conjunto,
        conceptos: Annotated[list[str], Field(min_length=1, max_length=20, description="Claves o nombres")],
        instituciones: Annotated[
            list[str],
            Field(min_length=1, max_length=30, description="Claves CASFIM o nombres; «sistema» es el total del sector"),
        ],
        desde: Annotated[str | None, Field(description="AAAA-MM")] = None,
        hasta: Annotated[str | None, Field(description="AAAA-MM")] = None,
        ultimos: Annotated[int | None, Field(ge=1, le=400, description="Solo los N periodos más recientes")] = None,
        flujo_mensual: Annotated[
            bool, Field(description="Convierte las cuentas de resultados, acumuladas desde enero, a lo de cada mes")
        ] = False,
        tipo_saldo: Annotated[str | None, Field(description="Clave de tipo de saldo; ver describir_conjunto")] = None,
    ) -> RespuestaSeries:
        """Evolución en el tiempo de uno o varios conceptos para una o varias instituciones.

        Sin fechas devuelve los últimos 13 periodos. Solo para conjuntos de tipo «series»."""
        if desde is None and hasta is None and ultimos is None:
            ultimos = _PERIODOS_OMISION
        r = self._cnbv.datos.serie(
            conjunto, conceptos, instituciones, desde=desde, hasta=hasta, ultimos=ultimos, tipo_saldo=tipo_saldo,
            flujo_mensual=flujo_mensual, maximo_puntos=3_000,
        )  # fmt: skip
        periodos = sorted({p for s in r.series for p in (*(x.periodo for x in s.puntos), *s.faltantes)})
        series = []
        for s in r.series:
            por_periodo = {p.periodo: p for p in s.puntos}
            series.append(
                SerieCompacta(
                    concepto=s.concepto.ruta,
                    clave_concepto=s.concepto.id,
                    institucion=s.institucion.nombre,
                    clave_institucion=s.institucion.id,
                    unidad=s.concepto.unidad,
                    naturaleza=s.transformacion or s.concepto.naturaleza,
                    dimensiones=s.dimensiones,
                    valores=[por_periodo[p].valor if p in por_periodo else None for p in periodos],
                    contradictorios={p.periodo: p.publicados for p in s.puntos if p.valor is None and p.publicados},
                )
            )
        return RespuestaSeries(
            conjunto=r.conjunto, periodos=periodos, series=series, sin_datos=r.sin_datos, notas=r.notas, fuente=r.fuente
        )

    def comparar_instituciones(
        self,
        conjunto: Conjunto,
        concepto: Annotated[str, Field(description="Clave o nombre")],
        periodo: Annotated[str | None, Field(description="AAAA-MM; si se omite, el último con dato")] = None,
        ascendente: Annotated[bool, Field(description="De menor a mayor")] = False,
        limite: Annotated[int, Field(ge=1, le=200)] = 20,
        tipo_saldo: Annotated[str | None, Field(description="Clave de tipo de saldo; ver describir_conjunto")] = None,
        filtros: Annotated[
            dict[str, str] | None, Field(description="Dimensión → valor, si el conjunto tiene dimensiones")
        ] = None,
    ) -> RespuestaComparacion:
        """Ordena a todas las instituciones de un sector por un concepto en un periodo."""
        r = self._cnbv.datos.comparar(
            conjunto,
            concepto,
            periodo=periodo,
            ascendente=ascendente,
            limite=limite,
            tipo_saldo=tipo_saldo,
            filtros=filtros,
        )

        def posicion(p: PosicionInstitucion) -> tuple[int, str, float]:
            return p.lugar, f"{p.institucion.nombre} ({p.institucion.id})", p.valor

        return RespuestaComparacion(
            conjunto=r.conjunto,
            concepto=f"{r.concepto.ruta} ({r.concepto.id})",
            unidad=r.concepto.unidad,
            naturaleza=r.concepto.naturaleza,
            periodo=r.periodo,
            posiciones=[posicion(p) for p in r.instituciones],
            agregados={a.institucion.nombre: a.valor for a in r.agregados},
            con_dato=r.con_dato,
            sin_dato=r.sin_dato,
            notas=r.notas,
            fuente=r.fuente,
        )

    def consultar_tabla(
        self,
        conjunto: Conjunto,
        agrupar: Annotated[
            list[str], Field(description="Dimensiones por las que se desglosa; el periodo va siempre")
        ] = [],  # noqa: B006
        medidas: Annotated[list[str], Field(description="Medidas; si se omiten, todas")] = [],  # noqa: B006
        filtros: Annotated[
            dict[str, str | list[str]] | None,
            Field(
                description='Dimensión → valor o valores, por ejemplo {"institucion": "BBVA"}. Basta parte del texto'
            ),
        ] = None,
        desde: Annotated[str | None, Field(description="AAAA-MM; si se omite, solo el último periodo")] = None,
        hasta: Annotated[str | None, Field(description="AAAA-MM")] = None,
        ordenar_por: Annotated[
            str | None, Field(description="Medida que ordena, de mayor a menor; si no, la primera de `medidas`")
        ] = None,
        limite: Annotated[int, Field(ge=1, le=300)] = 50,
        desplazamiento: Desplazamiento = 0,
    ) -> RespuestaTabla:
        """Agrupa y filtra un conjunto de tipo «tabla»: cartera comercial, consumo, vivienda, captación por localidad,
        reclamaciones. Consulta antes describir_conjunto para conocer sus dimensiones y medidas."""
        r = self._cnbv.datos.tabla(
            conjunto, agrupar=agrupar, medidas=medidas, filtros=filtros, desde=desde, hasta=hasta,
            ordenar_por=ordenar_por, limite=limite, desplazamiento=desplazamiento,
        )  # fmt: skip
        return RespuestaTabla(
            conjunto=r.conjunto,
            columnas=[f"{c.nombre} ({c.unidad})" if c.unidad else c.nombre for c in r.columnas],
            filas=[[f[c.nombre] for c in r.columnas] for f in r.filas],
            filtros=r.filtros,
            pagina=r.pagina,
            notas=r.notas,
            fuente=r.fuente,
        )

    def descargar_conjunto(
        self, conjunto: Annotated[str, Field(description="Id del conjunto, o «normatividad» para todas las normas")]
    ) -> Descarga:
        """Descarga un conjunto a este equipo, o lo actualiza si la CNBV publicó una versión nueva.

        Los conjuntos chicos se descargan solos al consultarlos; esto hace falta con los grandes. Si tarda, responde
        «en_curso»: vuelve a llamar para saber si terminó."""
        with self._candado:
            tarea = self._descargas.get(conjunto)
            if tarea is None:
                tarea = self._hilos.submit(self._cnbv.sincronizar, conjunto)
                self._descargas[conjunto] = tarea
        try:
            tarea.result(timeout=_ESPERA_DESCARGA)
        except TimeoutError:
            if not tarea.done():
                mensaje = "La descarga sigue en segundo plano. Vuelve a llamar en un minuto."
                return Descarga(conjunto=conjunto, estado="en_curso", mensaje=mensaje)
            raise
        finally:
            if tarea.done():
                with self._candado:
                    self._descargas.pop(conjunto, None)
        return Descarga(conjunto=conjunto, estado="listo", mensaje="Ya se puede consultar.")

    # ── emisoras ──

    def consultar_emisora(
        self, emisora: Annotated[str, Field(description="Clave de pizarra o nombre, por ejemplo WALMEX")]
    ) -> FichaEmisora:
        """Ficha registral de una emisora: denominación, sector, y sus inscripciones en el Registro Nacional de Valores.
        Si el nombre corresponde a varias emisoras, el error las enumera."""
        return self._cnbv.emisoras.ficha(emisora)

    def buscar_valores(
        self,
        emisora: Annotated[str | None, Field(description="Clave de pizarra o nombre")] = None,
        instrumento: Annotated[
            str | None, Field(description="Tipo de valor, por ejemplo acciones, certificados bursátiles, fibra")
        ] = None,
        solo_vigentes: Annotated[bool, Field(description="Con false incluye los cancelados")] = True,
        limite: Annotated[int, Field(ge=1, le=100)] = 25,
        desplazamiento: Desplazamiento = 0,
    ) -> ListaValores:
        """Valores inscritos en el Registro Nacional de Valores, por emisora o por tipo de instrumento."""
        return self._cnbv.emisoras.valores(
            emisora, instrumento=instrumento, vigentes=solo_vigentes, limite=limite, desplazamiento=desplazamiento
        )

    def listar_envios(
        self,
        emisora: Annotated[str | None, Field(description="Clave de pizarra o nombre; sin ella, todas")] = None,
        tipo: Annotated[
            Literal[
                "eventos_relevantes", "eventos_corporativos", "anual", "trimestral", "mensual", "accionistas", "avisos",
                "calificadoras",
            ] | None,
            Field(description="Los estados financieros van en trimestral y anual; si se omite, todos"),
        ] = None,
        desde: Annotated[date | None, Field(description="AAAA-MM-DD")] = None,
        hasta: Annotated[date | None, Field(description="AAAA-MM-DD")] = None,
        limite: Annotated[int, Field(ge=1, le=60)] = 20,
        desplazamiento: Desplazamiento = 0,
    ) -> ListaEnvios:  # fmt: skip
        """Lo que las emisoras envían a la CNBV: eventos relevantes, reportes trimestrales y anuales, avisos.
        Del más reciente al más antiguo. Sin emisora ni fechas, los últimos siete días."""
        return self._cnbv.emisoras.envios(
            emisora, tipo=tipo, desde=desde, hasta=hasta, limite=limite, desplazamiento=desplazamiento
        )

    def leer_envio(
        self,
        id_envio: Annotated[str, Field(description="Id que devuelve listar_envios")],
        desde: Desde = 1,
        maximo_caracteres: Caracteres = 12_000,
    ) -> ContenidoEnvio:
        """Texto del documento de un envío. De un reporte XBRL, sus notas y los PDF que lleva dentro, con un índice que
        dice en qué parte empieza cada uno: con él se va directo a la que interesa."""
        return self._cnbv.emisoras.leer(id_envio, desde=desde, maximo_caracteres=maximo_caracteres)

    def estados_financieros(
        self,
        emisora: Annotated[str | None, Field(description="Clave de pizarra o nombre")] = None,
        id_envio: Annotated[str | None, Field(description="Id de un envío concreto, en vez de la emisora")] = None,
        trimestre: Annotated[
            str | None, Field(description="AAAA-T, por ejemplo 2026-3; si no, el más reciente")
        ] = None,
        estados: Annotated[
            list[str] | None, Field(max_length=6, description="Claves de `otros_estados`; si no, los principales")
        ] = None,
        desde_columna: Annotated[
            int, Field(ge=1, description="Para seguir un estado con muchas columnas; pide solo ese estado")
        ] = 1,
    ) -> RespuestaEstados:
        """Balance, resultados y flujo de efectivo que una emisora reportó en XBRL, con sus comparativos.
        Las notas completas se leen con leer_envio.

        Los bancos y grupos financieros no usan XBRL: para ellos, consulta los datos del sector o lee el envío."""
        r = self._cnbv.emisoras.reporte(
            emisora, id_envio=id_envio, trimestre=trimestre, estados=estados or ESTADOS_PRINCIPALES, omitir_ceros=True,
            desde_columna=desde_columna, maximo_texto=3_000 if estados else 500,
        )  # fmt: skip
        compactos: list[EstadoCompacto] = []
        disponible = _MAXIMO_ESTADOS
        for n, e in enumerate(r.estados):
            compactos.append(_ajustar(e, r.moneda, desde_columna, disponible // (len(r.estados) - n)))
            disponible -= len(compactos[-1].model_dump_json())
        incluidos = {e.clave for e in compactos}
        return RespuestaEstados(
            emisora=r.entidad,
            envio=r.envio,
            fecha_cierre=r.fecha_cierre,
            moneda=r.moneda,
            estados=compactos,
            otros_estados=[d for d in r.disponibles if d.clave not in incluidos and d.hechos],
        )

    def buscar_prospectos(
        self,
        fondo: Annotated[str | None, Field(description="Clave de pizarra (VLMXLPE), nombre o id del fondo")] = None,
        limite: Annotated[int, Field(ge=1, le=50)] = 20,
        desplazamiento: Desplazamiento = 0,
    ) -> ListaDocumentosFondo:
        """Prospectos, documentos de información clave (DICI) y avisos de los fondos de inversión, del más reciente al
        más antiguo. Ahí están su objetivo, sus comisiones y su régimen de inversión. Sin fondo, los últimos."""
        return self._cnbv.fondos.documentos(fondo, limite=limite, desplazamiento=desplazamiento)

    def leer_prospecto(
        self,
        id_documento: Annotated[str, Field(description="Id que devuelve buscar_prospectos")],
        desde: Desde = 1,
        maximo_caracteres: Caracteres = 12_000,
    ) -> ContenidoDocumentoFondo:
        """Texto de un documento de un fondo de inversión, por páginas."""
        return self._cnbv.fondos.leer(id_documento, desde=desde, maximo_caracteres=maximo_caracteres)

    # ── normatividad ──

    def listar_normas(
        self,
        texto: Annotated[str | None, Field(description="Palabras del título, o siglas como CUB, LMV o LIC")] = None,
        coleccion: Annotated[
            Literal["norma", "reforma", "anexo"],
            Field(description="norma: texto vigente; reforma: resoluciones que la modifican; anexo: sus formatos"),
        ] = "norma",
        tipo: Annotated[str | None, Field(description="Ley, Disposiciones, Circular, Acuerdo, Reglas…")] = None,
        sector: Annotated[str | None, Field(description="Por ejemplo «Emisoras» o «Sector Bancario»")] = None,
        limite: Annotated[int, Field(ge=1, le=60)] = 20,
        desplazamiento: Desplazamiento = 0,
    ) -> ListaNormas:
        """Catálogo de leyes, disposiciones, circulares, reformas y anexos que publica la CNBV. Busca en los títulos;
        para buscar en el contenido usa buscar_en_normas."""
        return self._cnbv.normatividad.documentos(
            texto, coleccion=coleccion, tipo=tipo, sector=sector, limite=limite, desplazamiento=desplazamiento
        )

    def describir_norma(
        self, documento: Annotated[str, Field(description="Id o siglas, por ejemplo CUB")]
    ) -> FichaNorma:
        """Índice de una norma (títulos, capítulos y los artículos que abarcan), sus reformas recientes y sus anexos."""
        r = self._cnbv.normatividad.documento(documento)
        return FichaNorma(
            norma=r.norma,
            total_reformas=len(r.reformas),
            reformas=[f"{x.id} ({x.fecha}): {x.titulo}" for x in r.reformas[:_REFORMAS]],
            anexos=[f"{x.id}: {x.titulo}" for x in r.anexos],
            indice=_indice(r.indice),
            aviso=None if r.indice else "Sin índice: su texto no está descargado o no se divide en artículos.",
            fuente=r.fuente,
        )

    def buscar_en_normas(
        self,
        consulta: Annotated[
            str, Field(description="Términos como los usaría la norma: «coeficiente de cobertura de liquidez»")
        ],
        documento: Annotated[str | None, Field(description="Limita a una norma, reforma o anexo: id o siglas")] = None,
        sector: Annotated[str | None, Field(description="Limita a las normas de un sector")] = None,
        incluir_transitorios: Annotated[
            bool, Field(description="Incluye artículos transitorios: vigencias y plazos de cada reforma")
        ] = False,
        limite: Annotated[int, Field(ge=1, le=25)] = 8,
        desplazamiento: Desplazamiento = 0,
    ) -> ResultadoBusqueda:
        """Encuentra los artículos que tratan de un tema en toda la normatividad o en una norma. Devuelve extractos:
        antes de citar o interpretar, lee el artículo completo con leer_norma."""
        return self._cnbv.normatividad.buscar(
            consulta, documento=documento, sector=sector, incluir_transitorios=incluir_transitorios, limite=limite,
            desplazamiento=desplazamiento,
        )  # fmt: skip

    def leer_norma(
        self,
        documento: Annotated[str, Field(description="Id o siglas: norma-1024, CUB, reforma-895, anexo-12")],
        seccion: Annotated[
            str | None, Field(description="Artículo o numeral, por ejemplo «2 Bis 5»; sin él, desde el inicio")
        ] = None,
        desde: Desde = 1,
        maximo_caracteres: Caracteres = 12_000,
    ) -> TextoNorma:
        """Texto vigente de un artículo, con las reformas que lo modificaron y sus fechas."""
        return self._cnbv.normatividad.leer(documento, seccion, desde=desde, maximo_caracteres=maximo_caracteres)

    # ── registro ──

    def buscar_entidades(
        self,
        texto: Annotated[str | None, Field(description="Nombre, nombre corto o clave CASFIM")] = None,
        sector: Annotated[str | None, Field(description="Por ejemplo «instituciones de banca múltiple»")] = None,
        limite: Annotated[int, Field(ge=1, le=100)] = 20,
        desplazamiento: Desplazamiento = 0,
    ) -> ListaEntidades:
        """Padrón oficial: dice si una entidad está autorizada o registrada ante la CNBV y en qué sector."""
        return self._cnbv.registro.entidades(texto, sector=sector, limite=limite, desplazamiento=desplazamiento)

    def buscar_sanciones(
        self,
        texto: Annotated[str | None, Field(description="Sancionado o conducta")] = None,
        sector: Annotated[str | None, Field(description="Por ejemplo «sofipo» o «casas de bolsa»")] = None,
        tipo: Annotated[
            str | None, Field(description="Multa, Amonestación, Cancelación, Suspensión, Inhabilitación")
        ] = None,
        desde: Annotated[date | None, Field(description="AAAA-MM-DD, fecha de imposición")] = None,
        hasta: Annotated[date | None, Field(description="AAAA-MM-DD")] = None,
        monto_minimo: Annotated[float | None, Field(ge=0, description="Pesos")] = None,
        ordenar_por: Annotated[Literal["fecha", "monto"], Field(description="De mayor a menor")] = "fecha",
        limite: Annotated[int, Field(ge=1, le=100)] = 20,
        desplazamiento: Desplazamiento = 0,
    ) -> ListaSanciones:
        """Sanciones que impuso la CNBV, con el monto total y el número por tipo de todas las que cumplen el filtro.
        `ultima_impuesta` dice hasta cuándo llega la base."""
        return self._cnbv.registro.sanciones(
            texto, sector=sector, tipo=tipo, desde=desde, hasta=hasta, monto_minimo=monto_minimo,
            ordenar_por=ordenar_por, limite=limite, desplazamiento=desplazamiento,
        )  # fmt: skip

    # ── publicaciones ──

    def buscar_publicaciones(
        self,
        texto: Annotated[str | None, Field(description="Palabras del nombre, tema o sector")] = None,
        sector: Annotated[str | None, Field(description="Por ejemplo «Banca Múltiple»")] = None,
        tema: Annotated[str | None, Field(description="Boletines, Evaluación de Calidad, Pruebas de Estrés…")] = None,
        ano: Annotated[int | None, Field(ge=1990, le=2100, description="Año de la información")] = None,
        limite: Annotated[int, Field(ge=1, le=60)] = 20,
        desplazamiento: Desplazamiento = 0,
    ) -> ListaPublicaciones:
        """Archivos del Portafolio de Información: boletines, reportes de capitalización y alertas tempranas,
        evaluaciones, pruebas de estrés. Para cifras, prefiere consultar_serie."""
        return self._cnbv.publicaciones.buscar(
            texto, sector=sector, tema=tema, ano=ano, limite=limite, desplazamiento=desplazamiento
        )

    def leer_publicacion(
        self,
        id_publicacion: Annotated[str, Field(description="Id que devuelve buscar_publicaciones")],
        desde: Desde = 1,
        maximo_caracteres: Caracteres = 12_000,
    ) -> ContenidoPublicacion:
        """Texto de una publicación, por páginas del PDF o partes de los demás formatos."""
        return self._cnbv.publicaciones.leer(id_publicacion, desde=desde, maximo_caracteres=maximo_caracteres)

    def consultar_glosario(
        self,
        texto: Annotated[str | None, Field(description="Término")] = None,
        limite: Annotated[int, Field(ge=1, le=50)] = 5,
        desplazamiento: Desplazamiento = 0,
    ) -> ListaTerminos:
        """Definiciones oficiales de términos financieros y contables."""
        return self._cnbv.glosario.consultar(texto, limite=limite, desplazamiento=desplazamiento)


_TITULOS: dict[str, dict[str, str]] = {
    "datos": {
        "buscar_conjuntos": "Buscar conjuntos de datos",
        "describir_conjunto": "Describir un conjunto",
        "explorar_conjunto": "Explorar conceptos e instituciones",
        "consultar_serie": "Consultar series de tiempo",
        "comparar_instituciones": "Comparar instituciones",
        "consultar_tabla": "Consultar una tabla",
        "descargar_conjunto": "Descargar un conjunto",
    },
    "emisoras": {
        "consultar_emisora": "Consultar una emisora",
        "buscar_valores": "Buscar valores inscritos",
        "listar_envios": "Listar envíos de emisoras",
        "leer_envio": "Leer un envío",
        "estados_financieros": "Estados financieros de una emisora",
        "buscar_prospectos": "Buscar prospectos de fondos",
        "leer_prospecto": "Leer un prospecto de fondo",
    },
    "normatividad": {
        "listar_normas": "Listar normas",
        "describir_norma": "Describir una norma",
        "buscar_en_normas": "Buscar en las normas",
        "leer_norma": "Leer una norma",
        "descargar_conjunto": "Descargar un conjunto",
    },
    "registro": {"buscar_entidades": "Buscar entidades supervisadas", "buscar_sanciones": "Buscar sanciones"},
    "publicaciones": {
        "buscar_publicaciones": "Buscar publicaciones",
        "leer_publicacion": "Leer una publicación",
        "consultar_glosario": "Consultar el glosario",
    },
}


def crear_servidor(cnbv: CNBV | None = None, *, superficies: Iterable[str] | None = None) -> MCPServer:
    """Arma el servidor con todas las herramientas, o solo con las de las superficies pedidas."""
    pedidas = [s.strip() for s in superficies] if superficies is not None else list(SUPERFICIES)
    if desconocidas := [s for s in pedidas if s not in SUPERFICIES] or not pedidas:
        raise ParametroInvalido(
            f"No existen las superficies {desconocidas}.", sugerencia=f"Usa: {', '.join(SUPERFICIES)}."
        )
    herramientas = Herramientas(cnbv or CNBV())
    servidor = MCPServer("cnbv", title="CNBV", instructions=_INSTRUCCIONES, version=__version__)
    titulos = {nombre: titulo for s in SUPERFICIES if s in pedidas for nombre, titulo in _TITULOS[s].items()}
    for nombre, titulo in titulos.items():
        descarga = nombre == "descargar_conjunto"
        servidor.tool(
            title=titulo,
            annotations=ToolAnnotations(
                read_only_hint=not descarga, destructive_hint=False, idempotent_hint=True, open_world_hint=True
            ),
        )(_adaptar(getattr(herramientas, nombre)))

    if "datos" in pedidas:

        @servidor.resource("cnbv://conjuntos", mime_type="application/json", title="Catálogo de conjuntos de datos")
        def catalogo() -> str:
            """Todos los conjuntos de datos, con su estado de descarga."""
            return herramientas.buscar_conjuntos().model_dump_json(exclude_defaults=True)

    return servidor


def _detalle(concepto: Concepto) -> str:
    cobertura = f"{concepto.primer_periodo} a {concepto.ultimo_periodo}" if concepto.ultimo_periodo else "sin valores"
    return f"{concepto.tema}, {concepto.unidad}, {cobertura}"


def _ajustar(estado: EstadoFinanciero, moneda: str | None, desde: int, espacio: int) -> EstadoCompacto:
    """La mayor parte de un estado que cabe en `espacio` caracteres: primero quita columnas y luego recorta textos."""
    columnas, largo = len(estado.columnas), 3_000
    while True:
        compacto = _compactar(estado, moneda, desde, columnas, largo)
        sobra = len(compacto.model_dump_json()) / espacio
        if sobra <= 1 or (columnas <= 1 and largo <= 100):
            return compacto
        if columnas > 1:
            columnas = max(1, min(columnas - 1, int(columnas / sobra)))
        else:
            largo = max(100, largo // 2)


def _compactar(estado: EstadoFinanciero, moneda: str | None, desde: int, columnas: int, largo: int) -> EstadoCompacto:
    filas: list[list[Celda]] = []
    recortado = estado.texto_recortado
    for f in estado.renglones:
        valores: list[Celda] = []
        for v in f.valores[:columnas]:
            if isinstance(v, str) and len(v) > largo:
                v, recortado = v[:largo] + "…", True
            valores.append(v)
        if f.valores and all(v is None for v in valores):
            continue
        unidad = f" [{f.unidad}]" if f.unidad and f.unidad != moneda else ""
        filas.append(["  " * f.nivel + f.etiqueta + unidad, *valores])
    incluidas = desde - 1 + columnas
    faltan = estado.columnas_totales - incluidas
    omitidos = [
        texto
        for cuenta, texto in (
            (estado.renglones_en_cero, f"{estado.renglones_en_cero} conceptos reportados en cero"),
            (estado.columnas_en_cero, f"{estado.columnas_en_cero} columnas reportadas en cero"),
            (faltan, f"{faltan} de {estado.columnas_totales} columnas: sigue con `desde_columna`"),
            (recortado, "parte de los textos largos: completos en leer_envio"),
        )
        if cuenta
    ]
    return EstadoCompacto(
        clave=estado.clave,
        titulo=estado.titulo,
        columnas=[
            " | ".join([f"{c.inicio} a {c.fin}" if c.inicio else str(c.fin), *c.dimensiones.values()])
            for c in estado.columnas[:columnas]
        ],
        filas=filas,
        siguiente_columna=incluidas + 1 if faltan else None,
        omitidos="; ".join(omitidos) or None,
    )


def _indice(divisiones: Sequence[Division]) -> list[str]:
    """Escribe cada título una sola vez, con sus capítulos debajo."""
    renglones: list[str] = []
    abiertos: list[str] = []
    for d in divisiones:
        niveles = d.ruta.split(" > ")
        comunes = 0
        while comunes < min(len(niveles), len(abiertos)) and niveles[comunes] == abiertos[comunes]:
            comunes += 1
        renglones += ["  " * n + niveles[n] for n in range(comunes, len(niveles))]
        abarca = f"art. {d.primero}" if d.articulos == 1 else f"arts. {d.primero} a {d.ultimo}"
        if comunes < len(niveles):
            renglones[-1] += f": {abarca}"
        abiertos = niveles
    return renglones


def _adaptar(metodo: Callable[..., T]) -> Callable[..., CallToolResult]:
    """Convierte un método en herramienta: JSON compacto de salida y errores que el modelo puede leer.

    Omitir los campos que tienen su valor por omisión ahorra cerca de una tercera parte del texto. Un dato que la CNBV
    no publicó nunca es un valor por omisión: se declara sin él, y por eso su null siempre aparece.
    """
    firma = inspect.signature(metodo, eval_str=True)

    @functools.wraps(metodo)
    def herramienta(**argumentos: Any) -> CallToolResult:
        try:
            respuesta = metodo(**argumentos).model_dump(mode="json", exclude_defaults=True)
        except DatosNoSincronizados as error:
            conjunto = error.detalles["conjunto"]
            raise ToolError(f'{error.mensaje} Llama a descargar_conjunto(conjunto="{conjunto}") y repite.') from error
        except ErrorCNBV as error:
            raise ToolError(str(error)) from error
        texto = json.dumps(respuesta, ensure_ascii=False, separators=(",", ":"))
        return CallToolResult(content=[TextContent(type="text", text=texto)], structured_content=respuesta)

    herramienta.__signature__ = firma.replace(  # type: ignore[attr-defined]
        return_annotation=Annotated[CallToolResult, firma.return_annotation]
    )
    herramienta.__annotations__ = {
        **{p.name: p.annotation for p in firma.parameters.values()},
        "return": Annotated[CallToolResult, firma.return_annotation],
    }
    return herramienta
