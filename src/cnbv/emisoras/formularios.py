"""Lectura de las páginas ASP.NET WebForms con controles DevExpress en que la CNBV publica las emisoras.

STIV no tiene API. Sus páginas guardan el estado en campos ocultos, y consultar es repetir ese formulario con los
filtros puestos. Todo lo que depende de su HTML está en este módulo.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime

from lxml import html

from cnbv.errores import FormatoInesperado

BASE = "https://stivconsultasexternas.cnbv.gob.mx/"
PREFIJO = "ctl00$DefaultPlaceholder$"

_ESPACIOS = re.compile(r"\s+")
_VALORES = re.compile(r"itemsValue=\[([^\]]*)\]")
_PAGINADOR = re.compile(r"P.ginas?\s+([\d,]+)\s+de\s+[\d,]+\s+\(([\d,]+)")
_FECHA = re.compile(r"(\d{2})/(\d{2})/(\d{4})(?:\s+(\d{1,2}):(\d{2}):(\d{2})\s+([ap]))?")


@dataclass(frozen=True, slots=True)
class Fila:
    """Renglón de una cuadrícula, con el texto de cada celda y los enlaces que contiene."""

    celdas: list[str]
    enlaces: list[str]


class PaginaWeb:
    """Página de STIV ya interpretada."""

    def __init__(self, contenido: str) -> None:
        self.contenido = contenido
        self.arbol: html.HtmlElement = html.fromstring(contenido)

    def campos(self) -> dict[str, str]:
        """Campos del formulario tal como los enviaría un navegador, sin botones."""
        campos: dict[str, str] = {}
        for e in self.arbol.xpath("//form//input[@name]|//form//select[@name]|//form//textarea[@name]"):
            nombre, tipo = e.get("name"), (e.get("type") or e.tag).lower()
            if tipo in ("submit", "button", "image", "reset", "file"):
                continue
            if tipo in ("radio", "checkbox") and e.get("checked") is None:
                continue
            if e.tag == "select":
                opciones = e.xpath(".//option[@selected]/@value") or e.xpath(".//option/@value")[:1]
                campos[nombre] = opciones[0] if opciones else ""
            else:
                campos[nombre] = e.get("value") or ""
        return campos

    def opciones(self, control: str) -> list[tuple[str, str]]:
        """Valores y textos de una lista desplegable de DevExpress."""
        inicio = self.contenido.find(f"{control}_DDD_L'] = dxo")
        valores = _VALORES.search(self.contenido, inicio) if inicio >= 0 else None
        tabla = self.arbol.xpath(f'//table[@id="{control}_DDD_L_LBT"]')
        if valores is None or not tabla:
            raise FormatoInesperado(f"STIV cambió: no se encontró la lista {control}.")
        ids = re.findall(r"'([^']*)'", valores[1]) or [v for v in valores[1].split(",") if v]
        textos = [texto(fila) for fila in tabla[0].xpath(".//tr")]
        if len(ids) != len(textos):
            raise FormatoInesperado(f"STIV cambió: {control} tiene {len(ids)} claves y {len(textos)} textos.")
        return list(zip(ids, textos, strict=True))

    def filas(self) -> list[Fila]:
        """Renglones de la cuadrícula principal."""
        return [
            Fila(
                [texto(c) for c in r.xpath("./td")],
                [str(e) for e in r.xpath(".//a/@href|.//a/@onclick") if e != "javascript:void(0);"],
            )
            for r in self.arbol.xpath('//tr[contains(@id, "DXDataRow")]')
        ]

    def total(self) -> int | None:
        """Total de elementos que anuncia el paginador, si hay más de una página."""
        return self._paginador(2)

    def numero(self) -> int | None:
        """Número de esta página, desde 1, si hay más de una."""
        return self._paginador(1)

    def _paginador(self, grupo: int) -> int | None:
        for pie in self.arbol.xpath('//*[contains(@class, "dxgvPager")]'):
            if hallado := _PAGINADOR.search(texto(pie)):
                return int(hallado[grupo].replace(",", ""))
        return None

    def etiqueta(self, id_: str) -> str | None:
        """Texto de un control por su id, o None si no está o viene vacío."""
        elementos = self.arbol.xpath(f'//*[@id="{id_}" or @id="DefaultPlaceholder_{id_}"]')
        if not elementos:
            return None
        return (elementos[0].get("value") or texto(elementos[0])).strip() or None


def texto(elemento: html.HtmlElement) -> str:
    return _ESPACIOS.sub(" ", str(elemento.text_content())).strip()


def campos_fecha(nombre: str, dia: date) -> dict[str, str]:
    """Campos de un calendario DevExpress: el texto visible y el valor interno en milisegundos."""
    milisegundos = int(datetime(dia.year, dia.month, dia.day, tzinfo=UTC).timestamp() * 1000)
    return {f"{PREFIJO}{nombre}": f"{dia:%d/%m/%Y}", f"DefaultPlaceholder_{nombre}_Raw": str(milisegundos)}


def campos_lista(
    control: str, valor: str, etiqueta: str, *, prefijo_vi: str = "ctl00_DefaultPlaceholder_"
) -> dict[str, str]:
    """Campos de una lista desplegable DevExpress con un elemento elegido."""
    return {f"{prefijo_vi}{control}_VI": valor, f"{PREFIJO}{control}": etiqueta, f"{PREFIJO}{control}$DDD$L": valor}


def campos_pagina(cuadricula: str, clave: str, pagina: int) -> dict[str, str]:
    """Campos para pedir otra página de una cuadrícula. `pagina` empieza en cero."""
    orden = f"8|GOTOPAGE{len(str(pagina))}|{pagina}"
    return {
        "__CALLBACKID": f"{PREFIJO}{cuadricula}",
        "__CALLBACKPARAM": f"c0:KV|{len(clave)};{clave};GB|{len(orden)};{orden};",
    }


def leer_fecha(valor: str) -> datetime | None:
    """«26/10/2026 06:57:00 p. m.» o «27/04/2012». La hora es la del centro de México, como la publica la CNBV."""
    hallada = _FECHA.search(valor.replace("\xa0", " "))
    if not hallada:
        return None
    dia, mes, ano = int(hallada[1]), int(hallada[2]), int(hallada[3])
    hora = int(hallada[4] or 0) % 12 + (12 if hallada[7] == "p" else 0) if hallada[4] else 0
    return datetime(ano, mes, dia, hora, int(hallada[5] or 0), int(hallada[6] or 0))
