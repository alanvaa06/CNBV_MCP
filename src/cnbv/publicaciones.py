"""Publicaciones del portafolio de información: boletines, reportes de capitalización, fichas y series en Excel."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote

from pydantic import Field

from cnbv import sharepoint
from cnbv.cache import Cache
from cnbv.configuracion import Configuracion
from cnbv.documentos import FragmentoTexto, fragmentar, leer_partes
from cnbv.errores import NoEncontrado
from cnbv.modelos import Fuente, Modelo, Pagina
from cnbv.texto import buscar, elegir, normalizar
from cnbv.transporte import Transporte, escribir_atomico

SITIO = "https://portafolioinfo.cnbv.gob.mx"
_BIBLIOTECA = "PortafolioInformacion"
_VIGENCIA = timedelta(hours=6)
_MESES = {
    m: n for n, m in enumerate(
        ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
         "noviembre", "diciembre"), 1)
}  # fmt: skip


class Publicacion(Modelo):
    id: str
    nombre: str = Field(description="Nombre del archivo")
    sector: str | None
    tema: str | None
    subtema: str | None
    periodo: str | None = Field(description="AAAA-MM, o AAAA si la CNBV no indica el mes")
    formato: str
    bytes: int
    url: str


class ListaPublicaciones(Modelo):
    publicaciones: list[Publicacion]
    por_tema: dict[str, int] = Field(description="Cuántas de las encontradas hay de cada tema")
    pagina: Pagina
    fuente: Fuente


class ContenidoPublicacion(Modelo):
    publicacion: Publicacion
    contenido: FragmentoTexto
    fuente: Fuente


class Publicaciones:
    def __init__(self, configuracion: Configuracion, transporte: Transporte, cache: Cache) -> None:
        self._directorio = configuracion.directorio / "archivos" / "publicaciones"
        self._transporte = transporte
        self._cache = cache

    def buscar(
        self,
        texto: str | None = None,
        *,
        sector: str | None = None,
        tema: str | None = None,
        ano: int | None = None,
        limite: int = 20,
        desplazamiento: int = 0,
    ) -> ListaPublicaciones:
        """Publicaciones de la más reciente a la más antigua."""
        guardado = self._cache.obtener("publicaciones/1", _VIGENCIA, self._leer_catalogo)
        filas: list[dict[str, Any]] = guardado.valor
        for campo, pedido in (("sector", sector), ("tema", tema)):
            if pedido:
                validas = elegir(pedido, (f[campo] for f in filas if f[campo]), campo)
                filas = [f for f in filas if f[campo] in validas]
        if ano:
            filas = [f for f in filas if (f["periodo"] or "").startswith(str(ano))]
        if texto:
            filas = buscar(
                texto, filas, lambda f: " ".join(str(f[c] or "") for c in ("nombre", "sector", "tema", "subtema"))
            )
        filas = sorted(filas, key=lambda f: (f["periodo"] or "", f["modificado"]), reverse=True)
        cuenta: dict[str, int] = {}
        for f in filas:
            cuenta[f["tema"] or "Sin tema"] = cuenta.get(f["tema"] or "Sin tema", 0) + 1
        pagina = filas[desplazamiento : desplazamiento + limite]
        return ListaPublicaciones(
            publicaciones=[Publicacion.model_validate(f) for f in pagina],
            por_tema=dict(sorted(cuenta.items(), key=lambda c: -c[1])),
            pagina=Pagina.de(len(filas), desplazamiento, len(pagina)),
            fuente=Fuente(nombre="CNBV, Portafolio de Información", url=SITIO, consultado=guardado.consultado),
        )

    def publicacion(self, id_: str) -> Publicacion:
        """Una publicación por su id."""
        return Publicacion.model_validate(self._fila(id_))

    def archivo(self, id_: str) -> Path:
        """Descarga una publicación y devuelve dónde quedó."""
        fila = self._fila(id_)
        destino = self._directorio / f"{fila['id']}-{fila['huella']}{fila['formato']}"
        if not destino.exists():
            escribir_atomico(destino, self._transporte.pedir("GET", fila["url"]).content)
        return destino

    def leer(self, id_: str, *, desde: int = 1, maximo_caracteres: int = 20_000) -> ContenidoPublicacion:
        """Texto de una publicación, por páginas del PDF o partes de los demás formatos."""
        fila = self._fila(id_)
        unidad, partes = leer_partes(fila["nombre"], self.archivo(id_).read_bytes())
        return ContenidoPublicacion(
            publicacion=Publicacion.model_validate(fila),
            contenido=fragmentar(unidad, partes, desde, maximo_caracteres),
            fuente=Fuente(
                nombre="CNBV, Portafolio de Información", url=fila["url"],
                actualizado=sharepoint.momento(fila["modificado"]),
            ),
        )  # fmt: skip

    def _fila(self, id_: str) -> dict[str, Any]:
        filas = self._cache.obtener("publicaciones/1", _VIGENCIA, self._leer_catalogo).valor
        fila: dict[str, Any] | None = next((f for f in filas if f["id"] == id_.strip()), None)
        if fila is None:
            raise NoEncontrado(
                f"No existe la publicación {id_!r}.", sugerencia="Obtén el id de la lista de publicaciones."
            )
        return fila

    def _leer_catalogo(self) -> list[dict[str, Any]]:
        return [_fila(a) for a in sharepoint.archivos(self._transporte, SITIO, _BIBLIOTECA)]


def _fila(archivo: dict[str, Any]) -> dict[str, Any]:
    campos = archivo["ListItemAllFields"]
    ano = str(campos.get("A_x00f1_o") or "")
    mes = _MESES.get(normalizar(campos.get("Mes") or ""))
    periodo = (f"{ano}-{mes:02d}" if mes else ano) if ano.isdigit() else None
    return {
        "id": f"publicacion-{campos['ID']}",
        "nombre": archivo["Name"],
        "sector": campos.get("Sector"),
        "tema": campos.get("Tema"),
        "subtema": campos.get("SubTema"),
        "periodo": periodo,
        "formato": PurePosixPath(archivo["Name"].lower()).suffix,
        "bytes": int(archivo["Length"]),
        "url": SITIO + quote(archivo["ServerRelativeUrl"]),
        "modificado": archivo["TimeLastModified"],
        "huella": "".join(c for c in archivo["ETag"] if c.isalnum()),
    }
