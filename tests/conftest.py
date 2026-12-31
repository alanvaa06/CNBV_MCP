"""Sitio de la CNBV simulado con recortes de sus archivos reales.

El paquete corre completo, desde la solicitud HTTP hasta la respuesta: solo se sustituye la red.
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path
from urllib.parse import parse_qs, unquote

import httpx
import pytest

from cnbv import CNBV, Configuracion

RECURSOS = Path(__file__).parent / "recursos"
INSUMOS = "https://portafolioinfdoctos.cnbv.gob.mx/Documentacion/minfo/"
TAXONOMIA = "https://taxonomiasxbrl.cnbv.gob.mx/prueba/entrada.xsd"
MODIFICADO = "Mon, 07 Dec 2026 18:00:00 GMT"


def recurso(ruta: str) -> bytes:
    return (RECURSOS / ruta).read_bytes()


def comprimir(miembros: dict[str, bytes]) -> bytes:
    salida = io.BytesIO()
    with zipfile.ZipFile(salida, "w", zipfile.ZIP_DEFLATED) as z:
        for nombre, contenido in miembros.items():
            z.writestr(nombre, contenido)
    return salida.getvalue()


class SitioCNBV:
    """Responde como los servidores de la CNBV y lleva la cuenta de lo que se le pide."""

    def __init__(self) -> None:
        self.solicitudes: list[tuple[str, str]] = []
        self.bytes_entregados = 0
        self.archivos: dict[str, tuple[bytes, str]] = {}
        self.rutas: dict[str, Callable[[httpx.Request], httpx.Response]] = {}
        self.fallas: list[httpx.Response | Exception] = []
        """Lo que se responde primero, en orden, antes de atender con normalidad."""

        carpeta = INSUMOS + "CSV/"
        self.publicar(
            carpeta + "series_historicas/BM/sh_datos_csv_40.zip",
            comprimir({"sh_datos_40.csv": recurso("series/sh_datos_40.csv")}),
        )
        for nombre in ("cat_conceptos_40.csv", "cat_instituciones_40.csv"):
            self.publicar(f"{carpeta}series_historicas/BM/{nombre}", recurso(f"series/{nombre}"))
        self.publicar(
            carpeta + "CDATOS/85/sh_datos_csv_85_i.zip",
            comprimir({r.name: r.read_bytes() for r in sorted((RECURSOS / "analisis").iterdir())}),
        )
        self.publicar(
            carpeta + "Vivienda/Historico.zip",
            comprimir({r.name: r.read_bytes() for r in sorted((RECURSOS / "tablas").iterdir())}),
        )
        self._publicar_sharepoint()
        self._publicar_registro()
        self._publicar_stiv()

    def publicar(self, url: str, contenido: bytes, etag: str = '"1"') -> None:
        self.archivos[url] = (contenido, etag)

    def pedidas(self, parte: str) -> int:
        return sum(parte in url for _, url in self.solicitudes)

    def atender(self, solicitud: httpx.Request) -> httpx.Response:
        url = unquote(str(solicitud.url))
        self.solicitudes.append((solicitud.method, url))
        if self.fallas:
            falla = self.fallas.pop(0)
            if isinstance(falla, Exception):
                raise falla
            return falla
        sin_consulta = url.split("?")[0]
        if sin_consulta in self.rutas:
            return self.rutas[sin_consulta](solicitud)
        if url not in self.archivos:
            return httpx.Response(404)
        contenido, etag = self.archivos[url]
        encabezados = {"ETag": etag, "Last-Modified": MODIFICADO}
        rango = solicitud.headers.get("Range")
        if not rango:
            return httpx.Response(200, headers=encabezados, content=contenido)
        inicio, _, fin = rango.removeprefix("bytes=").partition("-")
        tramo = contenido[int(inicio) : int(fin) + 1]
        self.bytes_entregados += len(tramo)
        encabezados["Content-Range"] = f"bytes {inicio}-{fin}/{len(contenido)}"
        return httpx.Response(206, headers=encabezados, content=tramo)

    def _publicar_sharepoint(self) -> None:
        def entregar(nombre: str) -> Callable[[httpx.Request], httpx.Response]:
            return lambda _: httpx.Response(
                200, headers={"Content-Type": "application/json"}, content=recurso(f"sitios/{nombre}")
            )

        carpeta = "/_api/web/GetFolderByServerRelativeUrl('/{}')/Files"
        for sitio, biblioteca, nombre in (
            ("www", "Normatividad", "normatividad.json"),
            ("www", "Resoluciones Modificatorias", "reformas.json"),
            ("www", "Anexos", "anexos.json"),
            ("portafolioinfo", "PortafolioInformacion", "publicaciones.json"),
        ):
            self.rutas[f"https://{sitio}.cnbv.gob.mx{carpeta.format(biblioteca)}"] = entregar(nombre)
        self.rutas["https://portafolioinfo.cnbv.gob.mx/_api/web/lists/getByTitle('Glosario')/items"] = entregar(
            "glosario.json"
        )
        self.publicar("https://www.cnbv.gob.mx/Normatividad/CIRCULAR 10-82.pdf", recurso("sitios/circular_10-82.pdf"))

    def _publicar_registro(self) -> None:
        relleno = "".join(
            f'<tr id="GridViewEntidad_DXDataRow{n}"><td></td><td>CENTRO CAMBIARIO DE PRUEBA {n}</td><td></td>'
            f'<td>CENTROS CAMBIARIOS</td><td><a href="/DetalleEntidad?q={n}">DETALLE</a></td></tr>'
            for n in range(9000, 10_000)
        )
        relleno += (
            '<tr id="GridViewEntidad_DXDataRow10000"><td>053380</td>'
            "<td>+TASA, S.A. DE C.V. FONDO DE INVERSIÓN EN INSTRUMENTOS DE DEUDA</td><td>+TASA</td>"
            "<td>FONDOS DE INVERSIÓN EN INSTRUMENTOS DE DEUDA</td>"
            '<td><a href="/DetalleEntidad?q=0">DETALLE</a></td></tr>'
        )
        padron = recurso("sitios/padron.html").decode().replace("</table>", relleno + "</table>")
        self.rutas["https://pes.cnbv.gob.mx/Consulta/ConsultaEntidad"] = lambda _: httpx.Response(200, text=padron)
        self.rutas["https://pes.cnbv.gob.mx/DetalleEntidad"] = lambda _: httpx.Response(
            200,
            text="<html><h2>040012</h2><script>var tenedora = 'GRUPO FINANCIERO BBVA M&#201;XICO, S.A. DE C.V.';\n"
            "var grupofinanciero = '';\nvar federacion = '';</script></html>",
        )
        self.publicar("https://sanciones.cnbv.gob.mx/data/sanciones.json", recurso("sitios/sanciones.json"))

    def _publicar_stiv(self) -> None:
        base = "https://stivconsultasexternas.cnbv.gob.mx/"

        def pagina(nombre: str) -> httpx.Response:
            return httpx.Response(200, content=recurso(f"stiv/{nombre}"))

        def informacion(solicitud: httpx.Request) -> httpx.Response:
            if solicitud.method == "GET":
                return pagina("informacion.html")
            campos = {k: v[0] for k, v in parse_qs(solicitud.content.decode(), keep_blank_values=True).items()}
            parametro = campos.get("__CALLBACKPARAM", "")
            if campos.get("__CALLBACKID", "").endswith("callbackPanel"):
                return pagina("envio_468741.txt" if parametro == "c0:468741" else "vacio.txt")
            if "GridViewResultados" in campos.get("__CALLBACKID", ""):
                assert parametro.endswith("GOTOPAGE1|1;"), parametro
                return pagina("pagina_2.txt")
            assert campos["ctl00_DefaultPlaceholder_ComboEmisoras_VI"] == "258"
            return pagina("informacion_walmex.html")

        adjunto = httpx.Response(
            200,
            headers={"Content-Disposition": "attachment; filename=ifrsxbrl_WALMEX_2026-2.zip"},
            content=comprimir({"ifrsxbrl_WALMEX_2026-2.xbrl": recurso("xbrl/reporte.xbrl")}),
        )

        def fondos(solicitud: httpx.Request) -> httpx.Response:
            if solicitud.method == "GET":
                return pagina("fondos.html")
            campos = {k: v[0] for k, v in parse_qs(solicitud.content.decode(), keep_blank_values=True).items()}
            evento = campos["__EVENTTARGET"].removeprefix("ctl00$DefaultPlaceholder$")
            if evento == "ComboFondo":
                assert campos["ctl00_DefaultPlaceholder_ComboFondo_VI"] == "17656"
                return pagina("fondos_tasa.html")
            if evento == "TablaDocumentos":
                assert campos["__EVENTARGUMENT"] == "8|GOTOPAGE1|1"
                segunda = recurso("stiv/fondos.html").decode().replace("Página 1 de", "Página 2 de")
                return httpx.Response(200, text=segunda)
            # Como STIV: entrega el documento del renglón seleccionado, y si no hay ninguno, el primero.
            elegido = int(campos["ctl00$DefaultPlaceholder$TablaDocumentos$DXFocusedRowInput"] or 0)
            kb = [641.20, 1123.89, 462.67, 3130.04, 6969.97, 89.31][elegido]
            previo, sep, final = recurso("sitios/circular_10-82.pdf").rpartition(b"startxref")
            previo = b"Content-type: application/pdf" + previo + b"%"
            relleno = b"x" * (round(kb * 1024) - len(previo) - len(sep) - len(final) - 1)
            return httpx.Response(
                200,
                headers={"Content-Disposition": f"attachment; filename=documento {elegido}..pdf"},
                content=previo + relleno + b"\n" + sep + final,
            )

        def segun_metodo(consulta: str, resultado: str) -> Callable[[httpx.Request], httpx.Response]:
            return lambda s: pagina(consulta if s.method == "GET" else resultado)

        self.rutas |= {
            base + "ConsultaInformacionEmisoras.aspx": informacion,
            base + "ConsultaRegistro.aspx": segun_metodo("registro.html", "registro_walmex.html"),
            base + "ConsultaValores.aspx": segun_metodo("valores.html", "valores_walmex.html"),
            base + "ConsultaProspectoFondo.aspx": fondos,
            base + "DatosEmisora.aspx": lambda _: pagina("datos_walmex.html"),
            base + "ConsultaRegistroEmisora.aspx": lambda _: pagina("inscripciones_walmex.html"),
            base + "Detalle.aspx": lambda s: pagina("detalle_468741.html") if s.method == "GET" else adjunto,
        }
        for ruta in ("entrada.xsd", "pre.xml", "lab_es.xml"):
            self.publicar(TAXONOMIA.rsplit("/", 1)[0] + "/" + ruta, recurso(f"xbrl/{ruta}"))


@pytest.fixture
def sitio(monkeypatch: pytest.MonkeyPatch) -> SitioCNBV:
    """Sustituye la red por el sitio simulado. Las esperas entre reintentos no duermen."""
    simulado = SitioCNBV()
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda _, solicitud: simulado.atender(solicitud))
    monkeypatch.setattr("cnbv.transporte.time.sleep", lambda _: None)
    return simulado


@pytest.fixture
def configuracion(tmp_path: Path) -> Configuracion:
    return Configuracion(directorio=tmp_path / "cnbv", solicitudes_por_segundo=0, descarga_automatica_mb=200)


@pytest.fixture
def cnbv(sitio: SitioCNBV, configuracion: Configuracion) -> Iterator[CNBV]:
    with CNBV(configuracion) as cliente:
        yield cliente
