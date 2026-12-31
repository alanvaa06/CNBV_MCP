"""Sectores supervisados que publican información financiera."""

from __future__ import annotations

from dataclasses import dataclass

from cnbv.errores import ParametroInvalido
from cnbv.texto import normalizar


@dataclass(frozen=True, slots=True)
class Sector:
    clave: str
    """Tres primeros dígitos de la clave CASFIM de sus instituciones, sin ceros."""
    id: str
    nombre: str


SECTORES: tuple[Sector, ...] = (
    Sector("40", "banca_multiple", "Banca múltiple"),
    Sector("37", "banca_desarrollo", "Banca de desarrollo"),
    Sector("68", "sofomer", "Sociedades financieras de objeto múltiple, entidades reguladas"),
    Sector("55", "grupos", "Grupos financieros"),
    Sector("13", "casas_bolsa", "Casas de bolsa"),
    Sector("16", "casas_cambio", "Casas de cambio"),
    Sector("29", "socap", "Sociedades cooperativas de ahorro y préstamo"),
    Sector("27", "sofipo", "Sociedades financieras populares"),
    Sector("85", "uniones_credito", "Uniones de crédito"),
    Sector("7", "almacenes", "Almacenes generales de depósito"),
    Sector("31", "fondos_fomento", "Fondos y fideicomisos de fomento"),
    Sector("32", "organismos", "Organismos de servicio social (Infonavit, Infonacot, Fovissste)"),
    Sector("65", "itf", "Instituciones de tecnología financiera"),
)
_POR_CLAVE = {s.clave: s for s in SECTORES} | {s.id: s for s in SECTORES}


def sector(texto: str) -> Sector:
    """Encuentra un sector por clave, id o nombre."""
    limpio = texto.strip()
    if hallado := _POR_CLAVE.get(limpio.lstrip("0")) or _POR_CLAVE.get(limpio.lower()):
        return hallado
    buscado = normalizar(texto)
    candidatos = [s for s in SECTORES if buscado and buscado in normalizar(f"{s.nombre} {s.id}")]
    if len(candidatos) == 1:
        return candidatos[0]
    raise ParametroInvalido(
        f"No existe el sector {texto!r}.", sugerencia="Usa uno de: " + ", ".join(s.id for s in SECTORES) + "."
    )
