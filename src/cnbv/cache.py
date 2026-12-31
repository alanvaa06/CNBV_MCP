"""Caché en disco para catálogos pequeños que cambian poco."""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from cnbv.errores import FuenteNoDisponible
from cnbv.transporte import escribir_atomico

bitacora = logging.getLogger("cnbv.cache")


@dataclass(frozen=True, slots=True)
class Guardado:
    """Valor de la caché y momento en que se consultó a la fuente."""

    valor: Any
    consultado: datetime


class Cache:
    """Guarda valores JSON con vigencia.

    Si la fuente no responde y hay una copia vencida, se entrega la copia: su fecha de consulta viaja con el
    dato, así que quien la recibe sabe qué tan vieja es.
    """

    def __init__(self, directorio: Path) -> None:
        self._directorio = directorio
        self._candados: defaultdict[str, threading.Lock] = defaultdict(threading.Lock)

    def obtener(self, clave: str, vigencia: timedelta, producir: Callable[[], Any]) -> Guardado:
        archivo = self._directorio / f"{hashlib.sha256(clave.encode()).hexdigest()[:32]}.json"
        with self._candados[clave]:
            previo = _leer(archivo)
            if previo and datetime.now(UTC) - previo.consultado < vigencia:
                return previo
            try:
                valor = producir()
            except FuenteNoDisponible:
                if previo is None:
                    raise
                bitacora.warning("Fuente no disponible; se usa la copia del %s", previo.consultado)
                return previo
            ahora = datetime.now(UTC)
            documento = {"clave": clave, "consultado": ahora.isoformat(), "valor": valor}
            escribir_atomico(archivo, json.dumps(documento, ensure_ascii=False).encode())
            return Guardado(valor, ahora)


def _leer(archivo: Path) -> Guardado | None:
    try:
        documento = json.loads(archivo.read_bytes())
        return Guardado(documento["valor"], datetime.fromisoformat(documento["consultado"]))
    except (OSError, ValueError, KeyError):
        return None
