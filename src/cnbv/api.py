"""API REST.

Cada ruta llama a un método del cliente y devuelve su modelo sin transformarlo, así que el esquema OpenAPI es la
documentación del paquete. Los errores siguen RFC 9457 (`application/problem+json`).
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, FastAPI, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException

from cnbv._version import __version__
from cnbv.cliente import CNBV, EstadoLocal
from cnbv.datos.modelos import (
    Comparacion,
    ConjuntoDetalle,
    ConjuntoResumen,
    EstadoSincronizacion,
    ListaConceptos,
    ListaInstituciones,
    ResultadoSeries,
    ResultadoTabla,
)
from cnbv.emisoras.fondos import ContenidoDocumentoFondo, ListaDocumentosFondo
from cnbv.emisoras.modelos import (
    ContenidoEnvio,
    DetalleEnvio,
    FichaEmisora,
    ListaEmisoras,
    ListaEnvios,
    ListaValores,
    ReporteXBRL,
)
from cnbv.emisoras.servicio import ESTADOS_PRINCIPALES
from cnbv.errores import ErrorCNBV
from cnbv.glosario import ListaTerminos
from cnbv.normatividad.modelos import (
    DetalleNorma,
    EstadoIndice,
    HistorialNorma,
    ListaNormas,
    ResultadoBusqueda,
    TextoNorma,
)
from cnbv.publicaciones import ContenidoPublicacion, ListaPublicaciones
from cnbv.registro import DetalleEntidad, ListaEntidades, ListaSanciones

bitacora = logging.getLogger("cnbv.api")


class Problema(BaseModel):
    """Error según RFC 9457, con lo que se puede intentar después."""

    type: str = Field(description="Código estable del error, por ejemplo parametro_invalido")
    title: str
    status: int
    detail: str
    sugerencia: str | None = None
    detalles: dict[str, Any] | None = None


class SolicitudTabla(BaseModel):
    """Consulta de una tabla. Va en el cuerpo porque sus filtros son un objeto."""

    agrupar: list[str] = Field(
        [], description="Dimensiones del desglose, por ejemplo institucion. El periodo va siempre"
    )
    medidas: list[str] = Field([], description="Si se omiten, todas")
    filtros: dict[str, str | list[str]] = Field({}, examples=[{"institucion": "BBVA"}])
    desde: str | None = Field(None, description="AAAA-MM. Sin rango, el último periodo")
    hasta: str | None = None
    ordenar_por: str | None = Field(
        None, description="Medida que ordena, de mayor a menor; si no, la primera de `medidas`"
    )
    limite: int = Field(100, ge=1, le=10_000)
    desplazamiento: int = Field(0, ge=0)


def _cnbv(solicitud: Request) -> CNBV:
    cliente: CNBV = solicitud.app.state.cnbv
    return cliente


Cliente = Annotated[CNBV, Depends(_cnbv)]
Limite = Annotated[int, Query(ge=1, le=500)]
Desplazamiento = Annotated[int, Query(ge=0)]
Desde = Annotated[int, Query(ge=1, description="Continúa la lectura donde quedó `siguiente`")]
Caracteres = Annotated[int, Query(ge=500, le=200_000)]
Mes = Annotated[str | None, Query(description="AAAA-MM")]

general = APIRouter(tags=["General"])
datos = APIRouter(prefix="/datos", tags=["Datos financieros"])
emisoras = APIRouter(prefix="/emisoras", tags=["Emisoras"])
normas = APIRouter(prefix="/normas", tags=["Normatividad"])
registro = APIRouter(tags=["Entidades y sanciones"])
fondos = APIRouter(prefix="/fondos", tags=["Fondos de inversión"])
publicaciones = APIRouter(tags=["Publicaciones y glosario"])

# Las rutas son funciones síncronas a propósito: FastAPI las corre en su grupo de hilos y el cliente es seguro ahí.


@general.get("/estado")
def estado(cnbv: Cliente) -> EstadoLocal:
    """Qué hay descargado en el servidor."""
    return cnbv.estado()


# ── datos ──


@datos.get("/conjuntos")
def listar_conjuntos(
    cnbv: Cliente, texto: str | None = None, sector: str | None = None, familia: str | None = None
) -> list[ConjuntoResumen]:
    """Conjuntos disponibles, estén o no descargados."""
    return cnbv.datos.conjuntos(texto=texto, sector=sector, familia=familia)


@datos.get("/conjuntos/{conjunto}")
def describir_conjunto(cnbv: Cliente, conjunto: str) -> ConjuntoDetalle:
    """Periodos, temas, unidades, dimensiones, medidas, notas y fuentes."""
    return cnbv.datos.conjunto(conjunto)


@datos.post("/conjuntos/{conjunto}/sincronizacion")
def sincronizar_conjunto(cnbv: Cliente, conjunto: str, forzar: bool = False) -> EstadoSincronizacion:
    """Descarga o actualiza un conjunto. Responde al terminar; los más grandes tardan cerca de un minuto."""
    return cnbv.datos.sincronizar(conjunto, forzar=forzar)


@datos.get("/conjuntos/{conjunto}/conceptos")
def listar_conceptos(
    cnbv: Cliente,
    conjunto: str,
    texto: str | None = None,
    tema: str | None = None,
    limite: Limite = 50,
    desplazamiento: Desplazamiento = 0,
) -> ListaConceptos:
    """Conceptos de un conjunto de series."""
    return cnbv.datos.conceptos(conjunto, texto, tema=tema, limite=limite, desplazamiento=desplazamiento)


@datos.get("/conjuntos/{conjunto}/instituciones")
def listar_instituciones(
    cnbv: Cliente, conjunto: str, texto: str | None = None, limite: Limite = 100, desplazamiento: Desplazamiento = 0
) -> ListaInstituciones:
    """Instituciones de un conjunto de series, con los agregados que publica la CNBV."""
    return cnbv.datos.instituciones(conjunto, texto, limite=limite, desplazamiento=desplazamiento)


@datos.get("/conjuntos/{conjunto}/series")
def consultar_series(
    cnbv: Cliente,
    conjunto: str,
    concepto: Annotated[list[str], Query(description="Clave o nombre; se puede repetir")],
    institucion: Annotated[list[str], Query(description="Clave CASFIM o nombre; se puede repetir")],
    desde: Mes = None,
    hasta: Mes = None,
    ultimos: Annotated[int | None, Query(ge=1)] = None,
    tipo_saldo: str | None = None,
    flujo_mensual: Annotated[bool, Query(description="Convierte lo acumulado en el año a lo de cada mes")] = False,
) -> ResultadoSeries:
    """Series de tiempo de uno o varios conceptos e instituciones."""
    return cnbv.datos.serie(
        conjunto, concepto, institucion, desde=desde, hasta=hasta, ultimos=ultimos, tipo_saldo=tipo_saldo,
        flujo_mensual=flujo_mensual,
    )  # fmt: skip


@datos.get("/conjuntos/{conjunto}/comparacion")
def comparar_instituciones(
    cnbv: Cliente,
    conjunto: str,
    concepto: str,
    periodo: Mes = None,
    tipo_saldo: str | None = None,
    ascendente: bool = False,
    limite: Limite = 20,
) -> Comparacion:
    """Instituciones ordenadas por el valor de un concepto."""
    return cnbv.datos.comparar(
        conjunto, concepto, periodo=periodo, tipo_saldo=tipo_saldo, ascendente=ascendente, limite=limite
    )


@datos.post("/conjuntos/{conjunto}/tabla")
def consultar_tabla(cnbv: Cliente, conjunto: str, solicitud: SolicitudTabla) -> ResultadoTabla:
    """Agrupa y filtra un conjunto de tipo tabla."""
    return cnbv.datos.tabla(conjunto, **solicitud.model_dump())


@datos.get("/conjuntos/{conjunto}/dimensiones/{dimension}")
def listar_valores_dimension(cnbv: Cliente, conjunto: str, dimension: str, texto: str | None = None) -> list[str]:
    """Valores de una dimensión."""
    return cnbv.datos.valores(conjunto, dimension, texto)


@datos.get("/conjuntos/{conjunto}/archivo", response_class=FileResponse)
def descargar_parquet(
    cnbv: Cliente, conjunto: str, tabla: Literal["datos", "conceptos", "instituciones"] = "datos"
) -> FileResponse:
    """El conjunto completo en Parquet, para analizarlo con otra herramienta."""
    return FileResponse(
        cnbv.datos.archivo(conjunto, tabla),
        filename=f"{conjunto}.{tabla}.parquet",
        media_type="application/vnd.apache.parquet",
    )


# ── emisoras ──
# Las rutas fijas van antes de /{emisora}: «envios» y «valores» no son claves de pizarra.


@emisoras.get("")
def buscar_emisoras(
    cnbv: Cliente, texto: str | None = None, limite: Limite = 20, desplazamiento: Desplazamiento = 0
) -> ListaEmisoras:
    """Emisoras por clave de pizarra o nombre."""
    return cnbv.emisoras.buscar(texto, limite=limite, desplazamiento=desplazamiento)


@emisoras.get("/valores")
def listar_valores(
    cnbv: Cliente,
    emisora: str | None = None,
    instrumento: str | None = None,
    vigentes: bool = True,
    limite: Annotated[int, Query(ge=1, le=200)] = 25,
    desplazamiento: Desplazamiento = 0,
) -> ListaValores:
    """Valores inscritos en el Registro Nacional de Valores."""
    return cnbv.emisoras.valores(
        emisora, instrumento=instrumento, vigentes=vigentes, limite=limite, desplazamiento=desplazamiento
    )


@emisoras.get("/envios")
def listar_envios(
    cnbv: Cliente,
    emisora: str | None = None,
    tipo: Annotated[str | None, Query(description="eventos_relevantes, trimestral, anual…")] = None,
    desde: date | None = None,
    hasta: date | None = None,
    limite: Annotated[int, Query(ge=1, le=200)] = 20,
    desplazamiento: Desplazamiento = 0,
) -> ListaEnvios:
    """Eventos relevantes, reportes y avisos, del más reciente al más antiguo."""
    return cnbv.emisoras.envios(
        emisora, tipo=tipo, desde=desde, hasta=hasta, limite=limite, desplazamiento=desplazamiento
    )


@emisoras.get("/envios/{id_envio}")
def describir_envio(cnbv: Cliente, id_envio: str) -> DetalleEnvio:
    """Qué es un envío y qué archivo trae."""
    return cnbv.emisoras.envio(id_envio)


@emisoras.get("/envios/{id_envio}/texto")
def leer_envio(
    cnbv: Cliente, id_envio: str, desde: Desde = 1, maximo_caracteres: Caracteres = 20_000
) -> ContenidoEnvio:
    """Texto del archivo de un envío."""
    return cnbv.emisoras.leer(id_envio, desde=desde, maximo_caracteres=maximo_caracteres)


@emisoras.get("/envios/{id_envio}/archivo", response_class=FileResponse)
def descargar_envio(cnbv: Cliente, id_envio: str) -> FileResponse:
    """Archivo original de un envío."""
    ruta = cnbv.emisoras.adjunto(id_envio)
    return FileResponse(ruta, filename=ruta.name)


EstadosPedidos = Annotated[list[str] | None, Query(description="Clave del estado; se puede repetir")]
DesdeColumna = Annotated[int, Query(ge=1, description="Continúa un estado con muchas columnas; pide solo ese estado")]


@emisoras.get("/envios/{id_envio}/estados")
def leer_estados_envio(
    cnbv: Cliente,
    id_envio: str,
    estado: EstadosPedidos = None,
    omitir_ceros: bool = False,
    desde_columna: DesdeColumna = 1,
) -> ReporteXBRL:
    """Estados financieros de un envío XBRL."""
    return cnbv.emisoras.reporte(
        id_envio=id_envio, estados=estado or ESTADOS_PRINCIPALES, omitir_ceros=omitir_ceros, desde_columna=desde_columna
    )


@emisoras.get("/{emisora}")
def describir_emisora(cnbv: Cliente, emisora: str) -> FichaEmisora:
    """Ficha registral de una emisora."""
    return cnbv.emisoras.ficha(emisora)


@emisoras.get("/{emisora}/estados")
def leer_estados(
    cnbv: Cliente,
    emisora: str,
    trimestre: Annotated[str | None, Query(description="AAAA-T; si se omite, el más reciente")] = None,
    estado: EstadosPedidos = None,
    omitir_ceros: bool = False,
    desde_columna: DesdeColumna = 1,
) -> ReporteXBRL:
    """Estados financieros del reporte trimestral."""
    return cnbv.emisoras.reporte(
        emisora,
        trimestre=trimestre,
        estados=estado or ESTADOS_PRINCIPALES,
        omitir_ceros=omitir_ceros,
        desde_columna=desde_columna,
    )


# ── fondos ──


@fondos.get("/documentos")
def listar_documentos_fondos(
    cnbv: Cliente,
    fondo: Annotated[str | None, Query(description="Clave de pizarra, nombre o id")] = None,
    limite: Limite = 20,
    desplazamiento: Desplazamiento = 0,
) -> ListaDocumentosFondo:
    """Prospectos y documentos de información clave, del más reciente al más antiguo."""
    return cnbv.fondos.documentos(fondo, limite=limite, desplazamiento=desplazamiento)


@fondos.get("/documentos/{id_documento}/texto")
def leer_documento_fondo(
    cnbv: Cliente, id_documento: str, desde: Desde = 1, maximo_caracteres: Caracteres = 20_000
) -> ContenidoDocumentoFondo:
    """Texto de un documento, por páginas."""
    return cnbv.fondos.leer(id_documento, desde=desde, maximo_caracteres=maximo_caracteres)


@fondos.get("/documentos/{id_documento}/archivo", response_class=FileResponse)
def descargar_documento_fondo(cnbv: Cliente, id_documento: str) -> FileResponse:
    """Archivo original."""
    ruta = cnbv.fondos.archivo(id_documento)
    return FileResponse(ruta, filename=ruta.name)


# ── normatividad ──


@normas.get("")
def listar_normas(
    cnbv: Cliente,
    texto: str | None = None,
    coleccion: Literal["norma", "reforma", "anexo"] = "norma",
    tipo: str | None = None,
    sector: str | None = None,
    limite: Limite = 20,
    desplazamiento: Desplazamiento = 0,
) -> ListaNormas:
    """Catálogo de normas, reformas y anexos."""
    return cnbv.normatividad.documentos(
        texto, coleccion=coleccion, tipo=tipo, sector=sector, limite=limite, desplazamiento=desplazamiento
    )


@normas.get("/busqueda")
def buscar_en_normas(
    cnbv: Cliente,
    consulta: str,
    documento: Annotated[str | None, Query(description="Id o siglas de una norma")] = None,
    sector: str | None = None,
    incluir_transitorios: bool = False,
    limite: Annotated[int, Query(ge=1, le=100)] = 10,
    desplazamiento: Desplazamiento = 0,
) -> ResultadoBusqueda:
    """Artículos que tratan de un tema."""
    return cnbv.normatividad.buscar(
        consulta, documento=documento, sector=sector, incluir_transitorios=incluir_transitorios, limite=limite,
        desplazamiento=desplazamiento,
    )  # fmt: skip


@normas.post("/sincronizacion")
def sincronizar_normas(cnbv: Cliente, forzar: bool = False) -> EstadoIndice:
    """Descarga e indexa las normas nuevas o reformadas."""
    return cnbv.normatividad.sincronizar(forzar=forzar)


@normas.get("/{documento}")
def describir_norma(cnbv: Cliente, documento: str) -> DetalleNorma:
    """Una norma con su índice, sus reformas y sus anexos."""
    return cnbv.normatividad.documento(documento)


@normas.get("/{documento}/texto")
def leer_norma(
    cnbv: Cliente,
    documento: str,
    seccion: Annotated[str | None, Query(description="Artículo o numeral, por ejemplo 2 Bis 5")] = None,
    desde: Desde = 1,
    maximo_caracteres: Caracteres = 20_000,
) -> TextoNorma:
    """Texto vigente de un artículo, o de la norma desde el inicio."""
    return cnbv.normatividad.leer(documento, seccion, desde=desde, maximo_caracteres=maximo_caracteres)


@normas.get("/{documento}/historial")
def historial_norma(cnbv: Cliente, documento: str, seccion: str | None = None) -> HistorialNorma:
    """Reformas de una norma o de un artículo."""
    return cnbv.normatividad.historial(documento, seccion)


@normas.get("/{documento}/archivo", response_class=FileResponse)
def descargar_norma(cnbv: Cliente, documento: str) -> FileResponse:
    """PDF original."""
    ruta = cnbv.normatividad.archivo(documento)
    return FileResponse(ruta, filename=ruta.name, media_type="application/pdf")


# ── padrón y sanciones ──


@registro.get("/entidades")
def buscar_entidades(
    cnbv: Cliente,
    texto: Annotated[str | None, Query(description="Nombre, nombre corto o clave CASFIM")] = None,
    sector: str | None = None,
    limite: Limite = 20,
    desplazamiento: Desplazamiento = 0,
) -> ListaEntidades:
    """Padrón de entidades supervisadas."""
    return cnbv.registro.entidades(texto, sector=sector, limite=limite, desplazamiento=desplazamiento)


@registro.get("/entidades/{clave}")
def describir_entidad(cnbv: Cliente, clave: str) -> DetalleEntidad:
    """Una entidad por su clave CASFIM, con el grupo al que pertenece."""
    return cnbv.registro.entidad(clave)


@registro.get("/sanciones")
def buscar_sanciones(
    cnbv: Cliente,
    texto: Annotated[str | None, Query(description="Sancionado o conducta")] = None,
    sector: str | None = None,
    tipo: str | None = None,
    desde: date | None = None,
    hasta: date | None = None,
    monto_minimo: Annotated[float | None, Query(ge=0)] = None,
    ordenar_por: Literal["fecha", "monto"] = "fecha",
    limite: Limite = 20,
    desplazamiento: Desplazamiento = 0,
) -> ListaSanciones:
    """Sanciones impuestas, con su monto total."""
    return cnbv.registro.sanciones(
        texto, sector=sector, tipo=tipo, desde=desde, hasta=hasta, monto_minimo=monto_minimo, ordenar_por=ordenar_por,
        limite=limite, desplazamiento=desplazamiento,
    )  # fmt: skip


# ── publicaciones y glosario ──


@publicaciones.get("/publicaciones")
def buscar_publicaciones(
    cnbv: Cliente,
    texto: str | None = None,
    sector: str | None = None,
    tema: str | None = None,
    ano: Annotated[int | None, Query(ge=1990, le=2100)] = None,
    limite: Limite = 20,
    desplazamiento: Desplazamiento = 0,
) -> ListaPublicaciones:
    """Boletines, reportes y series del Portafolio de Información."""
    return cnbv.publicaciones.buscar(
        texto, sector=sector, tema=tema, ano=ano, limite=limite, desplazamiento=desplazamiento
    )


@publicaciones.get("/publicaciones/{id_publicacion}/texto")
def leer_publicacion(
    cnbv: Cliente, id_publicacion: str, desde: Desde = 1, maximo_caracteres: Caracteres = 20_000
) -> ContenidoPublicacion:
    """Texto de una publicación, por páginas o partes."""
    return cnbv.publicaciones.leer(id_publicacion, desde=desde, maximo_caracteres=maximo_caracteres)


@publicaciones.get("/publicaciones/{id_publicacion}/archivo", response_class=FileResponse)
def descargar_publicacion(cnbv: Cliente, id_publicacion: str) -> FileResponse:
    """Archivo original."""
    ruta = cnbv.publicaciones.archivo(id_publicacion)
    return FileResponse(ruta, filename=cnbv.publicaciones.publicacion(id_publicacion).nombre)


@publicaciones.get("/glosario")
def consultar_glosario(
    cnbv: Cliente, texto: str | None = None, limite: Limite = 20, desplazamiento: Desplazamiento = 0
) -> ListaTerminos:
    """Definiciones oficiales."""
    return cnbv.glosario.consultar(texto, limite=limite, desplazamiento=desplazamiento)


# ── aplicación ──


def crear_api(cnbv: CNBV | None = None) -> FastAPI:
    """Arma la aplicación. Sin cliente, crea uno con la configuración del entorno y lo cierra al apagar."""

    @asynccontextmanager
    async def ciclo(app: FastAPI) -> AsyncIterator[None]:
        app.state.cnbv = cnbv or CNBV()
        yield
        if cnbv is None:
            app.state.cnbv.cerrar()

    respuestas: dict[int | str, dict[str, Any]] = {
        estado: {"model": Problema, "description": texto, "content": {"application/problem+json": {}}}
        for estado, texto in (
            (404, "No existe"),
            (409, "Hay que sincronizar el conjunto primero"),
            (413, "La consulta es demasiado grande"),
            (422, "Parámetro inválido"),
            (502, "La fuente cambió de formato"),
            (503, "La CNBV no responde"),
        )
    }
    app = FastAPI(
        title="API de datos públicos de la CNBV",
        version=__version__,
        description="Información financiera, emisoras, normatividad, padrón y sanciones. No es un servicio oficial.",
        lifespan=ciclo,
        responses=respuestas,
    )
    for rutas in (general, datos, emisoras, fondos, normas, registro, publicaciones):
        app.include_router(rutas, prefix="/v1")

    @app.get("/", include_in_schema=False)
    def inicio() -> RedirectResponse:
        return RedirectResponse("/docs")

    @app.get("/salud", include_in_schema=False)
    def salud() -> dict[str, str]:
        return {"estado": "ok", "version": __version__}

    @app.exception_handler(ErrorCNBV)
    async def error_anticipado(_: Request, error: ErrorCNBV) -> JSONResponse:
        return _problema(
            error.codigo, _TITULOS.get(error.codigo, "Error"), error.estado_http, error.mensaje, error.sugerencia,
            error.detalles or None,
        )  # fmt: skip

    @app.exception_handler(RequestValidationError)
    async def solicitud_invalida(_: Request, error: RequestValidationError) -> JSONResponse:
        errores = [{"campo": ".".join(map(str, e["loc"][1:])), "problema": e["msg"]} for e in error.errors()]
        detalle = "; ".join(f"{e['campo']}: {e['problema']}" for e in errores)
        return _problema("parametro_invalido", _TITULOS["parametro_invalido"], 422, detalle, None, {"errores": errores})

    @app.exception_handler(HTTPException)
    async def error_http(_: Request, error: HTTPException) -> JSONResponse:
        titulo = "No existe esa ruta" if error.status_code == 404 else "Error"
        return _problema("http", titulo, error.status_code, str(error.detail), "Consulta /docs.", None)

    @app.exception_handler(Exception)
    async def error_imprevisto(_: Request, error: Exception) -> JSONResponse:
        # El detalle queda en la bitácora del servidor: puede traer rutas del equipo.
        return _problema("interno", "Error interno", 500, f"Falla no prevista ({type(error).__name__}).", None, None)

    return app


_TITULOS = {
    "parametro_invalido": "Parámetro inválido",
    "no_encontrado": "No existe",
    "datos_no_sincronizados": "Faltan datos en el servidor",
    "limite_excedido": "Consulta demasiado grande",
    "fuente_no_disponible": "La CNBV no responde",
    "formato_inesperado": "La fuente cambió de formato",
}


def _problema(
    tipo: str, titulo: str, estado: int, detalle: str, sugerencia: str | None, detalles: dict[str, Any] | None
) -> JSONResponse:
    if estado >= 500:
        bitacora.error("%s: %s", tipo, detalle)
    problema = Problema(
        type=tipo, title=titulo, status=estado, detail=detalle, sugerencia=sugerencia, detalles=detalles
    )
    return JSONResponse(
        jsonable_encoder(problema, exclude_none=True), status_code=estado, media_type="application/problem+json"
    )
