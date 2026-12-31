from __future__ import annotations

import io
import ssl
import zipfile
from pathlib import Path

import httpx
import pytest

from cnbv import Configuracion
from cnbv.cache import Cache
from cnbv.errores import FormatoInesperado, FuenteNoDisponible, LimiteExcedido, NoEncontrado, ParametroInvalido
from cnbv.transporte import ArchivoRemoto, Transporte, contexto_tls, escribir_atomico, validar_url
from conftest import SitioCNBV, comprimir

URL = "https://www.cnbv.gob.mx/prueba.bin"


@pytest.fixture
def transporte(sitio: SitioCNBV, configuracion: Configuracion) -> Transporte:
    return Transporte(configuracion)


@pytest.mark.parametrize(
    "url",
    [
        "http://www.cnbv.gob.mx/",
        "https://ejemplo.com/",
        "https://cnbv.gob.mx.ejemplo.com/",
        "https://falsocnbv.gob.mx/",
        "https://www.cnbv.gob.mx@ejemplo.com/",
        "file:///etc/passwd",
    ],
)
def test_solo_se_conecta_a_la_cnbv_por_https(url: str) -> None:
    with pytest.raises(ParametroInvalido):
        validar_url(url)


def test_una_redireccion_no_puede_salir_del_dominio(sitio: SitioCNBV, transporte: Transporte) -> None:
    sitio.fallas = [httpx.Response(302, headers={"Location": "https://ejemplo.com/"})]
    with pytest.raises(ParametroInvalido, match=r"ejemplo\.com"):
        transporte.pedir("GET", URL)
    assert sitio.pedidas("ejemplo.com") == 0


def test_el_contexto_tls_verifica_siempre_hasta_una_raiz() -> None:
    contexto = contexto_tls()
    assert contexto.verify_mode is ssl.CERT_REQUIRED
    assert contexto.check_hostname
    assert not contexto.verify_flags & ssl.VERIFY_X509_PARTIAL_CHAIN
    emisores = {dict(x[0] for x in c["subject"]).get("commonName") for c in contexto.get_ca_certs()}
    assert any("GlobalSign" in (e or "") for e in emisores)


def test_reintenta_las_fallas_pasajeras(sitio: SitioCNBV, transporte: Transporte) -> None:
    sitio.publicar(URL, b"contenido")
    sitio.fallas = [
        httpx.Response(503),
        httpx.ConnectTimeout("lento"),
        httpx.Response(429, headers={"Retry-After": "2"}),
    ]
    assert transporte.pedir("GET", URL).content == b"contenido"
    assert sitio.pedidas(URL) == 4


def test_se_rinde_con_un_error_que_explica_que_paso(sitio: SitioCNBV, transporte: Transporte) -> None:
    sitio.fallas = [httpx.Response(503)] * 4
    with pytest.raises(FuenteNoDisponible, match="503"):
        transporte.pedir("GET", URL)
    sitio.fallas = [httpx.ReadTimeout("lento")] * 4
    with pytest.raises(FuenteNoDisponible, match="tras 4 intentos"):
        transporte.pedir("GET", URL)


def test_no_reintenta_lo_que_no_existe_ni_lo_rechazado(sitio: SitioCNBV, transporte: Transporte) -> None:
    with pytest.raises(NoEncontrado):
        transporte.pedir("GET", URL)
    sitio.fallas = [httpx.Response(403)]
    with pytest.raises(FuenteNoDisponible, match="403"):
        transporte.pedir("GET", URL)
    assert sitio.pedidas(URL) == 2


def test_corta_la_descarga_que_pasa_del_tope(sitio: SitioCNBV, transporte: Transporte, tmp_path: Path) -> None:
    sitio.publicar(URL, b"x" * 2_000_000)
    with pytest.raises(LimiteExcedido):
        transporte.descargar(URL, tmp_path / "salida.bin", maximo_mb=1)
    assert not (tmp_path / "salida.bin").exists()


def test_json_que_no_es_json(sitio: SitioCNBV, transporte: Transporte) -> None:
    sitio.publicar(URL, b"<html>")
    with pytest.raises(FormatoInesperado):
        transporte.json(URL)


def test_lee_un_zip_remoto_sin_bajarlo_completo(sitio: SitioCNBV, transporte: Transporte) -> None:
    grande = bytes(range(256)) * 20_000
    contenido = io.BytesIO()
    with zipfile.ZipFile(contenido, "w") as z:
        z.writestr("grande.csv", grande)
        z.writestr("chico.csv", b"a,b\n1,2\n")
    sitio.publicar(URL, contenido.getvalue())
    remoto = ArchivoRemoto(transporte, URL)
    with zipfile.ZipFile(remoto) as z:
        assert z.read("chico.csv") == b"a,b\n1,2\n"
        parcial = sitio.bytes_entregados
        assert z.read("grande.csv") == grande
    assert remoto.metadatos.etag == '"1"'
    assert parcial < len(grande) / 3


def test_se_detiene_si_el_archivo_cambia_a_media_lectura(sitio: SitioCNBV, transporte: Transporte) -> None:
    sitio.publicar(URL, comprimir({"a.csv": b"x"}))
    remoto = ArchivoRemoto(transporte, URL)
    sitio.publicar(URL, comprimir({"a.csv": b"y"}), etag='"2"')
    with pytest.raises(FuenteNoDisponible, match="cambió mientras"):
        remoto.read(10)


def test_la_cache_entrega_la_copia_vencida_solo_si_la_fuente_no_responde(tmp_path: Path) -> None:
    from datetime import timedelta

    cache = Cache(tmp_path)

    def caida() -> str:
        raise FuenteNoDisponible("caída")

    def cambiada() -> str:
        raise FormatoInesperado("cambió")

    with pytest.raises(FuenteNoDisponible):
        cache.obtener("a", timedelta(0), caida)
    primera = cache.obtener("a", timedelta(0), lambda: "valor")
    copia = cache.obtener("a", timedelta(0), caida)
    assert (copia.valor, copia.consultado) == ("valor", primera.consultado)
    with pytest.raises(FormatoInesperado):  # Un cambio de formato no se esconde detrás de la copia.
        cache.obtener("a", timedelta(0), cambiada)
    assert cache.obtener("a", timedelta(days=1), caida).valor == "valor"


def test_escritura_atomica_no_deja_restos(tmp_path: Path) -> None:
    destino = tmp_path / "carpeta" / "archivo.bin"
    escribir_atomico(destino, b"uno")
    with pytest.raises(TypeError):
        escribir_atomico(destino, "texto")  # type: ignore[arg-type]
    assert destino.read_bytes() == b"uno"
    assert [p.name for p in destino.parent.iterdir()] == ["archivo.bin"]
