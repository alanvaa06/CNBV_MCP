"""Índice local de normas: SQLite con búsqueda de texto completo (FTS5, BM25)."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from cnbv.errores import FormatoInesperado
from cnbv.normatividad.segmentos import Segmentado, clave_articulo, fecha_de
from cnbv.texto import raices

ESQUEMA = 1
"""Se sube al cambiar las tablas o la forma de dividir; un índice de otra versión se vuelve a crear."""

_TABLAS = """
CREATE TABLE documento (
    id TEXT PRIMARY KEY, titulo TEXT NOT NULL, huella TEXT NOT NULL, version TEXT, paginas INTEGER NOT NULL,
    actualizado TEXT, consultado TEXT NOT NULL
);
CREATE TABLE referencia (documento TEXT, marca INTEGER, descripcion TEXT, fecha TEXT, PRIMARY KEY (documento, marca));
CREATE TABLE seccion (
    id INTEGER PRIMARY KEY, documento TEXT NOT NULL, orden INTEGER NOT NULL, clase TEXT NOT NULL,
    clave TEXT NOT NULL, numero TEXT NOT NULL, etiqueta TEXT NOT NULL, ruta TEXT NOT NULL, marcas TEXT NOT NULL
);
CREATE INDEX seccion_clave ON seccion (documento, clave);
CREATE TABLE pasaje (id INTEGER PRIMARY KEY, seccion INTEGER NOT NULL, pagina INTEGER NOT NULL, texto TEXT NOT NULL);
CREATE INDEX pasaje_seccion ON pasaje (seccion);
CREATE VIRTUAL TABLE busqueda USING fts5 (titulo, encabezado, texto, tokenize = 'unicode61');
"""


@dataclass(frozen=True, slots=True)
class DocumentoIndexado:
    id: str
    titulo: str
    huella: str
    version: date | None
    actualizado: datetime | None
    consultado: datetime


@dataclass(frozen=True, slots=True)
class SeccionIndexada:
    id: int
    documento: str
    orden: int
    clase: str
    numero: str
    etiqueta: str
    ruta: str
    marcas: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class Candidato:
    """Un pasaje que coincide con la búsqueda."""

    seccion: SeccionIndexada
    pasaje: int
    pagina: int
    texto: str
    bm25: float
    """Mayor es mejor."""
    contexto: str
    """Raíces del título de la norma y del encabezado de la sección."""
    raices: str


class Indice:
    def __init__(self, archivo: Path) -> None:
        self._archivo = archivo
        self._escritura = threading.RLock()

    @contextmanager
    def _conexion(self) -> Iterator[sqlite3.Connection]:
        """Una conexión por operación: SQLite no comparte conexiones entre hilos."""
        self._archivo.parent.mkdir(parents=True, exist_ok=True)
        conexion = sqlite3.connect(self._archivo, timeout=60)
        try:
            conexion.execute("PRAGMA journal_mode = WAL")
            (version,) = conexion.execute("PRAGMA user_version").fetchone()
            if version != ESQUEMA:
                self._crear(conexion)
            yield conexion
        except sqlite3.DatabaseError as error:
            raise FormatoInesperado(
                f"El índice de normatividad está dañado ({error}).",
                sugerencia=f"Borra {self._archivo} y vuelve a sincronizar.",
            ) from error
        finally:
            conexion.close()

    def _crear(self, conexion: sqlite3.Connection) -> None:
        with self._escritura, conexion:
            conexion.execute("BEGIN IMMEDIATE")
            (version,) = conexion.execute("PRAGMA user_version").fetchone()
            if version == ESQUEMA:  # Otro hilo lo creó mientras se esperaba el candado.
                return
            for tabla in ("busqueda", "pasaje", "seccion", "referencia", "documento"):
                conexion.execute(f"DROP TABLE IF EXISTS {tabla}")
            for sentencia in _TABLAS.split(";\n"):
                if sentencia.strip():
                    conexion.execute(sentencia)
            conexion.execute(f"PRAGMA user_version = {ESQUEMA}")

    # ── escritura ──

    def guardar(
        self,
        id_: str,
        titulo: str,
        siglas: str | None,
        huella: str,
        publicada: date | None,
        actualizado: datetime | None,
        consultado: datetime,
        paginas: int,
        contenido: Segmentado,
    ) -> None:
        """Sustituye un documento en una sola transacción."""
        fechas = {m: fecha_de(d) for m, d in contenido.referencias.items()}
        version = max([f for f in (*fechas.values(), publicada) if f], default=None)
        with self._escritura, self._conexion() as conexion, conexion:
            conexion.execute("BEGIN IMMEDIATE")
            self._quitar(conexion, id_)
            conexion.execute(
                "INSERT INTO documento VALUES (?, ?, ?, ?, ?, ?, ?)",
                (id_, titulo, huella, _iso(version), paginas, _iso(actualizado), _iso(consultado)),
            )
            conexion.executemany(
                "INSERT INTO referencia VALUES (?, ?, ?, ?)",
                [(id_, m, d, _iso(fechas[m])) for m, d in contenido.referencias.items()],
            )
            titulo_raices = " ".join(raices(f"{titulo} {siglas or ''}"))
            for orden, s in enumerate(contenido.secciones):
                marcas = json.dumps(s.marcas)
                seccion = conexion.execute(
                    "INSERT INTO seccion (documento, orden, clase, clave, numero, etiqueta, ruta, marcas)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (id_, orden, s.clase, clave_articulo(s.numero), s.numero, s.etiqueta, s.ruta, marcas),
                ).lastrowid
                encabezado = " ".join(raices(f"{s.etiqueta} {s.ruta}"))
                for pagina, texto in s.pasajes():
                    pasaje = conexion.execute(
                        "INSERT INTO pasaje (seccion, pagina, texto) VALUES (?, ?, ?)", (seccion, pagina, texto)
                    ).lastrowid
                    conexion.execute(
                        "INSERT INTO busqueda (rowid, titulo, encabezado, texto) VALUES (?, ?, ?, ?)",
                        (pasaje, titulo_raices, encabezado, " ".join(raices(texto))),
                    )

    def quitar(self, ids: Sequence[str]) -> None:
        with self._escritura, self._conexion() as conexion, conexion:
            for id_ in ids:
                self._quitar(conexion, id_)

    @staticmethod
    def _quitar(conexion: sqlite3.Connection, id_: str) -> None:
        secciones = "SELECT id FROM seccion WHERE documento = ?"
        conexion.execute(
            f"DELETE FROM busqueda WHERE rowid IN (SELECT id FROM pasaje WHERE seccion IN ({secciones}))", (id_,)
        )
        conexion.execute(f"DELETE FROM pasaje WHERE seccion IN ({secciones})", (id_,))
        for tabla, columna in (("seccion", "documento"), ("referencia", "documento"), ("documento", "id")):
            conexion.execute(f"DELETE FROM {tabla} WHERE {columna} = ?", (id_,))

    # ── lectura ──

    def documentos(self) -> dict[str, DocumentoIndexado]:
        if not self._archivo.exists():
            return {}
        with self._conexion() as conexion:
            filas = conexion.execute("SELECT id, titulo, huella, version, actualizado, consultado FROM documento")
            return {
                f[0]: DocumentoIndexado(
                    f[0], f[1], f[2],
                    date.fromisoformat(f[3]) if f[3] else None,
                    datetime.fromisoformat(f[4]) if f[4] else None,
                    datetime.fromisoformat(f[5]),
                )
                for f in filas
            }  # fmt: skip

    def cuentas(self) -> tuple[int, int]:
        """Secciones y pasajes guardados."""
        with self._conexion() as conexion:
            consulta = "SELECT (SELECT count(*) FROM seccion), (SELECT count(*) FROM pasaje)"
            secciones, pasajes = conexion.execute(consulta).fetchone()
            return int(secciones), int(pasajes)

    def secciones(self, documento: str, clase: str | None = None) -> list[SeccionIndexada]:
        with self._conexion() as conexion:
            filas = conexion.execute(
                "SELECT id, documento, orden, clase, numero, etiqueta, ruta, marcas FROM seccion"
                " WHERE documento = ? AND clase = coalesce(?, clase) ORDER BY orden",
                (documento, clase),
            )
            return [_seccion(f) for f in filas]

    def por_clave(self, documento: str, clave: str) -> list[SeccionIndexada]:
        return [s for s in self.secciones(documento) if clave_articulo(s.numero) == clave]

    def pasajes(self, secciones: Sequence[int]) -> list[tuple[int, str]]:
        """Página y texto de los pasajes de varias secciones, en orden."""
        lugares = ", ".join("?" * len(secciones))
        with self._conexion() as conexion:
            consulta = f"SELECT pagina, texto FROM pasaje WHERE seccion IN ({lugares}) ORDER BY id"
            return [(int(p), str(t)) for p, t in conexion.execute(consulta, list(secciones))]

    def referencias(self, documento: str) -> dict[int, tuple[str, date | None]]:
        with self._conexion() as conexion:
            consulta = "SELECT marca, descripcion, fecha FROM referencia WHERE documento = ? ORDER BY marca"
            return {
                m: (d, date.fromisoformat(f) if f else None) for m, d, f in conexion.execute(consulta, (documento,))
            }

    def buscar(self, expresion: str, documentos: Sequence[str], clases: Sequence[str], maximo: int) -> list[Candidato]:
        """Los pasajes con mejor BM25. Quien llama los reordena."""
        with self._conexion() as conexion:
            filas = conexion.execute(
                """
                SELECT s.id, s.documento, s.orden, s.clase, s.numero, s.etiqueta, s.ruta, s.marcas, p.id, p.pagina,
                    p.texto, -bm25(busqueda, 2.0, 4.0, 1.0) AS puntaje, busqueda.titulo || ' ' || busqueda.encabezado,
                    busqueda.texto
                FROM busqueda JOIN pasaje p ON p.id = busqueda.rowid JOIN seccion s ON s.id = p.seccion
                WHERE busqueda MATCH ? AND s.documento IN (SELECT value FROM json_each(?))
                    AND s.clase IN (SELECT value FROM json_each(?))
                    -- Un artículo derogado conserva su número y nada más: solo estorba.
                    AND NOT (length(p.texto) < 120 AND p.texto LIKE '%erogad%')
                ORDER BY puntaje DESC, p.id LIMIT ?
                """,
                (expresion, json.dumps(list(documentos)), json.dumps(list(clases)), maximo),
            )
            return [Candidato(_seccion(f[:8]), *f[8:]) for f in filas]


def _seccion(f: Sequence[object]) -> SeccionIndexada:
    id_, documento, orden, clase, numero, etiqueta, ruta, marcas = f
    return SeccionIndexada(
        int(str(id_)), str(documento), int(str(orden)), str(clase), str(numero), str(etiqueta), str(ruta),
        tuple(json.loads(str(marcas))),
    )  # fmt: skip


def _iso(valor: date | datetime | None) -> str | None:
    return valor.isoformat() if valor else None
