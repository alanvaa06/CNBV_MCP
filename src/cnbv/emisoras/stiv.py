"""Sesión con STIV: consultar, paginar y descargar repitiendo sus formularios."""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import PurePosixPath
from urllib.parse import unquote_plus

from cnbv.emisoras.formularios import BASE, PREFIJO, Fila, PaginaWeb, campos_pagina
from cnbv.errores import FormatoInesperado, ParametroInvalido
from cnbv.transporte import Transporte

_VIGENCIA = 600.0
"""Segundos que se reutiliza una página. Su estado no caduca pronto, pero la lista de documentos sí cambia."""
_NOMBRE_ARCHIVO = re.compile(r"filename=\"?([^\";]+)")


class Stiv:
    """Páginas de STIV. Las recuerda unos minutos para no repetir la misma consulta al paginar."""

    def __init__(self, transporte: Transporte, maximo: int = 32) -> None:
        self._transporte = transporte
        self._recordadas: dict[str, tuple[float, PaginaWeb]] = {}
        self._maximo = maximo
        self._candado = threading.Lock()

    def pagina(self, ruta: str) -> PaginaWeb:
        return PaginaWeb(self._transporte.pedir("GET", BASE + ruta).content.decode("utf-8", "replace"))

    def enviar(self, ruta: str, campos: Mapping[str, str]) -> PaginaWeb:
        respuesta = self._transporte.pedir("POST", BASE + ruta, formulario=campos)
        return PaginaWeb(respuesta.content.decode("utf-8", "replace"))

    def formulario(self, ruta: str) -> PaginaWeb:
        """Página inicial de una consulta."""
        return self.recordar(ruta, lambda: self.pagina(ruta))

    def archivo(self, ruta: str, campos: Mapping[str, str]) -> tuple[str, bytes] | None:
        """Nombre y contenido del archivo que descarga un botón, o None si no entregó ninguno."""
        respuesta = self._transporte.pedir("POST", BASE + ruta, formulario=campos)
        encabezado = _NOMBRE_ARCHIVO.search(respuesta.headers.get("Content-Disposition", ""))
        if encabezado is None or not respuesta.content:
            return None
        return _nombre_seguro(unquote_plus(encabezado[1])), respuesta.content

    def cuadricula(
        self, ruta: str, campos: Mapping[str, str], por_pagina: int, desplazamiento: int, limite: int
    ) -> tuple[int, list[Fila]]:
        """Ejecuta una búsqueda y trae las páginas necesarias para cubrir el tramo pedido."""
        validar_tramo(desplazamiento, limite)
        consulta = f"{ruta}|{sorted(campos.items())}"
        completos = self.formulario(ruta).campos() | dict(campos) | {f"{PREFIJO}BotonBuscar": "Buscar"}
        primera = self.recordar(consulta, lambda: self.enviar(ruta, completos))
        filas = primera.filas()
        total = primera.total() or len(filas)
        if desplazamiento >= total:
            return total, []
        estado = primera.campos()
        llave = next((v for k, v in estado.items() if k.endswith("$DXKVInput")), "")
        fin = min(desplazamiento + limite, total)
        resultado: list[Fila] = []
        for n in range(desplazamiento // por_pagina, (fin - 1) // por_pagina + 1):
            if n > 0:
                peticion = estado | campos_pagina("GridViewResultados", llave, n)
                respuesta = self._transporte.pedir("POST", BASE + ruta, formulario=peticion).content
                filas = PaginaWeb(_desescapar(respuesta.decode("utf-8", "replace"))).filas()
                if not filas:
                    raise FormatoInesperado(f"STIV cambió: la página {n + 1} de resultados llegó vacía.")
            resultado += filas
        inicio = desplazamiento - desplazamiento // por_pagina * por_pagina
        return total, resultado[inicio : inicio + fin - desplazamiento]

    def recordar(self, clave: str, producir: Callable[[], PaginaWeb]) -> PaginaWeb:
        with self._candado:
            previa = self._recordadas.get(clave)
        if previa and time.monotonic() - previa[0] < _VIGENCIA:
            return previa[1]
        pagina = producir()
        with self._candado:
            self._recordadas[clave] = (time.monotonic(), pagina)
            while len(self._recordadas) > self._maximo:
                self._recordadas.pop(min(self._recordadas, key=lambda k: self._recordadas[k][0]))
        return pagina


def validar_tramo(desplazamiento: int, limite: int) -> None:
    if limite < 1 or desplazamiento < 0:
        raise ParametroInvalido("`limite` debe ser al menos 1 y `desplazamiento` no puede ser negativo.")


def _desescapar(respuesta: str) -> str:
    r"""El contenido de un callback llega como cadena de JavaScript: `<\/script>` tiene que volver a ser etiqueta."""
    return re.sub(r"\\(.)", lambda m: {"r": "\r", "n": "\n", "t": "\t"}.get(m[1], m[1]), respuesta)


def _nombre_seguro(nombre: str) -> str:
    """Nombre de archivo sin rutas ni caracteres problemáticos: viene de fuera."""
    limpio = re.sub(r"[^\w .()+-]", "_", PurePosixPath(nombre.replace("\\", "/")).name).strip(" .")
    return re.sub(r"\.{2,}", ".", limpio)[-150:] or "adjunto"
