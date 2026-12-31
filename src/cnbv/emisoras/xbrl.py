"""Lectura de reportes XBRL y su acomodo en los estados que define la taxonomía."""

from __future__ import annotations

from base64 import b64decode
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from lxml import etree

from cnbv.documentos import texto_de_html
from cnbv.emisoras.modelos import ColumnaEstado, EstadoFinanciero, RenglonEstado
from cnbv.emisoras.taxonomia import ANALIZADOR, ROL_INICIO, EstadoXBRL, Taxonomia
from cnbv.errores import FormatoInesperado

_XBRLI = "{http://www.xbrl.org/2003/instance}"
_XBRLDI = "{http://xbrl.org/2006/xbrldi}"
_LINK = "{http://www.xbrl.org/2003/linkbase}"
_XLINK = "{http://www.w3.org/1999/xlink}"
_PDF_BASE64 = "JVBERi0"
_NULO = "{http://www.w3.org/2001/XMLSchema-instance}nil"

Dimensiones = tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class Contexto:
    inicio: date | None
    """None si el contexto es un instante."""
    fin: date
    dimensiones: Dimensiones


@dataclass(frozen=True, slots=True)
class Hecho:
    concepto: str
    contexto: Contexto
    unidad: str | None
    valor: int | float | str | None


@dataclass(frozen=True, slots=True)
class Instancia:
    esquema: str
    entidad: str
    hechos: tuple[Hecho, ...]

    def documentos(self) -> list[tuple[str, bytes]]:
        """PDF que vienen dentro del reporte, codificados en base64."""
        encontrados = []
        for h in self.hechos:
            if isinstance(h.valor, str) and h.valor.startswith(_PDF_BASE64):
                try:
                    encontrados.append((h.concepto, b64decode(h.valor)))
                except ValueError as error:
                    raise FormatoInesperado("El PDF incluido en el reporte está dañado.") from error
        return encontrados

    def primero(self, nombre: str) -> str | None:
        """Valor del primer hecho sin dimensiones cuyo concepto termina con ese nombre."""
        for h in self.hechos:
            if h.concepto.endswith(f":{nombre}") and not h.contexto.dimensiones and h.valor is not None:
                return str(h.valor)
        return None


def esquema_de(contenido: bytes) -> str:
    """Punto de entrada de la taxonomía que usa un reporte."""
    referencias = _analizar(contenido).findall(f"{_LINK}schemaRef")
    if not referencias:
        raise FormatoInesperado("El reporte XBRL no indica su taxonomía.")
    return referencias[0].get(f"{_XLINK}href") or ""


def leer_instancia(contenido: bytes, taxonomia: Taxonomia) -> Instancia:
    raiz = _analizar(contenido)

    def clave(nombre: str, espacios: dict[str | None, str]) -> str:
        """«prefijo:Nombre» con el prefijo de la taxonomía, que puede no ser el que usó el reporte."""
        prefijo, _, local = nombre.strip().rpartition(":")
        espacio = espacios.get(prefijo or None, "")
        return f"{taxonomia.espacios.get(espacio, prefijo)}:{local}"

    contextos: dict[str, Contexto] = {}
    entidad = ""
    for c in raiz.iterfind(f"{_XBRLI}context"):
        entidad = entidad or (c.findtext(f"{_XBRLI}entity/{_XBRLI}identifier") or "").strip()
        dimensiones = []
        for m in c.iter(f"{_XBRLDI}explicitMember", f"{_XBRLDI}typedMember"):
            eje = clave(m.get("dimension") or "", m.nsmap)
            if m.tag == f"{_XBRLDI}explicitMember":
                dimensiones.append((eje, clave(m.text or "", m.nsmap)))
            else:
                dimensiones.append((eje, " ".join("".join(m.itertext()).split())))
        inicio, fin = _periodo(c)
        contextos[c.get("id") or ""] = Contexto(inicio, fin, tuple(sorted(dimensiones)))

    unidades = {u.get("id") or "": _unidad(u) for u in raiz.iterfind(f"{_XBRLI}unit")}
    hechos = []
    for e in raiz:
        contexto = contextos.get(e.get("contextRef") or "")
        if contexto is None or not isinstance(e.tag, str):
            continue
        nombre = etree.QName(e)
        concepto = f"{taxonomia.espacios.get(nombre.namespace or '', e.prefix)}:{nombre.localname}"
        unidad = unidades.get(e.get("unitRef") or "")
        hechos.append(Hecho(concepto, contexto, unidad, _valor(e, numerico=unidad is not None)))
    entidad = entidad or "Sin identificar"
    return Instancia(esquema_de(contenido), entidad, tuple(hechos))


def _analizar(contenido: bytes) -> etree._Element:
    try:
        raiz = etree.fromstring(contenido, ANALIZADOR)
    except etree.XMLSyntaxError as error:
        raise FormatoInesperado("El adjunto no es un XBRL válido.") from error
    if raiz.tag != f"{_XBRLI}xbrl":
        raise FormatoInesperado("El adjunto es un XML, pero no un reporte XBRL.")
    return raiz


def _periodo(contexto: etree._Element) -> tuple[date | None, date]:
    def fecha(nombre: str) -> date | None:
        valor = contexto.findtext(f"{_XBRLI}period/{_XBRLI}{nombre}")
        return date.fromisoformat(valor.strip()[:10]) if valor else None

    fin = fecha("instant") or fecha("endDate")
    if fin is None:
        raise FormatoInesperado("El reporte XBRL tiene un contexto sin periodo.")
    return fecha("startDate"), fin


def _unidad(unidad: etree._Element) -> str:
    def medidas(ruta: str) -> str:
        return "*".join((m.text or "").strip().split(":")[-1] for m in unidad.iterfind(ruta))

    simple = medidas(f"{_XBRLI}measure")
    if simple:
        return simple
    division = f"{_XBRLI}divide/{_XBRLI}unit"
    return f"{medidas(f'{division}Numerator/{_XBRLI}measure')}/{medidas(f'{division}Denominator/{_XBRLI}measure')}"


def _valor(elemento: etree._Element, *, numerico: bool) -> int | float | str | None:
    contenido = "".join(elemento.itertext()).strip()
    if elemento.get(_NULO) == "true" or not contenido:
        return None
    if not numerico:
        return texto_de_html(contenido) if "<" in contenido else contenido
    try:
        exacto = Decimal(contenido)
    except InvalidOperation as error:
        raise FormatoInesperado(f"El reporte XBRL trae un número inválido: {contenido[:40]!r}.") from error
    return int(exacto) if exacto == exacto.to_integral_value() else float(exacto)


def contar_hechos(instancia: Instancia, taxonomia: Taxonomia) -> dict[str, int]:
    """Cuántos hechos trae el reporte para cada estado de la taxonomía."""
    por_concepto: dict[str, int] = defaultdict(int)
    for h in instancia.hechos:
        por_concepto[h.concepto] += h.valor is not None
    return {e.clave: sum(por_concepto[c] for c in {c for c, _, _ in e.arbol}) for e in taxonomia.estados}


def armar_estado(
    instancia: Instancia,
    taxonomia: Taxonomia,
    estado: EstadoXBRL,
    *,
    maximo_texto: int,
    omitir_ceros: bool = False,
    maximo_columnas: int = 60,
) -> EstadoFinanciero:
    """Acomoda los hechos de un estado: conceptos en renglones, y periodos y dimensiones en columnas."""
    conceptos = {c for c, _, _ in estado.arbol}
    # Un concepto aparece en varios estados. Aquí solo van los hechos cuyas dimensiones pertenecen a este.
    propios = [
        h
        for h in instancia.hechos
        if h.concepto in conceptos
        and h.valor is not None
        and all(eje in conceptos for eje, _ in h.contexto.dimensiones)
    ]
    # En un estado de flujos el saldo inicial y el final son instantes: van en la columna de su periodo.
    duraciones = {(h.contexto.inicio, h.contexto.fin) for h in propios if h.contexto.inicio}
    con_rol = {(c, rol) for c, _, rol in estado.arbol}
    valores: dict[tuple[str, bool], dict[tuple[date | None, date, Dimensiones], Hecho]] = defaultdict(dict)
    columnas: set[tuple[date | None, date, Dimensiones]] = set()
    for h in propios:
        c = h.contexto
        if c.inicio or not duraciones:
            destinos = [((c.inicio, c.fin, c.dimensiones), False)]
        else:
            abre = (h.concepto, ROL_INICIO) in con_rol
            destinos = [((i, f, c.dimensiones), False) for i, f in duraciones if f == c.fin]
            destinos += [
                ((i, f, c.dimensiones), True)
                for i, f in duraciones
                if abre and i and i - c.fin <= timedelta(days=1) and c.fin <= i
            ]
        for columna, inicial in destinos:
            valores[h.concepto, inicial][columna] = h
            columnas.add(columna)
    orden = sorted(columnas, key=lambda x: (-x[1].toordinal(), len(x[2]), x[2], -(x[0] or x[1]).toordinal()))
    omitidas = max(0, len(orden) - maximo_columnas)
    orden = orden[:maximo_columnas]

    renglones: list[RenglonEstado] = []
    recortado, en_cero = False, 0
    for concepto, nivel, rol in estado.arbol:
        definicion = taxonomia.conceptos[concepto]
        fila = valores.get((concepto, rol == ROL_INICIO), {})
        celdas = [fila.get(c) for c in orden]
        if not definicion.abstracto and not any(celdas):
            continue
        if omitir_ceros and not definicion.abstracto and all(c is None or c.valor == 0 for c in celdas):
            en_cero += 1
            continue
        textos: list[int | float | str | None] = []
        for celda in celdas:
            valor = celda.valor if celda else None
            if isinstance(valor, str) and valor.startswith(_PDF_BASE64):
                valor = f"[PDF incluido en el reporte, de unos {len(valor) * 3 // 4096} KB]"
            if isinstance(valor, str) and len(valor) > maximo_texto:
                valor, recortado = valor[:maximo_texto] + "…", True
            textos.append(valor)
        renglones.append(
            RenglonEstado(
                concepto=concepto,
                etiqueta=taxonomia.etiqueta(concepto, rol),
                nivel=nivel,
                unidad=next((c.unidad for c in celdas if c and c.unidad), None),
                valores=[] if definicion.abstracto else textos,
            )
        )
    return EstadoFinanciero(
        clave=estado.clave,
        titulo=estado.titulo,
        columnas=[
            ColumnaEstado(inicio=i, fin=f, dimensiones={taxonomia.etiqueta(e): taxonomia.etiqueta(m) for e, m in d})
            for i, f, d in orden
        ],
        renglones=_sin_secciones_vacias(renglones),
        columnas_omitidas=omitidas,
        renglones_en_cero=en_cero,
        texto_recortado=recortado,
    )


def _sin_secciones_vacias(renglones: list[RenglonEstado]) -> list[RenglonEstado]:
    """Quita los encabezados que no tienen ningún dato debajo."""
    conservados: list[RenglonEstado] = []
    minimo = 0  # Nivel más profundo que todavía necesita su encabezado.
    for r in reversed(renglones):
        if r.valores:
            conservados.append(r)
            minimo = max(minimo, r.nivel)
        elif r.nivel < minimo:
            conservados.append(r)
            minimo = r.nivel
    return conservados[::-1]
