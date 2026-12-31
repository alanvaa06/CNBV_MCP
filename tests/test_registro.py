from __future__ import annotations

from datetime import date

import httpx
import pytest

from cnbv import CNBV
from cnbv.errores import FormatoInesperado, NoEncontrado, ParametroInvalido
from conftest import SitioCNBV


def test_padron_por_nombre_clave_y_sector(cnbv: CNBV) -> None:
    r = cnbv.registro.entidades("banorte")
    assert r.entidades[0].nombre_corto == "BANORTE"
    assert cnbv.registro.entidades("40012").entidades[0].nombre_corto == "BBVA MÉXICO"
    assert cnbv.registro.entidades("78-027").entidades[0].clave == "78-027"
    bancos = cnbv.registro.entidades(sector="bancos")
    assert set(bancos.por_sector) == {"INSTITUCIONES DE BANCA MÚLTIPLE"}
    assert cnbv.registro.entidades(sector="centros cambiarios", limite=10).pagina.siguiente == 10


def test_ficha_de_entidad(cnbv: CNBV) -> None:
    r = cnbv.registro.entidad("040012")
    assert r.controladora == "GRUPO FINANCIERO BBVA MÉXICO, S.A. DE C.V."
    assert r.federacion is None
    with pytest.raises(NoEncontrado):
        cnbv.registro.entidad("999999")
    with pytest.raises(FormatoInesperado, match="otra entidad"):  # El simulador siempre entrega la de BBVA.
        cnbv.registro.entidad("040072")


def test_ficha_de_una_entidad_con_clave_de_cinco_digitos(cnbv: CNBV, sitio: SitioCNBV) -> None:
    ruta = "https://pes.cnbv.gob.mx/Consulta/ConsultaEntidad"
    padron = sitio.rutas[ruta](httpx.Request("GET", ruta)).text
    # Las claves de uniones de crédito, entre otras, no llevan el cero inicial.
    sitio.rutas[ruta] = lambda _: httpx.Response(200, text=padron.replace("040072", "46214"))
    ficha = sitio.rutas["https://pes.cnbv.gob.mx/DetalleEntidad"](httpx.Request("GET", ruta)).text
    sitio.rutas["https://pes.cnbv.gob.mx/DetalleEntidad"] = lambda _: httpx.Response(
        200, text=ficha.replace("040012", "46214")
    )
    assert cnbv.registro.entidad("46214").clave == "46214"


def test_un_padron_a_medias_no_se_acepta(cnbv: CNBV, sitio: SitioCNBV) -> None:
    sitio.fallas = [httpx.Response(200, text="<html><table></table></html>")]
    with pytest.raises(FormatoInesperado, match="solo 0"):
        cnbv.registro.entidades()


def test_sanciones(cnbv: CNBV) -> None:
    todas = cnbv.registro.sanciones()
    assert todas.pagina.total == 9
    assert todas.sin_monto == 1
    assert [s.impuesta for s in todas.sanciones] == sorted((s.impuesta for s in todas.sanciones), reverse=True)
    mayor = cnbv.registro.sanciones(ordenar_por="monto", limite=1).sanciones[0]
    assert (mayor.sancionado, mayor.monto) == ("FONDEADORA 2.0, S.A.P.I. DE C.V.", 13_032_000.0)
    afirme = cnbv.registro.sanciones("afirme", desde=date(2018, 1, 1))
    assert afirme.pagina.total == 4
    assert afirme.monto_total == pytest.approx(sum(s.monto or 0 for s in afirme.sanciones))
    # Una sanción sin monto no cumple un mínimo: no se toma como cero ni como cumplida.
    assert all(s.monto is not None for s in cnbv.registro.sanciones(monto_minimo=0).sanciones)
    with pytest.raises(ParametroInvalido) as error:
        cnbv.registro.sanciones(tipo="regaño")
    assert "Multa" in (error.value.sugerencia or "")


def test_publicaciones(cnbv: CNBV, sitio: SitioCNBV) -> None:
    r = cnbv.publicaciones.buscar("icap sofipos")
    assert [p.periodo for p in r.publicaciones] == ["2026-10", "2026-09"]
    libro = cnbv.publicaciones.buscar(sector="banca de desarrollo").publicaciones[0]
    assert (libro.nombre, libro.periodo, libro.formato) == ("BD_Operativa_202111.xlsx", "2021-11", ".xlsx")
    with pytest.raises(NoEncontrado):
        cnbv.publicaciones.publicacion("publicacion-1")


def test_glosario(cnbv: CNBV) -> None:
    r = cnbv.glosario.consultar("actividad crediticia")
    assert r.terminos[0].definicion.startswith("Significa la colocación de los recursos")
    assert "<" not in r.terminos[0].definicion
    assert cnbv.glosario.consultar("zzzz qqqq").pagina.total == 0
