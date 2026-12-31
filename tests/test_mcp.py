from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp import Client, StdioServerParameters

from cnbv import CNBV
from cnbv.emisoras.modelos import ColumnaEstado, EstadoFinanciero, RenglonEstado
from cnbv.errores import ParametroInvalido
from cnbv.servidor_mcp import SUPERFICIES, _ajustar, crear_servidor
from conftest import SitioCNBV

SERIES = "banca_multiple.series"


def con_cliente(servidor: Any, *llamadas: tuple[str, dict[str, Any]]) -> list[Any]:
    async def correr() -> list[Any]:
        async with Client(servidor) as cliente:
            return [await cliente.call_tool(nombre, argumentos) for nombre, argumentos in llamadas]

    return anyio.run(correr)


def herramientas(servidor: Any) -> list[Any]:
    async def correr() -> list[Any]:
        async with Client(servidor) as cliente:
            return (await cliente.list_tools()).tools

    return anyio.run(correr)


def test_las_herramientas_estan_descritas_y_tipadas(cnbv: CNBV) -> None:
    lista = herramientas(crear_servidor(cnbv))
    assert len(lista) == 23
    for h in lista:
        assert h.description, h.name
        assert len(h.description) >= 40, h.name
        assert h.output_schema, h.name
        assert h.annotations.read_only_hint is (h.name != "descargar_conjunto")
        assert h.annotations.destructive_hint is not True
        for nombre, parametro in h.input_schema.get("properties", {}).items():
            assert parametro.get("description") or parametro.get("enum") or nombre in ("limite", "desplazamiento"), (
                f"{h.name}.{nombre} no está descrito"
            )


def test_se_puede_exponer_una_sola_superficie(cnbv: CNBV) -> None:
    nombres = {h.name for h in herramientas(crear_servidor(cnbv, superficies=["normatividad"]))}
    assert "buscar_en_normas" in nombres
    assert "consultar_serie" not in nombres
    por_superficie = [{h.name for h in herramientas(crear_servidor(cnbv, superficies=[s]))} for s in SUPERFICIES]
    assert len(set().union(*por_superficie)) == 23
    with pytest.raises(ParametroInvalido, match="deportes"):
        crear_servidor(cnbv, superficies=["deportes"])


def test_cada_herramienta_responde(cnbv: CNBV) -> None:
    llamadas: list[tuple[str, dict[str, Any]]] = [
        ("buscar_conjuntos", {"texto": "vivienda"}),
        ("descargar_conjunto", {"conjunto": SERIES}),
        ("describir_conjunto", {"conjunto": SERIES}),
        ("explorar_conjunto", {"conjunto": SERIES, "lista": "conceptos", "texto": "morosidad"}),
        ("consultar_serie", {"conjunto": SERIES, "conceptos": ["Activo"], "instituciones": ["bbva"], "ultimos": 2}),
        ("comparar_instituciones", {"conjunto": SERIES, "concepto": "Activo"}),
        ("consultar_tabla", {"conjunto": "vivienda.historico", "agrupar": ["institucion"], "medidas": ["saldo"]}),
        ("consultar_emisora", {"emisora": "WALMEX"}),
        ("buscar_valores", {"emisora": "WALMEX"}),
        ("listar_envios", {"emisora": "WALMEX", "tipo": "trimestral"}),
        ("estados_financieros", {"id_envio": "468741", "estados": ["210000"]}),
        ("buscar_prospectos", {"fondo": "+TASA"}),
        ("leer_prospecto", {"id_documento": "17656-23704-022-29a947"}),
        ("listar_normas", {"texto": "mercado de valores"}),
        ("describir_norma", {"documento": "norma-633"}),
        ("buscar_en_normas", {"consulta": "tarjetas de crédito", "documento": "norma-633"}),
        ("leer_norma", {"documento": "norma-633"}),
        ("buscar_entidades", {"texto": "bbva"}),
        ("buscar_sanciones", {"texto": "fondeadora"}),
        ("buscar_publicaciones", {"texto": "icap"}),
        ("consultar_glosario", {"texto": "crediticia"}),
    ]
    for (nombre, _), r in zip(llamadas, con_cliente(crear_servidor(cnbv), *llamadas), strict=True):
        assert not r.is_error, (nombre, r.content[0].text)
        assert json.loads(r.content[0].text) == r.structured_content, nombre


def test_lo_que_falta_llega_como_null_con_su_explicacion(cnbv: CNBV) -> None:
    argumentos = {
        "conjunto": "uniones_credito.analisis",
        "conceptos": ["160102000000"],
        "instituciones": ["Agrícola yaqui"],
        "desde": "2017-07",
        "hasta": "2017-07",
    }
    [r] = con_cliente(crear_servidor(cnbv), ("consultar_serie", argumentos))
    texto = r.content[0].text
    assert "null" in texto
    assert "23737238" in texto
    assert "26366063" in texto
    assert r.structured_content["fuente"]["url"].startswith("https://")


def test_los_errores_llegan_al_modelo_con_la_sugerencia(cnbv: CNBV) -> None:
    ambigua, inexistente, sin_indice = con_cliente(
        crear_servidor(cnbv),
        ("consultar_serie", {"conjunto": SERIES, "conceptos": ["IMO"], "instituciones": ["bbva"]}),
        ("describir_conjunto", {"conjunto": "banca_multiple.serie"}),
        ("buscar_en_normas", {"consulta": "tarjetas"}),
    )
    assert ambigua.is_error
    assert "40200017" in ambigua.content[0].text
    assert inexistente.is_error
    assert SERIES in inexistente.content[0].text
    assert sin_indice.is_error
    assert "descargar_conjunto" in sin_indice.content[0].text


def test_buscar_conjuntos_nunca_deja_sin_salida(cnbv: CNBV) -> None:
    [r] = con_cliente(crear_servidor(cnbv), ("buscar_conjuntos", {"sector": "itf", "texto": "panadería"}))
    assert r.structured_content["conjuntos"]
    assert "panadería" in r.structured_content["aviso"]


@pytest.mark.parametrize(("columnas", "largo"), [(60, 10), (1, 3_000), (3, 2_000)])
def test_un_estado_enorme_se_ajusta_al_espacio(columnas: int, largo: int) -> None:
    estado = EstadoFinanciero(
        clave="800001",
        titulo="Desglose de créditos",
        columnas=[ColumnaEstado(fin=date(2026, 9, 30), dimensiones={"Banco": f"Banco {n}"}) for n in range(columnas)],
        renglones=[
            RenglonEstado(concepto=f"p:C{n}", etiqueta=f"Concepto {n}", nivel=1, valores=["x" * largo] * columnas)
            for n in range(100)
        ],
        columnas_totales=columnas + 40,
        siguiente_columna=columnas + 1,
    )
    compacto = _ajustar(estado, "MXN", 1, 40_000)
    assert len(compacto.model_dump_json()) <= 40_000
    assert len(compacto.filas) == 100
    # Lo que se quitó se puede pedir.
    assert compacto.siguiente_columna == len(compacto.columnas) + 1
    assert "columnas: sigue con `desde_columna`" in (compacto.omitidos or "")
    if largo > 1_000:
        assert "completos en leer_envio" in (compacto.omitidos or "")


def test_por_stdio_con_el_programa_instalado(cnbv: CNBV, sitio: SitioCNBV, tmp_path: Path) -> None:
    """Proceso aparte, como lo arranca un cliente de MCP. No usa la red: el conjunto ya está en disco."""
    cnbv.sincronizar(SERIES)
    servidor = StdioServerParameters(
        command=sys.executable, args=["-m", "cnbv", "mcp"], env={"CNBV_DIRECTORIO": str(cnbv.configuracion.directorio)}
    )
    [r] = con_cliente(
        servidor,
        ("consultar_serie", {"conjunto": SERIES, "conceptos": ["Activo"], "instituciones": ["bbva"], "ultimos": 1}),
    )
    assert not r.is_error, r.content[0].text
    assert "3995477017349.58" in r.content[0].text
