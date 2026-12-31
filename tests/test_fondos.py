from __future__ import annotations

from datetime import date

import pytest

from cnbv import CNBV
from cnbv.errores import FormatoInesperado, NoEncontrado, ParametroInvalido
from conftest import SitioCNBV

DICI = "17656-23704-022-29a947"


@pytest.mark.parametrize("pedido", ["+TASA", "+tasa", "17656", "Tasa, S.A. de C.V. Fondo de Inversión en Instrumentos"])
def test_documentos_de_un_fondo_por_clave_id_o_nombre(cnbv: CNBV, pedido: str) -> None:
    if pedido.startswith("Tasa"):  # El nombre también es el inicio de «+Tasa US».
        with pytest.raises(ParametroInvalido, match="coincide con") as error:
            cnbv.fondos.documentos(pedido)
        assert "17656 = +Tasa, S.A. de C.V." in (error.value.sugerencia or "")
        return
    r = cnbv.fondos.documentos(pedido, limite=4)
    assert r.fondo == "+Tasa, S.A. de C.V. Fondo de Inversión en Instrumentos de Deuda"
    assert (r.pagina.total, r.pagina.siguiente) == (6, 4)
    segundo = r.documentos[1]
    assert (segundo.id, segundo.fondo, segundo.fecha, segundo.kb) == (DICI, "+TASA", date(2021, 1, 26), 1123.89)
    assert segundo.tipo.startswith("Documento de Información Clave")
    assert len({d.id for d in r.documentos}) == 4


def test_los_ultimos_documentos_se_paginan(cnbv: CNBV, sitio: SitioCNBV) -> None:
    r = cnbv.fondos.documentos(limite=4, desplazamiento=48)
    assert (len(r.documentos), r.pagina.total, r.pagina.siguiente) == (4, 6811, 52)
    assert r.fondo is None
    # Sin saber qué fondo es en STIV no hay id, y es mejor decirlo que dar uno que no sirve.
    assert {d.id for d in r.documentos} == {None}
    assert cnbv.fondos.documentos(limite=2, desplazamiento=7_000).documentos == []


def test_se_descarga_el_documento_pedido_y_no_el_primero(cnbv: CNBV, sitio: SitioCNBV) -> None:
    ruta = cnbv.fondos.archivo(DICI)
    assert ruta.name == "documento 1..pdf"
    assert round(ruta.stat().st_size / 1024, 2) == 1123.89
    pedidas = len(sitio.solicitudes)
    texto = cnbv.fondos.leer(DICI, maximo_caracteres=500)
    assert texto.documento.nombre == "DICI definitivo + TASA"
    assert "CIRCULAR" in texto.contenido.texto.upper()
    assert len(sitio.solicitudes) == pedidas  # Ya estaba en disco.


def test_si_stiv_entrega_otro_archivo_se_rechaza(cnbv: CNBV, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cnbv.fondos._stiv, "archivo", lambda *_: ("otro.pdf", b"%PDF"))
    with pytest.raises(FormatoInesperado, match=r"otro archivo \(otro.pdf\)"):
        cnbv.fondos.archivo(DICI)


def test_errores_de_fondos(cnbv: CNBV) -> None:
    with pytest.raises(NoEncontrado, match="No hay un fondo"):
        cnbv.fondos.documentos("inexistente")
    with pytest.raises(ParametroInvalido, match="Id de documento inválido"):
        cnbv.fondos.leer("../../etc/passwd")
    with pytest.raises(NoEncontrado, match="No existe el documento"):
        cnbv.fondos.leer("17656-23704-022-000000")
    with pytest.raises(NoEncontrado, match="ya no publica"):
        cnbv.fondos.leer("99-23704-022-000000")
