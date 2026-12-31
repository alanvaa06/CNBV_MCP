"""Texto de los documentos que publica la CNBV: PDF, HTML, Word y Excel."""

from __future__ import annotations

import io
import re
import threading
import zipfile
from base64 import b64decode
from pathlib import PurePosixPath

import pypdfium2
from lxml import etree, html
from pydantic import Field
from python_calamine import CalamineError, CalamineWorkbook

from cnbv.errores import FormatoInesperado, LimiteExcedido, NoEncontrado, ParametroInvalido
from cnbv.modelos import Modelo

MAXIMO_DESCOMPRIMIDO = 200 * 1024 * 1024
"""Tope al abrir archivos comprimidos ajenos."""
_MAXIMO_PAGINA = 15_000
"""Caracteres de una página de PDF que se entregan juntos. Una página normal tiene unos tres mil."""

# PDFium no admite uso concurrente desde varios hilos.
_CANDADO_PDF = threading.Lock()
# Un PDF en base64 empieza siempre igual.
_PDF_INCRUSTADO = re.compile(r"JVBERi0[A-Za-z0-9+/=\s]{500,}")
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_BLOQUES = ("p", "div", "tr", "li", "table", "h1", "h2", "h3", "h4", "h5", "h6")
_XLSX = (".xlsx", ".xls", ".xlsm", ".xlsb")
LEGIBLES = (".pdf", ".html", ".htm", ".xhtml", ".txt", ".csv", ".docx", *_XLSX)


class FragmentoTexto(Modelo):
    """Parte de un documento largo."""

    texto: str
    unidad: str = Field(description="En qué se divide el documento: página o parte")
    desde: int = Field(description="Primera página o parte incluida, contando desde 1")
    hasta: int
    total: int
    siguiente: int | None = Field(None, description="Página o parte con que continúa; null si ya terminó")
    recortado: bool = Field(False, description="Si la página no cupo completa: pídela con un máximo mayor")
    sin_texto: list[int] = Field([], description="Páginas sin texto extraíble; suelen ser imágenes escaneadas")


def leer_partes(nombre: str, contenido: bytes) -> tuple[str, list[str]]:
    """Texto completo de un documento y en qué se divide."""
    extension = PurePosixPath(nombre.lower().strip()).suffix
    if b"%PDF" in contenido[:1024]:  # Los lectores de PDF aceptan basura antes del encabezado, y la CNBV la manda.
        lugares, paginas = paginas_de_pdf(contenido)
        if not any(", parte " in lugar for lugar in lugares):
            return "página", paginas
        return "parte", [f"[{lugar}]\n{p}" for lugar, p in zip(lugares, paginas, strict=True)]
    if extension in _XLSX:
        return "parte", _partes_de_excel(contenido)
    if extension == ".docx":
        return "parte", en_partes(_texto_de_word(contenido))
    if extension in (".html", ".htm", ".xhtml"):
        return "parte", _partes_de_html(contenido.decode("utf-8", "replace"))
    if extension in (".txt", ".csv"):
        return "parte", en_partes(_decodificar(contenido))
    raise FormatoInesperado(
        f"No se puede extraer texto de {nombre!r}.",
        sugerencia=f"Descarga el archivo original. Se leen: {', '.join(LEGIBLES)}.",
    )


def fragmentar(unidad: str, partes: list[str], desde: int, maximo_caracteres: int) -> FragmentoTexto:
    """Junta páginas completas a partir de `desde` sin pasarse del máximo.

    Siempre incluye al menos una; si no cabe entera, la recorta y lo indica.
    """
    if not partes:
        raise NoEncontrado("El documento está vacío.")
    if not 1 <= desde <= len(partes):
        raise ParametroInvalido(f"El documento va de la {unidad} 1 a la {len(partes)}; se pidió la {desde}.")
    hasta, largo = desde, len(partes[desde - 1])
    while hasta < len(partes) and largo + len(partes[hasta]) <= maximo_caracteres:
        largo += len(partes[hasta])
        hasta += 1
    elegidas = partes[desde - 1 : hasta]
    texto = "\n\n".join(f"[{unidad} {n}]\n{p}" for n, p in enumerate(elegidas, desde) if p)
    recortado = largo > maximo_caracteres
    return FragmentoTexto(
        texto=texto[:maximo_caracteres] if recortado else texto,
        unidad=unidad,
        desde=desde,
        hasta=hasta,
        total=len(partes),
        siguiente=hasta + 1 if hasta < len(partes) else None,
        recortado=recortado,
        sin_texto=[n for n, p in enumerate(elegidas, desde) if not p.strip()],
    )


def texto_de_pdf(contenido: bytes) -> list[str]:
    """Texto por página."""
    with _CANDADO_PDF:
        try:
            pdf = pypdfium2.PdfDocument(contenido)
        except pypdfium2.PdfiumError as error:
            raise FormatoInesperado("El PDF está dañado o protegido con contraseña.") from error
        try:
            paginas = []
            for pagina in pdf:
                texto = pagina.get_textpage()
                paginas.append(limpiar(texto.get_text_bounded()))
                texto.close()
                pagina.close()
            return paginas
        finally:
            pdf.close()


def paginas_de_pdf(contenido: bytes) -> tuple[list[str], list[str]]:
    """Texto por página, con el nombre de cada una. Las enormes (planos, tablas en letra mínima) van en varias."""
    paginas = texto_de_pdf(contenido)
    lugares, textos = [], []
    for n, pagina in enumerate(paginas, 1):
        trozos = en_partes(pagina, _MAXIMO_PAGINA) or [""]
        for k, trozo in enumerate(trozos, 1):
            lugares.append(
                f"página {n} de {len(paginas)}" + (f", parte {k} de {len(trozos)}" if len(trozos) > 1 else "")
            )
            textos.append(trozo)
    return lugares, textos


def texto_de_html(contenido: str) -> str:
    """Texto visible, con saltos de línea entre bloques y « | » entre celdas."""
    try:
        arbol = html.fromstring(contenido.encode("utf-8"), parser=html.HTMLParser(encoding="utf-8"))
    except (etree.ParserError, ValueError):
        return ""
    for e in arbol.xpath("//script|//style|//head|//*[local-name()='header' or name()='ix:header']"):
        e.drop_tree()
    for e in arbol.iter():
        if e.tag == "br" or e.tag in _BLOQUES:
            e.tail = "\n" + (e.tail or "")
        elif e.tag in ("td", "th") and e.getnext() is not None:
            e.tail = " | " + (e.tail or "")
    return limpiar(str(arbol.text_content()))


def _partes_de_html(contenido: str) -> list[str]:
    """Texto de un HTML y de los PDF que traiga incrustados, como los informes en iXBRL."""
    incrustados = _PDF_INCRUSTADO.findall(contenido)
    partes = en_partes(texto_de_html(_PDF_INCRUSTADO.sub("[documento PDF incluido más adelante]", contenido)))
    for pdf in incrustados:
        try:
            partes += texto_de_pdf(b64decode(re.sub(r"\s", "", pdf)))
        except ValueError as error:
            raise FormatoInesperado("El PDF incluido en el documento está dañado.") from error
    return partes


def limpiar(texto: str) -> str:
    """Quita espacios sobrantes y caracteres de control sin perder los saltos de línea."""
    texto = texto.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    # PDFium marca con U+FFFE el guion con que se corta una palabra al final del renglón.
    texto = re.sub(r"[\ufffe\u00ad]\s*", "", texto)
    texto = re.sub(r"[\x00-\x08\x0b-\x1f\ufeff\uffff]", "", texto)
    texto = re.sub(r"[ \t]+", " ", texto)
    return re.sub(r" ?\n ?(?:\n ?)+", "\n\n", re.sub(r" ?\n ?", "\n", texto)).strip()


def _decodificar(contenido: bytes) -> str:
    """La CNBV publica texto en UTF-8 y en Windows-1252, sin decir en cuál."""
    try:
        return contenido.decode("utf-8-sig")
    except UnicodeDecodeError:
        return contenido.decode("cp1252", "replace")


def _partes_de_excel(contenido: bytes) -> list[str]:
    """Una parte por hoja; las hojas largas, en varias. Todas dicen de qué hoja son."""
    try:
        libro = CalamineWorkbook.from_filelike(io.BytesIO(contenido))
        partes = []
        for nombre in libro.sheet_names:
            filas = libro.get_sheet_by_name(nombre, load_merged_cells=False).to_python(skip_empty_area=True)
            renglones = (" | ".join("" if c is None else str(c).strip() for c in f).rstrip(" |") for f in filas)
            tramos = en_partes("\n".join(r for r in renglones if r)) or [""]
            for n, tramo in enumerate(tramos, 1):
                titulo = f"Hoja {nombre}" + (f" ({n} de {len(tramos)})" if len(tramos) > 1 else "")
                partes.append(f"{titulo}\n{tramo}".strip())
        return partes
    except CalamineError as error:
        raise FormatoInesperado("El archivo de Excel está dañado o protegido.") from error


def _texto_de_word(contenido: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(contenido)) as z:
            informacion = z.getinfo("word/document.xml")
            if informacion.file_size > MAXIMO_DESCOMPRIMIDO:
                raise LimiteExcedido("El documento de Word es demasiado grande.")
            raiz = etree.fromstring(z.read(informacion), etree.XMLParser(resolve_entities=False, no_network=True))
    except (zipfile.BadZipFile, KeyError, etree.XMLSyntaxError) as error:
        raise FormatoInesperado("El archivo de Word está dañado.") from error
    parrafos = ("".join(t.text or "" for t in p.iter(f"{_W}t")) for p in raiz.iter(f"{_W}p"))
    return limpiar("\n".join(parrafos))


def en_partes(texto: str, largo: int = 4000) -> list[str]:
    """Corta un texto corrido en partes de tamaño parecido. Solo parte los renglones que no caben en una."""
    partes, actual = [], ""
    renglones = (r[i : i + largo] for r in texto.split("\n") for i in range(0, max(len(r), 1), largo))
    for renglon in renglones:
        if actual and len(actual) + len(renglon) > largo:
            partes.append(actual.strip())
            actual = ""
        actual += renglon + "\n"
    if actual.strip():
        partes.append(actual.strip())
    return partes
