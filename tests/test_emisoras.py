from __future__ import annotations

from datetime import date

import pytest

from cnbv import CNBV
from cnbv.emisoras.formularios import PaginaWeb, leer_fecha
from cnbv.emisoras.taxonomia import Taxonomia, compilar
from cnbv.emisoras.xbrl import leer_instancia
from cnbv.errores import FormatoInesperado, NoEncontrado, ParametroInvalido
from conftest import TAXONOMIA, SitioCNBV, recurso


def test_catalogo_une_registro_y_envios(cnbv: CNBV) -> None:
    walmex = cnbv.emisoras.resolver("walmex")
    assert (walmex.id, walmex.clave, walmex.nombre) == ("258", "WALMEX", "Wal-Mart de México, S.A.B. de C.V.")
    assert walmex.en_registro
    assert walmex.publica_envios
    assert cnbv.emisoras.resolver("wal-mart de mexico") == walmex
    with pytest.raises(NoEncontrado) as error:
        cnbv.emisoras.resolver("WALMX")
    assert "WALMEX" in (error.value.sugerencia or "")


def test_ficha_sin_datos_de_contacto(cnbv: CNBV) -> None:
    ficha = cnbv.emisoras.ficha("WALMEX")
    assert (ficha.folio_rnv, ficha.sector) == ("12", "Productos de consumo frecuente")
    assert ficha.inscripciones[0].matricula == "0012-1.00-2025-036"
    assert ficha.inscripciones[0].fecha == date(2012, 4, 27)
    assert not {"domicilio", "telefono", "funcionarios"} & set(type(ficha).model_fields)


def test_valores_del_registro(cnbv: CNBV) -> None:
    r = cnbv.emisoras.valores("WALMEX")
    assert r.pagina.total == 1
    assert r.valores[0].estatus == "Vigente"


def test_envios_cruza_paginas_de_la_fuente(cnbv: CNBV, sitio: SitioCNBV) -> None:
    r = cnbv.emisoras.envios("WALMEX", tipo="trimestral", limite=3, desplazamiento=19)
    assert [e.id for e in r.envios] == ["421061", "421059", "421052"]
    assert (r.pagina.total, r.pagina.siguiente) == (179, 22)
    antes = len(sitio.solicitudes)
    primera = cnbv.emisoras.envios("WALMEX", tipo="trimestral", limite=5)
    assert len(primera.envios) == 5
    assert len(sitio.solicitudes) == antes  # La consulta ya hecha se reutiliza.


def test_envio_inexistente_o_mal_escrito(cnbv: CNBV) -> None:
    with pytest.raises(NoEncontrado):
        cnbv.emisoras.envio("1")
    with pytest.raises(ParametroInvalido):
        cnbv.emisoras.envio("abc")
    with pytest.raises(ParametroInvalido, match="invertido"):
        cnbv.emisoras.envios("WALMEX", desde=date(2026, 2, 1), hasta=date(2026, 1, 1))
    with pytest.raises(ParametroInvalido) as error:
        cnbv.emisoras.envios("WALMEX", tipo="chisme")
    assert "trimestral" in (error.value.sugerencia or "")


def test_reporte_xbrl_de_principio_a_fin(cnbv: CNBV, sitio: SitioCNBV) -> None:
    r = cnbv.emisoras.reporte(id_envio="468741", estados=["210000", "610000"])
    assert r.envio.es_xbrl
    assert r.entidad == "PRUEBA"
    situacion, cambios = r.estados

    assert situacion.titulo == "Estado de situación financiera"
    assert [c.fin for c in situacion.columnas] == [date(2026, 6, 30), date(2025, 12, 31)]
    renglones = {x.etiqueta: x for x in situacion.renglones}
    # Los enteros grandes conservan todos sus dígitos; en punto flotante se perderían.
    assert renglones["Total de activos"].valores == [123_456_789_012_345_678, 1000.5]
    assert renglones["Total de activos"].unidad == "MXN"
    assert renglones["Nota"].valores[0] == "Primera nota\nSegunda"
    # Una sección cuyo único concepto viene nulo no se muestra.
    assert "Activos sin datos [sinopsis]" not in renglones

    # El saldo inicial y el final son instantes, pero pertenecen a la columna del periodo que abren y cierran.
    assert [(c.inicio, c.dimensiones) for c in cambios.columnas] == [
        (date(2026, 1, 1), {}),
        (date(2026, 1, 1), {"Componentes del capital [eje]": "Utilidades acumuladas [miembro]"}),
    ]
    assert [(x.etiqueta, x.valores) for x in cambios.renglones if x.valores] == [
        ("Capital al comienzo del periodo", [100, None]),
        ("Utilidad (pérdida) neta", [20, 15]),
        ("Capital al final del periodo", [120, None]),
    ]

    pedidas = sitio.pedidas("taxonomiasxbrl")
    cnbv.emisoras.reporte(id_envio="468741", estados=["210000"])
    assert sitio.pedidas("taxonomiasxbrl") == pedidas == 3
    assert sitio.pedidas("ejemplo.com") == 0  # Los enlaces de la taxonomía a otros sitios no se siguen.


def test_reporte_con_estado_que_no_existe(cnbv: CNBV) -> None:
    with pytest.raises(ParametroInvalido) as error:
        cnbv.emisoras.reporte(id_envio="468741", estados=["999999"])
    assert "210000 = Estado de situación financiera" in (error.value.sugerencia or "")
    with pytest.raises(ParametroInvalido):
        cnbv.emisoras.reporte("WALMEX", id_envio="468741")


@pytest.fixture(scope="module")
def taxonomia() -> Taxonomia:
    return compilar(TAXONOMIA, lambda url: recurso("xbrl/" + url.rsplit("/", 1)[1]))


@pytest.mark.parametrize(
    ("contenido", "mensaje"),
    [
        (b"no es xml", "no es un XBRL"),
        (b"<html/>", "no un reporte XBRL"),
        (recurso("xbrl/reporte.xbrl").replace(b"1000.50", b"mil"), "trae un n"),
    ],
)
def test_xbrl_invalido(taxonomia: Taxonomia, contenido: bytes, mensaje: str) -> None:
    with pytest.raises(FormatoInesperado, match=mensaje):
        leer_instancia(contenido, taxonomia)


def test_xbrl_no_resuelve_entidades_externas(taxonomia: Taxonomia) -> None:
    malicioso = recurso("xbrl/reporte.xbrl").replace(
        b"<xbrli:xbrl ", b'<!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><xbrli:xbrl ', 1
    )
    malicioso = malicioso.replace(b"&lt;p&gt;Primera", b"&e;Primera")
    assert not any("root:" in str(h.valor) for h in leer_instancia(malicioso, taxonomia).hechos)


def test_fechas_de_stiv() -> None:
    hora = leer_fecha("22/07/2026 03:07:00 p. m.")
    assert hora is not None
    assert hora.isoformat() == "2026-07-22T15:07:00"
    medianoche = leer_fecha("01/01/2026 12:00:00 a. m.")
    assert medianoche is not None
    assert medianoche.hour == 0
    assert leer_fecha("") is None


def test_un_cambio_en_la_pagina_se_detecta() -> None:
    with pytest.raises(FormatoInesperado, match="no se encontró la lista"):
        PaginaWeb("<html><form></form></html>").opciones("ComboEmisoras")
