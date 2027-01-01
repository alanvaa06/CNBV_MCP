"""Almacén local: un directorio por conjunto, con versiones inmutables y un manifiesto.

    conjuntos/<id>/manifiesto.json        versión vigente y su procedencia
    conjuntos/<id>/<version>/datos.parquet
    conjuntos/<id>/<version>/conceptos.parquet, instituciones.parquet

Una versión se escribe completa en un directorio temporal, se renombra y al final se reemplaza el manifiesto.
Quien consulta lee siempre una versión entera, aunque otro proceso esté sincronizando.
"""

from __future__ import annotations

import shutil
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from tempfile import mkdtemp

from pydantic import BaseModel, ValidationError

from cnbv.transporte import escribir_atomico

_VERSIONES_CONSERVADAS = 2
_ABANDONADO = 24 * 3600
"""Segundos tras los que un directorio temporal es resto de un proceso que murió."""


class ArchivoFuente(BaseModel):
    """Archivo de la CNBV del que salió una versión."""

    url: str
    miembro: str | None
    bytes: int
    etag: str | None
    modificado: datetime | None


class Manifiesto(BaseModel):
    """Qué hay en disco, de dónde salió y qué tan completo está."""

    id: str
    huella: str
    """Resume los archivos de la CNBV y la receta con que se leyeron. Si no cambia, no hay nada que descargar."""
    version: str
    """Carpeta de esta publicación. Cada una estrena la suya, aunque repita la huella."""
    sincronizado: datetime
    fuentes: list[ArchivoFuente]
    renglones: int
    periodo_inicial: int
    periodo_final: int
    periodos: list[int]
    claves_repetidas: int = 0
    conflictos: int = 0
    advertencias: list[str] = []

    @property
    def modificado(self) -> datetime | None:
        """Última modificación entre los archivos de datos."""
        return max((f.modificado for f in self.fuentes if f.modificado), default=None)


class Almacen:
    def __init__(self, directorio: Path) -> None:
        self.directorio = directorio / "conjuntos"

    def manifiesto(self, id_: str) -> Manifiesto | None:
        """Manifiesto de la versión vigente, o None si el conjunto no está en disco."""
        try:
            manifiesto = Manifiesto.model_validate_json((self.directorio / id_ / "manifiesto.json").read_bytes())
        except (OSError, ValidationError):
            return None
        return manifiesto if self.ruta(manifiesto, "datos").is_file() else None

    def ruta(self, manifiesto: Manifiesto, tabla: str) -> Path:
        return self.directorio / manifiesto.id / manifiesto.version / f"{tabla}.parquet"

    @contextmanager
    def preparar(self, id_: str) -> Iterator[Path]:
        """Directorio temporal en el mismo disco, que se borra al salir."""
        base = self.directorio / id_
        base.mkdir(parents=True, exist_ok=True)
        for resto in base.glob(".preparando-*"):
            if time.time() - resto.stat().st_mtime > _ABANDONADO:
                shutil.rmtree(resto, ignore_errors=True)
        temporal = Path(mkdtemp(dir=base, prefix=".preparando-"))
        try:
            yield temporal
        finally:
            shutil.rmtree(temporal, ignore_errors=True)

    def publicar(self, manifiesto: Manifiesto, preparado: Path) -> None:
        """Convierte un directorio preparado en la versión vigente."""
        destino = self.directorio / manifiesto.id / manifiesto.version
        preparado.rename(destino)
        escribir_atomico(
            self.directorio / manifiesto.id / "manifiesto.json", manifiesto.model_dump_json(indent=1).encode()
        )
        versiones = [d for d in destino.parent.iterdir() if d.is_dir() and not d.name.startswith(".")]
        versiones.sort(key=lambda d: d.stat().st_mtime, reverse=True)
        for vieja in versiones[_VERSIONES_CONSERVADAS:]:
            if vieja != destino:
                shutil.rmtree(vieja, ignore_errors=True)

    def borrar(self, id_: str) -> bool:
        """Elimina un conjunto del disco."""
        directorio = self.directorio / id_
        existia = directorio.is_dir()
        shutil.rmtree(directorio, ignore_errors=True)
        return existia
