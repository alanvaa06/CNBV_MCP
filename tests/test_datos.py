from __future__ import annotations

import dataclasses

import duckdb
import pytest

from cnbv import CNBV, Configuracion
from cnbv.datos.catalogo import ConjuntoSeries, ConjuntoTabla
from cnbv.datos.servicio import CONJUNTOS
from cnbv.errores import DatosNoSincronizados, FormatoInesperado, LimiteExcedido, NoEncontrado, ParametroInvalido
from cnbv.transporte import validar_url
from conftest import INSUMOS, SitioCNBV, comprimir, recurso

SERIES = "banca_multiple.series"
UNIONES = "uniones_credito.analisis"
VIVIENDA = "vivienda.historico"
ZIP_SERIES = INSUMOS + "CSV/series_historicas/BM/sh_datos_csv_40.zip"

# ── catálogo ──


def test_el_catalogo_es_coherente() -> None:
    assert len(CONJUNTOS) == 86
    for c in CONJUNTOS.values():
        assert c.titulo
        assert c.descripcion
        assert c.descarga_mb > 0, c.id
        for archivo in c.archivos:
            validar_url(archivo.url)
        if isinstance(c, ConjuntoSeries):
            assert c.conceptos, c.id
            assert c.instituciones, c.id
            assert set(c.alias_saldo.values()) <= set(c.tipos_saldo), c.id
        else:
            assert isinstance(c, ConjuntoTabla)
            nombres = [d.nombre for d in c.dimensiones] + [m.nombre for m in c.medidas] + [r.nombre for r in c.razones]
            assert len(nombres) == len(set(nombres)), c.id
            medidas = {m.nombre for m in c.medidas}
            assert all({r.numerador, r.denominador} <= medidas for r in c.razones), c.id


# ── ingesta ──


def test_sincroniza_y_no_vuelve_a_descargar_lo_que_no_cambio(cnbv: CNBV, sitio: SitioCNBV) -> None:
    primero = cnbv.datos.sincronizar(SERIES)
    assert (primero.actualizado, primero.renglones) == (True, 360)
    assert (primero.periodo_inicial, primero.periodo_final) == ("2025-08", "2026-10")
    descargas = sitio.pedidas("cat_conceptos_40.csv")

    assert not cnbv.datos.sincronizar(SERIES).actualizado
    assert sitio.pedidas("cat_conceptos_40.csv") == descargas

    contenido, _ = sitio.archivos[ZIP_SERIES]
    sitio.publicar(ZIP_SERIES, contenido, etag='"2"')
    assert cnbv.datos.sincronizar(SERIES).actualizado


def test_un_formato_nuevo_no_toca_la_version_guardada(cnbv: CNBV, sitio: SitioCNBV) -> None:
    cnbv.datos.sincronizar(SERIES)
    csv = recurso("series/sh_datos_40.csv")
    for roto, mensaje in (
        (csv.replace(b'"valor"', b'"otra"', 1), "falta la columna de valor"),
        (csv.replace(b",3334146876303.82000", b",n.d.", 1), "1 valores no numéricos"),
        (csv.replace(b",202508,", b",209913,", 1).replace(b",202508,", b",0,", 1), "periodos inválidos"),
    ):
        sitio.publicar(ZIP_SERIES, comprimir({"sh_datos_40.csv": roto}), etag=f'"{len(mensaje)}"')
        with pytest.raises(FormatoInesperado, match=mensaje):
            cnbv.datos.sincronizar(SERIES)
    assert cnbv.datos.serie(SERIES, "Activo", "BBVA México", ultimos=1).series[0].puntos[0].valor


def test_los_parquet_guardan_lo_publicado(cnbv: CNBV) -> None:
    cnbv.datos.sincronizar(SERIES)
    ruta = cnbv.datos.archivo(SERIES)
    publicado = {
        (int(c), e, int(p), s, float(v))
        for _, c, e, p, s, v in (
            r.replace(b'"', b"").decode().split(",") for r in recurso("series/sh_datos_40.csv").splitlines()[1:]
        )
    }
    guardado = duckdb.sql(f"SELECT concepto::BIGINT, institucion, periodo, tipo_saldo, valor FROM '{ruta}'").fetchall()
    assert set(guardado) == publicado


def test_valores_contradictorios_quedan_sin_dato_y_a_la_vista(cnbv: CNBV) -> None:
    estado = cnbv.datos.sincronizar(UNIONES)
    assert estado.renglones > 0
    assert cnbv.datos.conjunto(UNIONES).conflictos == 2  # Con y sin consolidar.
    serie = cnbv.datos.serie(UNIONES, "160102000000", "Agrícola yaqui", desde="2017-07", hasta="2017-07").series[0]
    assert serie.puntos[0].valor is None
    assert serie.puntos[0].publicados == [23_737_238.0, 26_366_063.0]


def test_lee_latin_1_y_quita_la_sangria_del_catalogo(cnbv: CNBV) -> None:
    conceptos = {c.id: c for c in cnbv.datos.conceptos(UNIONES).conceptos}
    revaluacion = conceptos["160102000000"]
    assert revaluacion.descripcion == "Revaluación de propiedades mobiliario y equipo"
    assert revaluacion.ruta.startswith("ACTIVO")
    nombres = {i.nombre for i in cnbv.datos.instituciones(UNIONES).instituciones}
    assert "Agrícola yaqui" in nombres


# ── consultas ──


def test_serie_con_unidad_procedencia_y_fecha(cnbv: CNBV) -> None:
    r = cnbv.datos.serie(SERIES, ["activo total", "ROE"], ["bbva", "040072"], desde="2026-09")
    assert len(r.series) == 4
    activo = r.series[0]
    assert (activo.concepto.unidad, activo.concepto.naturaleza) == ("pesos", "saldo")
    assert (activo.institucion.id, activo.tipo_saldo) == ("040012", "130")
    assert [p.periodo for p in activo.puntos] == ["2026-09", "2026-10"]
    assert activo.puntos[-1].valor == 3_995_477_017_349.58
    assert r.fuente.url.startswith("https://")
    assert r.fuente.actualizado is not None
    assert r.fuente.consultado is not None


def test_flujo_mensual_desacumula_y_reinicia_en_enero(cnbv: CNBV) -> None:
    def valores(**opciones: bool) -> dict[str, float | None]:
        r = cnbv.datos.serie(SERIES, "40100013", "bbva", desde="2025-11", hasta="2026-02", **opciones)
        return {p.periodo: p.valor for p in r.series[0].puntos}

    acumulado, mensual = valores(), valores(flujo_mensual=True)
    assert mensual["2026-01"] == acumulado["2026-01"]
    assert mensual["2025-12"] == pytest.approx((acumulado["2025-12"] or 0) - (acumulado["2025-11"] or 0))
    assert mensual["2026-02"] == pytest.approx((acumulado["2026-02"] or 0) - (acumulado["2026-01"] or 0))


def test_un_periodo_sin_dato_se_reporta_como_faltante(cnbv: CNBV, sitio: SitioCNBV) -> None:
    csv = recurso("series/sh_datos_40.csv").splitlines(keepends=True)
    sin_uno = [r for r in csv if not r.startswith(b'40,40100001,"040012",202609,130')]
    assert len(sin_uno) == len(csv) - 1
    sitio.publicar(ZIP_SERIES, comprimir({"sh_datos_40.csv": b"".join(sin_uno)}))
    serie = cnbv.datos.serie(SERIES, "Activo", "bbva", ultimos=3).series[0]
    assert [p.periodo for p in serie.puntos] == ["2026-08", "2026-10"]
    assert serie.faltantes == ["2026-09"]


def test_comparar_separa_los_agregados(cnbv: CNBV) -> None:
    r = cnbv.datos.comparar(SERIES, "Activo")
    assert r.periodo == "2026-10"
    assert [(p.lugar, p.institucion.nombre) for p in r.instituciones] == [(1, "BBVA México"), (2, "Banorte")]
    assert [p.institucion.nombre for p in r.agregados] == ["Total Banca Múltiple"]
    assert r.agregados[0].valor > sum(p.valor for p in r.instituciones)


def test_tabla_agrupa_filtra_y_no_suma_periodos(cnbv: CNBV) -> None:
    r = cnbv.datos.tabla(VIVIENDA, agrupar=["institucion"], medidas=["saldo"], desde="2026-09", hasta="2026-10")
    assert {f["periodo"] for f in r.filas} == {"2026-09", "2026-10"}
    assert r.filas[0]["periodo"] == "2026-10"
    assert r.filtros["informacion"] == ["cartera_total"]
    solo = cnbv.datos.tabla(VIVIENDA, agrupar=["institucion"], medidas=["saldo"], filtros={"institucion": "banjercito"})
    assert [f["institucion"] for f in solo.filas] == ["Banjército"]
    assert solo.filtros["institucion"] == ["Banjército"]
    assert cnbv.datos.valores(VIVIENDA, "clave_institucion", "0400") == ["040012", "040072"]


def test_los_errores_dicen_que_intentar(cnbv: CNBV) -> None:
    with pytest.raises(NoEncontrado) as error:
        cnbv.datos.conjunto("banca_multiple.serie")
    assert SERIES in (error.value.sugerencia or "")
    with pytest.raises(NoEncontrado) as error:
        cnbv.datos.serie(SERIES, "resultado neto de algo que no hay", "bbva")
    assert error.value.sugerencia
    with pytest.raises(ParametroInvalido) as error:
        cnbv.datos.serie(SERIES, "IMO", "bbva")
    assert "40200017" in (error.value.sugerencia or "")
    with pytest.raises(ParametroInvalido) as error:
        cnbv.datos.serie(SERIES, "Activo", "bbva", desde="octubre")
    assert "AAAA-MM" in (error.value.sugerencia or "")
    with pytest.raises(ParametroInvalido) as error:
        cnbv.datos.tabla(VIVIENDA, agrupar=["color"])
    assert "institucion" in (error.value.sugerencia or "")
    with pytest.raises(LimiteExcedido):
        cnbv.datos.serie(SERIES, "Activo", "bbva", maximo_puntos=5)


def test_lo_que_pesa_mucho_no_se_descarga_sin_pedirlo(sitio: SitioCNBV, configuracion: Configuracion) -> None:
    with CNBV(dataclasses.replace(configuracion, descarga_automatica_mb=0)) as cliente:
        with pytest.raises(DatosNoSincronizados, match=SERIES):
            cliente.datos.serie(SERIES, "Activo", "bbva")
        assert not sitio.solicitudes
        cliente.sincronizar(SERIES)
        assert cliente.estado().conjuntos_en_disco == [SERIES]
        cliente.datos.borrar(SERIES)
        assert cliente.estado().conjuntos_en_disco == []


def test_los_valores_del_usuario_no_llegan_al_sql(cnbv: CNBV) -> None:
    with pytest.raises(ParametroInvalido):
        cnbv.datos.tabla(VIVIENDA, filtros={"institucion": "x'); DROP TABLE datos; --"})
    with pytest.raises(ParametroInvalido):
        cnbv.datos.tabla(VIVIENDA, agrupar=["institucion; DROP TABLE x"])
    with pytest.raises(ParametroInvalido):
        cnbv.datos.tabla(VIVIENDA, medidas=["saldo"], ordenar_por="1; DROP TABLE x")
