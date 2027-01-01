"""Glosario de términos que publica la CNBV."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from pydantic import Field

from cnbv import sharepoint
from cnbv.cache import Cache
from cnbv.documentos import texto_de_html
from cnbv.modelos import Fuente, Modelo, Pagina
from cnbv.publicaciones import SITIO
from cnbv.texto import buscar, normalizar
from cnbv.transporte import Transporte


class Termino(Modelo):
    termino: str
    definicion: str
    sectores: list[str] = Field(description="Sectores para los que la CNBV publica esta definición")


class ListaTerminos(Modelo):
    terminos: list[Termino]
    pagina: Pagina
    fuente: Fuente


class Glosario:
    def __init__(self, transporte: Transporte, cache: Cache) -> None:
        self._transporte = transporte
        self._cache = cache

    def consultar(self, texto: str | None = None, *, limite: int = 10, desplazamiento: int = 0) -> ListaTerminos:
        """Definiciones oficiales. Busca primero en el nombre del término y, si no está, en su definición."""
        guardado = self._cache.obtener("glosario/1", timedelta(days=7), self._leer)
        terminos = [Termino.model_validate(t) for t in guardado.valor]
        if texto:
            terminos = buscar(texto, terminos, lambda t: t.termino) or buscar(texto, terminos, lambda t: t.definicion)
        pagina = terminos[desplazamiento : desplazamiento + limite]
        return ListaTerminos(
            terminos=pagina,
            pagina=Pagina.de(len(terminos), desplazamiento, len(pagina)),
            fuente=Fuente(
                nombre="CNBV, Glosario del Portafolio de Información", url=SITIO, consultado=guardado.consultado
            ),
        )

    def _leer(self) -> list[dict[str, Any]]:
        # La lista repite cada término por sector, casi siempre con la misma definición.
        unidos: dict[tuple[str, str], dict[str, Any]] = {}
        for e in sharepoint.elementos(self._transporte, SITIO, "Glosario"):
            definicion = texto_de_html(e.get("Significado") or "")
            nombre = " ".join((e.get("Title") or "").split())
            if not nombre or not definicion:
                continue
            clave = (normalizar(nombre), normalizar(definicion))
            termino = unidos.setdefault(clave, {"termino": nombre, "definicion": definicion, "sectores": []})
            if (sector := e.get("SectorText")) and sector not in termino["sectores"]:
                termino["sectores"].append(sector)
        return sorted(unidos.values(), key=lambda t: normalizar(t["termino"]))
