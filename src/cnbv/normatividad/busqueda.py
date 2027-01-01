"""Interpreta una consulta y ordena los pasajes candidatos.

BM25 solo cuenta palabras: premia al artículo que repite «capitalización» veinte veces sobre el que dice «el índice
de capitalización mínimo será igual a 8 por ciento». Por eso FTS5 propone candidatos y aquí se reordenan según
cuántas de las palabras pedidas tienen y qué tan juntas están.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from cnbv.normatividad.indice import Candidato
from cnbv.texto import normalizar, raices

# Cómo pregunta la gente, y cómo lo dice la norma.
_EQUIVALENTES = {
    "lavado de dinero": ("procedencia ilicita",),
    "computo en la nube": ("servicios de computo en la nube", "terceros que presten servicios"),
    "secreto bancario": ("caracter confidencial",),
    "fecha de entrega": ("dias habiles siguientes", "a mas tardar"),
    "icap": ("indice de capitalizacion",),
    "ccl": ("coeficiente de cobertura de liquidez",),
    "cfen": ("coeficiente de financiamiento estable neto",),
    "pld": ("procedencia ilicita",),
    "lavado": ("procedencia ilicita",),
    "kyc": ("identificacion del cliente", "conocimiento del cliente"),
    "ciberseguridad": ("seguridad de la informacion",),
    "fintech": ("tecnologia financiera",),
    "sofipo": ("sociedad financiera popular",),
    "sofipos": ("sociedad financiera popular",),
    "sofom": ("sociedad financiera de objeto multiple",),
    "sofomes": ("sociedad financiera de objeto multiple",),
    "socap": ("sociedad cooperativa de ahorro y prestamo",),
    "socaps": ("sociedad cooperativa de ahorro y prestamo",),
    "auditados": ("dictaminados",),
    "ifpe": ("fondos de pago electronico",),
    "morosidad": ("cartera vencida", "etapa 3"),
    "reservas": ("estimaciones preventivas",),
    "provisiones": ("estimaciones preventivas",),
    "hipotecaria": ("hipotecaria de vivienda",),
    "opa": ("oferta publica de adquisicion",),
    "prestamo": ("credito",),
    "prestamos": ("credito",),
    "bancos": ("instituciones de credito", "instituciones de banca multiple"),
    "banco": ("instituciones de credito", "instituciones de banca multiple"),
    "multa": ("sancion",),
    "multas": ("sancion",),
}
_VENTANA_MAXIMA = 200


@dataclass(frozen=True, slots=True)
class Termino:
    """Una idea de la consulta y las formas en que puede aparecer, ya como raíces."""

    texto: str
    formas: tuple[tuple[str, ...], ...]


@dataclass(frozen=True, slots=True)
class Ordenado:
    candidato: Candidato
    ausentes: tuple[str, ...]
    puntaje: float


def interpretar(consulta: str) -> list[Termino]:
    """Separa la consulta en ideas: cada palabra con significado, o una frase con equivalente conocido."""
    pendiente = f" {normalizar(consulta)} "
    terminos: list[Termino] = []
    for frase in sorted((e for e in _EQUIVALENTES if " " in e), key=len, reverse=True):
        if f" {frase} " in pendiente:
            pendiente = pendiente.replace(f" {frase} ", " ")
            terminos.append(_termino(frase))
    vistos: set[tuple[str, ...]] = set()
    for palabra in pendiente.split():
        raiz = tuple(raices(palabra))
        if raiz and raiz not in vistos:
            vistos.add(raiz)
            terminos.append(_termino(palabra))
    return terminos


def _termino(texto: str) -> Termino:
    return Termino(texto, tuple(tuple(raices(f)) for f in (texto, *_EQUIVALENTES.get(texto, ()))))


def expresion(terminos: Sequence[Termino]) -> str:
    """Consulta de FTS5. Las raíces solo tienen letras y dígitos, así que las comillas bastan para aislarlas."""
    return " OR ".join(f'"{" ".join(f)}"' for t in terminos for f in t.formas)


def ordenar(candidatos: Sequence[Candidato], terminos: Sequence[Termino]) -> list[Ordenado]:
    """Reordena y deja el mejor pasaje de cada sección. Descarta los que no tienen ni la mitad de las ideas."""
    mejores: dict[int, Ordenado] = {}
    for c in candidatos:
        titulo, texto = c.contexto.split(), c.raices.split()
        posiciones = [_posiciones(texto, t) for t in terminos]
        en_contexto = [bool(_posiciones(titulo, t)) for t in terminos]
        ausentes = [t.texto for t, p, e in zip(terminos, posiciones, en_contexto, strict=True) if not p and not e]
        cobertura = 1 - len(ausentes) / len(terminos)
        if cobertura < 0.5:
            continue
        encontradas = [p for p in posiciones if p]
        ventana = _ventana(encontradas)
        cercania = len(encontradas) / ventana if ventana else 0.0
        presentes = len(encontradas) / len(terminos)
        puntaje = c.bm25 * cobertura**3 * (1 + 3 * cercania * presentes**2)
        previo = mejores.get(c.seccion.id)
        if previo is None or puntaje > previo.puntaje:
            mejores[c.seccion.id] = Ordenado(c, tuple(ausentes), puntaje)
    return sorted(mejores.values(), key=lambda o: (-o.puntaje, o.candidato.id))


def _posiciones(palabras: Sequence[str], termino: Termino) -> list[int]:
    encontradas = []
    for forma in termino.formas:
        largo = len(forma)
        for i, palabra in enumerate(palabras):
            if palabra == forma[0] and (largo == 1 or tuple(palabras[i : i + largo]) == forma):
                encontradas.append(i)
    return sorted(encontradas)


def _ventana(posiciones: Sequence[Sequence[int]]) -> int:
    """Largo del tramo más corto que contiene al menos una aparición de cada término; 0 si hay menos de dos."""
    if len(posiciones) < 2:
        return 0
    eventos = sorted((p, k) for k, lista in enumerate(posiciones) for p in lista)
    ultima: dict[int, int] = {}
    mejor = _VENTANA_MAXIMA
    for p, k in eventos:
        ultima[k] = p
        if len(ultima) == len(posiciones):
            mejor = min(mejor, p - min(ultima.values()) + 1)
    return mejor


def extracto(texto: str, terminos: Sequence[Termino], largo: int = 700) -> tuple[str, int]:
    """La parte del pasaje con más palabras buscadas, sin cortar palabras, y dónde está la primera de ellas."""
    corrido = texto.replace("\n", " ")
    claves = {p for t in terminos for f in t.formas for p in f}
    aciertos = [(m.start(), r) for m in re.finditer(r"\w+", corrido) for r in raices(m[0]) if r in claves]
    # Cuentan las palabras distintas: un tramo con las tres vale más que uno que repite la misma.
    acierto = max(
        (a for a, _ in aciertos), key=lambda a: len({r for b, r in aciertos if a <= b < a + largo - 120}), default=0
    )
    if len(corrido) <= largo:
        return corrido, acierto
    inicio = max(0, min(acierto - 80, len(corrido) - largo))
    if inicio:
        inicio = corrido.find(" ", inicio) + 1
    fin = corrido.rfind(" ", inicio, inicio + largo) if inicio + largo < len(corrido) else len(corrido)
    return ("…" if inicio else "") + corrido[inicio:fin] + ("…" if fin < len(corrido) else ""), acierto
