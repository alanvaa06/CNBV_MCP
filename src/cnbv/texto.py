"""Normalización y búsqueda de texto en español."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable
from difflib import get_close_matches
from functools import lru_cache
from typing import TypeVar

from cnbv.errores import ParametroInvalido

T = TypeVar("T")

_PALABRA = re.compile(r"[a-z0-9]+")
_VACIAS = frozenset(
    [
        "a",
        "al",
        "ante",
        "como",
        "con",
        "cual",
        "cuales",
        "cuando",
        "de",
        "del",
        "desde",
        "donde",
        "e",
        "el",
        "en",
        "entre",
        "es",
        "esta",
        "este",
        "ha",
        "hay",
        "la",
        "las",
        "le",
        "lo",
        "los",
        "mas",
        "me",
        "mi",
        "no",
        "o",
        "para",
        "pero",
        "por",
        "que",
        "se",
        "segun",
        "ser",
        "si",
        "sin",
        "sobre",
        "son",
        "su",
        "sus",
        "tiene",
        "un",
        "una",
        "uno",
        "y",
        "ya",
    ]
)
# Palabras que la gente agrega y los catálogos suelen omitir: «activo total» es el concepto «Activo».
_OPCIONALES = frozenset(("total", "totales", "saldo", "monto", "numero", "nivel", "indice", "razon"))

# Siglas con las que la CNBV nombra sus conceptos, y las palabras con que la gente los busca.
_SINONIMOS: dict[str, tuple[str, ...]] = {
    "morosidad": ("imor",),
    "imor": ("morosidad",),
    "imora": ("morosidad ajustado", "morosidad ajustada"),
    "cobertura": ("icor",),
    "icor": ("cobertura",),
    "capitalizacion": ("icap",),
    "icap": ("capitalizacion",),
    "nicap": ("nivel de capitalizacion",),
    "reservas": ("estimacion", "eprc"),
    "eprc": ("estimacion",),
    "utilidad": ("resultado neto",),
    "ganancia": ("resultado neto",),
    "rentabilidad": ("roa", "roe"),
    "prestamos": ("credito", "cartera"),
    "depositos": ("captacion",),
    "ahorro": ("captacion",),
    "hipotecario": ("vivienda",),
    "hipotecaria": ("vivienda",),
    "autos": ("automotriz",),
    "tdc": ("tarjeta de credito",),
    "gastos": ("gap",),
    "patrimonio": ("capital contable",),
    # Sectores, por las siglas con que se les conoce.
    "banco": ("banca",),
    "bancos": ("banca",),
    "sofipo": ("sociedades financieras populares",),
    "sofipos": ("sociedades financieras populares",),
    "socap": ("sociedades cooperativas de ahorro y prestamo",),
    "socaps": ("sociedades cooperativas de ahorro y prestamo",),
    "sofom": ("sociedades financieras de objeto multiple",),
    "sofomes": ("sociedades financieras de objeto multiple",),
    "ifpe": ("fondos de pago electronico",),
    "fintech": ("tecnologia financiera", "fondos de pago electronico", "financiamiento colectivo"),
    "crowdfunding": ("financiamiento colectivo",),
}


@lru_cache(maxsize=65536)
def normalizar(texto: str) -> str:
    """Minúsculas, sin acentos y con las palabras separadas por un espacio."""
    plano = unicodedata.normalize("NFKD", texto.lower())
    return " ".join(_PALABRA.findall("".join(c for c in plano if not unicodedata.combining(c))))


@lru_cache(maxsize=65536)
def raiz(palabra: str) -> str:
    """Quita plural y género de una palabra ya normalizada: «créditos» y «crédito» dan la misma raíz.

    Es un derivador ligero (Savoy, 2006): no intenta conjugar verbos, porque en texto legal eso junta
    términos que significan cosas distintas.
    """
    if len(palabra) < 5 or palabra[0].isdigit():
        return palabra
    if palabra.endswith("eses"):
        return palabra[:-2]
    if palabra.endswith("ces"):
        return palabra[:-3] + "z"
    if palabra.endswith(("os", "as", "es")):
        return palabra[:-2]
    if palabra.endswith("s"):
        palabra = palabra[:-1]
    return palabra[:-1] if palabra[-1] in "oae" else palabra


def raices(texto: str) -> list[str]:
    """Raíces de las palabras con significado."""
    return [raiz(p) for p in normalizar(texto).split() if p not in _VACIAS]


def esencia(texto: str) -> str:
    """Texto normalizado sin las palabras que no lo distinguen: «activo total» y «Activo» son lo mismo."""
    palabras = normalizar(texto).split()
    return " ".join(p for p in palabras if p not in _VACIAS and p not in _OPCIONALES) or " ".join(palabras)


def buscar(consulta: str, elementos: Iterable[T], campo: Callable[[T], str]) -> list[T]:
    """Elementos que contienen las palabras de la consulta, del más al menos parecido.

    Una palabra coincide si alguna palabra del elemento empieza por ella (o por un sinónimo). Es búsqueda
    exacta sobre catálogos: si no hay coincidencia, devuelve una lista vacía en vez de adivinar.
    """
    palabras = [p for p in normalizar(consulta).split() if p not in _VACIAS] or normalizar(consulta).split()
    if not palabras:
        return list(elementos)
    elementos = list(elementos)
    necesarias = [p for p in palabras if p not in _OPCIONALES] or palabras
    alternativas = [(p, raiz(p), *(normalizar(s) for s in _SINONIMOS.get(p, ()))) for p in necesarias]
    frase = normalizar(consulta)
    exactas = {frase, " ".join(necesarias)}
    encontrados: list[tuple[tuple[float, ...], int, T]] = []
    for posicion, elemento in enumerate(elementos):
        texto = " " + normalizar(campo(elemento))
        if all(any(" " + a in texto for a in grupo) for grupo in alternativas):
            literales = sum((" " + p) in texto for p in palabras)
            clave = (texto.strip() not in exactas, -literales, not texto.startswith(" " + frase), len(texto))
            encontrados.append((clave, posicion, elemento))
    if not encontrados and len(junta := "".join(palabras)) >= 5:  # «walmart» también es «Wal-Mart».
        for posicion, elemento in enumerate(elementos):
            texto = normalizar(campo(elemento)).replace(" ", "")
            if junta in texto:
                encontrados.append(((not texto.startswith(junta), len(texto)), posicion, elemento))
    encontrados.sort(key=lambda t: (t[0], t[1]))
    return [elemento for _, _, elemento in encontrados]


def elegir(pedido: str, opciones: Iterable[str], nombre: str) -> set[str]:
    """Opciones de un catálogo que corresponden a lo pedido; si ninguna, falla y las enumera."""
    opciones = sorted(set(opciones))
    clave = normalizar(pedido)
    if hallados := {o for o in opciones if normalizar(o) == clave} or set(buscar(pedido, opciones, str)):
        return hallados
    # Una misma opción puede venir escrita de varias formas; se muestra una vez.
    distintas = list({normalizar(o): o for o in reversed(opciones)}.values())[::-1]
    raise ParametroInvalido(f"No existe el {nombre} {pedido!r}.", sugerencia=f"Usa uno de: {'; '.join(distintas)}.")


def parecidos(clave: str, opciones: Iterable[str], maximo: int = 5) -> list[str]:
    """Opciones parecidas a una clave mal escrita, para sugerirlas en un error."""
    return get_close_matches(clave, list(opciones), n=maximo, cutoff=0.5)
