"""Línea de comandos."""

from __future__ import annotations

import json
import logging
import shutil
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Any

import duckdb
import typer
from pydantic import BaseModel
from rich.console import Console
from rich.table import Table

from cnbv._version import __version__
from cnbv.cliente import CNBV
from cnbv.datos.servicio import CONJUNTOS
from cnbv.emisoras.servicio import ESTADOS_PRINCIPALES
from cnbv.errores import ErrorCNBV, ParametroInvalido

app = typer.Typer(no_args_is_help=True, help="Datos públicos de la CNBV.", pretty_exceptions_enable=False)
datos = typer.Typer(no_args_is_help=True, help="Series y tablas de las instituciones financieras.")
emisoras = typer.Typer(no_args_is_help=True, help="Emisoras de valores: registro, envíos y estados financieros.")
normas = typer.Typer(no_args_is_help=True, help="Leyes, disposiciones y circulares.")
app.add_typer(datos, name="datos")
app.add_typer(emisoras, name="emisoras")
app.add_typer(normas, name="normas")

_salida = Console()
_errores = Console(stderr=True)
_en_json = False

Limite = Annotated[int, typer.Option(min=1, max=1000, help="Máximo de renglones.")]
Texto = Annotated[str | None, typer.Argument(help="Palabras que buscar.")]


def _version(pedida: bool) -> None:
    if pedida:
        typer.echo(__version__)
        raise typer.Exit


@app.callback()
def _principal(
    en_json: Annotated[bool, typer.Option("--json", help="Devuelve la respuesta completa en JSON.")] = False,
    detallado: Annotated[bool, typer.Option("--detallado", help="Muestra cada solicitud a la CNBV.")] = False,
    _: Annotated[bool, typer.Option("--version", callback=_version, is_eager=True)] = False,
) -> None:
    global _en_json
    _en_json = en_json
    logging.basicConfig(level=logging.INFO if detallado else logging.WARNING, format="%(name)s: %(message)s")


@contextmanager
def _cliente() -> Iterator[CNBV]:
    try:
        with CNBV() as cnbv:
            yield cnbv
    except ErrorCNBV as error:
        _errores.print(f"Error: {error.mensaje}", style="red", markup=False)
        if error.sugerencia:
            _errores.print(error.sugerencia, markup=False)
        raise typer.Exit(1) from None


def _mostrar(respuesta: BaseModel | Sequence[BaseModel], tabla: Callable[[], None]) -> None:
    if not _en_json:
        tabla()
    elif isinstance(respuesta, BaseModel):
        typer.echo(respuesta.model_dump_json(indent=2))
    else:
        typer.echo(json.dumps([r.model_dump(mode="json") for r in respuesta], ensure_ascii=False, indent=2))


_COLUMNAS = 6
"""Columnas de un estado financiero que se leen bien en una terminal; las demás van en otra tabla, abajo."""


def _tabla(columnas: Sequence[str], filas: Sequence[Sequence[Any]], pie: str = "") -> None:
    tabla = Table(box=None, header_style="bold", pad_edge=False)
    numericas = {i for i in range(len(columnas)) if any(isinstance(f[i], int | float) for f in filas)}
    for i, columna in enumerate(columnas):
        tabla.add_column(_celda(columna), justify="right" if i in numericas else "left", overflow="fold")
    for fila in filas:
        tabla.add_row(*(_celda(v) for v in fila))
    _salida.print(tabla)
    if pie:
        _salida.print(pie, style="dim", markup=False)


def _celda(valor: Any) -> str:
    if valor is None:
        return "—"
    if isinstance(valor, float):
        return f"{valor:,.4f}".rstrip("0").rstrip(".") if abs(valor) < 1000 else f"{valor:,.0f}"
    return str(valor).replace("[", r"\[")


def _fecha(valor: datetime | None) -> date | None:
    return valor.date() if valor else None


# ── generales ──


@app.command()
def estado() -> None:
    """Qué hay descargado en este equipo."""
    with _cliente() as cnbv:
        e = cnbv.estado()
        n = e.normatividad
        filas = [
            ("Versión", e.version),
            ("Directorio", e.directorio),
            ("Conjuntos en disco", f"{len(e.conjuntos_en_disco)} de {e.conjuntos_disponibles}"),
            ("Normas indexadas", f"{n.documentos} ({n.normas_publicadas} publicadas), {n.pasajes} pasajes"),
            ("Descarga automática", f"hasta {e.descarga_automatica_mb:g} MB"),
        ]
        _mostrar(e, lambda: _tabla(("", ""), filas))


@app.command()
def sincronizar(
    ids: Annotated[list[str] | None, typer.Argument(help="Conjuntos, o «normatividad».")] = None,
    todo: Annotated[
        bool, typer.Option("--todo", help="Todos los conjuntos y la normatividad (cerca de 1 GB).")
    ] = False,
    en_disco: Annotated[bool, typer.Option("--en-disco", help="Actualiza lo que ya está descargado.")] = False,
    forzar: Annotated[bool, typer.Option(help="Vuelve a descargar aunque no haya cambios.")] = False,
) -> None:
    """Descarga conjuntos de datos y normatividad. Solo baja lo que cambió."""
    fallas = 0
    with _cliente() as cnbv:
        pedidos = list(ids or [])
        if todo:
            pedidos = [*CONJUNTOS, "normatividad"]
        elif en_disco:
            local = cnbv.estado()
            pedidos = [*local.conjuntos_en_disco, *(["normatividad"] if local.normatividad.documentos else [])]
        elif not pedidos:
            raise typer.BadParameter("Indica qué sincronizar, o usa --todo o --en-disco.")
        for id_ in pedidos:
            try:
                resultado = cnbv.sincronizar(id_, forzar=forzar)
            except ErrorCNBV as error:  # Un conjunto que falla no detiene a los demás.
                fallas += 1
                _errores.print(f"✗ {id_}: {error}", markup=False)
                continue
            typer.echo(resultado.model_dump_json() if _en_json else f"✓ {id_}")
    if fallas:
        raise typer.Exit(1)


@app.command()
def glosario(texto: Texto = None, limite: Limite = 10) -> None:
    """Definiciones oficiales."""
    with _cliente() as cnbv:
        r = cnbv.glosario.consultar(texto, limite=limite)
        _mostrar(r, lambda: _tabla(("Término", "Definición"), [(t.termino, t.definicion) for t in r.terminos]))


@app.command()
def entidades(texto: Texto = None, sector: Annotated[str | None, typer.Option()] = None, limite: Limite = 20) -> None:
    """Padrón de entidades supervisadas."""
    with _cliente() as cnbv:
        r = cnbv.registro.entidades(texto, sector=sector, limite=limite)
        filas = [(e.clave, e.nombre_corto, e.nombre, e.sector) for e in r.entidades]
        _mostrar(r, lambda: _tabla(("CASFIM", "Corto", "Nombre", "Sector"), filas, f"{r.pagina.total} entidades"))


@app.command()
def sanciones(
    texto: Texto = None,
    sector: Annotated[str | None, typer.Option()] = None,
    desde: Annotated[datetime | None, typer.Option(formats=["%Y-%m-%d"])] = None,
    hasta: Annotated[datetime | None, typer.Option(formats=["%Y-%m-%d"])] = None,
    ordenar_por: Annotated[str, typer.Option(help="fecha o monto")] = "fecha",
    limite: Limite = 20,
) -> None:
    """Sanciones impuestas."""
    with _cliente() as cnbv:
        r = cnbv.registro.sanciones(
            texto, sector=sector, desde=_fecha(desde), hasta=_fecha(hasta), ordenar_por=ordenar_por, limite=limite
        )
        filas = [(s.impuesta, s.sancionado, s.monto, s.conducta) for s in r.sanciones]
        pie = f"{r.pagina.total} sanciones por ${r.monto_total:,.2f}. La base llega al {r.ultima_impuesta}."
        _mostrar(r, lambda: _tabla(("Impuesta", "Sancionado", "Monto", "Conducta"), filas, pie))


@app.command()
def publicaciones(
    texto: Texto = None,
    sector: Annotated[str | None, typer.Option()] = None,
    tema: Annotated[str | None, typer.Option()] = None,
    ano: Annotated[int | None, typer.Option()] = None,
    descargar: Annotated[str | None, typer.Option(help="Id de la publicación que se guarda aquí.")] = None,
    limite: Limite = 20,
) -> None:
    """Boletines, reportes y series en Excel o PDF."""
    with _cliente() as cnbv:
        if descargar:
            nombre = cnbv.publicaciones.publicacion(descargar).nombre
            shutil.copyfile(cnbv.publicaciones.archivo(descargar), Path(nombre).name)
            typer.echo(Path(nombre).name)
            return
        r = cnbv.publicaciones.buscar(texto, sector=sector, tema=tema, ano=ano, limite=limite)
        filas = [(p.id, p.periodo, p.sector, p.tema, p.nombre) for p in r.publicaciones]
        _mostrar(r, lambda: _tabla(("Id", "Periodo", "Sector", "Tema", "Archivo"), filas, f"{r.pagina.total} en total"))


# ── datos ──


@datos.command("conjuntos")
def datos_conjuntos(
    texto: Texto = None,
    sector: Annotated[str | None, typer.Option()] = None,
    familia: Annotated[str | None, typer.Option()] = None,
) -> None:
    """Conjuntos de datos disponibles."""
    with _cliente() as cnbv:
        r = cnbv.datos.conjuntos(texto=texto, sector=sector, familia=familia)
        filas = [(c.id, c.titulo, c.periodo_final or f"~{c.descarga_mb:g} MB") for c in r]
        _mostrar(r, lambda: _tabla(("Id", "Título", "Hasta / descarga"), filas))


@datos.command("conceptos")
def datos_conceptos(conjunto: str, texto: Texto = None, limite: Limite = 30) -> None:
    """Conceptos de un conjunto."""
    with _cliente() as cnbv:
        r = cnbv.datos.conceptos(conjunto, texto, limite=limite)
        filas = [(c.id, c.ruta, c.tema, c.unidad) for c in r.conceptos]
        _mostrar(r, lambda: _tabla(("Id", "Concepto", "Tema", "Unidad"), filas, f"{r.pagina.total} en total"))


@datos.command("serie")
def datos_serie(
    conjunto: str,
    concepto: Annotated[list[str], typer.Option("--concepto", "-c", help="Clave o nombre; se puede repetir.")],
    institucion: Annotated[list[str], typer.Option("--institucion", "-i", help="Clave o nombre; se puede repetir.")],
    desde: Annotated[str | None, typer.Option(help="AAAA-MM")] = None,
    hasta: Annotated[str | None, typer.Option(help="AAAA-MM")] = None,
    ultimos: Annotated[int | None, typer.Option(min=1, help="Solo los periodos más recientes.")] = None,
    flujo_mensual: Annotated[bool, typer.Option(help="Convierte lo acumulado en el año a lo de cada mes.")] = False,
) -> None:
    """Series de tiempo."""
    with _cliente() as cnbv:
        r = cnbv.datos.serie(
            conjunto, concepto, institucion, desde=desde, hasta=hasta, ultimos=ultimos, flujo_mensual=flujo_mensual
        )
        filas = [
            (p.periodo, s.institucion.nombre, s.concepto.descripcion, p.valor, s.concepto.unidad)
            for s in r.series
            for p in s.puntos
        ]
        columnas = ("Periodo", "Institución", "Concepto", "Valor", "Unidad")
        pie = f"Fuente: {r.fuente.nombre}, actualizada {_fecha(r.fuente.actualizado)}."
        _mostrar(r, lambda: _tabla(columnas, filas, pie))


@datos.command("comparar")
def datos_comparar(
    conjunto: str,
    concepto: str,
    periodo: Annotated[str | None, typer.Option(help="AAAA-MM")] = None,
    limite: Limite = 20,
) -> None:
    """Instituciones ordenadas por un concepto."""
    with _cliente() as cnbv:
        r = cnbv.datos.comparar(conjunto, concepto, periodo=periodo, limite=limite)
        filas = [(p.lugar, p.institucion.nombre, p.valor) for p in r.instituciones]
        pie = f"{r.concepto.ruta} ({r.concepto.unidad}), {r.periodo}. {r.con_dato} instituciones con dato."
        _mostrar(r, lambda: _tabla(("Lugar", "Institución", "Valor"), filas, pie))


@datos.command("exportar")
def datos_exportar(
    conjunto: str, destino: Path, tabla: Annotated[str, typer.Option(help="datos, conceptos o instituciones")] = "datos"
) -> None:
    """Copia un conjunto completo en Parquet o CSV, según la extensión del destino."""
    with _cliente() as cnbv:
        if destino.suffix.lower() not in (".parquet", ".csv"):
            raise ParametroInvalido(f"No se puede exportar a {destino.name!r}.", sugerencia="Usa .parquet o .csv.")
        origen = cnbv.datos.archivo(conjunto, tabla)
        if destino.suffix.lower() == ".parquet":
            shutil.copyfile(origen, destino)
        else:
            duckdb.read_parquet(str(origen)).write_csv(str(destino), header=True)
        typer.echo(destino)


# ── emisoras ──


@emisoras.command("buscar")
def emisoras_buscar(texto: Texto = None, limite: Limite = 20) -> None:
    """Emisoras por clave o nombre."""
    with _cliente() as cnbv:
        r = cnbv.emisoras.buscar(texto, limite=limite)
        filas = [(e.clave, e.nombre, "sí" if e.publica_envios else "no") for e in r.emisoras]
        _mostrar(r, lambda: _tabla(("Clave", "Nombre", "Publica envíos"), filas, f"{r.pagina.total} en total"))


@emisoras.command("envios")
def emisoras_envios(
    emisora: Annotated[str | None, typer.Argument()] = None,
    tipo: Annotated[str | None, typer.Option(help="eventos_relevantes, trimestral, anual…")] = None,
    limite: Limite = 20,
) -> None:
    """Eventos relevantes, reportes y avisos."""
    with _cliente() as cnbv:
        r = cnbv.emisoras.envios(emisora, tipo=tipo, limite=limite)
        filas = [(e.id, e.fecha and f"{e.fecha:%Y-%m-%d %H:%M}", e.clave_emisora, e.asunto) for e in r.envios]
        _mostrar(r, lambda: _tabla(("Id", "Fecha", "Emisora", "Asunto"), filas, f"{r.pagina.total} en total"))


@emisoras.command("leer")
def emisoras_leer(envio: str, desde: Annotated[int, typer.Option(min=1)] = 1) -> None:
    """Texto de un envío."""
    with _cliente() as cnbv:
        r = cnbv.emisoras.leer(envio, desde=desde)
        _mostrar(r, lambda: typer.echo(r.contenido.texto))


@emisoras.command("reporte")
def emisoras_reporte(
    emisora: str,
    trimestre: Annotated[str | None, typer.Option(help="AAAA-T, por ejemplo 2026-3")] = None,
    estado: Annotated[list[str] | None, typer.Option(help="Clave del estado; se puede repetir.")] = None,
    desde_columna: Annotated[int, typer.Option(min=1, help="Continúa un estado con muchas columnas.")] = 1,
) -> None:
    """Estados financieros del reporte trimestral (XBRL)."""
    with _cliente() as cnbv:
        r = cnbv.emisoras.reporte(
            emisora,
            trimestre=trimestre,
            estados=estado or ESTADOS_PRINCIPALES,
            omitir_ceros=not _en_json,
            desde_columna=desde_columna,
        )

        def imprimir() -> None:
            for e in r.estados:
                columnas = [
                    "\n".join([str(c.fin) if c.inicio is None else f"{c.inicio} a {c.fin}", *c.dimensiones.values()])
                    for c in e.columnas
                ]
                vacia = [None] * len(columnas)
                _salida.print(f"\n{e.titulo} ({r.moneda})", style="bold", markup=False)
                for i in range(0, len(columnas), _COLUMNAS):
                    filas = [
                        ("  " * f.nivel + f.etiqueta, *(f.valores or vacia)[i : i + _COLUMNAS])
                        for f in e.renglones
                        if not f.valores or any(v is not None for v in f.valores[i : i + _COLUMNAS])
                    ]
                    _tabla(("", *columnas[i : i + _COLUMNAS]), filas)
                if e.siguiente_columna:
                    _salida.print(
                        f"Son {e.columnas_totales} columnas: sigue con --estado {e.clave}"
                        f" --desde-columna {e.siguiente_columna}."
                    )

        _mostrar(r, imprimir)


@emisoras.command("fondos")
def emisoras_fondos(
    fondo: Annotated[str | None, typer.Argument(help="Clave de pizarra, nombre o id.")] = None,
    descargar: Annotated[str | None, typer.Option(help="Id del documento que se guarda en la carpeta actual.")] = None,
    limite: Limite = 20,
) -> None:
    """Prospectos y documentos clave de los fondos de inversión."""
    with _cliente() as cnbv:
        if descargar:
            origen = cnbv.fondos.archivo(descargar)
            shutil.copyfile(origen, origen.name)
            _salida.print(origen.name, markup=False)
            return
        r = cnbv.fondos.documentos(fondo, limite=limite)
        filas = [(d.id, d.fecha, d.fondo, d.tipo.split(" final")[0], d.nombre) for d in r.documentos]
        _mostrar(r, lambda: _tabla(("Id", "Fecha", "Fondo", "Tipo", "Nombre"), filas, f"{r.pagina.total} en total"))


# ── normatividad ──


@normas.command("lista")
def normas_lista(
    texto: Texto = None, sector: Annotated[str | None, typer.Option()] = None, limite: Limite = 30
) -> None:
    """Normas vigentes que publica la CNBV."""
    with _cliente() as cnbv:
        r = cnbv.normatividad.documentos(texto, sector=sector, limite=limite)
        filas = [(n.id, n.siglas, n.tipo, n.fecha, n.titulo) for n in r.normas]
        _mostrar(r, lambda: _tabla(("Id", "Siglas", "Tipo", "DOF", "Título"), filas, f"{r.pagina.total} en total"))


@normas.command("buscar")
def normas_buscar(
    consulta: str,
    documento: Annotated[str | None, typer.Option("--en", help="Id o siglas de una norma.")] = None,
    limite: Limite = 8,
) -> None:
    """Pasajes de la normatividad."""
    with _cliente() as cnbv:
        r = cnbv.normatividad.buscar(consulta, documento=documento, limite=limite)

        def imprimir() -> None:
            for h in r.hallazgos:
                _salida.print(f"{h.titulo}, {h.seccion}", style="bold", markup=False)
                _salida.print(f"{h.extracto}\n{h.url}\n", markup=False)

        _mostrar(r, imprimir)


@normas.command("leer")
def normas_leer(
    documento: str,
    seccion: Annotated[str | None, typer.Argument(help="Artículo o numeral.")] = None,
    desde: Annotated[int, typer.Option(min=1)] = 1,
) -> None:
    """Texto de un artículo, o de la norma desde el inicio."""
    with _cliente() as cnbv:
        r = cnbv.normatividad.leer(documento, seccion, desde=desde)

        def imprimir() -> None:
            _salida.print(f"{r.titulo}, {r.seccion} (versión del {r.version})", style="bold", markup=False)
            typer.echo(r.texto)
            for c in r.cambios:
                _salida.print(f"({c.marca}) {c.descripcion}", style="dim", markup=False)

        _mostrar(r, imprimir)


# ── servidores ──

_LOCALES = ["127.0.0.1", "localhost"]


@app.command()
def api(
    direccion: Annotated[str, typer.Option(help="Dirección donde escucha.")] = "127.0.0.1",
    puerto: Annotated[int, typer.Option()] = 8000,
) -> None:
    """Inicia la API REST."""
    try:
        import uvicorn
        from starlette.middleware.trustedhost import TrustedHostMiddleware

        from cnbv.api import crear_api
    except ImportError as error:
        raise _falta("api", error) from None
    servidor = crear_api()
    if direccion in _LOCALES:
        # Así una página web ajena no puede usar la API de quien la visita. El SDK de MCP ya hace lo mismo.
        servidor.add_middleware(TrustedHostMiddleware, allowed_hosts=_LOCALES)
    uvicorn.run(servidor, host=direccion, port=puerto)


@app.command()
def mcp(
    transporte: Annotated[str, typer.Option(help="stdio o http")] = "stdio",
    direccion: Annotated[str, typer.Option(help="Dirección donde escucha con http.")] = "127.0.0.1",
    puerto: Annotated[int, typer.Option()] = 8001,
    superficies: Annotated[
        str | None,
        typer.Option(
            help="Grupos de herramientas, separados por comas: datos,emisoras,normatividad,registro,publicaciones"
        ),
    ] = None,
) -> None:
    """Inicia el servidor MCP."""
    if transporte not in ("stdio", "http"):
        raise typer.BadParameter("Usa stdio o http.", param_hint="--transporte")
    try:
        from cnbv.servidor_mcp import crear_servidor
    except ImportError as error:
        raise _falta("mcp", error) from None
    # En stdio la salida estándar es el protocolo: los registros van siempre a stderr.
    logging.basicConfig(stream=sys.stderr)
    try:
        servidor = crear_servidor(superficies=superficies.split(",") if superficies else None)
    except ErrorCNBV as error:
        raise typer.BadParameter(str(error), param_hint="--superficies") from None
    if transporte == "stdio":
        servidor.run(transport="stdio")
    else:
        servidor.run(transport="streamable-http", host=direccion, port=puerto, stateless_http=True, json_response=True)


def _falta(extra: str, error: ImportError) -> typer.Exit:
    _errores.print(f"Falta {error.name}. Instala: pip install 'cnbv-data[{extra}]'", markup=False)
    return typer.Exit(1)


if __name__ == "__main__":
    app()
