"""Tablas de crédito, reclamaciones y género.

La CNBV mezcla en estos archivos el detalle con sus totales: la tabla comercial por municipio trae ocho niveles
anidados, y sumarla completa daría ocho veces la cartera. Aquí se guarda solo el detalle, que suma exactamente
los totales publicados (se comprobó en cada archivo), y las tasas se recalculan ponderando por saldo.
"""

from __future__ import annotations

from cnbv.datos.catalogo import Archivo, ConjuntoTabla, Dimension, Medida, Razon

_PESOS = "pesos"
_NOTA_NO_ADITIVO = (
    "`acreditados` suma los que reporta cada renglón: quien tiene créditos en varias instituciones o carteras"
    " cuenta más de una vez."
)
_NOTA_DETALLE = (
    "Los renglones de total de la fuente se excluyen; al agrupar se obtienen los mismos totales. Las tasas y los"
    " plazos se recalculan ponderados por saldo."
)
_NOTA_MORA = "`imor` es la cartera en etapa 3 entre la cartera total; antes de 2022, la cartera vencida."

_INFORMACION = Dimension(
    "informacion",
    "informacion",
    "«cartera_total» son los saldos vigentes al periodo; «creditos_nuevos», lo otorgado en el periodo",
    separada=True,
    omision="cartera_total",
)


def _sector(columna: str) -> Dimension:
    return Dimension("sector", f'sector_id("{columna}")', "Sector de la institución (los mismos ids del catálogo)")


def _institucion(columna: str) -> Dimension:
    return Dimension("institucion", f'limpio("{columna}")', "Nombre corto de la institución")


def _clave(columna: str) -> Dimension:
    return Dimension("clave_institucion", f'casfim("{columna}")', "Clave CASFIM de la institución")


def _texto(nombre: str, columna: str, descripcion: str) -> Dimension:
    return Dimension(nombre, f'limpio("{columna}")', descripcion)


def _etiqueta(nombre: str, columna: str, descripcion: str, catalogo: str, clave: str, etiqueta: str) -> Dimension:
    return Dimension(nombre, f'"{columna}"', descripcion, (catalogo, clave, etiqueta))


def _num(nombre: str, columna: str, unidad: str, descripcion: str) -> Medida:
    return Medida(nombre, f'num("{columna}")', unidad, descripcion)


def _aux(nombre: str, expresion: str) -> Medida:
    return Medida(nombre, expresion, "", "", auxiliar=True)


def _dos(zip_: str, nuevos: str, total: str) -> tuple[Archivo, ...]:
    return (
        Archivo(zip_, total, {"informacion": "cartera_total"}),
        Archivo(zip_, nuevos, {"informacion": "creditos_nuevos"}),
    )


# ─────────────────────────────── crédito comercial ───────────────────────────────

_ETAPAS = (
    _num("saldo_etapa1", "saldo_etapa1", _PESOS, "Saldo en etapa 1 (desde 2022)"),
    _num("saldo_etapa2", "saldo_etapa2", _PESOS, "Saldo en etapa 2 (desde 2022)"),
    _num("saldo_etapa3", "saldo_etapa3", _PESOS, "Saldo en etapa 3; antes de 2022, cartera vencida"),
    _num("saldo_valor_razonable", "saldo_valuada_valor_razonable", _PESOS, "Saldo valuado a valor razonable"),
)
_COMERCIAL_RESUMEN = (
    _num("saldo", "cartera_total", _PESOS, "Saldo de la cartera"),
    _num("creditos", "numero_creditos", "créditos", "Número de créditos"),
    _num("acreditados", "numero_acreditados", "acreditados", "Número de acreditados"),
    _num("monto_dispuesto", "monto_dispuesto_reportado", _PESOS, "Monto dispuesto en el periodo"),
    *_ETAPAS,
    _aux("tasa_saldo", 'num("tasa_ponderada") * num("cartera_total")'),
    _aux("base_tasa", 'CASE WHEN num("tasa_ponderada") IS NOT NULL THEN num("cartera_total") END'),
)
_COMERCIAL_DETALLE = (
    _num("saldo", "saldo", _PESOS, "Saldo de la cartera"),
    _num("creditos", "numero_creditos", "créditos", "Número de créditos"),
    _num("monto_dispuesto", "monto_dispuesto", _PESOS, "Monto dispuesto en el periodo"),
    *_ETAPAS,
    _aux("tasa_saldo", 'num("tasa_por_saldo")'),
    _aux("base_tasa", 'CASE WHEN num("tasa_por_saldo") IS NOT NULL THEN num("saldo") END'),
    _aux("plazo_saldo", 'num("plazo_por_saldo")'),
    _aux("base_plazo", 'num("saldo_para_plazo_ponderado")'),
)
_IMOR = Razon("imor", "saldo_etapa3", "saldo", "%", "Índice de morosidad", factor=100)
_TASA = Razon("tasa", "tasa_saldo", "base_tasa", "% anual", "Tasa de interés promedio ponderada por saldo")
_PLAZO = Razon("plazo", "plazo_saldo", "base_plazo", "meses", "Plazo promedio ponderado por saldo")

_DETALLE = "CSV/Comercial/Base_Historica_Comercial.zip"
_SCIAN = "CSV/Comercial/Historico_Base_Subrama_Comercial.zip"


def _comercial(carpeta: str) -> tuple[Dimension, ...]:
    return (
        Dimension("sector", 'sector_id("clave_sector")', "Sector de la institución"),
        _clave("clave_institucion"),
        _etiqueta(
            "institucion",
            "clave_institucion",
            "Nombre corto de la institución",
            f"{carpeta}/cat_institucion.csv",
            "clave_institucion",
            "institucion",
        ),
        _etiqueta(
            "tipo_cartera",
            "clave_tipo_cartera",
            "Empresas, entidades financieras o gobierno",
            f"{carpeta}/cat_tipo_cartera.csv",
            "clave_tipo_cartera",
            "cartera",
        ),
        _etiqueta(
            "tamano_empresa",
            "clave_tamano_empresa",
            "Tamaño de la empresa. Vacío si el acreditado no es empresa: gobiernos y entidades financieras",
            f"{carpeta}/cat_tam_empresa.csv",
            "clave_tamano_empresa",
            "tamano_empresa",
        ),
        Dimension(
            "destino",
            '"clave_sector" || "clave_destino"',
            "Destino del crédito",
            (f"{carpeta}/cat_destino_credito.csv", "clave_destino", "destino_credito"),
        ),
        _etiqueta(
            "moneda", "clave_moneda", "Moneda del crédito", f"{carpeta}/cat_moneda.csv", "clave_moneda", "moneda"
        ),
        _etiqueta(
            "fondeo",
            "clave_apoyo",
            "Con o sin fondeo de la banca de desarrollo",
            f"{carpeta}/cat_apoyo.csv",
            "clave_apoyo",
            "apoyo",
        ),
    )


def _actividad(nombre: str, columna: str, descripcion: str) -> Dimension:
    return _etiqueta(
        nombre,
        "clave_sector_economico",
        descripcion,
        "cat_comercial_SCIAN/cat_sector_economico_SCIAN.csv",
        "clave_sector_economico",
        columna,
    )


COMERCIAL = (
    ConjuntoTabla(
        id="comercial.tipo_cartera",
        titulo="Crédito comercial por institución y tipo de cartera",
        descripcion="Empresas, entidades financieras y gobierno: saldo, etapas, tasa y morosidad, desde junio de 2016.",
        sector=None,
        familia="credito",
        archivos=_dos(
            "CSV/Comercial/Historico_TipoCartera.zip",
            "Marginal_Historico_TipoCartera.csv",
            "Total_Historico_TipoCartera.csv",
        ),
        periodo="periodo",
        dimensiones=(
            _INFORMACION,
            _sector("sector"),
            _clave("clave_institucion"),
            _institucion("institucion"),
            _texto("tipo_cartera", "tipo_cartera", "Empresas, entidades financieras, gobierno, estados y municipios"),
        ),
        medidas=_COMERCIAL_RESUMEN,
        razones=(_IMOR, _TASA),
        filtro="""length("clave_institucion") > 3 AND "tipo_cartera" NOT ILIKE '%total%'""",
        descarga_mb=2,
        notas=(_NOTA_DETALLE, _NOTA_NO_ADITIVO, _NOTA_MORA),
    ),
    ConjuntoTabla(
        id="comercial.tamano_empresa",
        titulo="Crédito a empresas por institución y tamaño",
        descripcion="Saldo, etapas, tasa y morosidad por tamaño de empresa, desde junio de 2016.",
        sector=None,
        familia="credito",
        archivos=_dos(
            "CSV/Comercial/Historico_TamañoEmpresa.zip",
            "Marginal_Historico_TamañoEmpresa.csv",
            "Total_Historico_TamañoEmpresa.csv",
        ),
        periodo="periodo",
        dimensiones=(
            _INFORMACION,
            _sector("sector"),
            _clave("clave_institucion"),
            _institucion("institucion"),
            _texto(
                "tamano_empresa",
                "tamano_empresa",
                "Micro, Pequeña, Mediana, Grande o Fideicomiso. Solo se publica para empresas",
            ),
        ),
        medidas=_COMERCIAL_RESUMEN,
        razones=(_IMOR, _TASA),
        filtro="""length("clave_institucion") > 3 AND "tamano_empresa" <> 'MiPyMEs'""",
        descarga_mb=3,
        notas=(_NOTA_DETALLE, _NOTA_NO_ADITIVO, _NOTA_MORA),
    ),
    ConjuntoTabla(
        id="comercial.municipio",
        titulo="Crédito comercial por municipio",
        descripcion="Saldo, etapas, tasa y morosidad por estado, municipio e institución, desde junio de 2016.",
        sector=None,
        familia="credito",
        archivos=(Archivo("CSV/Comercial/Historico_EstadoMunicipio.zip", "Total_Historico_Estado_Municipio.csv"),),
        periodo="periodo",
        dimensiones=(
            _sector("sector"),
            _clave("clave_institucion"),
            _institucion("institucion"),
            _texto("tipo_cartera", "tipo_cartera", "Tipo de acreditado"),
            _texto("estado", "estado", "Entidad federativa donde se destinó el crédito"),
            _texto("municipio", "municipio", "Municipio donde se destinó el crédito"),
        ),
        medidas=(
            *_COMERCIAL_RESUMEN[:-2],
            _aux("tasa_saldo", 'num("tasa_por_saldo")'),
            _aux("base_tasa", 'CASE WHEN num("tasa_por_saldo") IS NOT NULL THEN num("cartera_total") END'),
        ),
        razones=(_IMOR, _TASA),
        filtro="""length("clave_institucion") > 3 AND "tipo_cartera" NOT ILIKE '%total%' AND "EdoMun" <> '-1'""",
        descarga_mb=187,
        notas=(
            _NOTA_DETALLE,
            _NOTA_NO_ADITIVO,
            _NOTA_MORA,
            "Suma menos que los demás archivos de cartera comercial (4.6 % menos en octubre de 2026) y la CNBV no"
            " explica la diferencia. Para totales usa comercial.tipo_cartera.",
        ),
    ),
    ConjuntoTabla(
        id="comercial.detalle",
        titulo="Crédito comercial a detalle",
        descripcion=(
            "Cartera comercial por institución, estado, sector económico, tamaño, destino, moneda y fondeo, desde"
            " junio de 2016."
        ),
        sector=None,
        familia="credito",
        archivos=_dos(_DETALLE, "Marginal_Base_Historica_Comercial.csv", "Total_Base_Historica_Comercial.csv"),
        periodo="periodo",
        dimensiones=(
            _INFORMACION,
            *_comercial("cat_comercial"),
            _etiqueta(
                "sector_economico",
                "clave_sector_economico",
                "Sector económico del acreditado (SCIAN)",
                "cat_comercial/cat_sector_economico.csv",
                "clave_sector_economico",
                "sector_economico",
            ),
            Dimension(
                "estado",
                """CASE WHEN "clave_pais" = '484' THEN '484-' || "clave_estado" ELSE '888-888' END""",
                "Entidad federativa donde se destinó el crédito, o EXTRANJERO",
                ("cat_comercial/cat_pais_estado.csv", "clave_pais-clave_estado", "estado"),
            ),
        ),
        medidas=_COMERCIAL_DETALLE,
        razones=(_IMOR, _TASA, _PLAZO),
        descarga_mb=245,
        notas=(_NOTA_DETALLE, _NOTA_MORA),
    ),
    ConjuntoTabla(
        id="comercial.actividad",
        titulo="Crédito comercial por actividad económica (SCIAN)",
        descripcion="Cartera comercial hasta el nivel de subrama SCIAN, de los últimos 25 meses.",
        sector=None,
        familia="credito",
        archivos=_dos(
            _SCIAN, "Marginal_Base_Subrama_Comercial_25_meses.csv", "Total_Base_Subrama_Comercial_25_meses.csv"
        ),
        periodo="periodo",
        dimensiones=(
            _INFORMACION,
            *_comercial("cat_comercial_SCIAN"),
            _actividad("sector_scian", "sector_SCIAN", "Sector de actividad"),
            _actividad("subsector_scian", "subsector_SCIAN", "Subsector de actividad"),
            _actividad("rama_scian", "rama_SCIAN", "Rama de actividad"),
            _actividad("subrama_scian", "subrama_SCIAN", "Subrama de actividad"),
        ),
        medidas=_COMERCIAL_DETALLE,
        razones=(_IMOR, _TASA, _PLAZO),
        filtro="""length("clave_institucion") > 3""",
        descarga_mb=60,
        notas=(_NOTA_DETALLE, _NOTA_MORA),
    ),
)

# ─────────────────────────────── crédito al consumo ───────────────────────────────

_CONSUMO = (
    _num("saldo", "saldo", _PESOS, "Saldo de la cartera"),
    _num("creditos", "numero_creditos", "créditos", "Número de créditos"),
    _num("reservas", "reservas", _PESOS, "Estimación preventiva para riesgos crediticios"),
    _aux("tasa_saldo", 'num("tasa_x_saldo")'),
    _aux("base_tasa", 'CASE WHEN num("tasa_x_saldo") IS NOT NULL THEN num("saldo") END'),
)
_COBERTURA = Razon("reservas_saldo", "reservas", "saldo", "%", "Reservas entre saldo", factor=100)
_PRODUCTO = "TdC (tarjeta), Nómina, Personal, Auto, Abcd (bienes duraderos), Microcréditos u Otros"

CONSUMO = (
    ConjuntoTabla(
        id="consumo.historico",
        titulo="Crédito al consumo por institución y producto",
        descripcion="Tarjeta de crédito, nómina, personales, automotriz y otros: saldo, créditos, tasa, morosidad y"
        " reservas, desde febrero de 2019.",
        sector=None,
        familia="credito",
        archivos=_dos(
            "CSV/Consumo_Banxico/Consumo_Historico.zip",
            "Historico_Consumo_Marginal.csv",
            "Historico_Consumo_Portafolio_Total.csv",
        ),
        periodo="Periodo",
        dimensiones=(
            _INFORMACION,
            _sector("Sector"),
            _clave("Clave_Institucion"),
            _institucion("Institucion"),
            _texto("producto", "Tipo_Cartera", "Tarjeta de crédito, Nómina, Personales, Automotriz, etc."),
        ),
        medidas=(
            _num("saldo", "Saldo", _PESOS, "Saldo de la cartera"),
            _num("creditos", "Creditos", "créditos", "Número de créditos"),
            _num("acreditados", "Acreditados", "acreditados", "Número de acreditados"),
            _num("reservas", "Reservas", _PESOS, "Estimación preventiva para riesgos crediticios"),
            _aux("tasa_saldo", 'num("tasa_x_saldo")'),
            _aux("base_tasa", 'CASE WHEN num("tasa_x_saldo") IS NOT NULL THEN num("Saldo") END'),
            _aux("mora_saldo", 'num("IMOR") * num("Saldo")'),
            _aux("base_mora", 'CASE WHEN num("IMOR") IS NOT NULL THEN num("Saldo") END'),
        ),
        razones=(
            Razon("imor", "mora_saldo", "base_mora", "%", "Índice de morosidad, ponderado por saldo"),
            _TASA,
            _COBERTURA,
        ),
        filtro="""length("Clave_Institucion") > 3 AND "Tipo_Cartera" NOT ILIKE '%total%'""",
        periodicidad="bimestral",
        descarga_mb=1,
        notas=(_NOTA_DETALLE, _NOTA_NO_ADITIVO),
    ),
    ConjuntoTabla(
        id="consumo.detalle",
        titulo="Crédito al consumo a detalle",
        descripcion="Tarjeta de crédito, nómina, personales y automotriz por estado, género, ingreso, sector laboral y"
        " etapa, de los últimos dos años.",
        sector=None,
        familia="credito",
        archivos=_dos(
            "CSV/Consumo_Banxico/base_historica_consumo.zip",
            "Base_Consumo_Marginal.csv",
            "Base_Consumo_Portafolio_Total.csv",
        ),
        periodo="periodo",
        dimensiones=(
            _INFORMACION,
            _sector("sector"),
            _clave("clave_institucion"),
            _institucion("institucion"),
            _texto("producto", "tipo_cartera", _PRODUCTO),
            _texto("etapa", "etapa", "Etapa de riesgo de crédito (IFRS 9)"),
            _texto("estado", "estado", "Entidad federativa"),
            Dimension("genero", 'genero("genero")', "Mujer, Hombre o Sin clasificar"),
            _texto("sector_laboral", "sector_laboral", "Público, Privado o No asalariado"),
            _texto("ingreso", "intervalo_ingreso_cliente(MXN)", "Intervalo de ingreso mensual, en pesos"),
        ),
        medidas=(*_CONSUMO, _aux("mora", """CASE WHEN "etapa" = 'Etapa 3' THEN num("saldo") ELSE 0 END""")),
        razones=(
            Razon("imor", "mora", "saldo", "%", "Saldo en etapa 3 entre saldo total", factor=100),
            _TASA,
            _COBERTURA,
        ),
        periodicidad="bimestral",
        descarga_mb=40,
        notas=(_NOTA_DETALLE,),
    ),
    ConjuntoTabla(
        id="consumo.municipio",
        titulo="Crédito al consumo por municipio",
        descripcion="Cartera de consumo por municipio, institución y producto, de los últimos dos años.",
        sector=None,
        familia="credito",
        archivos=(Archivo("CSV/Consumo_Banxico/historico_estado_municipio.zip", "Base_Consumo_Estado_Municipio.csv"),),
        periodo="periodo",
        dimensiones=(
            _sector("sector"),
            _clave("clave_institucion"),
            _institucion("institucion"),
            _texto("producto", "tipo_cartera", _PRODUCTO),
            _texto("estado", "estado", "Entidad federativa"),
            _texto("municipio", "municipio", "Municipio"),
        ),
        medidas=(
            _num("saldo", "saldo_total", _PESOS, "Saldo de la cartera"),
            _num("creditos", "numero_creditos", "créditos", "Número de créditos"),
            _num("reservas", "reservas", _PESOS, "Estimación preventiva para riesgos crediticios"),
            *_ETAPAS,
            _aux("tasa_saldo", 'num("tasa_x_saldototal")'),
            _aux("base_tasa", 'CASE WHEN num("tasa_x_saldototal") IS NOT NULL THEN num("saldo_total") END'),
        ),
        razones=(_IMOR, _TASA, _COBERTURA),
        periodicidad="bimestral",
        descarga_mb=29,
        notas=(
            _NOTA_DETALLE,
            "Suma menos que los demás archivos de cartera de consumo (10 % menos en agosto de 2026) y la CNBV no"
            " explica la diferencia. Para totales usa consumo.historico.",
        ),
    ),
)

# ─────────────────────────────── crédito a la vivienda ───────────────────────────────

_CV = "Catalogos/catalogo_"


def _vivienda(saldo: str, tasa: str, plazo: str | None) -> tuple[Medida, ...]:
    return (
        _num("saldo", saldo, _PESOS, "Saldo insoluto al final del periodo"),
        _num("creditos", "numero_de_creditos", "créditos", "Número de créditos"),
        _num("monto_originacion", "monto_originacion_credito", _PESOS, "Monto con que se otorgaron los créditos"),
        _num("valor_vivienda", "valor_vivienda_originacion", _PESOS, "Valor de la vivienda al otorgar el crédito"),
        _num("monto_exigible", "monto_exigible", _PESOS, "Monto exigible al acreditado en el periodo"),
        _aux("tasa_saldo", f'num("{tasa}")'),
        _aux("base_tasa", f'CASE WHEN num("{tasa}") IS NOT NULL THEN num("{saldo}") END'),
        *(
            (
                _aux("plazo_saldo", f'num("{plazo}")'),
                _aux("base_plazo", f'CASE WHEN num("{plazo}") IS NOT NULL THEN num("{saldo}") END'),
            )
            if plazo
            else ()
        ),
    )


_LTV = Razon(
    "credito_valor",
    "monto_originacion",
    "valor_vivienda",
    "%",
    "Monto del crédito entre valor de la vivienda",
    factor=100,
)
_MORA_VIVIENDA = Razon("imor", "mora", "saldo", "%", "Saldo en etapa 3 (o vencido) entre saldo total", factor=100)
_TASA_VIVIENDA = "tasa_interes_por_saldo_insoluto_final_periodo"

VIVIENDA = (
    ConjuntoTabla(
        id="vivienda.historico",
        titulo="Crédito a la vivienda por institución",
        descripcion="Cartera hipotecaria: saldo, número de créditos, tasa, plazo y morosidad, desde junio de 2017.",
        sector=None,
        familia="credito",
        archivos=_dos("CSV/Vivienda/Historico.zip", "Historico_Marginal.csv", "Historico_Portafolio_Total.csv"),
        periodo="periodo",
        dimensiones=(_INFORMACION, _sector("sector"), _clave("clave_institucion"), _institucion("institucion")),
        medidas=(
            *_vivienda("saldo_insoluto_final_periodo", _TASA_VIVIENDA, "plazo_x_saldo_insoluto_final_periodo"),
            _aux("mora", 'num("saldo_insoluto_final_periodo_etapa3")'),
        ),
        razones=(_MORA_VIVIENDA, _TASA, _PLAZO, _LTV),
        filtro="""length("clave_institucion") > 3""",
        descarga_mb=0.5,
        notas=(_NOTA_DETALLE,),
    ),
    ConjuntoTabla(
        id="vivienda.nuevos",
        titulo="Hipotecas nuevas por perfil del acreditado",
        descripcion="Hipotecas otorgadas cada mes por estado, ingreso, edad, género y destino, desde enero de 2022.",
        sector=None,
        familia="credito",
        archivos=(Archivo("CSV/Vivienda/Hipotecarios_Marginales.zip", "Hipotecarios_Marginales.csv"),),
        periodo="periodo",
        dimensiones=(
            _sector("sector"),
            _institucion("institucion"),
            _texto("estado", "estado", "Entidad federativa de la vivienda"),
            _texto("genero", "género", "Mujer u Hombre"),
            _texto("ingreso", "intervalo_ingreso_acreditado_MXN", "Intervalo de ingreso mensual, en pesos"),
            _texto("edad", "intervalo_edades", "Intervalo de edad"),
            _texto("tipo_acreditado", "tipo_acreditado", "Asalariado público, privado o no asalariado"),
            _texto("destino", "destino_credito", "Destino del crédito"),
            _texto("segmento", "segmento_vivienda", "Interés social, media o residencial, etc."),
            _texto("producto", "producto_hipotecario", "Producto con que la institución ofrece el crédito"),
        ),
        medidas=(
            _num("saldo", "saldo_insoluto_al_final_periodo", _PESOS, "Saldo insoluto al final del periodo"),
            _num("creditos", "número_de_creditos", "créditos", "Número de créditos"),
            _num("monto_originacion", "monto_originacion_credito", _PESOS, "Monto otorgado"),
            _num("valor_vivienda", "valor_vivienda_originacion", _PESOS, "Valor de la vivienda"),
            _aux("tasa_saldo", 'num("tasa_de_interes_x_saldo_insoluto_al_final_periodo")'),
            _aux(
                "base_tasa",
                'CASE WHEN num("tasa_de_interes_x_saldo_insoluto_al_final_periodo") IS NOT NULL'
                ' THEN num("saldo_insoluto_al_final_periodo") END',
            ),
        ),
        razones=(_TASA, _LTV),
        descarga_mb=16,
        notas=(_NOTA_DETALLE, "Doce renglones de febrero de 2024 no traen sector ni institución en la fuente."),
    ),
    ConjuntoTabla(
        id="vivienda.municipio",
        titulo="Crédito a la vivienda por municipio",
        descripcion="Cartera hipotecaria por municipio e institución, desde enero de 2022.",
        sector=None,
        familia="credito",
        archivos=_dos(
            "CSV/Vivienda/Base_Vivienda_Estado_Municipio.zip",
            "Base_Estado_Municipio_Marginal.csv",
            "Base_Estado_Municipio_Portafolio_Total.csv",
        ),
        periodo="periodo",
        dimensiones=(
            _INFORMACION,
            _sector("clave_sector"),
            _clave("clave_institucion"),
            _etiqueta(
                "institucion",
                "clave_institucion",
                "Nombre corto de la institución",
                "catalogo_institucion.csv",
                "cve_institucion",
                "institucion",
            ),
            _etiqueta(
                "estado",
                "clave_edo_mun",
                "Entidad federativa",
                "catalogo_estado_municipio.csv",
                "clave_edo_mun",
                "desc_estado",
            ),
            _etiqueta(
                "municipio",
                "clave_edo_mun",
                "Municipio",
                "catalogo_estado_municipio.csv",
                "clave_edo_mun",
                "desc_municipio",
            ),
        ),
        medidas=(
            *_vivienda("saldo_insoluto_final_periodo", _TASA_VIVIENDA, "saldo_insoluto_x_plazo"),
            _aux("mora", """num(coalesce(COLUMNS('^saldo_insoluto(_final_periodo)?_etapa3$')))"""),
        ),
        razones=(_MORA_VIVIENDA, _TASA, _PLAZO, _LTV),
        descarga_mb=38,
        notas=(_NOTA_DETALLE,),
    ),
    ConjuntoTabla(
        id="vivienda.detalle",
        titulo="Crédito a la vivienda a detalle",
        descripcion=(
            "Cartera hipotecaria por estado, destino, ingreso, edad, género, segmento, moneda y etapa, desde enero"
            " de 2022. Es el archivo más grande: 14.5 millones de renglones."
        ),
        sector=None,
        familia="credito",
        archivos=_dos(
            "CSV/Vivienda/Base_Vivienda_IFRS9.zip", "Base_Marginal_IFRS9.csv", "Base_Portafolio_Total_IFRS9.csv"
        ),
        periodo="periodo",
        dimensiones=(
            _INFORMACION,
            _sector("clave_sector"),
            _clave("clave_institucion"),
            _etiqueta(
                "institucion",
                "clave_institucion",
                "Nombre corto de la institución",
                f"{_CV}sector_institucion.csv",
                "clave_institucion",
                "institucion",
            ),
            _etiqueta(
                "estado",
                "clave_estado",
                "Entidad federativa de la vivienda",
                f"{_CV}entidad_federativa.csv",
                "clave_estado",
                "estado",
            ),
            _etiqueta(
                "etapa",
                "clave_etapa",
                "Etapa de riesgo de crédito (IFRS 9)",
                f"{_CV}etapas.csv",
                "clave_etapa",
                "etapa",
            ),
            _etiqueta(
                "genero", "clave_genero", "Mujer, Hombre o No aplica", f"{_CV}genero.csv", "clave_genero", "genero"
            ),
            _etiqueta(
                "ingreso",
                "clave_intervalo_ingreso_acred",
                "Intervalo de ingreso mensual, en pesos",
                f"{_CV}ingreso_acreditado.csv",
                "clave_intervalo_ingreso_acreditado",
                "intervalo_ingreso_acreditado",
            ),
            _etiqueta(
                "edad",
                "clave_intervalo_edades",
                "Intervalo de edad",
                f"{_CV}intervalo_edades.csv",
                "clave_intervalo_edades",
                "intervalo_edades",
            ),
            _etiqueta(
                "tipo_acreditado",
                "clave_tipo_acreditado",
                "Asalariado público, privado o no asalariado",
                f"{_CV}tipo_acreditado.csv",
                "clave_tipo_acreditado",
                "tipo_acreditado",
            ),
            _etiqueta(
                "destino",
                "clave_destino_credito",
                "Destino del crédito",
                f"{_CV}destino_credito.csv",
                "clave_destino_credito",
                "destino_credito",
            ),
            _etiqueta(
                "segmento",
                "clave_segmento_vivienda",
                "Segmento de vivienda",
                f"{_CV}segmento_vivienda.csv",
                "clave_segmento_vivienda",
                "segmento_vivienda",
            ),
            _etiqueta(
                "sector_laboral",
                "clave_sector_laboral",
                "Sector laboral",
                f"{_CV}sector_laboral.csv",
                "clave_sector_laboral",
                "sector_laboral",
            ),
            _etiqueta("moneda", "clave_moneda", "Moneda del crédito", f"{_CV}moneda.csv", "clave_moneda", "moneda"),
        ),
        medidas=(
            *_vivienda("saldo_insoluto_final_periodo", _TASA_VIVIENDA, "saldo_insoluto_x_plazo"),
            _aux("mora", """CASE WHEN "clave_etapa" = '5' THEN num("saldo_insoluto_final_periodo") ELSE 0 END"""),
        ),
        razones=(_MORA_VIVIENDA, _TASA, _PLAZO, _LTV),
        descarga_mb=590,
        notas=(_NOTA_DETALLE,),
    ),
)

# ─────────────────────────────── reclamaciones ───────────────────────────────

RECLAMACIONES = (
    ConjuntoTabla(
        id="reclamaciones.banca",
        titulo="Reclamaciones de clientes de la banca (R27)",
        descripcion="Reclamaciones por institución, producto, canal, motivo y resolución, desde julio de 2025.",
        sector=None,
        familia="reclamaciones",
        archivos=(Archivo("CSV/CDATOS/R27/sh_datos_csv_R27_n.zip", "R27_datos.csv"),),
        periodo="Periodo",
        dimensiones=(
            _sector("Sector"),
            _institucion("Institucion"),
            _texto("producto", "Producto financiero", "Producto reclamado"),
            _texto("canal", "Canal de la transaccion", "Canal de la operación"),
            _texto("motivo", "Motivo de la reclamacion", "Motivo de la reclamación"),
            _texto("estado_reclamacion", "Estado de la reclamacion", "Pendiente, Concluida o Concluida en reapertura"),
            _texto("resolucion", "Resolucion", "Procedente, Improcedente o Pendiente"),
            _texto("causa", "Causa de la resolucion", "Causa de la resolución"),
            _texto("recuperacion", "Medio de recuperacion del importe", "Cómo se recuperó el importe"),
            _texto("fraude", "Conducta observable de gestion de fraude", "Conducta de fraude asociada"),
            _texto("origen", "Origen de la reclamacion", "Institución, CONDUSEF o UNE"),
            _texto(
                "entidad_publicada", "Entidad federativa donde se origino la reclamacion", "Entidad según la fuente"
            ),
            _texto("genero", "Genero", "Género de quien reclama"),
            _texto("personalidad", "Personalidad juridica", "Persona física o moral, nacional o extranjera"),
            _texto("vulnerabilidad", "Persona en situacion de vulnerabilidad", "Situación de vulnerabilidad declarada"),
            _texto("autenticacion", "Uso de factor de autenticacion y categoria", "Factor de autenticación usado"),
            _texto("sin_contacto", "Tecnologia de pago sin contacto", "Uso de pago sin contacto"),
        ),
        medidas=(
            _num("reclamaciones", "Numero de reclamacion", "reclamaciones", "Número de reclamaciones"),
            _num("cuentas", "Numero de cuenta", "cuentas", "Número de cuentas con reclamación"),
            _num("monto", "Monto de la reclamacion", _PESOS, "Monto reclamado"),
            _num("abonado", "Importe abonado", _PESOS, "Importe abonado al cliente"),
            _num("recuperado", "Importe recuperado", _PESOS, "Importe recuperado por la institución"),
            _num("quebranto", "Quebranto", _PESOS, "Quebranto para la institución"),
        ),
        descarga_mb=48,
        notas=(
            "La fuente publica la entidad federativa con un catálogo equivocado: aparecen «VELIKO TARNOVO» o"
            " «SHANXI» en vez de estados de México. Se conserva tal cual en `entidad_publicada`; no la uses como"
            " ubicación.",
            "Se omite el tiempo de atención: la fuente no aclara si es suma o promedio del renglón.",
        ),
    ),
)

# ─────────────────────────────── género ───────────────────────────────

_8M = "CSV/CDATOS/8M/sh_export_csv_PresenciaMujerSistemaBancario.zip"
_EACP = "CSV/CDatos/8M(EACP)/sh_datos_csv_8M_EACP.zip"


def _estado(columna: str) -> Dimension:
    return Dimension("estado", f'estado_inegi("{columna}")', "Entidad federativa, según la clave de localidad")


def _tasa_genero(tasa: str, saldo: str) -> tuple[Medida, ...]:
    return (
        _aux("tasa_saldo", f'num("{tasa}")'),
        _aux("base_tasa", f'CASE WHEN num("{tasa}") IS NOT NULL THEN num("{saldo}") END'),
    )


GENERO = (
    ConjuntoTabla(
        id="genero.consumo",
        titulo="Crédito al consumo de la banca por género",
        descripcion="Créditos y clientes por género, estado civil, ingreso, sector laboral y etapa.",
        sector=None,
        familia="genero",
        archivos=(Archivo(_8M, "Consumo_datos.csv"),),
        periodo="Periodo",
        dimensiones=(
            _sector("Sector"),
            _institucion("Institución"),
            _texto("genero", "Sexo", "Mujer u Hombre"),
            _texto("producto", "Tipo de Crédito", "Tipo de crédito"),
            _texto("etapa", "Etapa de Deterioro", "Etapa de deterioro: 1, 2, 3 o 4 (valor razonable)"),
            _texto("estado_civil", "Estado Civil", "Soltero o Casado"),
            _texto("sector_laboral", "Sector Laboral", "Público, privado o no asalariado"),
            _texto("ingreso", "Ingreso Mensual Acreditado", "Intervalo de ingreso mensual"),
            _estado("Localidad"),
        ),
        medidas=(
            _num("saldo", "Saldo a la Fecha de Corte", _PESOS, "Saldo a la fecha de corte"),
            _num("creditos", "Número de Créditos", "créditos", "Número de créditos"),
            _num("clientes", "Número de Clientes", "clientes", "Número de clientes"),
            _num("monto_originacion", "Importe Original del Crédito", _PESOS, "Importe original"),
        ),
        periodicidad="irregular",
        descarga_mb=40,
        notas=("La fuente solo conserva el último periodo.",),
    ),
    ConjuntoTabla(
        id="genero.vivienda",
        titulo="Crédito a la vivienda de la banca por género",
        descripcion="Hipotecas por género, estado civil, ingreso, destino y etapa, desde febrero de 2023.",
        sector=None,
        familia="genero",
        archivos=(Archivo(_8M, "Vivienda_datos.csv"),),
        periodo="Periodo",
        dimensiones=(
            _sector("Sector"),
            _institucion("Institución"),
            _texto("genero", "Género", "Mujer u Hombre"),
            _texto("etapa", "Etapa de Deterioro", "Etapa de deterioro: 1, 2 o 3"),
            _texto("estado_civil", "Estado Civil", "Soltero o Casado"),
            _texto("sector_laboral", "Sector Laboral", "Público, privado o no asalariado"),
            _texto("ingreso", "Ingreso Mensual Acreditado", "Intervalo de ingreso mensual"),
            _texto("destino", "Destino del Crédito", "Destino del crédito"),
            _estado("Localidad Vivienda"),
        ),
        medidas=(
            _num("saldo", "Saldo Insoluto Final", _PESOS, "Saldo insoluto al final del periodo"),
            _num("creditos", "Número de Créditos", "créditos", "Número de créditos"),
            _num("clientes", "Número de Clientes", "clientes", "Número de clientes"),
            _num("monto_originacion", "Monto Autorizado", _PESOS, "Monto autorizado"),
            _num("valor_vivienda", "Valor Vivienda en Originación", _PESOS, "Valor de la vivienda al otorgar"),
            *_tasa_genero("TasaxSaldo", "Saldo Insoluto Final"),
        ),
        razones=(
            Razon("tasa", "tasa_saldo", "base_tasa", "% anual", "Tasa promedio ponderada por saldo", factor=100),
            _LTV,
        ),
        periodicidad="irregular",
        descarga_mb=120,
    ),
    ConjuntoTabla(
        id="genero.captacion",
        titulo="Cuentas y depósitos de la banca por género",
        descripcion="Número de cuentas y saldo por género, estado, tipo de producto y moneda, desde febrero de 2022.",
        sector=None,
        familia="genero",
        archivos=(Archivo(_8M, "Captacion_datos.csv"),),
        periodo="cve_periodo",
        dimensiones=(
            _sector("Sector"),
            _institucion("Institución"),
            _texto("genero", "Sexo", "Mujer u Hombre"),
            _texto("estado", "Entidad Federativa", "Entidad federativa"),
            _texto("producto", "Tipo de Producto", "Tipo de cuenta o depósito"),
            _texto("actividad", "Grupo", "Cuentas activas, no activas o con saldo sin movimiento"),
            _texto("clasificacion", "Clasificación Contable", "Clasificación contable"),
            _texto("moneda", "Moneda", "Moneda nacional o extranjera"),
            _texto("modalidad", "Modalidad", "Mercado abierto o nómina"),
        ),
        medidas=(
            _num("saldo", "Saldo del producto", _PESOS, "Saldo de las cuentas"),
            _num("cuentas", "Número de cuentas", "cuentas", "Número de cuentas"),
        ),
        periodicidad="irregular",
        descarga_mb=10,
    ),
    ConjuntoTabla(
        id="genero.operacion",
        titulo="Empleo y tarjetas en la banca por género",
        descripcion="Empleados, alta dirección, tarjetas y banca móvil por género y estado, desde febrero de 2022.",
        sector=None,
        familia="genero",
        archivos=(Archivo(_8M, "Operativo_datos.csv"),),
        periodo="cve_periodo",
        dimensiones=(
            Dimension(
                "concepto", 'limpio("Tipo de informacion")', "Qué se cuenta: empleados, tarjetas, etc.", separada=True
            ),
            _sector("Sector"),
            _institucion("Institución"),
            _texto("genero", "Sexo", "Mujer u Hombre"),
            _texto("estado", "Entidad Federativa", "Entidad federativa"),
        ),
        medidas=(_num("numero", "Dato", "número", "Personas, tarjetas u operaciones, según el concepto"),),
        periodicidad="irregular",
        descarga_mb=2,
    ),
    ConjuntoTabla(
        id="genero.banca_electronica",
        titulo="Banca electrónica por género",
        descripcion="Clientes, operaciones e importes por servicio y tipo de operación, trimestral desde 2022.",
        sector=None,
        familia="genero",
        archivos=(Archivo(_8M, "BancaElectronica_datos.csv"),),
        periodo="cve_periodo",
        dimensiones=(
            _sector("Sector"),
            _institucion("Institución"),
            _texto("genero", "Personalidad Jurídica", "Mujer u Hombre, con o sin actividad empresarial"),
            _texto("servicio", "Servicio de Banca Electrónica", "Internet, móvil, cajeros, etc."),
            _texto("operacion", "Tipo de Operación", "Tipo de operación"),
            _texto("nivel_cuenta", "Nivel de Cuenta", "Nivel de la cuenta"),
            _texto("tipo_cliente", "Tipo de Cliente", "Servicios contratados"),
        ),
        medidas=(
            _num("operaciones", "Número de Operaciones", "operaciones", "Número de operaciones"),
            _num("importe", "Importe Total de las Operaciones", _PESOS, "Importe de las operaciones"),
            _num("clientes", "Número de Clientes que Operaron", "clientes", "Clientes que operaron"),
        ),
        periodicidad="trimestral",
        descarga_mb=1,
        notas=("`clientes` cuenta más de una vez a quien usa varios servicios o tipos de operación.",),
    ),
    ConjuntoTabla(
        id="genero.ahorro_popular_credito",
        titulo="Crédito de SOCAP, SOFIPO y uniones de crédito por género",
        descripcion="Créditos por género, estado, cartera y etapa, desde septiembre de 2022.",
        sector=None,
        familia="genero",
        archivos=(Archivo(_EACP, "Créditos_datos.csv"),),
        periodo="cve_periodo",
        dimensiones=(
            _sector("Sector"),
            _institucion("institucion"),
            _texto("genero", "genero", "Mujer, Hombre o No binario"),
            _texto("estado", "estado", "Entidad federativa"),
            _texto("cartera", "cartera", "Consumo, Comercial o Vivienda"),
            _texto("etapa", "etapa", "Vigente o Vencida"),
        ),
        medidas=(
            _num("saldo", "dat_saldo_insoluto", _PESOS, "Saldo insoluto"),
            _num("creditos", "# Créditos", "créditos", "Número de créditos"),
            _num("monto_originacion", "dat_monto_credito", _PESOS, "Monto otorgado"),
            _aux("mora", """CASE WHEN "etapa" = 'Vencida' THEN num("dat_saldo_insoluto") ELSE 0 END"""),
            *_tasa_genero("Ponderador", "dat_saldo_insoluto"),
        ),
        razones=(_MORA_VIVIENDA, _TASA),
        periodicidad="irregular",
        descarga_mb=5,
    ),
    ConjuntoTabla(
        id="genero.ahorro_popular_captacion",
        titulo="Ahorro en SOCAP, SOFIPO y uniones de crédito por género",
        descripcion="Clientes, contratos y saldos por género, estado y tipo de socio, desde enero de 2024.",
        sector=None,
        familia="genero",
        archivos=(Archivo(_EACP, "Captacion_datos.csv"),),
        periodo="cve_periodo",
        dimensiones=(
            _sector("Sector"),
            _institucion("Institucion"),
            _texto("genero", "Género", "Mujer, Hombre o No binario"),
            _texto("estado", "Estado", "Entidad federativa"),
            _texto("tipo_socio", "Tipo de socio", "Tipo de socio"),
            _texto("actividad", "Actividad economica", "Actividad económica del cliente"),
        ),
        medidas=(
            _num("saldo", "Saldo al final de periodo", _PESOS, "Saldo al final del periodo"),
            _num("clientes", "Clientes", "clientes", "Número de clientes"),
            _num("contratos", "Contratos", "contratos", "Número de contratos"),
            *_tasa_genero("Tasa x saldo", "Saldo al final de periodo"),
        ),
        razones=(_TASA,),
        periodicidad="irregular",
        descarga_mb=50,
    ),
    ConjuntoTabla(
        id="genero.ahorro_popular_operacion",
        titulo="Socios y personal de SOCAP, SOFIPO y uniones de crédito por género",
        descripcion="Socios, clientes, empleados y alta dirección por género y estado, desde 2018.",
        sector=None,
        familia="genero",
        archivos=(Archivo(_EACP, "Operativo_datos.csv"),),
        periodo="cve_periodo",
        dimensiones=(
            Dimension("concepto", 'limpio("Concepto")', "Qué se cuenta: socios, empleados, etc.", separada=True),
            _sector("Sector"),
            _clave("cve_institucion"),
            _institucion("nombre_publicacion"),
            _texto("genero", "Genero", "Mujer u Hombre"),
            _texto("estado", "Estado", "Entidad federativa"),
        ),
        medidas=(_num("numero", "Valor", "personas", "Número de personas"),),
        periodicidad="trimestral",
        descarga_mb=1,
    ),
)

TABLAS: tuple[ConjuntoTabla, ...] = (*COMERCIAL, *CONSUMO, *VIVIENDA, *RECLAMACIONES, *GENERO)
