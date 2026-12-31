"""Divide una norma en artículos, y cada artículo en pasajes que se pueden buscar y citar.

Las compilaciones de la CNBV siguen un mismo orden: carátula, índice, articulado, transitorios y considerandos de
cada reforma, y al final una tabla de referencias. En el articulado, una marca como «(292)» indica que la
reforma 292 de esa tabla tocó el párrafo; con eso se reconstruye la historia de cada artículo.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date

from cnbv.texto import normalizar

# «(65) (95) 15 »: marcas de reforma y, a veces, una llamada a pie de página.
_MARCAS = r"^\W*((?:\(\d{1,3}\)+\s*)+)?(?:\d{1,3}\s*(?=Art))?"
_LATINOS = r"(?:Bis|Ter|Qu[aá]ter|Quintus|Qu[ií]nquies|Sexies|Sextus|Septies|S[eé]ptimus|Octies|Octavus|Nonies|Decies)"
_ARTICULO = re.compile(
    # La mayúscula inicial distingue el encabezado de una cita: «conforme al / artículo 81-A de la Ley».
    _MARCAS + r"(?:Art[ií]culo|ART[IÍ]CULO)\s+(\d+)\s*(?:[oOaº°ª]\b\.?|[º°ª])?"
    rf"((?:\s*[-–]\s*[A-ZÑ]\b(?:\s*-?\s*\d+\b)?|\s*[\s-]\s*(?i:{_LATINOS})\b(?:\s*-?\s*\d+\b)?(?:\s*-\s*[A-Z]\b)?"
    r"|\.?\s*[a-zñ](?=\.\s*-))*)"
    # Algunos artículos reformados perdieron el «.-»: «(134) Artículo 250 Las Instituciones…».
    r"\s*(?:[.\s]*[-–—]+\s*|\.\s+(?=[\"“(]?[A-ZÁÉÍÓÚÑ])|\.\s*$|(?(1)\s(?=[A-ZÁÉÍÓÚÑ])|(?!)))(.*)"
)
_ORDINAL = (
    r"(?:PRIMER|SEGUND|TERCER|CUART|QUINT|SEXT|S[EÉ]PTIM|OCTAV|NOVEN|D[EÉ]CIM|UND[EÉ]CIM|DUOD[EÉ]CIM|VIG[EÉ]SIM"
    r"|TRIG[EÉ]SIM|CUADRAG[EÉ]SIM|QUINCUAG[EÉ]SIM|SEXAG[EÉ]SIM|[UÚ]NIC)[OA]"
)
_NUMERAL = re.compile(_MARCAS + rf"({_ORDINAL}(?:\s+{_ORDINAL})*)\s*\.\s*[-–—]?\s*(\S.*)", re.IGNORECASE)
_DIVISION = re.compile(
    _MARCAS
    + r"((LIBRO|T[IÍ]TULO|CAP[IÍ]TULO|SECCI[OÓ]N|APARTADO)\s+\w+(?:\s+(?:Bis|Ter|\d+|[A-Z]))*)\s*[.:-]*\s*(.*)$",
    re.IGNORECASE,
)
_TRANSITORIOS = re.compile(
    _MARCAS + r"(?:ART[IÍ]CULOS?\s+|DISPOSICION(?:ES)?\s+)?TRANSITORI[OA]S?(?:\s+DE.{0,80})?\s*[.:]?$", re.IGNORECASE
)
_REFERENCIAS = re.compile(r"^\s*REFERENCIAS\s*$")
_REFERENCIA = re.compile(r"^\(?(\d{1,3})\)\s+(.+)")
_MARCA_SUELTA = re.compile(r"^\W*((?:\(\d{1,3}\)\s*)+)")
_FECHA = re.compile(r"(\d{1,2})[°ºo]?\s+de\s+([a-z]+)\s+(?:de|del)\s+(\d{4})", re.IGNORECASE)
_MESES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
          "noviembre", "diciembre")  # fmt: skip
_NIVEL = {"libro": 0, "titulo": 1, "capitulo": 2, "seccion": 3, "apartado": 4}

LARGO_PASAJE = 1_800
"""Caracteres por pasaje: cabe un párrafo largo con su contexto, y diez caben en una respuesta."""


@dataclass(slots=True)
class Seccion:
    """Un artículo, un numeral, el transitorio de una reforma o, si no hay estructura, una página."""

    clase: str
    """articulo, transitorio, preambulo o pagina."""
    numero: str
    """Clave para pedirla: «2 Bis 5», «Primera», «T1», «p3»."""
    etiqueta: str
    ruta: str
    pagina: int
    renglones: list[tuple[int, str]] = field(default_factory=list)

    @property
    def marcas(self) -> list[int]:
        """Reformas que tocaron la sección, según las marcas al inicio de sus párrafos."""
        encontradas = {
            int(m) for _, r in self.renglones if (s := _MARCA_SUELTA.match(r)) for m in re.findall(r"\d+", s[1])
        }
        return sorted(encontradas)

    def pasajes(self) -> Iterator[tuple[int, str]]:
        """Trozos de tamaño parecido, cortados donde termina un párrafo, con la página en que empieza cada uno."""
        pagina, largo = self.pagina, 0
        actual: list[str] = []
        for numero, renglon in self.renglones:
            if not actual:
                pagina = numero
            actual.append(renglon)
            largo += len(renglon) + 1
            termina = renglon.rstrip().endswith((".", ";", ":"))
            if (largo >= LARGO_PASAJE * 0.6 and termina) or largo >= LARGO_PASAJE * 1.4:
                yield pagina, "\n".join(actual)
                actual, largo = [], 0
        if actual:
            yield pagina, "\n".join(actual)


@dataclass(frozen=True, slots=True)
class Segmentado:
    secciones: list[Seccion]
    referencias: dict[int, str]
    """Qué hizo cada reforma marcada en el texto."""


def segmentar(paginas: list[str]) -> Segmentado:
    renglones = [(n, r.strip()) for n, p in enumerate(_sin_encabezados(paginas), 1) for r in p.split("\n") if r.strip()]
    renglones, referencias = _apartar_referencias(renglones)
    primero = next((i for i, (_, r) in enumerate(renglones) if _ARTICULO.match(r)), None)
    patron = _ARTICULO
    if primero is None:
        patron = _NUMERAL
        primero = next((i for i, (_, r) in enumerate(renglones) if _NUMERAL.match(r)), None)
    if primero is None:
        return Segmentado(_por_pagina(paginas), referencias)

    # El articulado empieza en los títulos que anteceden al primer artículo, después del índice.
    inicio = primero
    while inicio and (_DIVISION.match(renglones[inicio - 1][1]) or _es_rotulo(renglones[inicio - 1][1])):
        inicio -= 1
    fin = next((i for i in range(primero, len(renglones)) if _TRANSITORIOS.match(renglones[i][1])), len(renglones))

    secciones: list[Seccion] = []
    if inicio:
        secciones.append(Seccion("preambulo", "0", "Preámbulo", "", renglones[0][0], renglones[:inicio]))
    secciones += _articulado(renglones[inicio:fin], patron)
    secciones += _transitorios(renglones[fin:])
    return Segmentado([s for s in secciones if s.renglones], referencias)


def fecha_de(texto: str) -> date | None:
    """Última fecha escrita con palabras en un texto: «30 de diciembre de 2026»."""
    for dia, mes, ano in reversed(_FECHA.findall(texto)):
        if normalizar(mes) in _MESES:
            try:
                return date(int(ano), _MESES.index(normalizar(mes)) + 1, int(dia))
            except ValueError:
                continue
    return None


def clave_articulo(texto: str) -> str:
    """Forma única del número de un artículo: «Art. 2 bis-5», «2 BIS 5.» y «2 Bis 5» son el mismo."""
    limpio = normalizar(re.sub(r"(?<=\d)[oOaº°ª]\b", "", texto))
    return re.sub(r"^(articulo|art|numeral|disposicion|regla)\s+", "", limpio)


def _articulado(renglones: list[tuple[int, str]], patron: re.Pattern[str]) -> list[Seccion]:
    divisiones: dict[int, str] = {}
    secciones: list[Seccion] = []
    actual: Seccion | None = None
    ultimo = 0
    rotulo = False
    for pagina, renglon in renglones:
        if division := _DIVISION.match(renglon):
            # «Capítulo II» es un título; «Capítulo II de la Ley, …» es texto corrido.
            resto = division[4]
            if not resto or resto[0].isupper():
                nivel = _NIVEL[normalizar(division[3])]
                divisiones = {n: t for n, t in divisiones.items() if n < nivel}
                divisiones[nivel] = f"{division[2]}. {resto}".rstrip(". ")
                rotulo = not resto
                actual = None
                continue
        inicio = patron.match(renglon)
        if inicio and patron is _ARTICULO:
            base = int(inicio[2])
            # Un artículo citado al principio de un renglón rompería la secuencia.
            if ultimo and not ultimo <= base <= ultimo + 40:
                inicio = None
            else:
                ultimo = base
        if inicio:
            if patron is _ARTICULO:
                numero = re.sub(r"\s+", " ", f"{inicio[2]}{inicio[3]}").strip()
                numero = re.sub(r"\s*[-–]\s*", "-", numero).replace(".", "")
                numero = re.sub(rf"-(?={_LATINOS})", " ", numero, flags=re.IGNORECASE)
                etiqueta = f"Artículo {numero}"
            else:
                numero = etiqueta = inicio[2].capitalize()
            actual = Seccion("articulo", numero, etiqueta, " > ".join(divisiones.values()), pagina)
            secciones.append(actual)
            rotulo = False
        elif (rotulo or actual is None) and divisiones and len(renglon) < 200:
            # Nombre del título o capítulo, que va en los renglones siguientes.
            nivel = max(divisiones)
            union = ". " if rotulo else " "
            divisiones[nivel] = _MARCA_SUELTA.sub("", divisiones[nivel] + union + _MARCA_SUELTA.sub("", renglon))
            rotulo = False
            continue
        if actual is not None:
            actual.renglones.append((pagina, renglon))
    return secciones


def _transitorios(renglones: list[tuple[int, str]]) -> list[Seccion]:
    """Un bloque por reforma: sus transitorios, sus considerandos y los artículos que cita."""
    secciones: list[Seccion] = []
    for pagina, renglon in renglones:
        if not secciones or _TRANSITORIOS.match(renglon):
            numero = f"T{len(secciones) + 1}"
            secciones.append(
                Seccion("transitorio", numero, f"Transitorios ({numero})", "Transitorios y considerandos", pagina)
            )
        secciones[-1].renglones.append((pagina, renglon))
    for seccion in secciones:
        # Tras el título va entre paréntesis qué reforma es: «(Resolución … publicada en el DOF el 3 de marzo de 2006)».
        caratula = " ".join(r for _, r in seccion.renglones[1:9])
        if caratula.startswith("(") and (fecha := fecha_de(caratula.split(")")[0])):
            seccion.etiqueta = f"Transitorios de la reforma del {fecha} ({seccion.numero})"
    return secciones


def _apartar_referencias(renglones: list[tuple[int, str]]) -> tuple[list[tuple[int, str]], dict[int, str]]:
    inicio = next((i for i in range(len(renglones) - 1, -1, -1) if _REFERENCIAS.match(renglones[i][1])), None)
    if inicio is None:
        return renglones, {}
    referencias: dict[int, str] = {}
    actual = 0
    for _, renglon in renglones[inicio + 1 :]:
        nueva = _REFERENCIA.match(renglon)
        # La numeración es corrida; un paréntesis dentro de un texto no abre otra referencia.
        if nueva and int(nueva[1]) > actual:
            actual = int(nueva[1])
            referencias[actual] = nueva[2]
        elif actual:
            referencias[actual] += f" {renglon}"
    return renglones[:inicio], referencias


def _por_pagina(paginas: list[str]) -> list[Seccion]:
    return [
        Seccion("pagina", f"p{n}", f"Página {n}", "", n, [(n, r) for r in p.split("\n") if r.strip()])
        for n, p in enumerate(paginas, 1)
        if p.strip()
    ]


def _sin_encabezados(paginas: list[str]) -> list[str]:
    """Quita los renglones que se repiten arriba o abajo de casi todas las páginas, y los números de página."""
    if len(paginas) < 4:
        return paginas
    cuenta: dict[str, int] = {}
    partidas = [[r.strip() for r in p.split("\n")] for p in paginas]
    for renglones in partidas:
        for r in {*renglones[:3], *renglones[-3:]}:
            cuenta[r] = cuenta.get(r, 0) + 1
    repetidos = {r for r, n in cuenta.items() if r and n > len(paginas) * 0.6}
    return [
        "\n".join(
            r
            for r in renglones
            if r not in repetidos and not re.fullmatch(r"(?:P[aá]gina\s+)?\d{1,4}(?:\s+de\s+\d+)?", r)
        )
        for renglones in partidas
    ]


def _es_rotulo(renglon: str) -> bool:
    """Un nombre de capítulo: corto y sin punto final."""
    return len(renglon) < 90 and not renglon.endswith((".", ";", ":", ","))
