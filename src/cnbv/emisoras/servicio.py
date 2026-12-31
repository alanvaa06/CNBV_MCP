"""Consulta de emisoras, sus envíos, valores y reportes."""

from __future__ import annotations

import io
import re
import threading
import time
import zipfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from html import unescape
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import unquote_plus, urlsplit

from cnbv.cache import Cache
from cnbv.configuracion import Configuracion
from cnbv.documentos import LEGIBLES, MAXIMO_DESCOMPRIMIDO, en_partes, fragmentar, leer_partes, paginas_de_pdf
from cnbv.emisoras.formularios import (
    BASE,
    PREFIJO,
    Fila,
    PaginaWeb,
    campos_fecha,
    campos_lista,
    campos_pagina,
    leer_fecha,
    texto,
)
from cnbv.emisoras.modelos import (
    ContenidoEnvio,
    DetalleEnvio,
    Emisora,
    Envio,
    EstadoDisponible,
    FichaEmisora,
    ListaEmisoras,
    ListaEnvios,
    ListaValores,
    ReporteXBRL,
    SeccionEnvio,
    Valor,
)
from cnbv.emisoras.taxonomia import SERVIDOR, Taxonomia, compilar, direccion
from cnbv.emisoras.xbrl import Instancia, armar_estado, contar_hechos, esquema_de, leer_instancia, textos
from cnbv.errores import FormatoInesperado, LimiteExcedido, NoEncontrado, ParametroInvalido
from cnbv.modelos import Fuente, Pagina
from cnbv.texto import buscar, normalizar, parecidos
from cnbv.transporte import Transporte, escribir_atomico

TIPOS_ENVIO = {
    "eventos_relevantes": "1",
    "eventos_corporativos": "2",
    "anual": "3",
    "trimestral": "4",
    "mensual": "7",
    "accionistas": "8",
    "avisos": "9",
    "calificadoras": "10",
}
"""Tipos de información con que STIV clasifica los envíos, y su clave en el formulario."""

ESTADOS_PRINCIPALES = ("210000", "310000", "410000", "510000", "520000")
"""Situación financiera, resultados, resultado integral y flujos de efectivo."""

_ENVIOS = "ConsultaInformacionEmisoras.aspx"
_REGISTRO = "ConsultaRegistro.aspx"
_VALORES = "ConsultaValores.aspx"
_NOMBRE_SISTEMA = "CNBV, STIV-2: consulta de información de emisoras"
_NOMBRE_REGISTRO = "CNBV, Registro Nacional de Valores"

_POR_PAGINA_ENVIOS = 20
_POR_PAGINA_VALORES = 25
_VIGENCIA_CATALOGO = timedelta(days=1)
_VIGENCIA_FORMULARIO = 600.0
_ENTRE_TRIMESTRES = timedelta(days=75)
"""Lo que puede tardar en llegar, después del reporte de un trimestre, el dictaminado del anterior."""
_CLAVE_AL_INICIO = re.compile(r"^\[\s*([^\]]*?)\s*\]\s*(.*)$")
_CLAVE_AL_FINAL = re.compile(r"^(.*?)\s*\[\s*([^\[\]]*?)\s*\]$")
_NOMBRE_ARCHIVO = re.compile(r"filename=\"?([^\";]+)")


class Emisoras:
    """Emisoras de valores inscritas en la CNBV."""

    def __init__(self, configuracion: Configuracion, transporte: Transporte, cache: Cache) -> None:
        self._transporte = transporte
        self._cache = cache
        self._directorio = configuracion.directorio
        self._formularios = _Memoria()
        self._taxonomias: dict[str, Taxonomia] = {}
        self._candado = threading.Lock()
        # Un reporte anual tarda segundos en leerse y se consulta por partes. El archivo de un envío no cambia.
        self._textos = lru_cache(maxsize=4)(self._leer_textos)

    # ── catálogo ──

    def catalogo(self) -> list[Emisora]:
        """Todas las emisoras: las que envían información periódica y las del Registro Nacional de Valores."""
        return [Emisora(**e) for e in self._catalogo().valor]

    def _catalogo(self) -> Any:
        def producir() -> list[dict[str, Any]]:
            emisoras: dict[str, dict[str, Any]] = {}
            for id_, nombre in self._formulario(_REGISTRO).opciones("comboRegistro"):
                partes = _CLAVE_AL_FINAL.match(nombre)
                emisoras[id_] = {
                    "id": id_,
                    "clave": partes[2] if partes else "",
                    "nombre": partes[1] if partes else nombre,
                    "en_registro": True,
                    "publica_envios": False,
                }
            for id_, nombre in self._formulario(_ENVIOS).opciones("ctl00_DefaultPlaceholder_ComboEmisoras"):
                if id_ == "0":  # «Todas»
                    continue
                partes = _CLAVE_AL_INICIO.match(nombre)
                base = {"id": id_, "clave": partes[1] if partes else "", "nombre": partes[2] if partes else nombre}
                previa = emisoras.get(id_, {"en_registro": False})
                emisoras[id_] = previa | base | {"publica_envios": True}
            return sorted(emisoras.values(), key=lambda e: (not e["publica_envios"], normalizar(e["nombre"])))

        return self._cache.obtener("emisoras/catalogo/1", _VIGENCIA_CATALOGO, producir)

    def buscar(self, texto_: str | None = None, *, limite: int = 20, desplazamiento: int = 0) -> ListaEmisoras:
        """Busca emisoras por clave de cotización o nombre. Primero las que publican envíos."""
        guardado = self._catalogo()
        emisoras = [Emisora(**e) for e in guardado.valor]
        if texto_:
            clave = normalizar(texto_)
            iguales = [e for e in emisoras if normalizar(e.clave) == clave]
            otras = buscar(texto_, emisoras, lambda e: f"{e.nombre} {e.clave}")
            otras.sort(key=lambda e: not e.publica_envios)
            emisoras = iguales + [e for e in otras if e not in iguales]
        pagina = emisoras[desplazamiento : desplazamiento + limite]
        return ListaEmisoras(
            emisoras=pagina,
            pagina=Pagina.de(len(emisoras), desplazamiento, len(pagina)),
            fuente=Fuente(nombre=_NOMBRE_REGISTRO, url=BASE + _REGISTRO, consultado=guardado.consultado),
        )

    def resolver(self, pedido: str, *, para_envios: bool = False) -> Emisora:
        """Encuentra una emisora por clave, id o nombre. Falla si hay más de una."""
        emisoras = [e for e in self.catalogo() if e.publica_envios or not para_envios]
        clave = normalizar(pedido)
        candidatas = [e for e in emisoras if normalizar(e.clave) == clave or e.id == pedido.strip()]
        if len(candidatas) > 1:
            candidatas = [e for e in candidatas if e.publica_envios] or candidatas
        candidatas = candidatas or buscar(pedido, emisoras, lambda e: f"{e.nombre} {e.clave}")
        if len(candidatas) == 1:
            return candidatas[0]
        if candidatas:
            muestra = "; ".join(f"{e.clave} (id {e.id}) = {e.nombre}" for e in candidatas[:8])
            raise ParametroInvalido(
                f"{pedido!r} coincide con {len(candidatas)} emisoras.",
                sugerencia=f"Usa la clave o el id de una: {muestra}.",
            )
        cercanas = parecidos(clave, [normalizar(e.clave) for e in emisoras if e.clave], 4)
        sugerencia = f"¿Será {', '.join(c.upper() for c in cercanas)}? " if cercanas else ""
        raise NoEncontrado(
            f"No hay una emisora {pedido!r}{' que publique envíos' if para_envios else ''}.",
            sugerencia=sugerencia + "Los fideicomisos (FIBRA, CKD, CERPI) suelen aparecer bajo su fiduciario.",
        )

    def ficha(self, emisora: str) -> FichaEmisora:
        """Datos registrales de una emisora y sus inscripciones en el Registro Nacional de Valores."""
        e = self.resolver(emisora)
        if not e.en_registro:
            raise NoEncontrado(
                f"{e.clave or e.nombre} publica envíos, pero no aparece en el Registro Nacional de Valores.",
                sugerencia="Consulta sus envíos.",
            )

        def producir() -> dict[str, Any]:
            formulario = self._formulario(_REGISTRO)
            nombre = dict(formulario.opciones("comboRegistro"))[e.id]
            campos = formulario.campos() | campos_lista("comboRegistro", e.id, nombre, prefijo_vi="")
            general = self._enviar(_REGISTRO, campos | {"__EVENTTARGET": f"{PREFIJO}LinkInformacionGeneral"})
            if general.etiqueta("LabelFolioSector") != e.id:
                raise FormatoInesperado(f"STIV devolvió los datos de otra emisora en vez de {nombre}.")
            datos = self._pagina(_enlace("DatosEmisora", general.contenido))
            registro = self._pagina(_enlace("ConsultaRegistroEmisora", general.contenido))
            # La página trae también domicilio, teléfonos y funcionarios. No se recogen: no son información financiera.
            return {
                "denominacion": datos.etiqueta("LabelDenominacion") or e.nombre,
                "folio_rnv": datos.etiqueta("LabelFolioRnv"),
                "sector": datos.etiqueta("LabelSector"),
                "ramo": datos.etiqueta("LabelRamo"),
                "subramo": datos.etiqueta("LabelSubRamo"),
                "inscripciones": [
                    {"instrumento": c[1], "matricula": c[2] or None, "estatus": c[3], "fecha": _dia_iso(c[4])}
                    for c in (f.celdas for f in registro.filas())
                ],
            }

        guardado = self._cache.obtener(f"emisoras/ficha/{e.id}/1", _VIGENCIA_CATALOGO, producir)
        fuente = Fuente(nombre=_NOMBRE_REGISTRO, url=BASE + _REGISTRO, consultado=guardado.consultado)
        return FichaEmisora.model_validate({**guardado.valor, "emisora": e, "fuente": fuente})

    def valores(
        self,
        emisora: str | None = None,
        *,
        instrumento: str | None = None,
        vigentes: bool = True,
        limite: int = 25,
        desplazamiento: int = 0,
    ) -> ListaValores:
        """Valores inscritos en el Registro Nacional de Valores."""
        formulario = self._formulario(_VALORES)
        prefijo = "ctl00_DefaultPlaceholder_"
        e = self.resolver(emisora) if emisora else None
        opciones = formulario.opciones(f"{prefijo}ComboEmisoras")
        elegida = next((o for o in opciones if o[0] == (e.id if e else "0")), None)
        if elegida is None:
            raise NoEncontrado(f"{emisora} no tiene valores en el Registro Nacional de Valores.")
        tipo = ("0", "Todos [ * ]")
        if instrumento:
            tipos = formulario.opciones(f"{prefijo}ComboBoxInstrumento")
            hallados = buscar(instrumento, tipos, lambda o: o[1])
            if not hallados:
                raise ParametroInvalido(
                    f"No existe el tipo de instrumento {instrumento!r}.",
                    sugerencia=f"Usa uno de: {'; '.join(t for _, t in tipos)}.",
                )
            iguales = [t for t in hallados if normalizar(t[1]) == normalizar(instrumento)]
            if len(hallados) > 1 and not iguales:
                raise ParametroInvalido(
                    f"{instrumento!r} coincide con {len(hallados)} tipos de instrumento.",
                    sugerencia=f"Indica uno: {'; '.join(t for _, t in hallados)}.",
                )
            tipo = (iguales or hallados)[0]
        estatus = next(o for o in formulario.opciones(f"{prefijo}ComboBoxStatus") if o[0] == ("V" if vigentes else "T"))
        campos = (
            campos_lista("ComboEmisoras", *elegida)
            | campos_lista("ComboBoxInstrumento", *tipo)
            | campos_lista("ComboBoxStatus", *estatus)
        )
        total, filas = self._cuadricula(_VALORES, campos, _POR_PAGINA_VALORES, desplazamiento, limite)
        valores = []
        for f in filas:
            nombre = _CLAVE_AL_FINAL.match(f.celdas[1])
            valores.append(
                Valor(
                    emisora=nombre[1] if nombre else f.celdas[1],
                    clave_emisora=nombre[2] if nombre else None,
                    programa=f.celdas[2],
                    estatus=f.celdas[3],
                    fecha=_dia(f.celdas[4]),
                )
            )
        return ListaValores(
            valores=valores,
            pagina=Pagina.de(total, desplazamiento, len(valores)),
            fuente=Fuente(nombre=_NOMBRE_REGISTRO, url=BASE + _VALORES, consultado=datetime.now(UTC)),
        )

    # ── envíos ──

    def envios(
        self,
        emisora: str | None = None,
        *,
        tipo: str | None = None,
        desde: date | None = None,
        hasta: date | None = None,
        limite: int = 20,
        desplazamiento: int = 0,
    ) -> ListaEnvios:
        """Envíos de una emisora, o de todas, del más reciente al más antiguo.

        Sin emisora ni fechas devuelve los últimos siete días.
        """
        if tipo and tipo not in TIPOS_ENVIO:
            raise ParametroInvalido(
                f"No existe el tipo de envío {tipo!r}.", sugerencia=f"Usa uno de: {', '.join(TIPOS_ENVIO)}."
            )
        e = self.resolver(emisora, para_envios=True) if emisora else None
        fin = hasta or datetime.now(UTC).date()
        inicio = desde or (date(1990, 1, 1) if e else fin - timedelta(days=7))
        if inicio > fin:
            raise ParametroInvalido(f"El rango está invertido: {inicio} es posterior a {fin}.")
        opciones = dict(self._formulario(_ENVIOS).opciones("ctl00_DefaultPlaceholder_ComboEmisoras"))
        id_ = e.id if e else "0"
        campos = (
            campos_lista("ComboEmisoras", id_, opciones[id_])
            | campos_fecha("DateDesde", inicio)
            | campos_fecha("DateHasta", fin)
            | {f"{PREFIJO}ComboPeriodo": "0", f"{PREFIJO}ComboTipoInformacion": TIPOS_ENVIO.get(tipo or "", "0")}
        )
        total, filas = self._cuadricula(_ENVIOS, campos, _POR_PAGINA_ENVIOS, desplazamiento, limite)
        envios = []
        for f in filas:
            hallado = re.search(r"PerformCallback\((\d+)\)", " ".join(f.enlaces))
            if hallado is None:
                raise FormatoInesperado("STIV cambió: un envío no trae su identificador.")
            fecha, clave, asunto = f.celdas[:3]
            envios.append(Envio(id=hallado[1], fecha=leer_fecha(fecha), clave_emisora=clave, asunto=asunto))
        return ListaEnvios(
            envios=envios,
            pagina=Pagina.de(total, desplazamiento, len(envios)),
            fuente=Fuente(nombre=_NOMBRE_SISTEMA, url=BASE + _ENVIOS, consultado=datetime.now(UTC)),
        )

    def envio(self, id_: str) -> DetalleEnvio:
        """Qué es un envío y qué archivo trae."""
        numero = str(id_).strip()
        if not numero.isdigit():
            raise ParametroInvalido(f"El id de un envío es un número; se recibió {id_!r}.")
        # Un envío recibido no cambia, así que se guarda sin vencimiento práctico.
        guardado = self._cache.obtener(
            f"emisoras/envio/{numero}/1", timedelta(days=3650), lambda: self._leer_envio(numero)
        )
        fuente = Fuente(nombre=_NOMBRE_SISTEMA, url=BASE + _ENVIOS, consultado=guardado.consultado)
        return DetalleEnvio.model_validate({**guardado.valor, "fuente": fuente})

    def _leer_envio(self, numero: str) -> dict[str, Any]:
        pagina = self._pagina_envio(numero)[1]
        campos: dict[str, str] = {}
        for fila in pagina.arbol.xpath("//tr[count(td)=2]"):
            nombre, valor = (texto(c) for c in fila.xpath("./td"))
            campos.setdefault(normalizar(nombre), valor)
        documento = campos.get("documento")
        if not documento:
            raise FormatoInesperado(f"STIV cambió: el envío {numero} no indica qué documento es.")
        recibido = leer_fecha(campos.get("fecha de recepcion en la cnbv", ""))
        nombre_emisora = campos.get("emisora", "")
        partes = _CLAVE_AL_INICIO.match(nombre_emisora) or _CLAVE_AL_FINAL.match(nombre_emisora)
        al_inicio = bool(_CLAVE_AL_INICIO.match(nombre_emisora))
        archivo = campos.get("archivo adjunto") or None
        return {
            "id": numero,
            "fecha": recibido.isoformat() if recibido else None,
            "clave_emisora": (partes[1] if al_inicio else partes[2]) if partes else "",
            "emisora": (partes[2] if al_inicio else partes[1]) if partes else nombre_emisora,
            "asunto": campos.get("asunto", ""),
            "tipo": campos.get("tipo de informacion", ""),
            "documento": documento,
            "periodicidad": campos.get("periodicidad") or None,
            "archivo": archivo,
            "es_xbrl": "XBRL" in documento and bool(archivo) and not (archivo or "").lower().endswith(".xbri"),
        }

    def _pagina_envio(self, numero: str) -> tuple[str, PaginaWeb]:
        campos = self._formulario(_ENVIOS).campos()
        campos |= {"__CALLBACKID": f"{PREFIJO}callbackPanel", "__CALLBACKPARAM": f"c0:{numero}"}
        respuesta = self._transporte.pedir("POST", BASE + _ENVIOS, formulario=campos).text
        hallado = re.search(r"Detalle\.aspx\?enc=[^'\"\\]+", respuesta)
        if hallado is None:
            raise NoEncontrado(f"No existe el envío {numero}.", sugerencia="Obtén el id de la lista de envíos.")
        return hallado[0], self._pagina(hallado[0])

    def adjunto(self, id_: str) -> Path:
        """Descarga el archivo de un envío y devuelve dónde quedó."""
        envio = self.envio(id_)
        if not envio.archivo:
            raise NoEncontrado(f"El envío {envio.id} no trae archivo.")
        directorio = self._directorio / "archivos" / "envios" / envio.id
        if previos := [p for p in directorio.glob("*") if not p.name.startswith(".")]:
            return previos[0]
        ruta, pagina = self._pagina_envio(envio.id)
        campos = pagina.campos() | {"__EVENTTARGET": "DataViewContenido$DescargaArchivo"}
        respuesta = self._transporte.pedir("POST", BASE + ruta, formulario=campos)
        encabezado = _NOMBRE_ARCHIVO.search(respuesta.headers.get("Content-Disposition", ""))
        if encabezado is None or not respuesta.content:
            raise NoEncontrado(f"La CNBV no entregó el archivo del envío {envio.id}.")
        destino = directorio / _nombre_seguro(unquote_plus(encabezado[1]))
        escribir_atomico(destino, respuesta.content)
        return destino

    def leer(self, id_: str, *, desde: int = 1, maximo_caracteres: int = 20_000) -> ContenidoEnvio:
        """Texto del archivo de un envío. De un reporte XBRL, sus notas y los PDF que lleva dentro."""
        envio = self.envio(id_)
        unidad, partes, indice = self._textos(envio.id)
        return ContenidoEnvio(
            envio=envio,
            contenido=fragmentar(unidad, partes, desde, maximo_caracteres),
            indice=indice if desde == 1 else [],
        )

    def _leer_textos(self, id_: str) -> tuple[str, list[str], list[SeccionEnvio]]:
        envio = self.envio(id_)
        nombre, contenido = self._documento(envio, self.adjunto(id_))
        if not nombre.lower().endswith((".xbrl", ".xml")):
            return *leer_partes(nombre, contenido), []
        partes: list[str] = []
        indice: list[SeccionEnvio] = []
        for titulo, nota in textos(*self._instancia(contenido)):
            indice.append(SeccionEnvio(parte=len(partes) + 1, titulo=titulo))
            if isinstance(nota, str):
                trozos = en_partes(nota)
                lugares = [f"{n} de {len(trozos)}" if len(trozos) > 1 else "" for n in range(1, len(trozos) + 1)]
            else:
                lugares, trozos = paginas_de_pdf(nota)
            for lugar, trozo in zip(lugares, trozos, strict=True):
                partes.append(f"{titulo}{f' ({lugar})' if lugar else ''}\n{trozo}" if trozo else "")
        return "parte", partes, indice

    # ── reportes XBRL ──

    def reporte(
        self,
        emisora: str | None = None,
        *,
        id_envio: str | None = None,
        trimestre: str | None = None,
        estados: Sequence[str] = ESTADOS_PRINCIPALES,
        omitir_ceros: bool = False,
        desde_columna: int = 1,
        maximo_texto: int = 2_000,
    ) -> ReporteXBRL:
        """Estados financieros de un reporte XBRL.

        Se pide por emisora, y entonces se usa el reporte de su último trimestre o el del `trimestre` indicado
        («2026-3»), o por el id de un envío concreto. `desde_columna` continúa un estado con muchas columnas.
        """
        if bool(emisora) == bool(id_envio):
            raise ParametroInvalido("Indica la emisora o el id de un envío, pero no ambos.")
        if desde_columna > 1 and len(estados) != 1:
            raise ParametroInvalido("`desde_columna` continúa un solo estado.", sugerencia="Pide solo ese estado.")
        envio = self.envio(id_envio) if id_envio else self._ultimo_trimestral(str(emisora), trimestre)
        if not envio.es_xbrl:
            raise ParametroInvalido(
                f"El envío {envio.id} ({envio.documento}) no es un reporte XBRL.", sugerencia="Lee su texto."
            )
        instancia, taxonomia = self._instancia(self._documento(envio, self.adjunto(envio.id))[1])
        hechos = contar_hechos(instancia, taxonomia)
        definidos = {e.clave: e for e in taxonomia.estados}
        pedidos = [c for c in dict.fromkeys(estados) if hechos.get(c)]
        if not pedidos and tuple(estados) == ESTADOS_PRINCIPALES:  # Eventos relevantes, Anexo T y similares.
            pedidos = [c for c, n in hechos.items() if n][:1]
        if faltantes := [c for c in estados if c not in definidos and tuple(estados) != ESTADOS_PRINCIPALES]:
            opciones = "; ".join(f"{c} = {definidos[c].titulo}" for c, n in hechos.items() if n)
            raise ParametroInvalido(
                f"El reporte no define el estado {faltantes[0]!r}.", sugerencia=f"Trae: {opciones}."
            )
        return ReporteXBRL(
            envio=envio,
            entidad=instancia.entidad,
            fecha_cierre=_fecha_cierre(instancia),
            moneda=instancia.primero("DescriptionOfPresentationCurrency"),
            taxonomia=taxonomia.url,
            disponibles=[
                EstadoDisponible(clave=c, titulo=definidos[c].titulo, hechos=n) for c, n in hechos.items() if n
            ],
            estados=[
                armar_estado(
                    instancia,
                    taxonomia,
                    definidos[c],
                    maximo_texto=maximo_texto,
                    omitir_ceros=omitir_ceros,
                    desde_columna=desde_columna,
                )
                for c in pedidos
            ],
        )

    def _ultimo_trimestral(self, emisora: str, trimestre: str | None) -> DetalleEnvio:
        """Localiza el reporte XBRL del último trimestre de una emisora, o del que se pida.

        La lista de envíos no dice cuáles son XBRL ni de qué trimestre: hay que abrir cada uno, del más reciente al
        más antiguo. El último recibido puede no ser del último trimestre, porque el cuarto trimestre dictaminado
        suele llegar después del primero del año siguiente. Y un fiduciario entrega los de muchos fideicomisos.
        """
        e = self.resolver(emisora, para_envios=True)
        cierre = _cierre(trimestre) if trimestre else None
        # Un trimestre se entrega en semanas, pero las correcciones pueden llegar meses después.
        tope = min(cierre + timedelta(days=270), _hoy()) if cierre else None
        if cierre and cierre >= _hoy():
            raise NoEncontrado(f"El trimestre {trimestre} todavía no termina.")
        lista = self.envios(e.id, tipo="trimestral", desde=cierre, hasta=tope, limite=30)
        otros: list[str] = []
        ilegibles: list[str] = []
        leidos: list[tuple[date, str, DetalleEnvio]] = []
        for detalle in self._detalles(lista.envios):
            if not detalle.es_xbrl:
                otros.append(detalle.documento)
                continue
            recientes = [d.fecha for _, _, d in leidos if d.fecha]
            if not cierre and recientes and detalle.fecha and detalle.fecha < recientes[0] - _ENTRE_TRIMESTRES:
                break
            try:
                instancia, _ = self._instancia(self._documento(detalle, self.adjunto(detalle.id))[1])
            except (FormatoInesperado, LimiteExcedido, NoEncontrado) as error:
                ilegibles.append(f"{detalle.id} ({error.mensaje})")
                continue
            if fin := _fecha_cierre(instancia):
                leidos.append((fin, instancia.entidad, detalle))
            if len({quien for _, quien, _ in leidos}) > 1:
                raise ParametroInvalido(
                    f"{e.clave or e.nombre} entrega reportes de varios fideicomisos o programas.",
                    sugerencia="Elige el envío por su asunto e indica su id. Los más recientes: "
                    + "; ".join(f"{x.id} = {x.asunto}" for x in lista.envios[:10]) + ".",
                )  # fmt: skip
        hallados = [d for fin, _, d in leidos if fin == (cierre or max(f for f, _, _ in leidos))]
        if hallados:
            return hallados[0]  # Si lo corrigió, el último que envió.
        explicacion = [f"Sí entregó: {', '.join(dict.fromkeys(otros))}."] if otros else []
        if ilegibles:
            explicacion.append(f"No se pudieron leer: {'; '.join(ilegibles)}.")
        if lista.pagina.siguiente:
            explicacion.append(f"Solo se revisaron los {len(lista.envios)} más recientes de {lista.pagina.total}.")
        cual = f" de {trimestre}" if trimestre else ""
        raise NoEncontrado(
            " ".join([f"{e.clave or e.nombre} no tiene un reporte trimestral XBRL{cual}.", *explicacion]),
            sugerencia="Los bancos y grupos financieros reportan en PDF: revisa sus envíos trimestrales, o usa los"
            " conjuntos de datos de su sector.",
        )

    def _detalles(self, envios: Sequence[Envio]) -> Iterator[DetalleEnvio]:
        """Detalle de cada envío, en orden. Se piden de cuatro en cuatro para no abrir los que ya no hagan falta."""
        with ThreadPoolExecutor(4) as hilos:
            for i in range(0, len(envios), 4):
                yield from hilos.map(lambda x: self.envio(x.id), envios[i : i + 4])

    def _instancia(self, contenido: bytes) -> tuple[Instancia, Taxonomia]:
        taxonomia = self._taxonomia(esquema_de(contenido))
        return leer_instancia(contenido, taxonomia), taxonomia

    def _taxonomia(self, url: str) -> Taxonomia:
        url = direccion(url)
        if urlsplit(url).hostname != SERVIDOR:
            raise FormatoInesperado(f"El reporte usa una taxonomía que no es de la CNBV: {url}.")
        with self._candado:
            if url not in self._taxonomias:
                guardado = self._cache.obtener(
                    f"taxonomias/{url}/1",
                    timedelta(days=3650),  # Cada versión de una taxonomía tiene su propia dirección.
                    lambda: compilar(url, lambda u: self._transporte.pedir("GET", u).content).model_dump(),
                )
                self._taxonomias[url] = Taxonomia.model_validate(guardado.valor)
            return self._taxonomias[url]

    def _documento(self, envio: DetalleEnvio, ruta: Path) -> tuple[str, bytes]:
        """Documento principal de un adjunto, que puede venir dentro de un ZIP."""
        contenido = ruta.read_bytes()
        if not contenido.startswith(b"PK") or ruta.suffix.lower() in (".xlsx", ".xlsm", ".docx"):
            return ruta.name, contenido
        extensiones = (".xbrl", ".xml") if envio.es_xbrl else LEGIBLES
        try:
            with zipfile.ZipFile(io.BytesIO(contenido)) as z:
                archivos = [i for i in z.infolist() if "META-INF" not in i.filename]
                # Algunos eventos relevantes son un XBRL aunque su descripción no lo diga.
                legibles = [i for i in archivos if i.filename.lower().endswith(extensiones)] or [
                    i for i in archivos if i.filename.lower().endswith(".xbrl")
                ]
                if not legibles:
                    dentro = ", ".join(z.namelist()[:10])
                    raise FormatoInesperado(
                        f"El adjunto del envío {envio.id} no trae un documento legible. Contiene: {dentro}.",
                        sugerencia="Descarga el archivo original.",
                    )
                principal = max(legibles, key=lambda i: i.file_size)
                if principal.file_size > MAXIMO_DESCOMPRIMIDO:
                    raise LimiteExcedido(f"El adjunto del envío {envio.id} es demasiado grande.")
                return principal.filename, z.read(principal)
        except zipfile.BadZipFile as error:
            raise FormatoInesperado(f"El adjunto del envío {envio.id} está dañado.") from error

    # ── páginas de STIV ──

    def _pagina(self, ruta: str) -> PaginaWeb:
        return PaginaWeb(self._transporte.pedir("GET", BASE + ruta).content.decode("utf-8", "replace"))

    def _enviar(self, ruta: str, campos: Mapping[str, str]) -> PaginaWeb:
        respuesta = self._transporte.pedir("POST", BASE + ruta, formulario=campos)
        return PaginaWeb(respuesta.content.decode("utf-8", "replace"))

    def _formulario(self, ruta: str) -> PaginaWeb:
        """Página inicial de una consulta. Su estado no caduca pronto, así que se reutiliza unos minutos."""
        return self._formularios.obtener(ruta, lambda: self._pagina(ruta))

    def _cuadricula(
        self, ruta: str, campos: Mapping[str, str], por_pagina: int, desplazamiento: int, limite: int
    ) -> tuple[int, list[Fila]]:
        """Ejecuta una búsqueda y trae las páginas necesarias para cubrir el tramo pedido."""
        if limite < 1 or desplazamiento < 0:
            raise ParametroInvalido("`limite` debe ser al menos 1 y `desplazamiento` no puede ser negativo.")
        consulta = f"{ruta}|{sorted(campos.items())}"
        completos = self._formulario(ruta).campos() | dict(campos) | {f"{PREFIJO}BotonBuscar": "Buscar"}
        primera = self._formularios.obtener(consulta, lambda: self._enviar(ruta, completos))
        filas = primera.filas()
        total = primera.total() or len(filas)
        if desplazamiento >= total:
            return total, []
        estado = primera.campos()
        llave = next((v for k, v in estado.items() if k.endswith("$DXKVInput")), "")
        fin = min(desplazamiento + limite, total)
        resultado: list[Fila] = []
        for n in range(desplazamiento // por_pagina, (fin - 1) // por_pagina + 1):
            if n > 0:
                peticion = estado | campos_pagina("GridViewResultados", llave, n)
                respuesta = self._transporte.pedir("POST", BASE + ruta, formulario=peticion).content
                filas = PaginaWeb(_desescapar(respuesta.decode("utf-8", "replace"))).filas()
                if not filas:
                    raise FormatoInesperado(f"STIV cambió: la página {n + 1} de resultados llegó vacía.")
            resultado += filas
        inicio = desplazamiento - desplazamiento // por_pagina * por_pagina
        return total, resultado[inicio : inicio + fin - desplazamiento]


class _Memoria:
    """Páginas recientes, para no repetir la misma consulta al paginar."""

    def __init__(self, maximo: int = 32) -> None:
        self._guardadas: dict[str, tuple[float, PaginaWeb]] = {}
        self._maximo = maximo
        self._candado = threading.Lock()

    def obtener(self, clave: str, producir: Callable[[], PaginaWeb]) -> PaginaWeb:
        with self._candado:
            previa = self._guardadas.get(clave)
        if previa and time.monotonic() - previa[0] < _VIGENCIA_FORMULARIO:
            return previa[1]
        pagina = producir()
        with self._candado:
            self._guardadas[clave] = (time.monotonic(), pagina)
            while len(self._guardadas) > self._maximo:
                self._guardadas.pop(min(self._guardadas, key=lambda k: self._guardadas[k][0]))
        return pagina


def _desescapar(respuesta: str) -> str:
    r"""El contenido de un callback llega como cadena de JavaScript: `<\/script>` tiene que volver a ser etiqueta."""
    return re.sub(r"\\(.)", lambda m: {"r": "\r", "n": "\n", "t": "\t"}.get(m[1], m[1]), respuesta)


def _enlace(pagina: str, contenido: str) -> str:
    hallado = re.search(rf"{pagina}\.aspx\?param1=[^\"'\\ <&]+", contenido)
    if hallado is None:
        raise FormatoInesperado(f"STIV cambió: falta el enlace a {pagina}.")
    return unescape(hallado[0])


def _hoy() -> date:
    return datetime.now(UTC).date()


def _dia(valor: str) -> date | None:
    momento = leer_fecha(valor)
    return momento.date() if momento else None


def _dia_iso(valor: str) -> str | None:
    dia = _dia(valor)
    return dia.isoformat() if dia else None


def _cierre(trimestre: str) -> date:
    """Último día de un trimestre: «2026-3», «2026T3» o «3T2026»."""
    limpio = trimestre.strip().upper()
    hallado = re.fullmatch(r"((?:19|20)\d{2})[- ]?[TQ]?([1-4])", limpio)
    ano, numero = (hallado[1], hallado[2]) if hallado else ("", "")
    if not hallado and (invertido := re.fullmatch(r"([1-4])[TQ][- ]?((?:19|20)\d{2})", limpio)):
        ano, numero = invertido[2], invertido[1]
    if not ano:
        raise ParametroInvalido(f"Trimestre inválido: {trimestre!r}.", sugerencia="Usa AAAA-T, por ejemplo 2026-3.")
    mes = int(numero) * 3
    return date(int(ano), mes, 31 if mes in (3, 12) else 30)


def _fecha_cierre(instancia: Instancia) -> date | None:
    cierre = instancia.primero("DateOfEndOfReportingPeriod2013")
    return date.fromisoformat(cierre[:10]) if cierre else None


def _nombre_seguro(nombre: str) -> str:
    """Nombre de archivo sin rutas ni caracteres problemáticos: viene de fuera."""
    limpio = re.sub(r"[^\w .()+-]", "_", PurePosixPath(nombre.replace("\\", "/")).name).strip(" .")
    return limpio[-150:] or "adjunto"
