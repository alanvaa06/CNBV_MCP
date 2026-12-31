"""Lectura de los archivos de la CNBV: codificación, encabezados y catálogos.

Los archivos vienen en UTF-8 (con y sin BOM) o en Windows-1252, los encabezados cambian de nombre entre sectores
y la jerarquía de los conceptos está en la sangría del texto. Todo eso se resuelve aquí.
"""

from __future__ import annotations

import codecs
import csv
import io
import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import IO, Any

from python_calamine import CalamineError, CalamineWorkbook

from cnbv.errores import FormatoInesperado
from cnbv.texto import normalizar

_BLOQUE = 4 * 1024 * 1024
_SANGRIA = re.compile(r"^(?:\s|\.{2,}|…)+")
_ESPACIOS = re.compile(r"\s+")
# La CNBV distingue conceptos homónimos agregándoles signos al final: «Tarjeta de crédito,» o «Comercialesˆ».
_SIGNOS_FINALES = re.compile(r"(?:[\s'`´ˆ‚·?,¸¨-]|(?<=\w{4})\.)+$")


@dataclass(frozen=True, slots=True)
class ConceptoLeido:
    id: str
    descripcion: str
    ruta: str
    """Conceptos que lo contienen y su nombre, separados por « › »."""
    nivel: int
    tema: str
    orden: int
    indicador: bool


@dataclass(frozen=True, slots=True)
class InstitucionLeida:
    id: str
    nombre: str
    es_agregado: bool
    orden: int


def decodificar(contenido: bytes) -> str:
    """UTF-8 si es válido; si no, Windows-1252."""
    try:
        return contenido.decode("utf-8-sig")
    except UnicodeDecodeError:
        return contenido.decode("cp1252", errors="replace")


def copiar_como_utf8(origen: IO[bytes], destino: Path) -> None:
    """Copia un CSV de cualquier tamaño y lo deja en UTF-8, sin cargarlo en memoria."""
    decodificador = codecs.getincrementaldecoder("utf-8")()
    es_utf8 = True
    with destino.open("wb") as salida:
        while bloque := origen.read(_BLOQUE):
            if es_utf8:
                try:
                    decodificador.decode(bloque)
                except UnicodeDecodeError:
                    es_utf8 = False
            salida.write(bloque)
    if es_utf8:
        return
    temporal = destino.with_suffix(".cp1252")
    destino.replace(temporal)
    with temporal.open("rb") as entrada, destino.open("w", encoding="utf-8", newline="") as salida_texto:
        while bloque := entrada.read(_BLOQUE):
            salida_texto.write(bloque.decode("cp1252", errors="replace"))
    temporal.unlink()


def leer_tabla(nombre: str, contenido: bytes) -> list[dict[str, str]]:
    """Lee un catálogo CSV o Excel. Las llaves son los encabezados normalizados."""
    if nombre.lower().endswith(".xlsx"):
        try:
            libro = CalamineWorkbook.from_filelike(io.BytesIO(contenido))
        except CalamineError as error:
            raise FormatoInesperado(f"No se pudo leer {nombre}: {error}") from error
        renglones: Iterable[Sequence[Any]] = libro.get_sheet_by_index(0).iter_rows()
    else:
        renglones = csv.reader(io.StringIO(decodificar(contenido)))
    iterador = iter(renglones)
    encabezado = [normalizar(str(celda)) for celda in next(iterador, [])]
    if len(encabezado) < 2:
        raise FormatoInesperado(f"El catálogo {nombre} llegó vacío o con otro formato.")
    return [
        dict(zip(encabezado, (_texto(celda) for celda in renglon), strict=False))
        for renglon in iterador
        if any(str(celda).strip() for celda in renglon)
    ]


def _texto(celda: Any) -> str:
    """Los números de Excel llegan como flotantes: 40100001.0 es la clave «40100001»."""
    if isinstance(celda, float) and celda.is_integer():
        return str(int(celda))
    return str(celda)


def _columna(renglones: Sequence[dict[str, str]], nombre: str, *opciones: str) -> str:
    for opcion in opciones:
        if renglones and opcion in renglones[0]:
            return opcion
    encontradas = ", ".join(renglones[0]) if renglones else "ninguna"
    raise FormatoInesperado(f"Falta la columna de {nombre} en un catálogo. Columnas encontradas: {encontradas}.")


def _columna_opcional(renglones: Sequence[dict[str, str]], *opciones: str) -> str | None:
    return next((o for o in opciones if renglones and o in renglones[0]), None)


def _entero(texto: str | None) -> int:
    try:
        return int(float(texto or 0))
    except ValueError:
        return 0


def clave_concepto(texto: str) -> str:
    return texto.strip().lstrip("0")


def clave_institucion(texto: str) -> str:
    """Claves CASFIM a seis dígitos; los agregados (hasta tres dígitos) quedan sin ceros."""
    limpio = texto.strip().lstrip("0")
    return limpio if len(limpio) <= 3 else limpio.zfill(6)


def limpiar(texto: str) -> str:
    return _ESPACIOS.sub(" ", _SIGNOS_FINALES.sub("", _SANGRIA.sub("", texto))).strip()


def sangria(texto: str) -> int:
    """Ancho de la sangría. Los puntos suspensivos cuentan como tres espacios."""
    hallada = _SANGRIA.match(texto)
    return len(hallada.group().replace("…", "...")) if hallada else 0


def leer_conceptos(
    renglones: Sequence[dict[str, str]], *, tema: str | None = None, temas: dict[str, str] | None = None
) -> list[ConceptoLeido]:
    """Convierte un catálogo de conceptos y reconstruye la ruta de cada uno a partir de la sangría."""
    c_id = _columna(renglones, "clave", "id", "idconcepto", "cve ifrs9", "clave", "concepto")
    c_texto = _columna(renglones, "descripción", "descripcion identada", "nombrepresentacion", "cuenta", "descripcion")
    c_tema = _columna_opcional(renglones, "tema", "idtema", "estado financiero", "subreporte")
    c_nivel = _columna_opcional(renglones, "nivel")
    c_indicador = _columna_opcional(renglones, "indicador", "escala")
    c_orden = _columna(renglones, "orden", "orden")

    por_tema: dict[str, list[dict[str, str]]] = {}
    for renglon in renglones:
        if clave_concepto(renglon.get(c_id, "")):
            por_tema.setdefault(renglon[c_tema].strip() if c_tema else "", []).append(renglon)
    leidos: list[ConceptoLeido] = []
    for clave_tema, propios in por_tema.items():
        nombre_tema = (temas or {}).get(clave_tema) or tema or clave_tema
        ancestros: list[tuple[int, str]] = []
        for renglon in sorted(propios, key=lambda r: _entero(r.get(c_orden))):
            ancho = _entero(renglon.get(c_nivel)) if c_nivel else sangria(renglon[c_texto])
            nombre = limpiar(renglon[c_texto])
            while ancestros and ancestros[-1][0] >= ancho:
                ancestros.pop()
            ancestros.append((ancho, nombre))
            leidos.append(
                ConceptoLeido(
                    id=clave_concepto(renglon[c_id]),
                    descripcion=nombre,
                    ruta=" › ".join(n for _, n in ancestros),
                    nivel=len(ancestros),
                    tema=limpiar(nombre_tema),
                    orden=len(leidos),
                    indicador=bool(c_indicador and _entero(renglon.get(c_indicador))),
                )
            )
    return leidos


def unir_conceptos(listas: Iterable[Sequence[ConceptoLeido]]) -> list[ConceptoLeido]:
    """Une varios catálogos. Si una clave se repite, gana la primera aparición."""
    unicos: dict[str, ConceptoLeido] = {}
    for concepto in (c for lista in listas for c in lista):
        unicos.setdefault(concepto.id, replace(concepto, orden=len(unicos)))
    return list(unicos.values())


def leer_instituciones(renglones: Sequence[dict[str, str]]) -> Iterator[InstitucionLeida]:
    """Convierte un catálogo de instituciones."""
    c_id = _columna(
        renglones,
        "institución",
        "claveinstitucion",
        "cve institucion",
        "clave casfim",
        "casfim",
        "entidad",
        "institucion",
    )
    c_nombre = _columna(
        renglones, "nombre", "nombreinstitucion", "nombre entidad", "nombre corto", "descripcion", "institucion"
    )
    for posicion, renglon in enumerate(renglones):
        clave, nombre = renglon.get(c_id, ""), renglon.get(c_nombre, "")
        if not clave.strip().isdigit():
            continue
        identificador = clave_institucion(clave)
        yield InstitucionLeida(
            id=identificador,
            nombre=re.sub(r"^\d+\s*-\s*", "", limpiar(nombre)),
            es_agregado=len(identificador) <= 3,
            orden=posicion,
        )
