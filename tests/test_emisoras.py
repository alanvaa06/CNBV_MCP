from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from typing import Any

import pytest

from cnbv import CNBV
from cnbv.emisoras.formularios import PaginaWeb, leer_fecha
from cnbv.emisoras.modelos import EstadoFinanciero, ListaEnvios
from cnbv.emisoras.taxonomia import Taxonomia, compilar, direccion
from cnbv.emisoras.xbrl import Contexto, Hecho, Instancia, armar_estado, leer_instancia
from cnbv.errores import FormatoInesperado, NoEncontrado, ParametroInvalido
from cnbv.modelos import Pagina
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


def test_xbrl_con_dtd_se_rechaza(taxonomia: Taxonomia) -> None:
    """Una entidad podría leer archivos locales o crecer hasta agotar la memoria."""
    malicioso = recurso("xbrl/reporte.xbrl").replace(
        b"<xbrli:xbrl ", b'<!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><xbrli:xbrl ', 1
    )
    malicioso = malicioso.replace(b"&lt;p&gt;Primera", b"&e;Primera")
    with pytest.raises(FormatoInesperado, match="DTD"):
        leer_instancia(malicioso, taxonomia)


def test_las_taxonomias_de_2015_se_toman_de_la_cnbv() -> None:
    vieja = "http://emisnet.bmv.com.mx/taxonomy/mx-ifrs-2014-12-05/entrada.xsd"
    nueva = "https://taxonomiasxbrl.cnbv.gob.mx/taxonomy/mx-ifrs-2014-12-05/entrada.xsd"
    assert direccion(vieja) == nueva
    assert direccion("pre.xml#a", vieja) == nueva.replace("entrada.xsd", "pre.xml#a")
    assert direccion("http://www.xbrl.org/2003/x.xsd") == "http://www.xbrl.org/2003/x.xsd"


# ── estados con muchas columnas ──

EJE, MIEMBRO = "p:Eje", "p:Utilidades"
_SEMESTRE = (date(2026, 1, 1), date(2026, 6, 30))


def _instancia(*hechos: tuple[str, tuple[date | None, date], str | None, int]) -> Instancia:
    return Instancia(
        TAXONOMIA,
        "PRUEBA",
        tuple(
            Hecho(concepto, Contexto(*periodo, ((EJE, miembro),) if miembro else ()), "MXN", valor)
            for concepto, periodo, miembro, valor in hechos
        ),
    )


def _cambios(taxonomia: Taxonomia, instancia: Instancia, **opciones: int | bool) -> EstadoFinanciero:
    estado = next(e for e in taxonomia.estados if e.clave == "610000")
    return armar_estado(instancia, taxonomia, estado, maximo_texto=100, **opciones)  # type: ignore[arg-type]


def test_un_saldo_solo_va_en_periodos_con_sus_mismas_dimensiones(taxonomia: Taxonomia) -> None:
    estado = _cambios(
        taxonomia,
        _instancia(
            ("p:Utilidad", _SEMESTRE, None, 20),
            ("p:Utilidad", (date(2026, 4, 1), date(2026, 6, 30)), MIEMBRO, 5),
            ("p:Capital", (None, date(2026, 6, 30)), None, 120),
            ("p:Capital", (None, date(2026, 6, 30)), "otro", 7),
        ),
    )
    # Antes cada saldo se repetía en todos los periodos que cierran ese día: aquí serían seis columnas.
    assert [(c.inicio, list(c.dimensiones.values())) for c in estado.columnas] == [
        (date(2026, 1, 1), []),
        (None, ["otro"]),
        (date(2026, 4, 1), ["Utilidades acumuladas [miembro]"]),
    ]
    assert {r.etiqueta: r.valores for r in estado.renglones if r.valores} == {
        "Utilidad (pérdida) neta": [20, None, 5],
        "Capital al final del periodo": [120, 7, None],
    }


def test_un_estado_con_muchas_columnas_se_recorre_completo(taxonomia: Taxonomia) -> None:
    instancia = _instancia(*(("p:Utilidad", _SEMESTRE, f"crédito {n:03}", n) for n in range(150)))
    vistos: list[object] = []
    desde: int | None = 1
    while desde:
        estado = _cambios(taxonomia, instancia, desde_columna=desde, omitir_ceros=True)
        assert len(estado.columnas) <= 60
        assert (estado.columnas_totales, estado.columnas_en_cero) == (149, 1)
        vistos += next(r.valores for r in estado.renglones if r.valores)
        desde = estado.siguiente_columna
    assert vistos == list(range(1, 150))
    with pytest.raises(ParametroInvalido, match="tiene 150 columnas"):
        _cambios(taxonomia, instancia, desde_columna=151)


def test_las_notas_largas_se_leen_completas(cnbv: CNBV, taxonomia: Taxonomia, monkeypatch: pytest.MonkeyPatch) -> None:
    corto = cnbv.emisoras.leer("468741")
    assert corto.contenido.texto.endswith("Nota\nPrimera nota\nSegunda")  # Si solo hay textos cortos, se dan esos.
    nota = "\n".join(f"Renglón {n} de la nota." for n in range(1_000))
    cierre = Contexto(None, date(2026, 6, 30), ())
    instancia = Instancia(TAXONOMIA, "PRUEBA", (Hecho("p:Nota", cierre, None, nota),))
    monkeypatch.setattr(cnbv.emisoras, "_instancia", lambda _: (instancia, taxonomia))
    cnbv.emisoras._textos.cache_clear()
    primera = cnbv.emisoras.leer("468741", maximo_caracteres=5_000)
    assert [(s.parte, s.titulo) for s in primera.indice] == [(1, "Nota")]
    leido, sigue = primera.contenido.texto, primera.contenido.siguiente
    while sigue:
        r = cnbv.emisoras.leer("468741", desde=sigue, maximo_caracteres=5_000)
        leido, sigue = leido + "\n" + r.contenido.texto, r.contenido.siguiente
    assert all(f"Renglón {n} de la nota." in leido for n in range(1_000))
    # El estado recorta la nota y lo dice.
    assert cnbv.emisoras.reporte(id_envio="468741", estados=["210000"]).estados[0].texto_recortado


# ── qué reporte es el último ──


@pytest.fixture
def con_envios(cnbv: CNBV, monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Sustituye los envíos trimestrales de WALMEX: id, recepción, cierre (None si no se puede leer) y entidad."""

    def preparar(*envios: tuple[str, str, str | None, str]) -> None:
        modelo = cnbv.emisoras.envio("468741")
        detalles = {
            i: modelo.model_copy(update={"id": i, "fecha": datetime.fromisoformat(f), "asunto": f"Reporte {i}"})
            for i, f, _, _ in envios
        }
        cierres = {i: (c, quien) for i, _, c, quien in envios}

        def instancia(contenido: bytes) -> tuple[Instancia, None]:
            cierre, quien = cierres[contenido.decode()]
            if cierre is None:
                raise FormatoInesperado("El adjunto no es un XBRL válido.")
            contexto = Contexto(None, date.fromisoformat(cierre), ())
            return Instancia("", quien, (Hecho("x:DateOfEndOfReportingPeriod2013", contexto, None, cierre),)), None

        def lista(*_: object, **filtros: Any) -> ListaEnvios:
            elegidos = [
                d for d in detalles.values() if d.fecha and (not (x := filtros["desde"]) or d.fecha.date() >= x)
            ]
            pagina = Pagina.de(len(elegidos), 0, len(elegidos))
            return ListaEnvios(envios=list(elegidos), pagina=pagina, fuente=modelo.fuente)

        monkeypatch.setattr(cnbv.emisoras, "envios", lista)
        monkeypatch.setattr(cnbv.emisoras, "envio", lambda i: detalles[i])
        monkeypatch.setattr(cnbv.emisoras, "adjunto", lambda i: i)
        monkeypatch.setattr(cnbv.emisoras, "_documento", lambda d, _: ("reporte.xbrl", d.id.encode()))
        monkeypatch.setattr(cnbv.emisoras, "_instancia", instancia)

    return preparar


def test_el_ultimo_reporte_es_el_del_ultimo_trimestre(cnbv: CNBV, con_envios: Callable[..., None]) -> None:
    con_envios(
        ("5", "2026-04-28", "2025-12-31", "A"),  # El cuarto trimestre dictaminado llega después del primero.
        ("4", "2026-04-25", None, "A"),
        ("3", "2026-04-21", "2026-03-31", "A"),
        ("2", "2026-02-10", "2025-12-31", "A"),
    )
    ultimo = cnbv.emisoras._ultimo_trimestral
    assert ultimo("WALMEX", None).id == "3"
    assert ultimo("WALMEX", "2025-4").id == "5"  # De un mismo trimestre, la última versión.
    with pytest.raises(NoEncontrado, match=r"No se pudieron leer: 4 \(El adjunto no es un XBRL"):
        ultimo("WALMEX", "2025-3")


def test_un_fiduciario_tiene_que_elegir_el_fideicomiso(cnbv: CNBV, con_envios: Callable[..., None]) -> None:
    con_envios(("9", "2026-10-29", "2026-09-30", "FCFE"), ("8", "2026-10-28", "2026-09-30", "PBFF1CK"))
    for trimestre in (None, "2026-3"):
        with pytest.raises(ParametroInvalido, match="varios fideicomisos") as error:
            cnbv.emisoras._ultimo_trimestral("WALMEX", trimestre)
        assert "8 = Reporte 8" in (error.value.sugerencia or "")


@pytest.mark.parametrize("trimestre", ["0000-1", "2026-5", "tercero"])
def test_trimestre_mal_escrito(cnbv: CNBV, trimestre: str) -> None:
    with pytest.raises(ParametroInvalido, match="Trimestre inválido"):
        cnbv.emisoras.reporte("WALMEX", trimestre=trimestre)


def test_un_instrumento_ambiguo_se_pregunta(cnbv: CNBV) -> None:
    with pytest.raises(ParametroInvalido, match="coincide con") as error:
        cnbv.emisoras.valores(instrumento="deuda")
    assert (error.value.sugerencia or "").count(";") >= 1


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
