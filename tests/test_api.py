from __future__ import annotations

from collections.abc import Iterator
from io import BytesIO

import httpx
import pyarrow.parquet as pq
import pytest
from fastapi.testclient import TestClient

from cnbv import CNBV
from cnbv.api import crear_api
from conftest import SitioCNBV

SERIES = "/v1/datos/conjuntos/banca_multiple.series"


@pytest.fixture
def api(cnbv: CNBV) -> Iterator[TestClient]:
    with TestClient(crear_api(cnbv), raise_server_exceptions=False) as cliente:
        yield cliente


def test_openapi_describe_todas_las_rutas(api: TestClient) -> None:
    documento = api.get("/openapi.json").json()
    operaciones = [(r, m, o) for r, metodos in documento["paths"].items() for m, o in metodos.items()]
    assert len(operaciones) == 37
    for ruta, metodo, operacion in operaciones:
        assert operacion.get("description") or operacion.get("summary"), ruta
        assert ruta.startswith("/v1/"), ruta
        if not ruta.endswith("/archivo"):
            assert operacion["responses"]["200"]["content"]["application/json"]["schema"], (metodo, ruta)


def test_series(api: TestClient) -> None:
    parametros = {"concepto": ["activo total", "ROE"], "institucion": "bbva", "ultimos": 2}
    r = api.get(f"{SERIES}/series", params=parametros)
    assert r.status_code == 200
    cuerpo = r.json()
    assert cuerpo["series"][0]["puntos"][-1] == {"periodo": "2026-10", "valor": 3995477017349.58, "publicados": None}
    assert cuerpo["fuente"]["url"].startswith("https://portafolioinfdoctos.cnbv.gob.mx/")
    assert cuerpo["fuente"]["actualizado"]


@pytest.mark.parametrize(
    "ruta",
    [
        "/v1/estado",
        "/v1/datos/conjuntos?sector=itf",
        SERIES,
        f"{SERIES}/conceptos?texto=morosidad",
        f"{SERIES}/instituciones",
        f"{SERIES}/comparacion?concepto=Activo",
        "/v1/datos/conjuntos/vivienda.historico/dimensiones/institucion",
        "/v1/emisoras?texto=walmex",
        "/v1/emisoras/WALMEX",
        "/v1/emisoras/valores?emisora=WALMEX",
        "/v1/emisoras/envios?emisora=WALMEX&tipo=trimestral",
        "/v1/emisoras/envios/468741",
        "/v1/emisoras/envios/468741/estados?estado=210000",
        "/v1/fondos/documentos?fondo=%2BTASA",
        "/v1/fondos/documentos/17656-23704-022-29a947/texto",
        "/v1/normas?texto=credito",
        "/v1/normas/norma-633",
        "/v1/normas/norma-633/texto",
        "/v1/normas/norma-633/historial",
        "/v1/normas/busqueda?consulta=tarjetas&documento=norma-633",
        "/v1/entidades?texto=bbva",
        "/v1/entidades/040012",
        "/v1/sanciones?ordenar_por=monto",
        "/v1/publicaciones?texto=icap",
        "/v1/glosario?texto=credito",
    ],
)
def test_cada_consulta_responde(api: TestClient, ruta: str) -> None:
    r = api.get(ruta)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/json"
    assert r.json()


def test_tabla_y_sincronizacion(api: TestClient) -> None:
    r = api.post("/v1/datos/conjuntos/vivienda.historico/sincronizacion")
    assert r.json()["actualizado"] is True
    r = api.post(
        "/v1/datos/conjuntos/vivienda.historico/tabla", json={"agrupar": ["institucion"], "medidas": ["saldo"]}
    )
    assert {"periodo", "institucion", "saldo"} <= set(r.json()["filas"][0])
    assert api.post("/v1/normas/sincronizacion").json()["documentos"] == 1


def test_descargas(api: TestClient) -> None:
    api.post(f"{SERIES}/sincronizacion")
    r = api.get(f"{SERIES}/archivo")
    assert "banca_multiple.series.datos.parquet" in r.headers["content-disposition"]
    assert pq.read_table(BytesIO(r.content)).num_rows == 360
    r = api.get("/v1/normas/norma-633/archivo")
    assert r.content.startswith(b"%PDF-")
    r = api.get("/v1/emisoras/envios/468741/archivo")
    assert "ifrsxbrl_WALMEX_2026-2.zip" in r.headers["content-disposition"]
    r = api.get("/v1/fondos/documentos/17656-23704-022-29a947/archivo")
    assert len(r.content) == round(1123.89 * 1024)


@pytest.mark.parametrize(
    ("ruta", "estado", "tipo"),
    [
        ("/v1/datos/conjuntos/nada", 404, "no_encontrado"),
        (f"{SERIES}/series", 422, "parametro_invalido"),
        (f"{SERIES}/series?concepto=Activo&institucion=bbva&desde=ayer", 422, "parametro_invalido"),
        ("/v1/sanciones?limite=100000", 422, "parametro_invalido"),
        ("/v1/entidades/999999", 404, "no_encontrado"),
        ("/v1/normas/busqueda?consulta=tarjetas", 409, "datos_no_sincronizados"),
        ("/v1/no/existe", 404, "http"),
    ],
)
def test_errores_en_formato_de_problema(api: TestClient, ruta: str, estado: int, tipo: str) -> None:
    r = api.get(ruta)
    assert (r.status_code, r.headers["content-type"]) == (estado, "application/problem+json")
    problema = r.json()
    assert (problema["type"], problema["status"]) == (tipo, estado)
    assert problema["detail"]


def test_la_caida_de_la_cnbv_es_un_503(api: TestClient, sitio: SitioCNBV) -> None:
    sitio.fallas = [httpx.Response(503)] * 4
    r = api.get("/v1/sanciones")
    assert (r.status_code, r.json()["type"]) == (503, "fuente_no_disponible")
