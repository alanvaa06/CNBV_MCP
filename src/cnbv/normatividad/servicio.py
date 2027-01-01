"""Catálogo, búsqueda y lectura de la normatividad que publica la CNBV."""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote

from cnbv import sharepoint
from cnbv.cache import Cache
from cnbv.configuracion import Configuracion
from cnbv.documentos import texto_de_pdf
from cnbv.errores import DatosNoSincronizados, ErrorCNBV, NoEncontrado, ParametroInvalido
from cnbv.modelos import Fuente, Pagina
from cnbv.normatividad.busqueda import Ordenado, Termino, expresion, extracto, interpretar, ordenar
from cnbv.normatividad.indice import DocumentoIndexado, Indice, SeccionIndexada
from cnbv.normatividad.modelos import (
    Cambio,
    DetalleNorma,
    Division,
    EstadoIndice,
    Hallazgo,
    HistorialNorma,
    ListaNormas,
    Norma,
    Reforma,
    ResultadoBusqueda,
    TextoNorma,
)
from cnbv.normatividad.segmentos import clave_articulo, segmentar
from cnbv.texto import buscar, elegir, normalizar
from cnbv.transporte import Transporte, escribir_atomico

bitacora = logging.getLogger("cnbv.normatividad")

SITIO = "https://www.cnbv.gob.mx"
_NOMBRE_FUENTE = "CNBV, Marco normativo"
_BIBLIOTECAS = {"norma": "Normatividad", "reforma": "Resoluciones Modificatorias", "anexo": "Anexos"}
_VIGENCIA = timedelta(days=1)

_DISPOSICIONES = "disposiciones de caracter general aplicables a "
_SIGLAS = {
    # Disposiciones: siglas con que la propia CNBV titula los anexos y reformas de cada una.
    _DISPOSICIONES + "las instituciones de credito": "CUB",
    _DISPOSICIONES + "las emisoras de valores y a otros participantes del mercado de valores": "CUE",
    _DISPOSICIONES + "las emisoras simplificadas y los valores objeto de inscripcion simplificada": "CUES",
    _DISPOSICIONES + "las casas de bolsa": "CUCB",
    _DISPOSICIONES + "los fondos de inversion y a las personas que les prestan servicios": "CUFI",
    _DISPOSICIONES + "los organismos de fomento y entidades de fomento": "CUOEF",
    _DISPOSICIONES + "los almacenes generales de deposito casas de cambio uniones de credito y sociedades"
    " financieras de objeto multiple reguladas": "CUIFE",
    _DISPOSICIONES + "las actividades de las sociedades cooperativas de ahorro y prestamo": "SOCAP",
    _DISPOSICIONES + "las entidades de ahorro y credito popular organismos de integracion sociedades financieras"
    " comunitarias y organismos de integracion financiera rural a que se refiere la ley de ahorro y credito popular":
    "EACP",
    _DISPOSICIONES + "las instituciones de tecnologia financiera": "CUITF",
    # Leyes: siglas de uso común.
    "ley de instituciones de credito": "LIC",
    "ley del mercado de valores": "LMV",
    "ley de fondos de inversion": "LFI",
    "ley de uniones de credito": "LUC",
    "ley de ahorro y credito popular": "LACP",
    "ley de la comision nacional bancaria y de valores": "LCNBV",
    "ley general de organizaciones y actividades auxiliares del credito": "LGOAAC",
    "ley para regular las agrupaciones financieras": "LRAF",
    "ley para regular las instituciones de tecnologia financiera": "LRITF",
    "ley para regular las sociedades de informacion crediticia": "LRSIC",
    "ley para regular las actividades de las sociedades cooperativas de ahorro y prestamo": "LRASCAP",
    "ley para la transparencia y ordenamiento de los servicios financieros": "LTOSF",
    "ley federal para la prevencion e identificacion de operaciones con recursos de procedencia ilicita": "LFPIORPI",
}  # fmt: skip

_CANDIDATOS = 300
"""Pasajes que se reordenan por búsqueda; más allá, las coincidencias ya son ruido."""
_NOTA_CANDIDATOS = (
    f"Hay más coincidencias que los {_CANDIDATOS} pasajes que se comparan; el total solo cuenta secciones de esos."
    " Con más palabras, o dentro de un documento, la búsqueda es completa."
)


class Normatividad:
    """Marco normativo: 116 normas vigentes, sus reformas y sus anexos."""

    def __init__(self, configuracion: Configuracion, transporte: Transporte, cache: Cache) -> None:
        self._transporte = transporte
        self._cache = cache
        self._directorio = configuracion.directorio
        self._archivo = configuracion.directorio / "normatividad" / "indice.sqlite"
        self._automatica_mb = configuracion.descarga_automatica_mb
        self._indice = Indice(self._archivo)
        self._candado = threading.Lock()

    # ── catálogo ──

    def documentos(
        self,
        texto: str | None = None,
        *,
        coleccion: str = "norma",
        tipo: str | None = None,
        sector: str | None = None,
        limite: int = 20,
        desplazamiento: int = 0,
    ) -> ListaNormas:
        """Normas, reformas o anexos publicados. No requiere descargar su texto."""
        catalogo, consultado = self._catalogo(coleccion)
        normas = list(catalogo.values())
        if tipo:
            tipos = elegir(tipo, (n["tipo"] for n in normas), "tipo de norma")
            normas = [n for n in normas if n["tipo"] in tipos]
        if sector:
            normas = _del_sector(normas, sector)
        if texto:
            clave = normalizar(texto)
            siglas = [n for n in normas if n["siglas"] and normalizar(n["siglas"]) == clave]
            normas = siglas or buscar(texto, normas, lambda n: f"{n['titulo']} {n['siglas'] or ''}")
        else:
            normas.sort(key=lambda n: n["fecha"] or "", reverse=True)
        pagina = normas[desplazamiento : desplazamiento + limite]
        indexados = self._indice.documentos()
        return ListaNormas(
            normas=[_norma(n, indexados) for n in pagina],
            pagina=Pagina.de(len(normas), desplazamiento, len(pagina)),
            fuente=_fuente(f"{SITIO}/{quote(_BIBLIOTECAS[coleccion])}", consultado),
        )

    def documento(self, documento: str) -> DetalleNorma:
        """Una norma con sus reformas, sus anexos y su índice de títulos y capítulos."""
        entrada, consultado = self._entrada(documento)
        indexados = self._indice.documentos()
        divisiones: list[Division] = []
        if entrada["id"] in indexados:
            por_ruta: dict[str, list[str]] = {}
            for s in self._indice.secciones(entrada["id"], "articulo"):
                por_ruta.setdefault(s.ruta, []).append(s.numero)
            divisiones = [
                Division(ruta=r, primero=a[0], ultimo=a[-1], articulos=len(a)) for r, a in por_ruta.items() if r
            ]
        return DetalleNorma(
            norma=_norma(entrada, indexados),
            reformas=self._ligados("reforma", entrada["ids_reformas"]),
            anexos=self._ligados("anexo", entrada["ids_anexos"]),
            indice=divisiones,
            fuente=_fuente(entrada["url"], consultado, sharepoint.momento(entrada["modificado"])),
        )

    def _ligados(self, coleccion: str, ids: Sequence[int]) -> list[Reforma]:
        if not ids:
            return []
        catalogo, _ = self._catalogo(coleccion)
        entradas = [e for i in ids if (e := catalogo.get(f"{coleccion}-{i}"))]
        # Los anexos se ordenan por su número; las reformas, por fecha.
        if coleccion == "anexo":
            entradas.sort(key=lambda e: [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", e["titulo"].lower())])
        else:
            entradas.sort(key=lambda e: e["fecha"] or "", reverse=True)
        return [Reforma(id=e["id"], titulo=e["titulo"], fecha=e["fecha"], url=e["url"]) for e in entradas]

    def _catalogo(self, coleccion: str) -> tuple[dict[str, dict[str, Any]], datetime]:
        if coleccion not in _BIBLIOTECAS:
            raise ParametroInvalido(
                f"No existe la colección {coleccion!r}.", sugerencia=f"Usa una de: {', '.join(_BIBLIOTECAS)}."
            )

        def producir() -> list[dict[str, Any]]:
            encontrados = sharepoint.archivos(self._transporte, SITIO, _BIBLIOTECAS[coleccion])
            return [_leer_entrada(coleccion, a) for a in encontrados]

        guardado = self._cache.obtener(f"normatividad/{coleccion}/1", _VIGENCIA, producir)
        return {n["id"]: n for n in guardado.valor}, guardado.consultado

    def _entrada(self, pedido: str) -> tuple[dict[str, Any], datetime]:
        """Encuentra un documento por id, siglas o título."""
        limpio = pedido.strip()
        coleccion = limpio.split("-")[0].lower()
        if coleccion in _BIBLIOTECAS and re.fullmatch(r"\w+-\d+", limpio):
            catalogo, consultado = self._catalogo(coleccion)
            if entrada := catalogo.get(limpio.lower()):
                return entrada, consultado
            raise NoEncontrado(f"No existe el documento {pedido!r}.", sugerencia="Búscalo por su título.")
        catalogo, consultado = self._catalogo("norma")
        clave = normalizar(limpio)
        exactas = [n for n in catalogo.values() if clave in (normalizar(n["siglas"] or ""), normalizar(n["titulo"]))]
        candidatas = exactas or buscar(limpio, catalogo.values(), lambda n: n["titulo"])
        if len(candidatas) == 1:
            return candidatas[0], consultado
        if candidatas:
            muestra = "; ".join(f"{n['id']} = {n['titulo'][:90]}" for n in candidatas[:6])
            raise ParametroInvalido(
                f"{pedido!r} coincide con {len(candidatas)} normas.", sugerencia=f"Usa el id de una: {muestra}."
            )
        conocidas = ", ".join(sorted(n["siglas"] for n in catalogo.values() if n["siglas"]))
        raise NoEncontrado(
            f"No hay una norma {pedido!r}.", sugerencia=f"Usa su id, su título o sus siglas: {conocidas}."
        )

    # ── índice local ──

    def sincronizar(self, *, coleccion: str = "norma", forzar: bool = False) -> EstadoIndice:
        """Descarga las normas nuevas o modificadas y las indexa. Las normas vigentes pesan unos 60 MB.

        Un documento que falla no detiene a los demás: queda en `fallidas`. Si no se pudo ninguno, lanza el error.
        """
        fallidas: list[str] = []
        with self._candado:
            catalogo, consultado = self._catalogo(coleccion)
            indexados = self._indice.documentos()
            pendientes = [
                n
                for n in catalogo.values()
                if forzar or n["id"] not in indexados or indexados[n["id"]].huella != n["huella"]
            ]
            retiradas = [i for i in indexados if i.startswith(f"{coleccion}-") and i not in catalogo]
            self._indice.quitar(retiradas)
            with ThreadPoolExecutor(6) as hilos:
                descargas = {hilos.submit(self._descargar, n): n for n in pendientes}
                for hecha in as_completed(descargas):
                    norma = descargas[hecha]
                    try:
                        self._indexar(norma, hecha.result(), consultado)
                    except ErrorCNBV as error:
                        if len(fallidas) + 1 == len(pendientes):
                            raise
                        bitacora.warning("%s no se pudo indexar: %s", norma["id"], error)
                        fallidas.append(f"{norma['id']} ({norma['titulo']}): {error.mensaje}")
        return self.estado().model_copy(update={"fallidas": sorted(fallidas)})

    def estado(self) -> EstadoIndice:
        indexados = self._indice.documentos()
        secciones, pasajes = self._indice.cuentas() if indexados else (0, 0)
        return EstadoIndice(
            documentos=len(indexados),
            secciones=secciones,
            pasajes=pasajes,
            normas_publicadas=len(self._catalogo("norma")[0]),
            bytes_en_disco=self._archivo.stat().st_size if self._archivo.exists() else 0,
            actualizado=max((d.consultado for d in indexados.values()), default=None),
        )

    def _descargar(self, entrada: dict[str, Any]) -> bytes:
        return self._transporte.pedir("GET", entrada["url"]).content

    def _indexar(self, entrada: dict[str, Any], contenido: bytes, consultado: datetime) -> None:
        paginas = texto_de_pdf(contenido)
        self._indice.guardar(
            entrada["id"], entrada["titulo"], entrada["siglas"], entrada["huella"],
            date.fromisoformat(entrada["fecha"]) if entrada["fecha"] else None,
            sharepoint.momento(entrada["modificado"]), consultado, len(paginas), segmentar(paginas),
        )  # fmt: skip
        bitacora.info("%s indexado: %s páginas", entrada["id"], len(paginas))

    def _asegurar(self, pedido: str) -> tuple[dict[str, Any], DocumentoIndexado]:
        """Devuelve un documento con su texto al día; si falta o cambió, lo descarga. Uno solo tarda segundos."""
        entrada, consultado = self._entrada(pedido)
        with self._candado:
            previo = self._indice.documentos().get(entrada["id"])
            if previo is None or previo.huella != entrada["huella"]:
                self._indexar(entrada, self._descargar(entrada), consultado)
                previo = self._indice.documentos()[entrada["id"]]
        return entrada, previo

    def archivo(self, documento: str) -> Path:
        """Descarga el PDF original."""
        entrada, _ = self._entrada(documento)
        destino = self._directorio / "archivos" / "normatividad" / f"{entrada['id']}-{entrada['huella']}.pdf"
        if not destino.exists():
            escribir_atomico(destino, self._descargar(entrada))
        return destino

    # ── búsqueda y lectura ──

    def buscar(
        self,
        consulta: str,
        *,
        documento: str | None = None,
        sector: str | None = None,
        incluir_transitorios: bool = False,
        limite: int = 8,
        desplazamiento: int = 0,
    ) -> ResultadoBusqueda:
        """Pasajes que tratan de la consulta, del más al menos pertinente, a lo más uno por artículo."""
        terminos = interpretar(consulta)
        pendientes = 0
        if not terminos:
            raise ParametroInvalido(
                "La consulta no tiene palabras que buscar.", sugerencia="Escribe términos concretos."
            )
        if documento:
            documentos = [self._asegurar(documento)[0]["id"]]
        else:
            pendientes = self._al_dia()
            normas = list(self._catalogo("norma")[0].values())
            documentos = [n["id"] for n in (_del_sector(normas, sector) if sector else normas)]
        clases = ["articulo", "pagina", "preambulo", *(["transitorio"] if incluir_transitorios else [])]
        candidatos = self._indice.buscar(expresion(terminos), documentos, clases, _CANDIDATOS)
        ordenados = ordenar(candidatos, terminos)
        hallazgos = [self._hallazgo(o, terminos) for o in ordenados[desplazamiento : desplazamiento + limite]]
        return ResultadoBusqueda(
            consulta=consulta,
            hallazgos=hallazgos,
            pagina=Pagina.de(len(ordenados), desplazamiento, len(hallazgos)),
            normas_pendientes=pendientes,
            notas=[_NOTA_CANDIDATOS] if len(candidatos) == _CANDIDATOS else [],
            fuente=_fuente(f"{SITIO}/Normatividad", self._catalogo("norma")[1]),
        )

    def leer(
        self, documento: str, seccion: str | None = None, *, desde: int = 1, maximo_caracteres: int = 20_000
    ) -> TextoNorma:
        """Texto de un artículo o sección, con las reformas que lo tocaron. Sin sección, el documento desde el inicio.

        `desde` cuenta pasajes y sirve para continuar una lectura que no cupo.
        """
        entrada, indexado = self._asegurar(documento)
        id_ = entrada["id"]
        todas = self._indice.secciones(id_)
        elegidas = self._secciones(entrada, todas, seccion) if seccion else todas
        pasajes = self._indice.pasajes([s.id for s in elegidas])
        if not pasajes:
            raise _sin_texto(entrada)
        if not 1 <= desde <= len(pasajes):
            raise ParametroInvalido(f"`desde` debe estar entre 1 y {len(pasajes)}; se pidió {desde}.")
        hasta, largo = desde - 1, 0
        while hasta < len(pasajes) and (hasta < desde or largo + len(pasajes[hasta].texto) <= maximo_caracteres):
            largo += len(pasajes[hasta].texto)
            hasta += 1
        tramo = pasajes[desde - 1 : hasta]
        primera, ultima = elegidas[0], elegidas[-1]
        referencias = self._indice.referencias(id_)
        marcas = sorted({m for s in elegidas for m in s.marcas}, reverse=True) if seccion else []
        return TextoNorma(
            documento=id_,
            titulo=entrada["titulo"],
            seccion=primera.etiqueta if seccion else "Documento completo",
            ruta=primera.ruta if seccion else "",
            pagina_inicial=tramo[0].cortes[0][1],
            pagina_final=tramo[-1].cortes[-1][1],
            texto="\n".join(p.texto for p in tramo),
            siguiente=hasta + 1 if hasta < len(pasajes) else None,
            seccion_anterior=todas[primera.orden - 1].numero if seccion and primera.orden else None,
            seccion_siguiente=todas[ultima.orden + 1].numero if seccion and ultima.orden + 1 < len(todas) else None,
            cambios=[Cambio(marca=m, descripcion=referencias[m][0], fecha=referencias[m][1])
                     for m in marcas if m in referencias],
            marcas_sin_referencia=[m for m in marcas if m not in referencias],
            version=indexado.version,
            fuente=_fuente(entrada["url"], indexado.consultado, indexado.actualizado),
        )  # fmt: skip

    def historial(self, documento: str, seccion: str | None = None) -> HistorialNorma:
        """Reformas de una norma, o solo las que tocaron un artículo."""
        entrada, indexado = self._asegurar(documento)
        referencias = self._indice.referencias(entrada["id"])
        elegidas = self._indice.secciones(entrada["id"])
        if seccion:
            elegidas = self._secciones(entrada, elegidas, seccion)
        tocadas = {m for s in elegidas for m in s.marcas}
        sin_referencia = sorted(tocadas - referencias.keys())
        if seccion:
            referencias = {m: r for m, r in referencias.items() if m in tocadas}
        fechas = {f.isoformat() for _, f in referencias.values() if f}
        reformas = self._ligados("reforma", entrada["ids_reformas"])
        if seccion:
            reformas = [r for r in reformas if r.fecha and r.fecha.isoformat() in fechas]
        return HistorialNorma(
            documento=entrada["id"],
            titulo=entrada["titulo"],
            seccion=elegidas[0].etiqueta if seccion else None,
            cambios=[
                Cambio(marca=m, descripcion=d, fecha=f) for m, (d, f) in sorted(referencias.items(), reverse=True)
            ],
            marcas_sin_referencia=sin_referencia,
            reformas=reformas,
            fuente=_fuente(entrada["url"], indexado.consultado, indexado.actualizado),
        )

    def _secciones(
        self, entrada: dict[str, Any], todas: Sequence[SeccionIndexada], pedida: str
    ) -> list[SeccionIndexada]:
        if not todas:
            raise _sin_texto(entrada)
        clave = clave_articulo(pedida)
        # Dos secciones con el mismo número (los numerales de un apartado y de otro) se leen juntas.
        if exactas := [s for s in todas if clave_articulo(s.numero) == clave]:
            return exactas
        cercanas = [s.numero for s in todas if clave_articulo(s.numero).startswith(clave.split(" ")[0])][:12]
        articulos = [s.numero for s in todas if s.clase in ("articulo", "pagina")]
        sugerencia = f"Parecidos: {', '.join(cercanas)}." if cercanas else ""
        if not cercanas and articulos:
            sugerencia = f"Va de {articulos[0]} a {articulos[-1]}."
        raise NoEncontrado(
            f"{entrada['siglas'] or entrada['titulo']} no tiene la sección {pedida!r}.", sugerencia=sugerencia
        )

    def _al_dia(self) -> int:
        """Prepara la búsqueda en todo el acervo. Devuelve cuántas normas publicadas quedan fuera o atrasadas."""
        publicadas, _ = self._catalogo("norma")

        def revisar() -> tuple[list[dict[str, Any]], int]:
            indexadas = self._indice.documentos()
            atrasadas = [n for i, n in publicadas.items() if i not in indexadas or indexadas[i].huella != n["huella"]]
            return atrasadas, sum(n["id"] not in indexadas for n in atrasadas)

        pendientes, faltan = revisar()
        pesan = sum(n["bytes"] for n in pendientes) / 1e6
        if pendientes and pesan <= self._automatica_mb:
            self.sincronizar()
            pendientes, faltan = revisar()
        # Con unas cuantas normas nuevas por bajar la búsqueda sigue siendo útil; con el índice casi vacío, engaña.
        if faltan > len(publicadas) / 10:
            raise DatosNoSincronizados(
                f"Para buscar en toda la normatividad faltan {faltan} normas por descargar ({pesan:.0f} MB).",
                sugerencia="Sincroniza «normatividad», o indica un documento: uno solo se descarga al momento.",
                detalles={"conjunto": "normatividad", "descarga_mb": round(pesan)},
            )
        return len(pendientes)

    def _hallazgo(self, ordenado: Ordenado, terminos: list[Termino]) -> Hallazgo:
        s, pasaje = ordenado.candidato.seccion, ordenado.candidato.pasaje
        indexado = self._indice.documentos()[s.documento]
        referencias = self._indice.referencias(s.documento)
        coleccion = s.documento.split("-")[0]
        entrada = self._catalogo(coleccion)[0][s.documento]
        fechas = [f for m in s.marcas if m in referencias and (f := referencias[m][1])]
        texto, acierto = extracto(pasaje.texto, terminos)
        pagina = pasaje.pagina(acierto)
        return Hallazgo(
            documento=s.documento,
            titulo=indexado.titulo,
            seccion=s.etiqueta,
            clave=s.numero,
            ruta=s.ruta,
            pagina=pagina,
            extracto=texto,
            palabras_ausentes=list(ordenado.ausentes),
            ultima_reforma=max(fechas, default=None),
            version=indexado.version,
            url=f"{entrada['url']}#page={pagina}",
        )


def _sin_texto(entrada: dict[str, Any]) -> NoEncontrado:
    return NoEncontrado(
        f"{entrada['titulo']} no trae texto que se pueda leer: el PDF es una imagen.",
        sugerencia=f"Ábrelo en {entrada['url']}.",
    )


def _del_sector(normas: list[dict[str, Any]], sector: str) -> list[dict[str, Any]]:
    sectores = elegir(sector, (s for n in normas for s in n["sectores"]), "sector")
    return [n for n in normas if sectores & set(n["sectores"])]


def _leer_entrada(coleccion: str, archivo: dict[str, Any]) -> dict[str, Any]:
    """Traduce un archivo de SharePoint. Los nombres de campo llevan los acentos codificados."""
    campos = archivo["ListItemAllFields"]
    # Algunas fichas no tienen título; el nombre del archivo sí lo es, a veces con «(1)» al final.
    titulo = " ".join((campos.get("Title") or re.sub(r"\s*\(\d+\)$", "", Path(archivo["Name"]).stem)).split())
    fecha = campos.get("Fecha_x0020_Publicaci_x00f3_n_x0020_DOF") or campos.get("Fecha_x0020_Publicaci_x00f3_n")
    reformas = [
        *(campos.get("Resoluciones_x0020_ModificatoriasId") or []),
        *(campos.get("Resoluciones_x0020_Modificatorias_x0020_2Id") or []),
    ]
    return {
        "id": f"{coleccion}-{campos['ID']}",
        "titulo": titulo,
        "siglas": _SIGLAS.get(normalizar(titulo)) if coleccion == "norma" else None,
        "tipo": campos.get("Tipo_x0020_Normatividad")
        or {"reforma": "Resolución modificatoria"}.get(coleccion, "Anexo"),
        "fecha": fecha[:10] if fecha else None,
        "sectores": campos.get("Sectores") or [],
        "ids_reformas": list(dict.fromkeys(reformas)),
        "ids_anexos": campos.get("AnexosId") or [],
        "url": SITIO + quote(archivo["ServerRelativeUrl"]),
        "huella": re.sub(r"[^0-9A-Fa-f]", "", archivo["ETag"]),
        "bytes": int(archivo["Length"]),
        "modificado": archivo["TimeLastModified"],
    }


def _norma(entrada: dict[str, Any], indexados: dict[str, DocumentoIndexado]) -> Norma:
    return Norma(
        id=entrada["id"],
        titulo=entrada["titulo"],
        siglas=entrada["siglas"],
        tipo=entrada["tipo"],
        fecha=entrada["fecha"],
        sectores=entrada["sectores"],
        reformas=len(entrada["ids_reformas"]),
        anexos=len(entrada["ids_anexos"]),
        indexada=entrada["id"] in indexados,
        url=entrada["url"],
    )


def _fuente(url: str, consultado: datetime, actualizado: datetime | None = None) -> Fuente:
    return Fuente(nombre=_NOMBRE_FUENTE, url=url, consultado=consultado, actualizado=actualizado)
