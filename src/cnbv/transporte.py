"""Acceso HTTP a los servidores de la CNBV.

Todo el tráfico pasa por aquí: TLS verificado, dominios permitidos, ritmo por servidor, reintentos y topes de
tamaño. Ningún otro módulo abre conexiones.
"""

from __future__ import annotations

import io
import logging
import os
import random
import ssl
import tempfile
import threading
import time
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from importlib import resources
from pathlib import Path
from types import TracebackType
from typing import Any, Self
from urllib.parse import urlsplit

import certifi
import httpx

from cnbv._version import __version__
from cnbv.configuracion import Configuracion
from cnbv.errores import FormatoInesperado, FuenteNoDisponible, LimiteExcedido, NoEncontrado, ParametroInvalido

bitacora = logging.getLogger("cnbv.transporte")

DOMINIO = "cnbv.gob.mx"
_INTENTOS = 4
_REINTENTABLES = frozenset({429, 500, 502, 503, 504})
_MIB = 1024 * 1024


def contexto_tls(extra: Path | None = None) -> ssl.SSLContext:
    """Contexto TLS que completa la cadena que los servidores de la CNBV envían incompleta.

    Los servidores presentan solo su certificado, sin el intermedio de GlobalSign, y por eso la verificación
    normal falla. El paquete incluye ese intermedio, que es público. No se relaja nada: la cadena completa se
    sigue verificando hasta una raíz de confianza del sistema o de certifi.
    """
    contexto = ssl.create_default_context()
    contexto.load_verify_locations(cafile=certifi.where())
    intermedio = resources.files("cnbv.recursos").joinpath("globalsign_gcc_r46_ov_tls_ca_2025.pem")
    contexto.load_verify_locations(cadata=intermedio.read_text(encoding="ascii"))
    if extra is not None:
        contexto.load_verify_locations(cafile=str(extra))
    # Desde Python 3.13 una cadena puede terminar en un intermedio. Aquí debe llegar siempre a una raíz.
    contexto.verify_flags &= ~ssl.VERIFY_X509_PARTIAL_CHAIN
    return contexto


def validar_url(url: str) -> None:
    """Rechaza cualquier destino que no sea HTTPS dentro de cnbv.gob.mx."""
    partes = urlsplit(url)
    servidor = (partes.hostname or "").lower()
    if partes.scheme != "https" or not (servidor == DOMINIO or servidor.endswith("." + DOMINIO)):
        raise ParametroInvalido(f"Destino no permitido: {url!r}.", sugerencia=f"Solo se consulta *.{DOMINIO}.")


def fecha_http(texto: str | None) -> datetime | None:
    if not texto:
        return None
    try:
        return parsedate_to_datetime(texto).astimezone(UTC)
    except ValueError:
        return None


@dataclass(frozen=True, slots=True)
class MetadatosArchivo:
    """Identidad de un archivo remoto en el momento de leerlo."""

    url: str
    bytes: int
    etag: str | None
    modificado: datetime | None


class _Ritmo:
    """Espacia las solicitudes a cada servidor, aunque vengan de varios hilos."""

    def __init__(self, por_segundo: float) -> None:
        self._intervalo = 1 / por_segundo if por_segundo else 0
        self._siguiente: defaultdict[str, float] = defaultdict(float)
        self._candado = threading.Lock()

    def esperar(self, servidor: str) -> None:
        with self._candado:
            ahora = time.monotonic()
            turno = max(ahora, self._siguiente[servidor])
            self._siguiente[servidor] = turno + self._intervalo
        if turno > ahora:
            time.sleep(turno - ahora)


class Transporte:
    """Cliente HTTP compartido. Se puede usar desde varios hilos."""

    def __init__(self, configuracion: Configuracion) -> None:
        self._ritmo = _Ritmo(configuracion.solicitudes_por_segundo)
        self._cliente = httpx.Client(
            verify=contexto_tls(configuracion.certificados_extra),
            timeout=httpx.Timeout(configuracion.tiempo_espera, connect=20),
            follow_redirects=True,
            headers={"User-Agent": f"cnbv-python/{__version__}", "Accept-Language": "es-MX,es;q=0.9"},
            limits=httpx.Limits(max_connections=16),
            # El gancho corre también en cada redirección, así que ninguna puede salir del dominio.
            event_hooks={"request": [lambda solicitud: validar_url(str(solicitud.url))]},
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, tipo: type[BaseException] | None, error: BaseException | None, traza: TracebackType | None
    ) -> None:
        self.cerrar()

    def cerrar(self) -> None:
        self._cliente.close()

    def pedir(
        self,
        metodo: str,
        url: str,
        *,
        parametros: Mapping[str, str] | None = None,
        formulario: Mapping[str, str] | None = None,
        encabezados: Mapping[str, str] | None = None,
        maximo_mb: float = 200,
    ) -> httpx.Response:
        """Hace una solicitud y devuelve la respuesta completa.

        Todas las operaciones contra la CNBV son consultas, incluidas las que usan POST, así que se pueden
        repetir sin efectos.
        """
        intento = 0
        while True:
            intento += 1
            self._ritmo.esperar(urlsplit(url).netloc)
            try:
                with self._cliente.stream(
                    metodo, url, params=parametros, data=formulario, headers=encabezados
                ) as respuesta:
                    if respuesta.status_code in _REINTENTABLES and intento < _INTENTOS:
                        espera = _espera(intento, respuesta.headers.get("Retry-After"))
                        bitacora.info("%s respondió %s; reintento en %.1f s", url, respuesta.status_code, espera)
                    else:
                        return _leer(respuesta, url, maximo_mb)
            except httpx.TransportError as error:
                if isinstance(error, httpx.ConnectError) and "CERTIFICATE_VERIFY_FAILED" in str(error):
                    raise FuenteNoDisponible(
                        f"No se pudo verificar el certificado de {urlsplit(url).netloc}.",
                        sugerencia="Si la CNBV cambió de autoridad, indica el PEM en CNBV_CERTIFICADOS.",
                    ) from error
                if intento >= _INTENTOS:
                    raise FuenteNoDisponible(
                        f"{urlsplit(url).netloc} no respondió tras {intento} intentos ({type(error).__name__}).",
                        sugerencia="Vuelve a intentarlo más tarde.",
                    ) from error
                espera = _espera(intento, None)
                bitacora.info("%s falló (%s); reintento en %.1f s", url, type(error).__name__, espera)
            time.sleep(espera)

    def json(self, url: str, **opciones: Any) -> Any:
        """GET de un documento JSON."""
        opciones.setdefault("encabezados", {"Accept": "application/json;odata=nometadata"})
        respuesta = self.pedir("GET", url, **opciones)
        try:
            return respuesta.json()
        except ValueError as error:
            raise FormatoInesperado(f"Se esperaba JSON en {url} y llegó otra cosa.") from error

    def descargar(self, url: str, destino: Path, *, maximo_mb: float = 200) -> MetadatosArchivo:
        """Descarga un archivo de forma atómica: o queda completo, o no queda."""
        respuesta = self.pedir("GET", url, maximo_mb=maximo_mb)
        escribir_atomico(destino, respuesta.content)
        return MetadatosArchivo(
            url,
            len(respuesta.content),
            respuesta.headers.get("ETag"),
            fecha_http(respuesta.headers.get("Last-Modified")),
        )


def _espera(intento: int, retry_after: str | None) -> float:
    if retry_after and retry_after.isdigit():
        return min(float(retry_after), 60)
    return float(min(2 ** (intento - 1), 8) * (0.5 + random.random() / 2))  # noqa: S311


def _leer(respuesta: httpx.Response, url: str, maximo_mb: float) -> httpx.Response:
    if respuesta.status_code == 404:
        raise NoEncontrado(f"La CNBV no tiene {url}.")
    if respuesta.status_code >= 400:
        raise FuenteNoDisponible(
            f"{urlsplit(url).netloc} respondió {respuesta.status_code} a {url}.",
            sugerencia="Vuelve a intentarlo más tarde.",
        )
    tope = int(maximo_mb * _MIB)
    recibido = bytearray()
    for trozo in respuesta.iter_bytes():
        recibido += trozo
        if len(recibido) > tope:
            raise LimiteExcedido(f"{url} pesa más de {maximo_mb:g} MB, el máximo de esta operación.")
    completa = httpx.Response(
        respuesta.status_code, headers=_sin_codificacion(respuesta.headers), content=bytes(recibido)
    )
    completa.request = respuesta.request
    return completa


def _sin_codificacion(encabezados: httpx.Headers) -> httpx.Headers:
    """El contenido ya viene descomprimido; conservar estos encabezados haría que se descomprima dos veces."""
    copia = httpx.Headers(encabezados)
    for nombre in ("Content-Encoding", "Content-Length", "Transfer-Encoding"):
        copia.pop(nombre, None)
    return copia


class ArchivoRemoto(io.RawIOBase):
    """Archivo remoto de solo lectura, por rangos HTTP.

    Con esto `zipfile` abre un ZIP de cientos de MB y extrae solo el miembro que hace falta. Si el archivo cambia
    a mitad de la lectura, se detiene: mezclar dos versiones daría datos corruptos.
    """

    _BLOQUE_MIN = 256 * 1024
    _BLOQUE_MAX = 16 * _MIB

    def __init__(self, transporte: Transporte, url: str) -> None:
        super().__init__()
        self._transporte = transporte
        cabecera = transporte.pedir("GET", url, encabezados={"Range": "bytes=0-0"})
        rango = cabecera.headers.get("Content-Range", "")
        if cabecera.status_code != 206 or "/" not in rango:
            raise FormatoInesperado(f"{url} ya no admite lectura por rangos.")
        self.metadatos = MetadatosArchivo(
            url,
            int(rango.rsplit("/", 1)[1]),
            cabecera.headers.get("ETag"),
            fecha_http(cabecera.headers.get("Last-Modified")),
        )
        self._posicion = 0
        self._inicio = 0
        self._bloque = b""
        self._tamano_bloque = self._BLOQUE_MIN

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._posicion

    def seek(self, desplazamiento: int, origen: int = io.SEEK_SET) -> int:
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self._posicion, io.SEEK_END: self.metadatos.bytes}[origen]
        self._posicion = max(0, base + desplazamiento)
        return self._posicion

    def readinto(self, destino: Any) -> int:
        vista = memoryview(destino).cast("B")
        if not len(vista) or self._posicion >= self.metadatos.bytes:
            return 0
        fin_bloque = self._inicio + len(self._bloque)
        if not self._inicio <= self._posicion < fin_bloque:
            # Lectura secuencial: cada bloque duplica al anterior. Un salto vuelve a empezar en pequeño.
            secuencial = self._posicion == fin_bloque and self._bloque
            self._tamano_bloque = min(self._tamano_bloque * 2, self._BLOQUE_MAX) if secuencial else self._BLOQUE_MIN
            self._traer(self._posicion, max(self._tamano_bloque, min(len(vista), self._BLOQUE_MAX)))
        desde = self._posicion - self._inicio
        trozo = self._bloque[desde : desde + len(vista)]
        vista[: len(trozo)] = trozo
        self._posicion += len(trozo)
        return len(trozo)

    def _traer(self, inicio: int, tamano: int) -> None:
        fin = min(inicio + tamano, self.metadatos.bytes) - 1
        respuesta = self._transporte.pedir("GET", self.metadatos.url, encabezados={"Range": f"bytes={inicio}-{fin}"})
        if respuesta.status_code != 206 or respuesta.headers.get("ETag") != self.metadatos.etag:
            raise FuenteNoDisponible(
                f"{self.metadatos.url} cambió mientras se descargaba.", sugerencia="Repite la sincronización."
            )
        if len(respuesta.content) != fin - inicio + 1:
            raise FuenteNoDisponible(f"{self.metadatos.url} llegó incompleto.", sugerencia="Repite la operación.")
        self._inicio, self._bloque = inicio, respuesta.content


def escribir_atomico(destino: Path, contenido: bytes) -> None:
    """Escribe a un temporal del mismo directorio y lo renombra."""
    destino.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporal = tempfile.mkstemp(dir=destino.parent, prefix=f".{destino.name[:40]}.")
    try:
        with os.fdopen(descriptor, "wb") as archivo:
            archivo.write(contenido)
        Path(temporal).replace(destino)
    except BaseException:
        Path(temporal).unlink(missing_ok=True)
        raise
