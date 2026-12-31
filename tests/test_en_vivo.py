"""Verificación contra los servidores reales de la CNBV: `pytest -m en_vivo`.

Comprueba lo que un simulador no puede: que las fuentes siguen donde estaban, con el formato que el paquete espera.
"""

from __future__ import annotations

import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import anyio
import httpx
import pytest
from mcp import Client

from cnbv import CNBV, Configuracion

pytestmark = pytest.mark.en_vivo


@pytest.fixture(scope="module")
def directorio(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("cnbv")


@pytest.fixture(scope="module")
def cnbv(directorio: Path) -> Iterator[CNBV]:
    with CNBV(Configuracion(directorio=directorio)) as cliente:
        yield cliente


@pytest.mark.parametrize("conjunto", ["banca_multiple.capitalizacion", "itf.analisis", "sofipo.r04a_419"])
def test_series(cnbv: CNBV, conjunto: str) -> None:
    estado = cnbv.datos.sincronizar(conjunto)
    assert estado.renglones > 1_000
    concepto = next(c for c in cnbv.datos.conceptos(conjunto, limite=200).conceptos if c.ultimo_periodo)
    r = cnbv.datos.comparar(conjunto, concepto.id)
    assert r.instituciones
    assert not cnbv.datos.sincronizar(conjunto).actualizado


def test_tabla(cnbv: CNBV) -> None:
    r = cnbv.datos.tabla("vivienda.historico", agrupar=["institucion"], medidas=["saldo"], limite=5)
    assert r.filas[0]["saldo"] > 1e9


def test_emisora_con_reporte_xbrl(cnbv: CNBV) -> None:
    assert len(cnbv.emisoras.catalogo()) > 1_000
    assert cnbv.emisoras.ficha("WALMEX").inscripciones
    r = cnbv.emisoras.reporte("WALMEX", trimestre="2026-2", estados=["210000"])
    assert str(r.fecha_cierre) == "2026-06-30"
    totales = {x.etiqueta: x.valores[0] for x in r.estados[0].renglones if x.valores}
    activos, pasivos, capital = (totales[e] for e in ("Total de activos", "Total pasivos", "Total de capital contable"))
    assert activos == pasivos + capital  # type: ignore[operator]


def test_fondos(cnbv: CNBV) -> None:
    documentos = cnbv.fondos.documentos("+TASA").documentos
    dici = next(d for d in documentos if d.tipo.startswith("Documento de Información Clave"))
    assert dici.id
    assert "+TASA" in cnbv.fondos.leer(dici.id).contenido.texto


def test_normatividad(cnbv: CNBV) -> None:
    r = cnbv.normatividad.leer("CUB", "2 Bis 5")
    assert "Artículo 2 Bis 5" in r.seccion
    assert "Índice de Capitalización" in r.texto or "índice de capitalización" in r.texto.lower()
    assert cnbv.normatividad.buscar("eventos relevantes", documento="CUE").hallazgos


def test_registro_publicaciones_y_glosario(cnbv: CNBV) -> None:
    assert cnbv.registro.entidades().pagina.total > 4_000
    assert cnbv.registro.entidad("040012").nombre_corto
    assert cnbv.registro.sanciones().pagina.total > 8_000
    reciente = cnbv.publicaciones.buscar("icap sofipos").publicaciones[0]
    assert cnbv.publicaciones.leer(reciente.id).contenido.texto
    assert cnbv.glosario.consultar().pagina.total > 300


@pytest.fixture(scope="module")
def servidor(directorio: Path, cnbv: CNBV) -> Iterator[dict[str, str]]:
    """La API y el servidor MCP como procesos aparte, igual que en producción."""
    cnbv.datos.sincronizar("banca_multiple.capitalizacion")
    direcciones, procesos = {}, []
    for nombre, opciones in (("api", ["api"]), ("mcp", ["mcp", "--transporte", "http"])):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            puerto = s.getsockname()[1]
        entorno = {"CNBV_DIRECTORIO": str(directorio), "PATH": "/usr/bin:/bin"}
        procesos.append(
            subprocess.Popen([sys.executable, "-m", "cnbv", *opciones, "--puerto", str(puerto)], env=entorno)
        )
        direcciones[nombre] = f"http://127.0.0.1:{puerto}"
        for _ in range(100):
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", puerto)) == 0:
                    break
            time.sleep(0.1)
    yield direcciones
    for p in procesos:
        p.terminate()
        p.wait(10)


def test_api_servida(servidor: dict[str, str]) -> None:
    with httpx.Client(base_url=servidor["api"], trust_env=False, timeout=60) as api:
        assert api.get("/salud").json()["estado"] == "ok"
        r = api.get("/v1/datos/conjuntos/banca_multiple.capitalizacion/conceptos", params={"texto": "icap"})
        assert r.json()["conceptos"]


def test_mcp_por_http(servidor: dict[str, str]) -> None:
    async def correr() -> None:
        async with Client(servidor["mcp"] + "/mcp") as cliente:
            assert len((await cliente.list_tools()).tools) == 21
            r = await cliente.call_tool("describir_conjunto", {"conjunto": "banca_multiple.capitalizacion"})
            assert not r.is_error
            assert r.structured_content["id"] == "banca_multiple.capitalizacion"

    anyio.run(correr)
