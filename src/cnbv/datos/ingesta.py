"""Descarga, limpia y guarda los conjuntos de datos."""

from __future__ import annotations

import hashlib
import io
import logging
import re
import secrets
import zipfile
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb

from cnbv.datos.almacen import Almacen, ArchivoFuente, Manifiesto
from cnbv.datos.catalogo import Archivo, Conjunto, ConjuntoSeries, ConjuntoTabla
from cnbv.datos.lectura import (
    ConceptoLeido,
    InstitucionLeida,
    copiar_como_utf8,
    leer_conceptos,
    leer_instituciones,
    leer_tabla,
    unir_conceptos,
)
from cnbv.errores import FormatoInesperado, LimiteExcedido
from cnbv.texto import normalizar
from cnbv.transporte import ArchivoRemoto, Transporte

bitacora = logging.getLogger("cnbv.datos")

VERSION_ESQUEMA = 3
"""Se incrementa cuando cambia la forma de guardar, para rehacer lo que ya está en disco."""

_MAXIMO_MIEMBRO = 4 * 1024**3
_MAXIMO_CATALOGO_MB = 20

_COLUMNAS = {
    "concepto": ("concepto", "idconcepto", "cve concepto"),
    "institucion": ("institucion", "entidad", "cve institucion"),
    "periodo": ("fecha", "periodo", "cve periodo"),
    "valor": ("saldo se", "saldose", "importe pesos", "importe", "dat importe", "valor"),
}
_COLUMNAS_SALDO = ("tipo saldo", "tipo de saldo", "cve tipo saldo", "saldo")
_COLUMNAS_DIMENSION = {
    "moneda": "moneda",
    "subreporte": "subreporte",
    "tipo_valor": "cve tipo valor",
    "subsidiaria": "subsidiaria",
}

_MACROS = r"""
CREATE MACRO num(x) AS try_cast(nullif(trim(x), '') AS DOUBLE);
CREATE MACRO periodo(x) AS try_cast(try_cast(x AS DOUBLE) AS INTEGER);
CREATE MACRO sin_ceros(x) AS ltrim(trim(x), '0');
CREATE MACRO casfim(x) AS
    CASE WHEN length(sin_ceros(x)) <= 3 THEN sin_ceros(x) ELSE lpad(sin_ceros(x), 6, '0') END;
CREATE MACRO limpio(x) AS
    nullif(trim(regexp_replace(regexp_replace(x, '^[\s.…]+', ''), '[\s.´*]+$', '')), '');
CREATE MACRO genero(x) AS CASE trim(x) WHEN 'M' THEN 'Mujer' WHEN 'H' THEN 'Hombre' ELSE limpio(x) END;
CREATE MACRO sector_id(x) AS CASE
    WHEN x IS NULL OR trim(x) = '' THEN NULL
    WHEN sin_ceros(x) = '40' OR strip_accents(lower(x)) LIKE 'banca multiple%' THEN 'banca_multiple'
    WHEN sin_ceros(x) = '37' OR strip_accents(lower(x)) LIKE 'banca de desarrollo%' THEN 'banca_desarrollo'
    WHEN sin_ceros(x) = '68' OR lower(x) LIKE 'sofomer%' OR strip_accents(lower(x)) LIKE '%objeto multiple%'
        THEN 'sofomer'
    WHEN lower(x) LIKE 'socap%' THEN 'socap'
    WHEN lower(x) LIKE 'sofipo%' THEN 'sofipo'
    WHEN lower(x) LIKE 'uniones de cr%' THEN 'uniones_credito'
    ELSE x END;
CREATE MACRO estado_inegi(x) AS list_extract([
    'Aguascalientes', 'Baja California', 'Baja California Sur', 'Campeche', 'Coahuila', 'Colima', 'Chiapas',
    'Chihuahua', 'Ciudad de México', 'Durango', 'Guanajuato', 'Guerrero', 'Hidalgo', 'Jalisco', 'Estado de México',
    'Michoacán', 'Morelos', 'Nayarit', 'Nuevo León', 'Oaxaca', 'Puebla', 'Querétaro', 'Quintana Roo',
    'San Luis Potosí', 'Sinaloa', 'Sonora', 'Tabasco', 'Tamaulipas', 'Tlaxcala', 'Veracruz', 'Yucatán', 'Zacatecas'
], CASE WHEN length(trim(x)) = 12 AND x LIKE '484%' THEN try_cast(substr(trim(x), 4, 2) AS INTEGER) END);
"""


class _Fuentes:
    """Archivos remotos de un conjunto. Cada ZIP se abre una sola vez."""

    def __init__(self, transporte: Transporte) -> None:
        self._transporte = transporte
        self._remotos: dict[str, ArchivoRemoto] = {}
        self._zips: dict[str, zipfile.ZipFile] = {}

    def describir(self, archivo: Archivo) -> ArchivoFuente:
        m = self._remoto(archivo.url).metadatos
        return ArchivoFuente(url=m.url, miembro=archivo.miembro, bytes=m.bytes, etag=m.etag, modificado=m.modificado)

    def _remoto(self, url: str) -> ArchivoRemoto:
        if url not in self._remotos:
            self._remotos[url] = ArchivoRemoto(self._transporte, url)
        return self._remotos[url]

    def _zip(self, url: str) -> zipfile.ZipFile:
        if url not in self._zips:
            lector = io.BufferedReader(self._remoto(url), 1024 * 1024)
            try:
                self._zips[url] = zipfile.ZipFile(lector)
            except zipfile.BadZipFile as error:
                raise FormatoInesperado(f"{url} no es un ZIP válido.") from error
        return self._zips[url]

    def leer(self, archivo: Archivo) -> tuple[str, bytes]:
        """Contenido de un catálogo, que siempre cabe en memoria."""
        if not archivo.ruta.lower().endswith(".zip"):
            return archivo.ruta, self._transporte.pedir("GET", archivo.url, maximo_mb=_MAXIMO_CATALOGO_MB).content
        return self.leer_miembro(archivo.url, archivo.miembro)

    def leer_miembro(self, url: str, miembro: str | None) -> tuple[str, bytes]:
        informacion = self._miembro(url, miembro)
        if informacion.file_size > _MAXIMO_CATALOGO_MB * 1024 * 1024:
            raise LimiteExcedido(f"El catálogo {informacion.filename} pesa más de {_MAXIMO_CATALOGO_MB} MB.")
        return informacion.filename, self._zip(url).read(informacion)

    def extraer(self, archivo: Archivo, destino: Path) -> None:
        informacion = self._miembro(archivo.url, archivo.miembro)
        if informacion.file_size > _MAXIMO_MIEMBRO:
            raise LimiteExcedido(f"{informacion.filename} pesa más de 4 GB descomprimido.")
        with self._zip(archivo.url).open(informacion) as origen:
            copiar_como_utf8(origen, destino)

    def _miembro(self, url: str, miembro: str | None) -> zipfile.ZipInfo:
        datos = [i for i in self._zip(url).infolist() if i.filename.lower().endswith((".csv", ".xlsx"))]
        elegidos = [i for i in datos if i.filename == miembro] if miembro else datos
        if len(elegidos) != 1:
            contenido = ", ".join(i.filename for i in datos)
            raise FormatoInesperado(f"No se encontró {miembro or 'un único archivo'} en {url}. Contiene: {contenido}.")
        return elegidos[0]


def sincronizar(
    conjunto: Conjunto, almacen: Almacen, transporte: Transporte, *, forzar: bool = False
) -> tuple[Manifiesto, bool]:
    """Trae la versión vigente de un conjunto. Devuelve su manifiesto y si hubo cambios.

    Si los archivos de la CNBV no cambiaron desde la última vez (mismo ETag, tamaño y fecha), no descarga nada. Eso
    incluye los catálogos: la CNBV corrige nombres sin tocar los datos.
    """
    fuentes = _Fuentes(transporte)
    archivos = [fuentes.describir(a) for a in conjunto.archivos]
    catalogos = (*conjunto.conceptos, *conjunto.instituciones) if isinstance(conjunto, ConjuntoSeries) else ()
    huella = _huella(conjunto, [*archivos, *(fuentes.describir(a) for a in catalogos)])
    anterior = almacen.manifiesto(conjunto.id)
    if anterior and anterior.huella == huella and not forzar:
        return anterior, False

    with almacen.preparar(conjunto.id) as temporal, _conexion(temporal) as con:
        salida = temporal / "version"
        salida.mkdir()
        if isinstance(conjunto, ConjuntoSeries):
            resumen = _ingerir_series(con, conjunto, fuentes, temporal, salida)
        else:
            resumen = _ingerir_tabla(con, conjunto, fuentes, temporal, salida)
        manifiesto = Manifiesto(
            id=conjunto.id,
            huella=huella,
            version=f"{huella}-{secrets.token_hex(4)}",
            sincronizado=datetime.now(UTC),
            fuentes=archivos,
            **resumen,
        )
        almacen.publicar(manifiesto, salida)
    bitacora.info("%s: %s renglones", conjunto.id, manifiesto.renglones)
    return manifiesto, True


def _huella(conjunto: Conjunto, archivos: Iterable[ArchivoFuente]) -> str:
    partes = [str(VERSION_ESQUEMA), repr(_receta(conjunto))]
    partes += [f"{a.url}|{a.etag}|{a.bytes}|{a.modificado}" for a in archivos]
    return hashlib.sha256("\n".join(partes).encode()).hexdigest()[:16]


def _conexion(temporal: Path) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(config={"temp_directory": str(temporal / "tmp"), "autoinstall_known_extensions": False})
    con.execute("SET preserve_insertion_order = false")
    con.execute(_MACROS)
    return con


def _leer_csv(con: duckdb.DuckDBPyConnection, vista: str, ruta: Path) -> list[str]:
    """Registra un CSV como vista de texto y devuelve sus columnas."""
    con.execute(
        f"CREATE OR REPLACE VIEW {vista} AS SELECT * FROM read_csv({_literal(str(ruta))}, header = true,"
        " all_varchar = true, delim = ',', quote = '\"', escape = '\"')"
    )
    return [fila[0] for fila in con.execute(f"DESCRIBE {vista}").fetchall()]


def _literal(texto: str) -> str:
    return "'" + texto.replace("'", "''") + "'"


def _uno(con: duckdb.DuckDBPyConnection, sql: str) -> tuple[Any, ...]:
    fila = con.execute(sql).fetchone()
    if fila is None:
        raise FormatoInesperado("Una consulta de control no devolvió resultados.")
    return fila


def _receta(c: Conjunto) -> tuple[Any, ...]:
    """Lo que cambia el resultado de la ingesta. Corregir una descripción no obliga a volver a descargar."""
    if isinstance(c, ConjuntoSeries):
        saldos = (tuple(c.alias_saldo.items()), bool(c.tipos_saldo))
        conceptos = (c.conceptos, c.tema, tuple(c.temas.items()), c.unidad_indicador)
        return c.archivos, conceptos, c.instituciones, saldos, tuple(c.dimensiones), c.duplicados, c.incluyen_total
    dimensiones = tuple((d.nombre, d.expresion, d.etiquetas) for d in c.dimensiones)
    return c.archivos, c.periodo, c.filtro, dimensiones, tuple((m.nombre, m.expresion) for m in c.medidas)


# ─────────────────────────────── series ───────────────────────────────


def _ingerir_series(
    con: duckdb.DuckDBPyConnection, conjunto: ConjuntoSeries, fuentes: _Fuentes, temporal: Path, salida: Path
) -> dict[str, Any]:
    advertencias: list[str] = []
    conceptos = unir_conceptos(
        leer_conceptos(leer_tabla(*fuentes.leer(a)), tema=conjunto.tema, temas=dict(conjunto.temas))
        for a in conjunto.conceptos
    )
    instituciones = {
        i.id: i for a in reversed(conjunto.instituciones) for i in leer_instituciones(leer_tabla(*fuentes.leer(a)))
    }
    _guardar_conceptos(con, conjunto, conceptos)
    _guardar_instituciones(con, instituciones.values())

    con.execute(
        "CREATE TABLE crudo (concepto VARCHAR, institucion VARCHAR, periodo INTEGER, tipo_saldo VARCHAR,"
        f" {''.join(f'{d} VARCHAR, ' for d in conjunto.dimensiones)} valor DOUBLE)"
    )
    for archivo in conjunto.archivos:
        csv = temporal / "datos.csv"
        fuentes.extraer(archivo, csv)
        _cargar_series(con, conjunto, archivo, csv)
        csv.unlink()

    llaves = ", ".join(["concepto", "institucion", "periodo", "tipo_saldo", *conjunto.dimensiones])
    # Una clave repetida puede ser un desglose que se suma o dos cifras que se contradicen; lo dice el catálogo.
    # Solo se suman montos. Un índice no se suma, y a los conteos les faltan renglones: la CNBV quita los idénticos, y
    # dos sucursales con siete empleados cada una quedan en una.
    con.execute(f"""
        CREATE TABLE repetidos AS
        SELECT {llaves}, count(*)::USMALLINT AS renglones, sum(valor) AS suma, list(valor ORDER BY valor) AS publicados,
               min(valor) = max(valor) AS iguales
        FROM crudo GROUP BY {llaves} HAVING count(*) > 1
    """)
    # Parte de la llave puede venir vacía, y en SQL un vacío no es igual a otro: «=» dejaría pasar esas repetidas.
    misma_llave = " AND ".join(f"r.{x} IS NOT DISTINCT FROM c.{x}" for x in llaves.split(", "))
    suma = _literal(conjunto.duplicados) + " = 'sumar' AND c.unidad = 'pesos'"
    # En algunos conceptos el desglose trae también su total: es el renglón que vale lo que suman los demás.
    con_total = f"c.id IN ({', '.join(map(_literal, conjunto.incluyen_total)) or 'NULL'})"
    total = "[x for x in publicados if abs(2 * x - suma) <= 0.01 + 1e-6 * abs(x)][1]"
    con.execute(f"""
        COPY (
            SELECT {llaves}, valor, 1::USMALLINT AS renglones, NULL::DOUBLE[] AS publicados
            FROM crudo c WHERE NOT EXISTS (SELECT 1 FROM repetidos r WHERE {misma_llave})
            UNION ALL
            SELECT {", ".join("r." + x for x in llaves.split(", "))},
                   CASE WHEN {con_total} THEN {total} WHEN {suma} THEN suma WHEN iguales THEN publicados[1] END,
                   renglones,
                   CASE WHEN NOT iguales THEN publicados END
            FROM repetidos r LEFT JOIN conceptos c ON c.id = r.concepto
            ORDER BY concepto, institucion, tipo_saldo, periodo
        ) TO {_literal(str(salida / "datos.parquet"))} (COMPRESSION zstd)
    """)
    con.execute(f"COPY conceptos TO {_literal(str(salida / 'conceptos.parquet'))}")
    con.execute(f"COPY instituciones TO {_literal(str(salida / 'instituciones.parquet'))}")

    datos = f"read_parquet({_literal(str(salida / 'datos.parquet'))})"
    (sin_institucion,) = _uno(con, f"SELECT count(*) FROM {datos} WHERE institucion IS NULL")
    if sin_institucion:
        advertencias.append(f"{sin_institucion} valores vienen sin institución: no se atribuyen a ninguna.")
    for tabla, columna, nombre in (
        ("conceptos", "concepto", "conceptos"),
        ("instituciones", "institucion", "instituciones"),
    ):
        huerfanas = [
            f[0]
            for f in con.execute(
                f"SELECT DISTINCT {columna} FROM {datos} WHERE {columna} NOT IN (SELECT id FROM {tabla}) ORDER BY 1"
            ).fetchall()
        ]
        if huerfanas:
            muestra = ", ".join(huerfanas[:5])
            advertencias.append(f"{len(huerfanas)} {nombre} con datos no están en el catálogo de la CNBV: {muestra}.")
    desconocidos = [
        f[0]
        for f in con.execute(
            f"SELECT DISTINCT tipo_saldo FROM {datos} WHERE tipo_saldo IS NOT NULL ORDER BY 1"
        ).fetchall()
        if f[0] not in conjunto.tipos_saldo
    ]
    if desconocidos:
        advertencias.append(f"Tipos de saldo sin descripción: {', '.join(desconocidos)}.")
    repetidas, conflictos = _uno(
        con, f"SELECT count(*), count(*) FILTER (valor IS NULL) FROM {datos} WHERE renglones > 1"
    )
    return _resumen(con, datos) | {
        "claves_repetidas": repetidas,
        "conflictos": conflictos,
        "advertencias": advertencias,
    }


def _cargar_series(con: duckdb.DuckDBPyConnection, conjunto: ConjuntoSeries, archivo: Archivo, csv: Path) -> None:
    columnas = {normalizar(c): f'"{c}"' for c in _leer_csv(con, "entrada", csv)}

    def columna(nombre: str, opciones: Sequence[str]) -> str:
        for opcion in opciones:
            if opcion in columnas:
                return columnas[opcion]
        raise FormatoInesperado(
            f"{archivo.url}: falta la columna de {nombre}. Columnas encontradas: {', '.join(columnas)}."
        )

    valor = columna("valor", _COLUMNAS["valor"])
    if "tipo_saldo" in archivo.constantes:
        saldo = _literal(archivo.constantes["tipo_saldo"])
    elif conjunto.tipos_saldo:
        origen = f"trim({columna('tipo de saldo', _COLUMNAS_SALDO)})"
        casos = "".join(f" WHEN {_literal(t)} THEN {_literal(c)}" for t, c in conjunto.alias_saldo.items())
        saldo = f"coalesce(nullif(regexp_extract({origen}, '^\\d+'), ''), {origen})"
        if casos:
            saldo = f"CASE {origen}{casos} ELSE {saldo} END"
    else:
        saldo = "NULL"
    dimensiones = "".join(
        f", {'casfim' if d == 'subsidiaria' else 'trim'}({columna(d, (_COLUMNAS_DIMENSION[d],))})"
        for d in conjunto.dimensiones
    )
    periodo = f"periodo({columna('periodo', _COLUMNAS['periodo'])})"
    con.execute(f"""
        INSERT INTO crudo
        SELECT sin_ceros({columna("concepto", _COLUMNAS["concepto"])}),
               casfim({columna("institución", _COLUMNAS["institucion"])}),
               {periodo}, {saldo}{dimensiones}, num({valor})
        FROM entrada WHERE nullif(trim({valor}), '') IS NOT NULL
    """)
    malos, sin_periodo = _uno(
        con,
        f"""
        SELECT count(*) FILTER (num({valor}) IS NULL),
               count(*) FILTER ({periodo} IS NULL OR {periodo} NOT BETWEEN 199001 AND 210012)
        FROM entrada WHERE nullif(trim({valor}), '') IS NOT NULL
    """,
    )
    if malos or sin_periodo:
        raise FormatoInesperado(
            f"{archivo.url}: {malos} valores no numéricos y {sin_periodo} periodos inválidos. No se guardó nada."
        )


def _guardar_conceptos(
    con: duckdb.DuckDBPyConnection, conjunto: ConjuntoSeries, conceptos: Sequence[ConceptoLeido]
) -> None:
    unidades = [unidad_y_naturaleza(c.tema, c.descripcion, c.indicador, conjunto.unidad_indicador) for c in conceptos]
    con.execute(
        """
        CREATE TABLE conceptos AS
        SELECT unnest($1::VARCHAR[]) AS id, unnest($2::VARCHAR[]) AS descripcion, unnest($3::VARCHAR[]) AS ruta,
               unnest($4::INTEGER[]) AS nivel, unnest($5::VARCHAR[]) AS tema, unnest($6::INTEGER[]) AS orden,
               unnest($7::BOOLEAN[]) AS indicador, unnest($8::VARCHAR[]) AS unidad,
               unnest($9::VARCHAR[]) AS naturaleza
        """,
        [
            [c.id for c in conceptos],
            [c.descripcion for c in conceptos],
            [c.ruta for c in conceptos],
            [c.nivel for c in conceptos],
            [c.tema for c in conceptos],
            [c.orden for c in conceptos],
            [c.indicador for c in conceptos],
            [u for u, _ in unidades],
            [n for _, n in unidades],
        ],
    )


def unidad_y_naturaleza(tema: str, descripcion: str, indicador: bool, unidad_indicador: str) -> tuple[str, str]:
    """Deduce la unidad y la naturaleza de un concepto a partir de su tema y su nombre.

    La CNBV no publica ninguna de las dos en sus archivos. La regla se verificó en cada reporte con sus propios
    valores: órdenes de magnitud, totales conocidos y cómo cambian de enero a diciembre. Está documentada en
    docs/references/fuentes-cnbv.md.
    """
    plano = normalizar(tema)
    if "operativ" in plano or plano.startswith("info"):
        return ("número", "existencia")  # La fuente los marca como indicadores, pero cuenta personas y sucursales.
    if indicador:
        return unidad_indicador, "indicador"
    if "cambios en el capital" in plano or "movimientos" in plano:
        # Estos estados abren y cierran con un saldo; en medio van los movimientos.
        if normalizar(descripcion).startswith("saldo"):
            return "pesos", "saldo"
        return "pesos", "movimiento" if "movimientos" in plano else "acumulado_en_el_ejercicio"
    if "resultado" in plano or "flujos de efectivo" in plano:
        return "pesos", "acumulado_en_el_ejercicio"
    if "adjudicados" in plano:
        return "pesos", "segun_tipo_de_saldo"
    if plano.startswith(("insumo", "calculad", "indicador")):
        return "pesos", "insumo"
    return "pesos", "saldo"


def _guardar_instituciones(con: duckdb.DuckDBPyConnection, instituciones: Iterable[InstitucionLeida]) -> None:
    lista = list(instituciones)
    con.execute(
        """
        CREATE TABLE instituciones AS
        SELECT unnest($1::VARCHAR[]) AS id, unnest($2::VARCHAR[]) AS nombre,
               unnest($3::BOOLEAN[]) AS es_agregado, unnest($4::INTEGER[]) AS orden
        """,
        [[i.id for i in lista], [i.nombre for i in lista], [i.es_agregado for i in lista], [i.orden for i in lista]],
    )


# ─────────────────────────────── tablas ───────────────────────────────


def _ingerir_tabla(
    con: duckdb.DuckDBPyConnection, conjunto: ConjuntoTabla, fuentes: _Fuentes, temporal: Path, salida: Path
) -> dict[str, Any]:
    advertencias: list[str] = []
    con.execute(
        "CREATE TABLE limpio_ (periodo INTEGER"
        + "".join(f", {d.nombre} VARCHAR" for d in conjunto.dimensiones)
        + "".join(f", {m.nombre} DOUBLE" for m in conjunto.medidas)
        + ")"
    )
    for d in conjunto.dimensiones:
        if d.etiquetas:
            _cargar_etiquetas(
                con, d.nombre, fuentes.leer_miembro(conjunto.archivos[0].url, d.etiquetas[0]), *d.etiquetas[1:]
            )
    dimensiones = ", ".join(
        f"coalesce(e_{d.nombre}.etiqueta, 'Clave ' || {d.expresion})" if d.etiquetas else d.expresion
        for d in conjunto.dimensiones
    )
    uniones = " ".join(
        f"LEFT JOIN e_{d.nombre} ON e_{d.nombre}.clave = clave_etiqueta({d.expresion})"
        for d in conjunto.dimensiones
        if d.etiquetas
    )
    for archivo in conjunto.archivos:
        csv = temporal / "datos.csv"
        fuentes.extraer(archivo, csv)
        columnas = _leer_csv(con, "leida", csv)
        constantes = "".join(f", {_literal(v)} AS {k}" for k, v in archivo.constantes.items())
        con.execute(
            f"CREATE OR REPLACE VIEW entrada AS SELECT *{constantes} FROM leida WHERE {conjunto.filtro or 'true'}"
        )
        try:
            con.execute(f"""
                INSERT INTO limpio_
                SELECT periodo("{conjunto.periodo}") AS p, {dimensiones},
                    {", ".join(f"sum({m.expresion})" for m in conjunto.medidas)}
                FROM entrada {uniones}
                GROUP BY ALL
            """)
        except duckdb.BinderException as error:
            raise FormatoInesperado(
                f"{archivo.url} cambió de columnas ({error}). Columnas encontradas: {', '.join(columnas)}."
            ) from error
        _verificar_numeros(con, conjunto, archivo)
        csv.unlink()
    for d in conjunto.dimensiones:
        if d.etiquetas:
            (faltantes,) = _uno(con, f"SELECT count(DISTINCT {d.nombre}) FROM limpio_ WHERE {d.nombre} LIKE 'Clave %'")
            if faltantes:
                advertencias.append(f"{faltantes} claves de `{d.nombre}` no están en el catálogo de la CNBV.")
    orden = ", ".join(["periodo", *(d.nombre for d in conjunto.dimensiones)])
    destino = _literal(str(salida / "datos.parquet"))
    con.execute(f"COPY (SELECT * FROM limpio_ ORDER BY {orden}) TO {destino} (COMPRESSION zstd)")
    return _resumen(con, f"read_parquet({destino})") | {"advertencias": advertencias}


def _cargar_etiquetas(
    con: duckdb.DuckDBPyConnection, nombre: str, catalogo: tuple[str, bytes], columna_clave: str, columna_etiqueta: str
) -> None:
    renglones = leer_tabla(*catalogo)
    # Las claves compuestas se declaran como «clave_pais-clave_estado».
    partes = [normalizar(c) for c in columna_clave.split("-")]
    etiqueta = normalizar(columna_etiqueta)
    if not renglones or any(c not in renglones[0] for c in [*partes, etiqueta]):
        raise FormatoInesperado(f"El catálogo {catalogo[0]} cambió de columnas.")
    pares = {
        "-".join(r[p].strip().lstrip("0") for p in partes): r[etiqueta].strip() for r in renglones if etiqueta in r
    }
    con.execute("CREATE OR REPLACE MACRO clave_etiqueta(x) AS regexp_replace(trim(x), '(^|-)0+', '\\1', 'g')")
    con.execute(
        f"CREATE TABLE e_{nombre} AS SELECT unnest($1::VARCHAR[]) AS clave, unnest($2::VARCHAR[]) AS etiqueta",
        [list(pares.keys()), list(pares.values())],
    )


def _verificar_numeros(con: duckdb.DuckDBPyConnection, conjunto: ConjuntoTabla, archivo: Archivo) -> None:
    """Ningún texto que no sea número se convierte en vacío sin que nadie se entere."""
    columnas = sorted({c for m in conjunto.medidas for c in re.findall(r'num\("([^"]+)"\)', m.expresion)})
    malos = _uno(
        con,
        "SELECT "
        + ", ".join(f'count(*) FILTER (num("{c}") IS NULL AND nullif(trim("{c}"), \'\') IS NOT NULL)' for c in columnas)
        + f', count(*) FILTER (periodo("{conjunto.periodo}") IS NULL) FROM entrada',
    )
    if any(malos):
        detalle = ", ".join(f"{c}: {n}" for c, n in zip([*columnas, conjunto.periodo], malos, strict=True) if n)
        raise FormatoInesperado(f"{archivo.url} trae valores no numéricos ({detalle}). No se guardó nada.")


def _resumen(con: duckdb.DuckDBPyConnection, datos: str) -> dict[str, Any]:
    renglones, periodos = _uno(con, f"SELECT count(*), list(DISTINCT periodo ORDER BY periodo) FROM {datos}")
    if not renglones:
        raise FormatoInesperado("El archivo de la CNBV llegó sin datos.")
    return {"renglones": renglones, "periodos": periodos, "periodo_inicial": periodos[0], "periodo_final": periodos[-1]}
