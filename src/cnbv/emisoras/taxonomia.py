"""Taxonomías XBRL de la CNBV: qué estados existen, en qué orden van sus conceptos y cómo se llaman en español.

Se compilan desde https://taxonomiasxbrl.cnbv.gob.mx la primera vez que un reporte usa cada una y se guardan en
disco. No se incluyen en el paquete porque la IFRS Foundation limita su redistribución.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urldefrag, urljoin, urlsplit

from lxml import etree
from pydantic import BaseModel

from cnbv.errores import FormatoInesperado

SERVIDOR = "taxonomiasxbrl.cnbv.gob.mx"
_SERVIDOR_ANTERIOR = "emisnet.bmv.com.mx"
"""Aquí apuntan los reportes de 2015 a 2018. La CNBV publica esas mismas taxonomías en las mismas rutas."""

_XS = "{http://www.w3.org/2001/XMLSchema}"
_LINK = "{http://www.xbrl.org/2003/linkbase}"
_XLINK = "{http://www.w3.org/1999/xlink}"
_XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"
_ETIQUETA_GENERICA = "{http://xbrl.org/2008/label}label"
_ENLACE_GENERICO = "{http://xbrl.org/2008/generic}link"
_PADRE_HIJO = "http://www.xbrl.org/2003/arcrole/parent-child"
_CONCEPTO_ETIQUETA = "http://www.xbrl.org/2003/arcrole/concept-label"

ROL_ETIQUETA = "http://www.xbrl.org/2003/role/label"
ROL_INICIO = "http://www.xbrl.org/2003/role/periodStartLabel"

# Archivos que no aportan orden ni nombres: fórmulas, cálculo, definiciones, referencias y documentación.
_OMITIBLES = re.compile(r"/(?:formula/|(?:cal|def|ref|gre|doc|dim)_)")
_CLAVE = re.compile(r"^\s*\[(\w+)\]\s*(.+?)\s*$", re.S)
_MAXIMO_ARCHIVOS = 600

ANALIZADOR = etree.XMLParser(
    resolve_entities=False,
    no_network=True,
    load_dtd=False,
    remove_comments=True,
    # Los reportes anuales llevan sus PDF dentro de un solo elemento, que rebasa el tope normal de 10 MB.
    huge_tree=True,
)


class ConceptoXBRL(BaseModel):
    etiqueta: str
    etiquetas: dict[str, str] = {}
    abstracto: bool = False


class EstadoXBRL(BaseModel):
    clave: str
    titulo: str
    arbol: list[tuple[str, int, str]]
    """Concepto, nivel y rol de la etiqueta con que se muestra."""


class Taxonomia(BaseModel):
    url: str
    espacios: dict[str, str]
    conceptos: dict[str, ConceptoXBRL]
    estados: list[EstadoXBRL]

    def etiqueta(self, concepto: str, rol: str = ROL_ETIQUETA) -> str:
        definido = self.conceptos.get(concepto)
        if definido is None:
            return concepto
        return definido.etiquetas.get(rol) or definido.etiqueta


def direccion(referencia: str, base: str = "") -> str:
    """Dirección absoluta de un archivo de taxonomía, en el servidor de la CNBV si es de los que ella publica."""
    partes = urlsplit(urljoin(base, referencia))
    if partes.hostname in (SERVIDOR, _SERVIDOR_ANTERIOR):
        partes = partes._replace(scheme="https", netloc=SERVIDOR)
    return partes.geturl()


def compilar(url: str, leer: Callable[[str], bytes]) -> Taxonomia:
    """Recorre una taxonomía desde su punto de entrada y se queda con lo necesario para presentar un reporte."""
    documentos = _recorrer(url, leer)
    esquemas = {u: d for u, d in documentos.items() if d.tag == f"{_XS}schema"}
    enlaces = {u: d for u, d in documentos.items() if d.tag == f"{_LINK}linkbase"}

    espacios: dict[str, str] = {}
    claves: dict[str, str] = {}  # «esquema.xsd#id» → «prefijo:Nombre»
    abstractos: set[str] = set()
    roles: dict[str, tuple[str, str]] = {}  # URI del rol → («esquema.xsd#id», definición)
    for u, d in esquemas.items():
        espacio = d.get("targetNamespace") or ""
        prefijo = next((p for p, e in d.nsmap.items() if e == espacio and p), None) or urlsplit(u).path.split("/")[-1]
        espacios[espacio] = prefijo
        for e in d.iterfind(f"{_XS}element[@id]"):
            clave = claves[f"{u}#{e.get('id')}"] = f"{prefijo}:{e.get('name')}"
            if e.get("abstract") == "true":
                abstractos.add(clave)
        for r in d.iter(f"{_LINK}roleType"):
            definicion = r.findtext(f"{_LINK}definition") or ""
            roles[r.get("roleURI") or ""] = (f"{u}#{r.get('id')}", definicion)

    etiquetas = _etiquetas(enlaces)
    hijos: dict[str, dict[str, list[tuple[float, str, str]]]] = defaultdict(lambda: defaultdict(list))
    for u, d in enlaces.items():
        for enlace in d.iterfind(f"{_LINK}presentationLink"):
            localizadores = _localizadores(u, enlace)
            for arco in enlace.iterfind(f"{_LINK}presentationArc"):
                if arco.get(f"{_XLINK}arcrole") != _PADRE_HIJO or arco.get("use") == "prohibited":
                    continue
                orden, rol = float(arco.get("order") or 1), arco.get("preferredLabel") or ROL_ETIQUETA
                for padre in localizadores[arco.get(f"{_XLINK}from")]:
                    for hijo in localizadores[arco.get(f"{_XLINK}to")]:
                        hijos[enlace.get(f"{_XLINK}role") or ""][padre].append((orden, hijo, rol))

    estados: list[EstadoXBRL] = []
    usados: set[str] = set()
    for uri, arcos in hijos.items():
        ancla, definicion = roles.get(uri, ("", ""))
        titulo = etiquetas.get(ancla, {}).get(("es", ""), "") or definicion or uri.rsplit("/", 1)[-1]
        partes = _CLAVE.match(titulo)
        arbol = [(claves[c], nivel, rol) for c, nivel, rol in _aplanar(arcos) if c in claves]
        usados.update(c for c, _, _ in arbol)
        estados.append(
            EstadoXBRL(
                clave=partes[1] if partes else uri.rsplit("/", 1)[-1],
                titulo=partes[2] if partes else titulo,
                arbol=arbol,
            )
        )
    conceptos: dict[str, ConceptoXBRL] = {}
    for ancla, clave in claves.items():
        if clave not in usados:
            continue
        propias = etiquetas.get(ancla, {})
        por_rol = {rol: t for (idioma, rol), t in sorted(propias.items()) if idioma in ("en", "es")}
        conceptos[clave] = ConceptoXBRL(
            etiqueta=por_rol.pop(ROL_ETIQUETA, clave.split(":")[-1]), etiquetas=por_rol, abstracto=clave in abstractos
        )
    if not estados:
        raise FormatoInesperado(f"La taxonomía {url} no define ningún estado.")
    return Taxonomia(url=url, espacios=espacios, conceptos=conceptos, estados=sorted(estados, key=lambda e: e.clave))


def _recorrer(url: str, leer: Callable[[str], bytes]) -> dict[str, etree._Element]:
    """Descarga por niveles el punto de entrada y todo lo que enlaza dentro del servidor de la CNBV."""
    documentos: dict[str, etree._Element] = {}
    pendientes = {url}
    with ThreadPoolExecutor(8) as hilos:
        while pendientes:
            if len(documentos) + len(pendientes) > _MAXIMO_ARCHIVOS:
                raise FormatoInesperado(f"La taxonomía {url} enlaza más de {_MAXIMO_ARCHIVOS} archivos.")
            lote = sorted(pendientes)
            for u, contenido in zip(lote, hilos.map(leer, lote), strict=True):
                try:
                    documentos[u] = etree.fromstring(contenido, ANALIZADOR)
                except etree.XMLSyntaxError as error:
                    raise FormatoInesperado(f"{u} no es un XML válido.") from error
            pendientes = {e for u in lote for e in _enlazados(u, documentos[u])} - documentos.keys()
    return documentos


def _enlazados(base: str, documento: etree._Element) -> Iterable[str]:
    referencias = [e.get("schemaLocation") for e in documento.iter(f"{_XS}import", f"{_XS}include")]
    referencias += [e.get(f"{_XLINK}href") for e in documento.iter(f"{_LINK}linkbaseRef", f"{_LINK}loc")]
    for referencia in referencias:
        absoluta = urldefrag(direccion(referencia or "", base)).url
        if urlsplit(absoluta).hostname == SERVIDOR and not _OMITIBLES.search(absoluta):
            yield absoluta


def _localizadores(base: str, enlace: etree._Element) -> dict[str | None, list[str]]:
    destinos: dict[str | None, list[str]] = defaultdict(list)
    for loc in enlace.iterfind(f"{_LINK}loc"):
        destinos[loc.get(f"{_XLINK}label")].append(direccion(loc.get(f"{_XLINK}href") or "", base))
    return destinos


def _etiquetas(enlaces: dict[str, etree._Element]) -> dict[str, dict[tuple[str, str], str]]:
    """Etiquetas por ancla, y dentro de cada una por idioma y rol. Las genéricas nombran roles y no llevan rol."""
    resultado: dict[str, dict[tuple[str, str], str]] = defaultdict(dict)
    for u, d in enlaces.items():
        for enlace in d.iter(f"{_LINK}labelLink", _ENLACE_GENERICO):
            generico = enlace.tag == _ENLACE_GENERICO
            recursos: dict[str | None, list[tuple[tuple[str, str], str]]] = defaultdict(list)
            for r in enlace.iter(_ETIQUETA_GENERICA if generico else f"{_LINK}label"):
                rol = "" if generico else r.get(f"{_XLINK}role") or ROL_ETIQUETA
                recursos[r.get(f"{_XLINK}label")].append((((r.get(_XML_LANG) or "")[:2], rol), "".join(r.itertext())))
            localizadores = _localizadores(u, enlace)
            for arco in enlace:
                if arco.get(f"{_XLINK}type") != "arc":
                    continue
                if not generico and arco.get(f"{_XLINK}arcrole") != _CONCEPTO_ETIQUETA:
                    continue
                for ancla in localizadores[arco.get(f"{_XLINK}from")]:
                    for llave, valor in recursos[arco.get(f"{_XLINK}to")]:
                        resultado[ancla][llave] = " ".join(valor.split())
    return resultado


def _aplanar(arcos: dict[str, list[tuple[float, str, str]]]) -> list[tuple[str, int, str]]:
    """Convierte los arcos de un rol en una lista ordenada con su nivel."""
    con_padre = {hijo for lista in arcos.values() for _, hijo, _ in lista}
    salida: list[tuple[str, int, str]] = []

    def visitar(concepto: str, nivel: int, rol: str, ancestros: frozenset[str]) -> None:
        salida.append((concepto, nivel, rol))
        for _, hijo, rol_hijo in sorted(arcos.get(concepto, ()), key=lambda a: a[0]):
            if hijo not in ancestros:
                visitar(hijo, nivel + 1, rol_hijo, ancestros | {hijo})

    for raiz in arcos:
        if raiz not in con_padre:
            visitar(raiz, 0, ROL_ETIQUETA, frozenset({raiz}))
    return salida
