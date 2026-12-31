"""Catálogo declarativo de los conjuntos de datos.

Aquí está lo que se sabe de cada archivo de la CNBV: dónde vive, cómo se llaman sus columnas, qué unidad tiene y
qué hacer con sus claves repetidas. Agregar un conjunto es agregar una definición; no se escribe código.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal

from cnbv.sectores import SECTORES

BASE = "https://portafolioinfdoctos.cnbv.gob.mx/Documentacion/minfo/"

Familia = Literal["analisis", "series", "reporte", "credito", "reclamaciones", "genero"]
Duplicados = Literal["sumar", "conflicto"]


@dataclass(frozen=True, slots=True)
class Archivo:
    """Un archivo remoto y, si es ZIP, el miembro que interesa."""

    ruta: str
    miembro: str | None = None
    constantes: Mapping[str, str] = field(default_factory=dict)
    """Valores que la CNBV pone en el nombre del archivo y no en sus columnas."""

    @property
    def url(self) -> str:
        return BASE + self.ruta


@dataclass(frozen=True, slots=True)
class ConjuntoSeries:
    """Observaciones concepto × institución × periodo."""

    id: str
    titulo: str
    descripcion: str
    sector: str
    familia: Familia
    archivos: tuple[Archivo, ...]
    conceptos: tuple[Archivo, ...]
    instituciones: tuple[Archivo, ...]
    descarga_mb: float
    periodicidad: Literal["mensual", "trimestral", "irregular"] = "mensual"
    tema: str | None = None
    """Tema de todos los conceptos, cuando el catálogo no trae columna de tema."""
    temas: Mapping[str, str] = field(default_factory=dict)
    """Nombre de cada tema, cuando el catálogo solo trae su número."""
    unidad_indicador: Literal["%", "proporción"] = "%"
    tipos_saldo: Mapping[str, str] = field(default_factory=dict)
    """Clave de tipo de saldo → descripción oficial."""
    tipo_saldo_omision: str | None = None
    alias_saldo: Mapping[str, str] = field(default_factory=dict)
    """Texto con que el archivo nombra el tipo de saldo → clave."""
    dimensiones: Mapping[str, str] = field(default_factory=dict)
    """Dimensiones adicionales → descripción."""
    duplicados: Duplicados = "conflicto"
    """Qué hacer con una clave repetida: sumar sus montos, porque es un desglose, o declararla contradictoria."""
    incluyen_total: tuple[str, ...] = ()
    """Conceptos cuyo desglose trae también el total, que no se debe volver a sumar."""
    notas: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Dimension:
    nombre: str
    expresion: str
    """SQL sobre las columnas originales, que llegan como texto."""
    descripcion: str
    etiquetas: tuple[str, str, str] | None = None
    """Catálogo que traduce la clave: (miembro del ZIP, columna de la clave, columna de la etiqueta)."""
    separada: bool = False
    """Sus valores no se pueden sumar entre sí, así que siempre se devuelven por separado."""
    omision: str | None = None
    """Valor que se aplica cuando quien consulta no filtra ni agrupa por esta dimensión."""


@dataclass(frozen=True, slots=True)
class Medida:
    """Medida que se puede sumar. `expresion` es SQL sobre las columnas originales."""

    nombre: str
    expresion: str
    unidad: str
    descripcion: str
    auxiliar: bool = False
    """Solo existe para calcular razones; no se ofrece a quien consulta."""


@dataclass(frozen=True, slots=True)
class Razon:
    """Medida que no se suma: se recalcula para cada grupo como numerador / denominador."""

    nombre: str
    numerador: str
    denominador: str
    unidad: str
    descripcion: str
    factor: int = 1


@dataclass(frozen=True, slots=True)
class ConjuntoTabla:
    """Tabla con varias dimensiones y medidas, que se consulta agrupando."""

    id: str
    titulo: str
    descripcion: str
    sector: str | None
    familia: Familia
    archivos: tuple[Archivo, ...]
    periodo: str
    dimensiones: tuple[Dimension, ...]
    medidas: tuple[Medida, ...]
    descarga_mb: float
    razones: tuple[Razon, ...] = ()
    filtro: str | None = None
    """SQL que descarta los renglones de total que la CNBV mezcla con el detalle."""
    periodicidad: Literal["mensual", "bimestral", "trimestral", "irregular"] = "mensual"
    notas: tuple[str, ...] = ()


Conjunto = ConjuntoSeries | ConjuntoTabla

# ─────────────────────────────── tipos de saldo ───────────────────────────────
# Descripciones publicadas por la CNBV en sus tableros, con la forma «… (Tipo Saldo:130)».

_SALDOS_BANCA = {
    "130": "Institución sin consolidar",
    "131": "Clave 131; la CNBV no publica su descripción",
    "133": "Consolidado con SOFOM, E.R.",
    "136": "Consolidado con SOFOM, E.R. y las otras subsidiarias",
    "137": "Suma de las subsidiarias",
}
_SALDOS = {
    "130": "Institución sin consolidar",
    "135": "Suma de la institución y sus subsidiarias",
    "136": "Consolidado con sus subsidiarias",
    "137": "Suma de las subsidiarias",
}
_SALDOS_GRUPO = {
    "130": "Sociedad controladora sin consolidar",
    "134": "Cada subsidiaria por separado",
    "135": "Suma de la controladora y sus subsidiarias",
    "136": "Grupo consolidado",
    "137": "Suma de las subsidiarias",
}
_SALDOS_CAPITAL = {
    "526": "Capital social",
    "529": "Prima en venta de acciones",
    "531": "Aportaciones para futuros aumentos de capital formalizadas por su órgano de gobierno",
    "533": "Reservas de capital",
    "535": "Resultado de ejercicios anteriores",
    "537": "Resultado por valuación de títulos disponibles para la venta",
    "539": "Efecto acumulado por conversión",
    "548": "Resultado neto",
    "549": "Remedición de beneficios definidos a los empleados",
    "554": "Instrumentos financieros que califican como capital",
    "556": "Valuación de instrumentos financieros derivados de cobertura de flujos de efectivo",
    "557": "Valuación de instrumentos financieros de cobertura de flujos de efectivo",
    "558": "Total participación de la controladora",
    "559": "Participación no controladora",
    "560": "Total capital contable",
    "561": "Resultado por tenencia de activos no monetarios",
    "562": "Resultados acumulados",
    "563": "Valuación de instrumentos financieros para cobrar o vender",
    "564": "Participación en ORI de otras entidades",
    "566": "Valuación de instrumentos financieros negociables",
    "570": "Ingresos y gastos relacionados con activos mantenidos para su disposición",
}
_SALDOS_ADJUDICADOS = {
    "310": "Saldo al inicio del periodo de bienes adjudicados",
    "320": "Saldo al inicio del periodo de estimaciones por bienes adjudicados",
    "342": "Adjudicaciones registradas en la contabilidad del periodo",
    "350": "Bajas de adjudicaciones ejecutadas en el periodo",
    "361": "Aumento en las estimaciones por tenencia de bienes adjudicados en el periodo",
    "362": "Disminuciones en las estimaciones por tenencia de bienes adjudicados en el periodo",
    "390": "Saldo final neto del mes actual",
    "410": "Saldo al final del periodo de bienes adjudicados",
    "420": "Saldo al final del periodo de estimaciones por bienes adjudicados",
}

_NOTA_ACUMULADO = (
    "Las cuentas de resultados vienen acumuladas desde enero de cada año: la cifra de junio es la suma de enero a"
    " junio. Usa `flujo_mensual` para obtener la del mes."
)
_NOTA_ANALISIS = "Los índices vienen en por ciento (2.26 = 2.26 %)."
_NOTA_SERIES = "Los índices vienen en proporción (0.0226 = 2.26 %)."
_NOTA_GRUPOS = (
    "La CNBV publica cada trimestre hasta diciembre de 2021 y cada mes desde enero de 2022. Un `flujo_mensual`"
    " anterior a 2022 abarca tres meses."
)

_NOMBRES = {s.clave: s.nombre for s in SECTORES}
_IDS = {s.clave: s.id for s in SECTORES}


# ─────────────────────────────── análisis ───────────────────────────────


def _analisis(
    clave: str,
    zip_: str,
    datos: str,
    conceptos: str,
    instituciones: str,
    mb: float,
    *,
    saldos: Mapping[str, str] | None = None,
    alias: Mapping[str, str] | None = None,
    duplicados: Duplicados = "conflicto",
    periodicidad: Literal["mensual", "irregular"] = "mensual",
    notas: tuple[str, ...] = (),
) -> ConjuntoSeries:
    return ConjuntoSeries(
        id=f"{_IDS[clave]}.analisis",
        titulo=f"{_NOMBRES[clave]}: estados financieros, capital e indicadores",
        descripcion=(
            "Situación financiera, resultados, capitalización, información operativa e indicadores ya calculados"
            " por la CNBV (IMOR, ICOR, ROA, ROE, tasas implícitas), por institución y para el sistema."
        ),
        sector=clave,
        familia="analisis",
        archivos=(Archivo(zip_, datos),),
        conceptos=(Archivo(zip_, conceptos),),
        instituciones=(Archivo(zip_, instituciones),),
        descarga_mb=mb,
        tipos_saldo=saldos or {},
        tipo_saldo_omision="130" if saldos else None,
        alias_saldo=alias or {},
        duplicados=duplicados,
        periodicidad=periodicidad,
        notas=(_NOTA_ANALISIS, _NOTA_ACUMULADO, *notas),
    )


_DOS_SALDOS = {"130": "Institución sin consolidar", "136": "Consolidado con sus subsidiarias"}
_ALIAS_DOS = {"Sin consolidar": "130", "Consolidado": "136"}

_ANALISIS = (
    _analisis(
        "40",
        "CSV/CDATOS/40/sh_datos_csv_40_i.zip",
        "040_TO.csv",
        "catalogo_conceptos_040.xlsx",
        "catalogo_instituciones_040.csv",
        108,
        saldos={k: _SALDOS_BANCA[k] for k in ("130", "133")},
        alias={"Sin consolidar": "130", "Consolidado con SOFOMER": "133"},
        duplicados="sumar",
    ),
    _analisis(
        "37",
        "CSV/CDATOS/37/sh_datos_csv_37_i.zip",
        "037_TO.csv",
        "catalogo_conceptos_037.csv",
        "catalogo_instituciones_037.csv",
        14,
        saldos=_DOS_SALDOS,
        alias=_ALIAS_DOS,
        duplicados="sumar",
    ),
    _analisis(
        "68",
        "CSV/CDatos/68/sh_datos_csv_68_i.zip",
        "068_TO.csv",
        "catalogo_conceptos_068.xlsx",
        "catalogo_instituciones_068.csv",
        37,
        saldos=_DOS_SALDOS,
        alias=_ALIAS_DOS,
    ),
    _analisis(
        "13",
        "CSV/CDatos/13/sh_datos_csv_13_i.zip",
        "013_TO.csv",
        "catalogo_conceptos_013.csv",
        "catalogo_instituciones_013.csv",
        18,
    ),
    _analisis(
        "16",
        "csv/Cdatos/16/sh_datos_csv_16_i.zip",
        "016_TO.csv",
        "CatalogoCuentas_16.xlsx",
        "CatalogoInstituciones_16.csv",
        4,
        saldos=_DOS_SALDOS,
        alias=_ALIAS_DOS,
    ),
    _analisis(
        "29",
        "CSV/CDATOS/29/sh_datos_csv_29_i.zip",
        "029_TO.csv",
        "catalogo_conceptos_029.csv",
        "catalogo_instituciones_029.csv",
        75,
    ),
    _analisis(
        "27",
        "CSV/CDATOS/27/sh_datos_csv_27_i.zip",
        "027_datos.csv",
        "catalogo_conceptos_027.xlsx",
        "catalogo_instituciones_027.xlsx",
        14,
        saldos={"130": _SALDOS["130"]},
    ),
    _analisis(
        "85",
        "CSV/CDATOS/85/sh_datos_csv_85_i.zip",
        "085_TO.csv",
        "catalogo_conceptos_085.csv",
        "catalogo_instituciones_085.csv",
        75,
        saldos=_DOS_SALDOS,
        alias=_ALIAS_DOS,
    ),
    _analisis(
        "7",
        "csv/Cdatos/7/sh_datos_csv_07_i.zip",
        "07_TO.csv",
        "CatalogoCuentas_07.csv",
        "CatalogoInstituciones_07.csv",
        3,
    ),
    _analisis(
        "31",
        "CSV/CDatos/31/sh_datos_csv_31_i.zip",
        "31_datos.csv",
        "catalogo_conceptos_031.xlsx",
        "catalogo_instituciones_031.csv",
        5,
        saldos=_DOS_SALDOS,
        duplicados="sumar",
    ),
    _analisis(
        "32",
        "CSV/CDatos/32/sh_datos_csv_32_i.zip",
        "32_datos.csv",
        "catalogo_conceptos_032.xlsx",
        "catalogo_instituciones_032.csv",
        3,
        saldos=_DOS_SALDOS,
        alias=_ALIAS_DOS,
    ),
    _analisis(
        "65",
        "CSV/CDatos/65/65.zip",
        "065_datos.csv",
        "Catalogo de cuentas.csv",
        "Catalogo de Instituciones.csv",
        2,
        duplicados="sumar",
        notas=("La CNBV no ha publicado periodos posteriores a diciembre de 2023 en este archivo.",),
    ),
    _analisis(
        "55",
        "CSV/CDatos/55/sh_datos_csv_55_GF_i.zip",
        "055_GF_datos.csv",
        "catalogo_conceptos_055_GF.xlsx",
        "catalogo_instituciones_055_GF.csv",
        57,
        saldos={k: v for k, v in _SALDOS_GRUPO.items() if k != "134"},
        duplicados="sumar",
        periodicidad="irregular",
        notas=(_NOTA_GRUPOS,),
    ),
    ConjuntoSeries(
        id="grupos.subsidiarias",
        titulo="Grupos financieros: estados financieros de cada subsidiaria",
        descripcion="Situación financiera y resultados de cada entidad que integra un grupo financiero.",
        sector="55",
        familia="analisis",
        archivos=(Archivo("CSV/CDatos/55/sh_datos_csv_55_subs.zip", "055_subs_datos.csv"),),
        conceptos=(Archivo("CSV/CDatos/55/sh_datos_csv_55_subs.zip", "catalogo_conceptos_055_subs.xlsx"),),
        instituciones=(
            Archivo("CSV/CDatos/55/sh_datos_csv_55_subs.zip", "catalogo_instituciones_055_subs.csv"),
            Archivo("CSV/CDatos/55/sh_datos_csv_55_subs.zip", "catalogo_instituciones_055_subs_subs.csv"),
        ),
        descarga_mb=22,
        tipos_saldo={"134": _SALDOS_GRUPO["134"]},
        tipo_saldo_omision="134",
        dimensiones={"subsidiaria": "Clave CASFIM de la entidad que forma parte del grupo"},
        periodicidad="irregular",
        notas=(_NOTA_ANALISIS, _NOTA_ACUMULADO, _NOTA_GRUPOS),
    ),
    ConjuntoSeries(
        id="banca_multiple.capitalizacion",
        titulo="Banca múltiple: integración del ICAP",
        descripcion="Capital neto y sus componentes, activos sujetos a riesgo y requerimientos, por institución.",
        sector="40",
        familia="analisis",
        archivos=(Archivo("CSV/CDATOS/40_C/sh_datos_csv_40_C.zip", "40C_datos.csv"),),
        conceptos=(Archivo("CSV/CDATOS/40_C/sh_datos_csv_40_C.zip", "catalogo_conceptos_040C.csv"),),
        instituciones=(Archivo("CSV/CDATOS/40_C/sh_datos_csv_40_C.zip", "catalogo_instituciones_040C.csv"),),
        descarga_mb=7,
        duplicados="sumar",
        incluyen_total=("4030212", "4030213", "4030214", "4030215"),
        notas=(_NOTA_ANALISIS,),
    ),
)

# ─────────────────────────────── series históricas ───────────────────────────────

_TEMAS_SERIES = {
    "1": "Situación financiera",
    "2": "Resultado integral",
    "5": "Indicadores",
    "8": "Insumos de los indicadores",
    "10": "Información operativa",
}


def _series(
    clave: str, carpeta: str, mb: float, desde: str, saldos: Mapping[str, str], *, grupos: bool = False
) -> ConjuntoSeries:
    raiz = f"CSV/series_historicas/{carpeta}"
    instituciones = f"{raiz}/cat_{'grupos' if grupos else 'instituciones'}_{clave}.csv"
    return ConjuntoSeries(
        id=f"{_IDS[clave]}.series",
        titulo=f"{_NOMBRES[clave]}: series históricas homologadas",
        descripcion=(
            f"Balance, resultados e indicadores desde {desde}, con los conceptos homologados al catálogo contable"
            " vigente (IFRS 9) para poder comparar periodos largos."
        ),
        sector=clave,
        familia="series",
        archivos=(Archivo(f"{raiz}/sh_datos_csv_{clave}.zip", f"sh_datos_{clave}.csv"),),
        conceptos=(Archivo(f"{raiz}/cat_conceptos_{clave}.csv"),),
        instituciones=(Archivo(instituciones),),
        descarga_mb=mb,
        temas=_TEMAS_SERIES,
        unidad_indicador="proporción",
        tipos_saldo=saldos,
        tipo_saldo_omision="130",
        periodicidad="irregular" if grupos else "mensual",
        notas=(_NOTA_SERIES, _NOTA_ACUMULADO, *((_NOTA_GRUPOS,) if grupos else ())),
    )


_SERIES = (
    _series("40", "BM", 65, "diciembre de 2000", {k: _SALDOS_BANCA[k] for k in ("130", "133")}),
    _series("37", "BD", 7, "febrero de 2011", _DOS_SALDOS),
    _series("68", "SOFOMER", 22, "marzo de 2012", _DOS_SALDOS),
    _series("13", "CB", 6, "enero de 2016", {"130": _SALDOS["130"]}),
    _series("27", "sofipos", 4, "enero de 2017", {"130": _SALDOS["130"]}),
    _series("55", "GF", 17, "marzo de 2011", {k: v for k, v in _SALDOS_GRUPO.items() if k != "134"}, grupos=True),
)

# ─────────────────────────────── reportes regulatorios ───────────────────────────────

_CARPETAS = {
    "40": ("BM", "BM", "BM", "catalogo_instituciones_BM"),
    "37": ("BD", "BD", "BD", "catalogo_instituciones_BD"),
    "13": ("CB", "CB", "CB", "catalogo_instituciones_CB"),
    "16": ("CC", "CC", "CC", "catalogo_instituciones_CC"),
    "55": ("GF", "GF", "GF", "catalogo_instituciones_GF"),
    "68": ("Sofom", "Sofom", "068", "catalogo_instituciones_Sofomer"),
    "27": ("sofipos", "sofipos", "SF", "cat_instituciones_SF"),
    "7": ("AGD", "AGD", "AGD", "catalogo_instituciones_AGD"),
    "31": ("FF", "FF", "FF", "catalogo_instituciones_FF"),
    "32": ("OSS", "OSS", "OSS", "catalogo_instituciones_OSS"),
}
"""Sector → carpeta de datos, carpeta de catálogos, sufijo de catálogos y archivo de instituciones."""

_REPORTES = {
    "R12A_1219": (
        "Estado de situación financiera con subsidiarias (A-1219)",
        "Situación financiera",
        "Consolidación del estado de situación financiera de la institución con sus subsidiarias.",
    ),
    "R12A_1220": (
        "Estado de resultado integral con subsidiarias (A-1220)",
        "Resultado integral",
        "Consolidación del estado de resultado integral de la institución con sus subsidiarias.",
    ),
    "R13B_1321": (
        "Estado de situación financiera (B-1321)",
        "Situación financiera",
        "Estado de situación financiera de publicación.",
    ),
    "R13B_1322": (
        "Estado de resultado integral (B-1322)",
        "Resultado integral",
        "Estado de resultado integral de publicación.",
    ),
    "R13A_1311": (
        "Estado de cambios en el capital contable (A-1311)",
        "Cambios en el capital contable",
        "Movimientos del periodo en cada componente del capital contable.",
    ),
    "R13A_1316": (
        "Estado de flujos de efectivo (A-1316)",
        "Flujos de efectivo",
        "Flujos de operación, inversión y financiamiento.",
    ),
    "R04A_419": (
        "Movimientos en la estimación preventiva para riesgos crediticios (A-0419)",
        "Movimientos de las reservas",
        "Cargos y abonos del mes a la estimación preventiva para riesgos crediticios.",
    ),
    "R04A_417": (
        "Calificación de la cartera de crédito y estimación preventiva (A-0417)",
        "Calificación de cartera",
        "Cartera base y estimación preventiva por etapa de riesgo y tipo de crédito.",
    ),
    "R06A_611": (
        "Bienes adjudicados (A-0611)",
        "Bienes adjudicados",
        "Saldos, altas, bajas y estimaciones de bienes adjudicados, según el tiempo transcurrido.",
    ),
}
_MONEDA = {
    "moneda": (
        "Clave de moneda del reporte. La CNBV publica 14 = pesos, 2 = dólares de EE. UU., 8 = UDIS y 20 = VSM;"
        " no publica la descripción de las demás"
    )
}


def _reporte(
    clave: str,
    codigo: str,
    archivos: tuple[Archivo, ...],
    mb: float,
    *,
    catalogos: tuple[str, ...] = (),
    saldos: Mapping[str, str] | None = None,
    omision: str | None = None,
    dimensiones: Mapping[str, str] | None = None,
    trimestral: bool = False,
    notas: tuple[str, ...] = (),
) -> ConjuntoSeries:
    titulo, tema, descripcion = _REPORTES[codigo]
    _, carpeta, sufijo, instituciones = _CARPETAS[clave]
    acumulado = (_NOTA_ACUMULADO,) if codigo in {"R12A_1220", "R13B_1322"} else ()
    return ConjuntoSeries(
        id=f"{_IDS[clave]}.{codigo.lower()}",
        titulo=f"{_NOMBRES[clave]}: {titulo[0].lower() + titulo[1:]}",
        descripcion=descripcion + " Cifras que cada institución reporta a la CNBV, desde enero de 2022 (IFRS 9).",
        sector=clave,
        familia="reporte",
        archivos=archivos,
        conceptos=tuple(Archivo(f"catalogos/{carpeta}/{c}.csv") for c in catalogos or (f"catalogo_{codigo}_{sufijo}",)),
        instituciones=(Archivo(f"catalogos/{carpeta}/{instituciones}.csv"),),
        descarga_mb=mb,
        periodicidad="trimestral" if trimestral else "mensual",
        tema=tema,
        tipos_saldo=saldos or {},
        tipo_saldo_omision=omision,
        dimensiones=dimensiones or {},
        notas=acumulado + notas,
    )


def _zip(clave: str, nombre: str, **constantes: str) -> Archivo:
    archivo = f"{int(clave):03d}_{nombre}"
    return Archivo(f"CSV/{_CARPETAS[clave][0]}/{archivo}.zip", None, constantes)


def _r12a(clave: str, saldos: Mapping[str, str], mb_1219: float, mb_1220: float) -> tuple[ConjuntoSeries, ...]:
    return tuple(
        _reporte(
            clave,
            codigo,
            tuple(_zip(clave, f"{codigo}_{s}", tipo_saldo=s) for s in saldos),
            mb,
            saldos=saldos,
            omision="130",
        )
        for codigo, mb in (("R12A_1219", mb_1219), ("R12A_1220", mb_1220))
    )


def _r13(clave: str) -> tuple[ConjuntoSeries, ...]:
    return (
        _reporte(clave, "R13B_1321", (_zip(clave, "R13B_1321"),), 3),
        _reporte(clave, "R13B_1322", (_zip(clave, "R13B_1322"),), 2),
        _reporte(
            clave,
            "R13A_1311",
            (_zip(clave, "R13A_1311"),),
            1,
            saldos=_SALDOS_CAPITAL,
            omision="560",
            trimestral=True,
            catalogos=("Catalogo_R13A_1311_068",) if clave == "68" else (),
            notas=(
                "El tipo de saldo es la columna del estado: qué componente del capital se movió.",
                "Los movimientos vienen acumulados desde enero: los del cuarto trimestre son los de todo el año.",
            ),
        ),
        _reporte(
            clave,
            "R13A_1316",
            (_zip(clave, "R13A_1316"),),
            1,
            saldos={"1": "Importe del periodo"},
            omision="1",
            trimestral=True,
        ),
    )


_R12_BANCA = {k: _SALDOS_BANCA[k] for k in ("130", "131", "133", "136", "137")}
_R12_SOCIEDAD = {k: _SALDOS[k] for k in ("130", "136", "137")}
_R12_DOS = {k: _SALDOS[k] for k in ("130", "136")}
_SALDOS_RESERVAS = {"1": "Importe del movimiento"}

_REGULATORIOS = (
    *_r12a("40", _R12_BANCA, 115, 102),
    *_r12a("37", _R12_BANCA, 16, 13),
    *_r12a("68", _SALDOS, 64, 54),
    *_r12a("55", {k: v for k, v in _SALDOS_GRUPO.items() if k != "134"}, 53, 43),
    *_r12a("13", _SALDOS, 27, 10),
    *_r12a("16", _SALDOS, 4, 2),
    *_r12a("27", _R12_SOCIEDAD, 3, 2),
    *_r12a("7", _R12_SOCIEDAD, 6, 3),
    *(
        _reporte(
            "31",
            codigo,
            tuple(_zip("31", f"{codigo}1_{s}", tipo_saldo=s) for s in _R12_DOS),
            3,
            catalogos=(f"catalogo_{codigo}1_FF",),
            saldos=_R12_DOS,
            omision="130",
        )
        for codigo in ("R12A_1219", "R12A_1220")
    ),
    *(
        _reporte(
            "32",
            codigo,
            tuple(_zip("32", f"{codigo}_{s}", tipo_saldo=s) for s in _R12_DOS),
            1,
            catalogos=tuple(f"catalogo_{codigo}{n}_OSS" for n in (2, 3, 4)),
            saldos=_R12_DOS,
            omision="130",
        )
        for codigo in ("R12A_1219", "R12A_1220")
    ),
    *_r13("40"),
    *_r13("37"),
    *_r13("68"),
    *_r13("13"),
    _reporte(
        "40",
        "R04A_417",
        (_zip("40", "R04A_417_9"), _zip("40", "R04A_417_10")),
        78,
        dimensiones=_MONEDA,
        saldos={"9": "Cartera base de la calificación", "10": "Estimación preventiva para riesgos crediticios"},
        omision="10",
    ),
    *(
        _reporte(c, "R04A_419", (_zip(c, "R04A_419"),), mb, dimensiones=_MONEDA, saldos=_SALDOS_RESERVAS, omision="1")
        for c, mb in (("40", 19), ("37", 2), ("68", 8))
    ),
    _reporte("27", "R04A_419", (_zip("27", "R04A_419"),), 1, dimensiones=_MONEDA, catalogos=("catalogo_419_SF",)),
    *(
        _reporte(
            c,
            "R06A_611",
            (_zip(c, "R06A_611"),),
            mb,
            saldos=_SALDOS_ADJUDICADOS,
            omision="390",
            dimensiones={"tipo_valor": "Clave de tipo de valor del reporte; la CNBV no publica su descripción"},
            notas=(
                "El tipo de saldo dice si la cifra es el saldo al inicio o al final del mes, o lo que se movió en él.",
            ),
        )
        for c, mb in (("40", 8), ("37", 1))
    ),
    ConjuntoSeries(
        id="itf.r10",
        titulo="Instituciones de tecnología financiera: estados financieros (R10)",
        descripcion="Situación financiera y resultados que reportan las IFPE y las IFC.",
        sector="65",
        familia="reporte",
        archivos=(Archivo("CSV/ITF/065_R10.zip", "065_R10.csv"),),
        conceptos=(Archivo("catalogos/ITF/cat_conceptos_R10.csv"),),
        instituciones=(Archivo("catalogos/ITF/catalogo_instituciones_ITF.csv"),),
        descarga_mb=3,
        temas={
            "10111": "Situación financiera (IFC)",
            "10112": "Situación financiera (IFPE)",
            "10121": "Resultados (IFC)",
            "10122": "Resultados (IFPE)",
        },
        dimensiones={
            "subreporte": "10111 situación financiera IFC, 10112 situación financiera IFPE, 10121 resultados IFC y"
            " 10122 resultados IFPE"
        },
        duplicados="sumar",
        notas=(_NOTA_ACUMULADO,),
    ),
)

SERIES: tuple[ConjuntoSeries, ...] = (*_ANALISIS, *_SERIES, *_REGULATORIOS)
