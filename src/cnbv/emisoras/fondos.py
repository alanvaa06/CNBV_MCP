"""Prospectos y documentos clave de los fondos de inversión."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from pathlib import Path

from pydantic import Field

from cnbv.cache import Cache, Guardado
from cnbv.configuracion import Configuracion
from cnbv.documentos import FragmentoTexto, fragmentar, leer_partes
from cnbv.emisoras.formularios import BASE, PREFIJO, Fila, PaginaWeb, campos_lista, leer_fecha
from cnbv.emisoras.stiv import Stiv, validar_tramo
from cnbv.errores import FormatoInesperado, NoEncontrado, ParametroInvalido
from cnbv.modelos import Fuente, Modelo, Pagina
from cnbv.registro import Registro
from cnbv.texto import buscar
from cnbv.transporte import escribir_atomico

_RUTA = "ConsultaProspectoFondo.aspx"
_FONDOS, _TABLA = "ComboFondo", "TablaDocumentos"
_TODOS = ("0", "")
_POR_PAGINA = 50
_ID = re.compile(r"(\d+)-(\d+)-(\d+)-([0-9a-f]{6})")


class DocumentoFondo(Modelo):
    id: str | None = Field(
        description="Para leerlo o descargarlo. Null si el fondo ya no está en el padrón: pide el fondo por su nombre"
    )
    fondo: str = Field(description="Clave del fondo")
    operadora: str
    fecha: date | None = Field(description="Fecha del prospecto")
    tipo: str
    nombre: str
    kb: float


class ListaDocumentosFondo(Modelo):
    documentos: list[DocumentoFondo]
    fondo: str | None = Field(None, description="Nombre completo del fondo pedido")
    pagina: Pagina
    fuente: Fuente


class ContenidoDocumentoFondo(Modelo):
    documento: DocumentoFondo
    contenido: FragmentoTexto
    fuente: Fuente


class Fondos:
    """Lo que cada fondo de inversión tiene que publicar para sus inversionistas."""

    def __init__(self, configuracion: Configuracion, cache: Cache, stiv: Stiv, registro: Registro) -> None:
        self._directorio = configuracion.directorio / "archivos" / "fondos"
        self._cache = cache
        self._stiv = stiv
        self._registro = registro

    def documentos(
        self, fondo: str | None = None, *, limite: int = 20, desplazamiento: int = 0
    ) -> ListaDocumentosFondo:
        """Prospectos, documentos de información clave y avisos de vigencia, del más reciente al más antiguo.

        Sin fondo, los últimos publicados.
        """
        validar_tramo(desplazamiento, limite)
        elegido = self._elegir(fondo) if fondo else _TODOS
        primera = self._consultar(elegido, 0)
        total = primera.total() or len(primera.filas())
        fin = min(desplazamiento + limite, total)
        filas: list[Fila] = []
        for n in range(desplazamiento // _POR_PAGINA, (fin - 1) // _POR_PAGINA + 1):
            filas += self._consultar(elegido, n).filas()
        inicio = desplazamiento % _POR_PAGINA
        ids = {} if fondo else self._ids_por_clave()
        documentos = [
            _documento(f, elegido[0] if fondo else ids.get(f.celdas[3].upper()))
            for f in filas[inicio : inicio + max(fin - desplazamiento, 0)]
        ]
        return ListaDocumentosFondo(
            documentos=documentos,
            fondo=elegido[1] if fondo else None,
            pagina=Pagina.de(total, desplazamiento, len(documentos)),
            fuente=_fuente(datetime.now(UTC)),
        )

    def documento(self, id_: str) -> DocumentoFondo:
        """Un documento por su id."""
        return DocumentoFondo.model_validate(self._guardado(id_).valor)

    def archivo(self, id_: str) -> Path:
        """Descarga un documento y devuelve dónde quedó."""
        documento = self.documento(id_)
        directorio = self._directorio / str(documento.id)
        if previos := [p for p in directorio.glob("*") if not p.name.startswith(".")]:
            return previos[0]
        pagina, fila = self._ubicar(id_)
        boton = re.search(r"cell(\d+)_\d+\$\w+", " ".join(fila.enlaces))
        if boton is None:
            raise FormatoInesperado("STIV cambió: un documento no trae su botón de descarga.")
        # STIV entrega el documento del renglón seleccionado, no el del botón. En el navegador un clic hace ambas cosas.
        recibido = self._stiv.archivo(
            _RUTA,
            pagina.campos()
            | {
                f"{PREFIJO}{_TABLA}$DXFocusedRowInput": boton[1],
                "__EVENTTARGET": f"{PREFIJO}{_TABLA}${boton[0]}",
                "__EVENTARGUMENT": "",
            },
        )
        if recibido is None:
            raise NoEncontrado(f"La CNBV no entregó el documento «{documento.nombre}».")
        nombre, contenido = recibido
        if abs(len(contenido) / 1024 - documento.kb) > 0.02:
            raise FormatoInesperado(f"STIV entregó otro archivo ({nombre}) en vez de «{documento.nombre}».")
        destino = directorio / nombre
        escribir_atomico(destino, contenido)
        return destino

    def leer(self, id_: str, *, desde: int = 1, maximo_caracteres: int = 20_000) -> ContenidoDocumentoFondo:
        """Texto de un documento, por páginas."""
        ruta = self.archivo(id_)
        unidad, partes = leer_partes(ruta.name, ruta.read_bytes())
        guardado = self._guardado(id_)
        return ContenidoDocumentoFondo(
            documento=DocumentoFondo.model_validate(guardado.valor),
            contenido=fragmentar(unidad, partes, desde, maximo_caracteres),
            fuente=_fuente(guardado.consultado),
        )

    # ── internos ──

    def _guardado(self, id_: str) -> Guardado:
        # Un documento publicado no cambia: si lo corrigen, entra otro.
        return self._cache.obtener(
            f"emisoras/fondo/{id_.strip()}/1",
            timedelta(days=3650),
            lambda: _documento(self._ubicar(id_)[1], id_.split("-")[0].strip()).model_dump(mode="json"),
        )

    def _ubicar(self, id_: str) -> tuple[PaginaWeb, Fila]:
        """Página y renglón en que aparece un documento."""
        partes = _ID.fullmatch(id_.strip())
        ayuda = "Obtén el id de la lista de documentos del fondo."
        if partes is None:
            raise ParametroInvalido(f"Id de documento inválido: {id_!r}.", sugerencia=ayuda)
        elegido = next((o for o in self._opciones() if o[0] == partes[1]), None)
        if elegido is None:
            raise NoEncontrado(f"STIV ya no publica documentos del fondo {partes[1]}.", sugerencia=ayuda)
        numero, visitadas = 0, 0
        while True:
            pagina = self._consultar(elegido, numero)
            filas = pagina.filas()
            for fila in filas:
                if _documento(fila, partes[1]).id == id_.strip():
                    return pagina, fila
            numero, visitadas = numero + 1, visitadas + len(filas)
            if visitadas >= (pagina.total() or 0):
                raise NoEncontrado(f"No existe el documento {id_!r}.", sugerencia=ayuda)

    def _consultar(self, elegido: tuple[str, str], numero: int) -> PaginaWeb:
        """Página de resultados con sus controles, que hacen falta para descargar."""

        def producir() -> PaginaWeb:
            if numero:
                campos = self._consultar(elegido, 0).campos()
                orden = f"8|GOTOPAGE{len(str(numero))}|{numero}"
                evento = {"__EVENTTARGET": f"{PREFIJO}{_TABLA}", "__EVENTARGUMENT": orden}
            else:
                campos = self._stiv.formulario(_RUTA).campos() | campos_lista(_FONDOS, *elegido)
                evento = {"__EVENTTARGET": f"{PREFIJO}{_FONDOS}", "__EVENTARGUMENT": ""}
            pagina = self._stiv.enviar(_RUTA, campos | evento)
            if pagina.campos().get(f"ctl00_DefaultPlaceholder_{_FONDOS}_VI") != elegido[0]:
                raise FormatoInesperado("STIV cambió: no aplicó el filtro pedido.")
            if numero and pagina.numero() != numero + 1:
                raise FormatoInesperado(f"STIV cambió: no entregó la página {numero + 1} de resultados.")
            return pagina

        if elegido == _TODOS and not numero:
            return self._stiv.formulario(_RUTA)
        return self._stiv.recordar(f"{_RUTA}|{elegido[0]}|{numero}", producir)

    def _opciones(self) -> list[tuple[str, str]]:
        opciones = self._stiv.formulario(_RUTA).opciones(f"ctl00_DefaultPlaceholder_{_FONDOS}")
        return [(id_, nombre) for id_, nombre in opciones if id_ != "0" and nombre]

    def _elegir(self, pedido: str) -> tuple[str, str]:
        """Id y nombre de un fondo, a partir de su clave de pizarra, su nombre o su id."""
        opciones, clave = self._opciones(), pedido.strip().upper()
        nombres = {_comparable(e.nombre) for e in self._registro.padron() if (e.nombre_corto or "").upper() == clave}
        candidatas = (
            [o for o in opciones if o[0] == clave]
            or [o for o in opciones if _comparable(o[1]) in nombres]
            or buscar(pedido, opciones, lambda o: o[1])
        )
        if len(candidatas) == 1:
            return candidatas[0]
        if candidatas:
            muestra = "; ".join(f"{id_} = {nombre}" for id_, nombre in candidatas[:10])
            raise ParametroInvalido(
                f"{pedido!r} coincide con {len(candidatas)} fondos.", sugerencia=f"Usa el id de uno: {muestra}."
            )
        raise NoEncontrado(
            f"No hay un fondo con la clave o el nombre {pedido!r}.",
            sugerencia="Escribe la clave de pizarra o parte del nombre. Sin fondo verás los últimos documentos.",
        )

    def _ids_por_clave(self) -> dict[str, str]:
        """Id en STIV de cada clave de pizarra. STIV no las relaciona; el padrón sí, por el nombre."""
        por_nombre = {_comparable(nombre): id_ for id_, nombre in self._opciones()}
        return {
            e.nombre_corto.upper(): por_nombre[_comparable(e.nombre)]
            for e in self._registro.padron()
            if e.nombre_corto and _comparable(e.nombre) in por_nombre
        }


def _documento(fila: Fila, id_fondo: str | None) -> DocumentoFondo:
    if len(fila.celdas) < 8:
        raise FormatoInesperado("STIV cambió: la lista de documentos de fondos tiene otras columnas.")
    tramite, _, operadora, clave, fecha, tipo, nombre, tamano = fila.celdas[:8]
    numero, _, descripcion = tipo.partition("-")
    dia = leer_fecha(fecha)
    # STIV no da un identificador por documento. El nombre y el tamaño distinguen los de un mismo trámite.
    firma = sha256(f"{nombre}|{tamano}".encode()).hexdigest()[:6]
    return DocumentoFondo(
        id=f"{id_fondo}-{tramite}-{numero}-{firma}" if id_fondo else None,
        fondo=clave,
        operadora=operadora,
        fecha=dia.date() if dia else None,
        tipo=descripcion or tipo,
        nombre=nombre,
        kb=float(tamano.removesuffix("KB").replace(",", "")),
    )


def _comparable(nombre: str) -> str:
    """Nombre sin puntuación ni espacios. El «+» sí cuenta: «+Tasa» y «Tasa» son fondos distintos."""
    return re.sub(r"[^\w+]", "", nombre).upper()


def _fuente(consultado: datetime) -> Fuente:
    return Fuente(nombre="CNBV, STIV-2: prospectos de fondos de inversión", url=BASE + _RUTA, consultado=consultado)
