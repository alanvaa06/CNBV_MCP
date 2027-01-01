"""Lectura de los sitios SharePoint públicos de la CNBV.

Solo se consultan las bibliotecas de publicaciones y las listas de contenido que usan las páginas públicas. Los sitios
exponen además listas internas (contactos, solicitudes, usuarios): el paquete no las lee.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

from cnbv.errores import FormatoInesperado
from cnbv.transporte import Transporte


def archivos(transporte: Transporte, sitio: str, carpeta: str) -> list[dict[str, Any]]:
    """Archivos de una biblioteca con sus campos de catálogo."""
    ruta = quote(f"/{carpeta}")
    url = f"{sitio}/_api/web/GetFolderByServerRelativeUrl('{ruta}')/Files?$expand=ListItemAllFields&$top=5000"
    return _todos(transporte, url)


def elementos(transporte: Transporte, sitio: str, lista: str) -> list[dict[str, Any]]:
    """Renglones de una lista."""
    return _todos(transporte, f"{sitio}/_api/web/lists/getByTitle('{quote(lista)}')/items")


def momento(texto: str) -> datetime:
    """Fecha de SharePoint. Sin zona horaria, está en UTC."""
    fecha = datetime.fromisoformat(texto)
    return fecha if fecha.tzinfo else fecha.replace(tzinfo=UTC)


def _todos(transporte: Transporte, url: str | None) -> list[dict[str, Any]]:
    encontrados: list[dict[str, Any]] = []
    while url:
        pagina = transporte.json(url)
        if not isinstance(pagina, dict) or "value" not in pagina:
            raise FormatoInesperado(f"SharePoint respondió con otra estructura en {url}.")
        encontrados += pagina["value"]
        url = pagina.get("odata.nextLink")
    return encontrados
