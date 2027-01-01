"""Punto de entrada del paquete: un cliente con un atributo por dominio."""

from __future__ import annotations

from types import TracebackType

from pydantic import Field

from cnbv._version import __version__
from cnbv.cache import Cache
from cnbv.configuracion import Configuracion
from cnbv.datos.modelos import EstadoSincronizacion
from cnbv.datos.servicio import Datos
from cnbv.emisoras.fondos import Fondos
from cnbv.emisoras.servicio import Emisoras
from cnbv.emisoras.stiv import Stiv
from cnbv.glosario import Glosario
from cnbv.modelos import Modelo
from cnbv.normatividad.modelos import EstadoIndice
from cnbv.normatividad.servicio import Normatividad
from cnbv.publicaciones import Publicaciones
from cnbv.registro import Registro
from cnbv.transporte import Transporte


class EstadoLocal(Modelo):
    """Qué hay descargado en este equipo."""

    version: str
    directorio: str
    conjuntos_disponibles: int
    conjuntos_en_disco: list[str]
    normatividad: EstadoIndice
    descarga_automatica_mb: float = Field(description="Hasta este tamaño, lo que falte se descarga al consultarlo")


class CNBV:
    """Cliente de los datos públicos de la CNBV.

    Se puede compartir entre hilos. Usa red, disco y caché solo cuando se consulta algo:

        from cnbv import CNBV

        with CNBV() as cnbv:
            cnbv.datos.serie("banca_multiple.series", "activo total", "bbva", ultimos=12)
            cnbv.emisoras.reporte("WALMEX")
            cnbv.normatividad.leer("CUB", "2 Bis 5")
    """

    def __init__(self, configuracion: Configuracion | None = None) -> None:
        self.configuracion = configuracion or Configuracion()
        self._transporte = Transporte(self.configuracion)
        cache = Cache(self.configuracion.directorio / "cache")
        self.datos = Datos(self.configuracion, self._transporte)
        stiv = Stiv(self._transporte)
        self.emisoras = Emisoras(self.configuracion, self._transporte, cache, stiv)
        self.normatividad = Normatividad(self.configuracion, self._transporte, cache)
        self.registro = Registro(self._transporte, cache)
        self.fondos = Fondos(self.configuracion, cache, stiv, self.registro)
        self.publicaciones = Publicaciones(self.configuracion, self._transporte, cache)
        self.glosario = Glosario(self._transporte, cache)

    def sincronizar(self, id_: str, *, forzar: bool = False) -> EstadoSincronizacion | EstadoIndice:
        """Descarga o actualiza un conjunto de datos, o «normatividad» para buscar en todas las normas."""
        if id_ == "normatividad":
            return self.normatividad.sincronizar(forzar=forzar)
        return self.datos.sincronizar(id_, forzar=forzar)

    def estado(self) -> EstadoLocal:
        """Qué hay descargado."""
        conjuntos = self.datos.conjuntos()
        return EstadoLocal(
            version=__version__,
            directorio=str(self.configuracion.directorio),
            conjuntos_disponibles=len(conjuntos),
            conjuntos_en_disco=[c.id for c in conjuntos if c.en_disco],
            normatividad=self.normatividad.estado(),
            descarga_automatica_mb=self.configuracion.descarga_automatica_mb,
        )

    def cerrar(self) -> None:
        self._transporte.cerrar()

    def __enter__(self) -> CNBV:
        return self

    def __exit__(
        self, tipo: type[BaseException] | None, error: BaseException | None, traza: TracebackType | None
    ) -> None:
        self.cerrar()
