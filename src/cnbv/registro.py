"""Padrón de entidades supervisadas y sanciones impuestas."""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any
from urllib.parse import urlsplit

from lxml import html
from pydantic import Field

from cnbv.cache import Cache
from cnbv.errores import FormatoInesperado, NoEncontrado, ParametroInvalido
from cnbv.modelos import Fuente, Modelo, Pagina
from cnbv.texto import buscar, elegir, normalizar
from cnbv.transporte import Transporte, fecha_http

_PADRON = "https://pes.cnbv.gob.mx"
_CONSULTA = "/Consulta/ConsultaEntidad?executed=true&entidad=&nombreCorto=&subsectorName=NULL&Buscar=Buscar"
_SANCIONES = "https://sanciones.cnbv.gob.mx/data/sanciones.json"
_VIGENCIA = timedelta(days=1)


class Entidad(Modelo):
    clave: str | None = Field(description="Clave CASFIM de seis dígitos; es la misma de los conjuntos de datos")
    nombre: str
    nombre_corto: str | None
    sector: str


class ListaEntidades(Modelo):
    entidades: list[Entidad]
    por_sector: dict[str, int] = Field(description="Cuántas de las encontradas hay en cada sector")
    pagina: Pagina
    fuente: Fuente


class DetalleEntidad(Entidad):
    controladora: str | None = Field(None, description="Sociedad controladora de la que depende")
    grupo_financiero: str | None = None
    federacion: str | None = Field(None, description="Federación que supervisa de forma auxiliar a una SOFIPO o SOCAP")
    fuente: Fuente


class Sancion(Modelo):
    id: int
    sancionado: str | None = Field(description="Null cuando la CNBV no publica el nombre")
    sector: str | None
    tipo: str
    monto: float | None = Field(description="Pesos. Null si la CNBV no lo publica")
    conducta: str | None
    impuesta: date
    publicada: date


class ListaSanciones(Modelo):
    sanciones: list[Sancion]
    monto_total: float = Field(description="Suma de los montos publicados de todas las encontradas, en pesos")
    sin_monto: int = Field(description="Sanciones encontradas cuyo monto no se publicó")
    por_tipo: dict[str, int]
    ultima_impuesta: date = Field(
        description="Sanción más reciente de toda la base; después de esta fecha no hay datos"
    )
    pagina: Pagina
    fuente: Fuente


class Registro:
    def __init__(self, transporte: Transporte, cache: Cache) -> None:
        self._transporte = transporte
        self._cache = cache

    # ── padrón ──

    def padron(self) -> list[Entidad]:
        """Todas las entidades."""
        return [
            Entidad.model_validate(f)
            for f in self._cache.obtener("registro/padron/1", _VIGENCIA, self._leer_padron).valor
        ]

    def entidades(
        self, texto: str | None = None, *, sector: str | None = None, limite: int = 20, desplazamiento: int = 0
    ) -> ListaEntidades:
        """Entidades autorizadas o registradas ante la CNBV, por nombre, nombre corto o clave CASFIM."""
        guardado = self._cache.obtener("registro/padron/1", _VIGENCIA, self._leer_padron)
        filas: list[dict[str, Any]] = guardado.valor
        if sector:
            validos = elegir(sector, (f["sector"] for f in filas), "sector")
            filas = [f for f in filas if f["sector"] in validos]
        if texto:
            clave = texto.strip()
            iguales = [f for f in filas if f["clave"] in (clave, clave.zfill(6))]
            filas = iguales if iguales or clave.isdigit() else _por_nombre(clave, filas)
        cuenta: dict[str, int] = {}
        for f in filas:
            cuenta[f["sector"]] = cuenta.get(f["sector"], 0) + 1
        pagina = filas[desplazamiento : desplazamiento + limite]
        return ListaEntidades(
            entidades=[Entidad.model_validate(f) for f in pagina],
            por_sector=dict(sorted(cuenta.items(), key=lambda c: -c[1])),
            pagina=Pagina.de(len(filas), desplazamiento, len(pagina)),
            fuente=Fuente(nombre="CNBV, Padrón de Entidades Supervisadas", url=_PADRON, consultado=guardado.consultado),
        )

    def entidad(self, clave: str) -> DetalleEntidad:
        """Una entidad por su clave CASFIM, con el grupo o la federación a que pertenece."""
        # La mayoría de las claves tiene seis dígitos; las de algunos sectores, cinco.
        pedidas = (clave.strip(), clave.strip().zfill(6))
        padron = self._cache.obtener("registro/padron/1", _VIGENCIA, self._leer_padron).valor
        fila = next((f for p in pedidas for f in padron if f["clave"] == p), None)
        if fila is None:
            raise NoEncontrado(
                f"No hay una entidad con la clave CASFIM {clave!r}.", sugerencia="Búscala por nombre para ver su clave."
            )

        numero: str = fila["clave"]

        def producir() -> dict[str, str | None]:
            # La ficha trae además el nombre del responsable, domicilio y teléfonos: no se recogen.
            pagina = self._transporte.pedir("GET", _PADRON + fila["detalle"]).content.decode("utf-8", "replace")
            if numero not in pagina:
                raise FormatoInesperado(f"El padrón devolvió la ficha de otra entidad en vez de {numero}.")
            return {
                campo: _variable(pagina, variable)
                for campo, variable in (
                    ("controladora", "tenedora"),
                    ("grupo_financiero", "grupofinanciero"),
                    ("federacion", "federacion"),
                )
            }

        guardado = self._cache.obtener(f"registro/entidad/{numero}/1", _VIGENCIA, producir)
        fuente = Fuente(nombre="CNBV, Padrón de Entidades Supervisadas", url=_PADRON, consultado=guardado.consultado)
        return DetalleEntidad.model_validate({**fila, **guardado.valor, "fuente": fuente})

    def _leer_padron(self) -> list[dict[str, Any]]:
        contenido = self._transporte.pedir("GET", _PADRON + _CONSULTA).content
        arbol = html.fromstring(contenido, parser=html.HTMLParser(encoding="utf-8"))
        entidades = []
        for fila in arbol.xpath("//tr[contains(@id, 'DXDataRow')]"):
            clave, nombre, corto, sector = (" ".join(c.text_content().split()) for c in fila.xpath("./td")[:4])
            # Tras «&onclick» el servidor pega atributos HTML dentro de la dirección.
            enlace = fila.xpath(".//a/@href")[0].split("&onclick")[0]
            entidades.append(
                {"clave": clave or None, "nombre": nombre, "nombre_corto": corto or None, "sector": sector,
                 "detalle": enlace}
            )  # fmt: skip
        if len(entidades) < 1000:
            raise FormatoInesperado(f"El padrón devolvió solo {len(entidades)} entidades; se esperaban miles.")
        return entidades

    # ── sanciones ──

    def sanciones(
        self,
        texto: str | None = None,
        *,
        sector: str | None = None,
        tipo: str | None = None,
        desde: date | None = None,
        hasta: date | None = None,
        monto_minimo: float | None = None,
        ordenar_por: str = "fecha",
        limite: int = 20,
        desplazamiento: int = 0,
    ) -> ListaSanciones:
        """Sanciones impuestas desde 2017, por sancionado o conducta, sector, tipo, fecha y monto."""
        if ordenar_por not in ("fecha", "monto"):
            raise ParametroInvalido(f"No se puede ordenar por {ordenar_por!r}.", sugerencia="Usa fecha o monto.")
        guardado = self._cache.obtener("registro/sanciones/1", _VIGENCIA, self._leer_sanciones)
        todas = [Sancion.model_validate(s) for s in guardado.valor["sanciones"]]
        filas = todas
        if sector:
            validos = elegir(sector, (s.sector for s in todas if s.sector), "sector")
            filas = [s for s in filas if s.sector in validos]
        if tipo:
            validos = elegir(tipo, (s.tipo for s in todas), "tipo de sanción")
            filas = [s for s in filas if s.tipo in validos]
        filas = [
            s
            for s in filas
            if (desde is None or s.impuesta >= desde)
            and (hasta is None or s.impuesta <= hasta)
            and (monto_minimo is None or (s.monto is not None and s.monto >= monto_minimo))
        ]
        if texto:
            filas = buscar(texto, filas, lambda s: f"{s.sancionado or ''} {s.conducta or ''}")
        if ordenar_por == "monto":
            filas = sorted(filas, key=lambda s: (-(s.monto or 0), s.impuesta))
        else:
            filas = sorted(filas, key=lambda s: (s.impuesta, s.id), reverse=True)
        por_tipo: dict[str, int] = {}
        for s in filas:
            por_tipo[s.tipo] = por_tipo.get(s.tipo, 0) + 1
        pagina = filas[desplazamiento : desplazamiento + limite]
        return ListaSanciones(
            sanciones=pagina,
            monto_total=round(sum(s.monto or 0 for s in filas), 2),
            sin_monto=sum(s.monto is None for s in filas),
            por_tipo=por_tipo,
            ultima_impuesta=max(s.impuesta for s in todas),
            pagina=Pagina.de(len(filas), desplazamiento, len(pagina)),
            fuente=Fuente(
                nombre="CNBV, Sanciones impuestas",
                url="https://" + (urlsplit(_SANCIONES).hostname or ""),
                actualizado=guardado.valor["actualizado"],
                consultado=guardado.consultado,
            ),
        )

    def _leer_sanciones(self) -> dict[str, Any]:
        respuesta = self._transporte.pedir("GET", _SANCIONES)
        actualizado = fecha_http(respuesta.headers.get("Last-Modified"))
        try:
            sanciones = [
                {
                    "id": s["id"], "sancionado": _limpio(s["obligatedSubject"]), "sector": _limpio(s["subSector"]),
                    "tipo": s["type"], "monto": s["amount"], "conducta": _limpio(s["conduct"]),
                    "impuesta": s["imposedOn"], "publicada": s["publishedOn"],
                }
                for s in respuesta.json()
            ]  # fmt: skip
        except (ValueError, KeyError, TypeError) as error:
            raise FormatoInesperado("La base de sanciones cambió de estructura.") from error
        return {"actualizado": actualizado.isoformat() if actualizado else None, "sanciones": sanciones}


def _por_nombre(texto: str, filas: list[dict[str, Any]]) -> list[dict[str, Any]]:
    clave = normalizar(texto)
    iguales = [f for f in filas if normalizar(f["nombre_corto"] or "") == clave]
    return iguales + [
        f for f in buscar(texto, filas, lambda f: f"{f['nombre']} {f['nombre_corto'] or ''}") if f not in iguales
    ]


def _variable(pagina: str, nombre: str) -> str | None:
    hallada = re.search(rf"var {nombre} = '([^']*)'", pagina)
    if hallada is None:
        raise FormatoInesperado(f"La ficha del padrón cambió: falta «{nombre}».")
    return _limpio(html.fromstring(f"<p>{hallada[1]}</p>").text_content())


def _limpio(texto: str | None) -> str | None:
    return " ".join((texto or "").split()) or None
