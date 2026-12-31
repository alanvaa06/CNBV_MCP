from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from cnbv import CNBV, __version__
from cnbv.cli import app
from conftest import SitioCNBV

SERIES = "banca_multiple.series"


@pytest.fixture
def cnbv_cli(sitio: SitioCNBV, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    monkeypatch.setenv("CNBV_DIRECTORIO", str(tmp_path / "cnbv"))
    monkeypatch.setenv("CNBV_SOLICITUDES_POR_SEGUNDO", "0")
    monkeypatch.setenv("COLUMNS", "200")

    def correr(*argumentos: str) -> Result:
        return CliRunner().invoke(app, list(argumentos))

    return correr


def test_version(cnbv_cli) -> None:  # type: ignore[no-untyped-def]
    assert __version__ in cnbv_cli("--version").output


def test_sincronizar_consultar_y_exportar(cnbv_cli, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    r = cnbv_cli("sincronizar", SERIES)
    assert r.exit_code == 0, r.output
    r = cnbv_cli("--json", "datos", "serie", SERIES, "-c", "Activo", "-i", "bbva", "--ultimos", "1")
    assert json.loads(r.stdout)["series"][0]["puntos"][0]["valor"] == 3995477017349.58
    r = cnbv_cli("datos", "comparar", SERIES, "Activo")
    assert "BBVA México" in r.output
    destino = tmp_path / "salida.csv"
    r = cnbv_cli("datos", "exportar", SERIES, str(destino))
    assert r.exit_code == 0, r.output
    with destino.open(encoding="utf-8", newline="") as archivo:
        assert sum(1 for _ in csv.DictReader(archivo)) == 360
    assert json.loads(cnbv_cli("--json", "estado").stdout)["conjuntos_en_disco"] == [SERIES]


def test_emisoras_normas_y_registro(cnbv_cli) -> None:  # type: ignore[no-untyped-def]
    for argumentos, esperado in (
        (("emisoras", "buscar", "walmex"), "Wal-Mart de México"),
        (("emisoras", "envios", "WALMEX", "--tipo", "trimestral"), "477395"),
        (("normas", "lista", "mercado de valores"), "LMV"),
        (("normas", "leer", "norma-633"), "tarjetas de crédito"),
        (("entidades", "bbva"), "040012"),
        (("sanciones", "fondeadora"), "FONDEADORA"),
        (("publicaciones", "icap"), "ICAP_SOFIPOS_202610.pdf"),
        (("glosario", "crediticia"), "colocación de los recursos"),
    ):
        r = cnbv_cli(*argumentos)
        assert r.exit_code == 0, (argumentos, r.output)
        assert esperado in r.output, (argumentos, r.output)


def test_un_error_sale_con_codigo_1_y_su_sugerencia(cnbv_cli) -> None:  # type: ignore[no-untyped-def]
    r = cnbv_cli("datos", "conceptos", "banca_multiple.serie")
    assert r.exit_code == 1
    assert SERIES in r.output
    assert "Traceback" not in r.output


def test_el_cliente_se_puede_usar_como_contexto(cnbv: CNBV) -> None:
    assert cnbv.estado().conjuntos_disponibles == 86
