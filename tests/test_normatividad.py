from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from cnbv import CNBV
from cnbv.errores import DatosNoSincronizados, NoEncontrado, ParametroInvalido
from cnbv.normatividad.busqueda import expresion, interpretar, ordenar
from cnbv.normatividad.indice import Indice
from cnbv.normatividad.segmentos import clave_articulo, fecha_de, segmentar
from conftest import SitioCNBV

NORMA = [
    """DISPOSICIONES DE PRUEBA
TITULO PRIMERO
Disposiciones preliminares
Capítulo I
Definiciones
Artículo 1.- Para efectos de estas disposiciones se entenderá por capital neto el que corresponda conforme al
artículo 2 siguiente.
(1) Artículo 2 Bis 5.- Las instituciones deberán mantener un índice de capitalización mínimo de 8 por ciento
de sus activos sujetos a riesgo.""",
    """Capítulo II
De la revelación
Artículo 3o.- Las instituciones publicarán su información financiera dentro del mes siguiente al cierre del
trimestre. El capital y la información se publican por separado, y cada índice va en su página.
(2) Artículo 4.- Se deroga.
TRANSITORIOS
PRIMERO.- Las presentes disposiciones entrarán en vigor el día siguiente al de su publicación.
SEGUNDO.- El índice de capitalización se calculará por primera vez en enero.
REFERENCIAS
1) Reformado por Resolución publicada en el Diario Oficial de la Federación el 7 de octubre de 2015.
2) Derogado por Resolución publicada en el Diario Oficial de la Federación el 31 de diciembre de 2021.""",
]


def test_segmenta_por_articulo_con_su_ubicacion_y_sus_reformas() -> None:
    r = segmentar(NORMA)
    secciones = {s.numero: s for s in r.secciones if s.clase == "articulo"}
    assert list(secciones) == ["1", "2 Bis 5", "3", "4"]
    articulo = secciones["2 Bis 5"]
    assert "TITULO PRIMERO" in articulo.ruta
    assert "Definiciones" in articulo.ruta
    assert articulo.marcas == [1]
    assert (articulo.pagina, secciones["3"].pagina) == (1, 2)
    assert any("artículo 2 siguiente" in x for _, x in secciones["1"].renglones)  # Una mención no abre un artículo.
    assert [s.clase for s in r.secciones].count("transitorio") == 1
    assert "7 de octubre de 2015" in r.referencias[1]


def test_marcas_seguidas_de_numeros() -> None:
    """Una llamada a pie o un numeral tras la marca no la ocultan, y las notas al pie no son nombres de capítulo."""
    r = segmentar(
        [
            """Artículo 1.- Objeto.
Apartado A
(2) 44De las metodologías95
40 Título reformado mediante Resolución publicada en el Diario Oficial de la Federación el 25 de abril de 2024.
(1) 93Artículo 2.- Las uniones de crédito se sujetarán a lo siguiente:
(2) 1. Determinarán el valor de las garantías.
La fórmula aplica en el caso (7).
(8), según corresponda.
Sección Segunda
(3)
De la garantía
41 Artículo adicionado mediante Resolución publicada en el Diario Oficial de la Federación el 25 de abril de 2024.
que entrará en vigor en 2027.
Artículo 3.- Las garantías se dividen en apartados.
Apartado F. Tratándose de posiciones calificadas, el factor será de 100
por ciento.
(3) Los demás casos se sujetan al artículo anterior.
Artículo 4.- Se reserva."""
        ]
    )
    secciones = {s.numero: s for s in r.secciones}
    assert secciones["1"].renglones[-1][1].startswith("40 Título reformado")
    assert secciones["2"].ruta == "Apartado A. De las metodologías"
    assert secciones["2"].marcas == [1, 2]
    assert secciones["2"].renglones[-1][1] == "que entrará en vigor en 2027."
    assert secciones["3"].ruta == "Sección Segunda. De la garantía"
    assert [t for _, t in secciones["3"].renglones][-2:] == [
        "por ciento.", "(3) Los demás casos se sujetan al artículo anterior.",
    ]  # fmt: skip
    assert secciones["3"].marcas == [3]
    assert secciones["4"].ruta == "Sección Segunda. De la garantía"


@pytest.mark.parametrize(
    ("escrito", "clave"), [("Artículo 2 Bis 5", "2 bis 5"), ("art. 3o", "3"), ("2 BIS 5", "2 bis 5"), ("142", "142")]
)
def test_claves_de_articulo(escrito: str, clave: str) -> None:
    assert clave_articulo(escrito) == clave


def test_la_busqueda_prefiere_las_palabras_juntas(tmp_path: Path) -> None:
    indice = Indice(tmp_path / "indice.sqlite")
    r = segmentar(NORMA)
    indice.guardar("norma-1", "Prueba", None, "h", date(2015, 1, 1), None, datetime.now(UTC), len(NORMA), r)
    assert indice.documentos()["norma-1"].version == date(2021, 12, 31)  # La reforma más reciente que cita.
    terminos = interpretar("índice de capitalización mínimo")
    hallados = ordenar(indice.buscar(expresion(terminos), ["norma-1"], ["articulo"], 50), terminos)
    assert hallados[0].candidato.seccion.numero == "2 Bis 5"


DOF = "en el Diario Oficial de la Federación el"


@pytest.mark.parametrize(
    ("descripcion", "fecha"),
    [
        (f"Reformado por Resolución (Centésima) publicada {DOF} 6 de noviembre de 2026.", date(2026, 11, 6)),
        (f"Adicionado por Resolución publicada {DOF} 23 de julio 2025.", date(2025, 7, 23)),
        # Ni la resolución que modifica, ni la entrada en vigor, ni la abrogación posterior son la fecha de la reforma.
        (
            f"Resolución modificatoria publicada {DOF} 27 de diciembre de 2024 que modifica la publicada en el citado"
            " medio de difusión el 23 de enero de 2018. La Resolución entrará en vigor el 1 de enero de 2027.",
            date(2024, 12, 27),
        ),
        (
            f"Se REFORMAN los artículos transitorios de la “Resolución que modifica las Disposiciones”, publicada {DOF}"
            f" 14 de junio de 2024 por Resolución (Centésima) publicada {DOF} 31 de marzo de 2025.",
            date(2025, 3, 31),
        ),
        (
            f"Reformado por Resolución publicada {DOF} 4 de noviembre de 2019. Abrogada por Resolución publicada {DOF}"
            " 30 de diciembre de 2021.",
            date(2019, 11, 4),
        ),
        (f"Fe de erratas a la Resolución del 25 de octubre de 2010. Publicada {DOF} 24 de noviembre de 2010.",
         date(2010, 11, 24)),
        (f"Reformado por Resolución publicada {DOF} 18 de diciembre de", None),
    ],
)  # fmt: skip
def test_la_fecha_de_una_reforma_es_la_de_su_publicacion(descripcion: str, fecha: date | None) -> None:
    assert fecha_de(descripcion) == fecha


def test_lee_la_tabla_de_referencias_aunque_varie_su_formato() -> None:
    ultima = NORMA[1].replace("\nREFERENCIAS\n", "\nR E F E R E N C I A S\n") + "\n3 Adicionado por Resolución."
    r = segmentar([NORMA[0], ultima])
    assert list(r.referencias) == [1, 2, 3]
    # «…empresas listadas\n(138).» es la nota de una oración, no la marca de una reforma.
    texto = NORMA[0].replace("de sus activos sujetos a riesgo.", "de sus activos\n(138). Sujetos a riesgo.")
    assert {s.numero: s.marcas for s in segmentar([texto, ultima]).secciones}["2 Bis 5"] == [1]


@pytest.fixture
def larga(cnbv: CNBV, monkeypatch: pytest.MonkeyPatch) -> str:
    """Una norma cuyo artículo 1 ocupa dos páginas y trae una marca que la norma no explica."""
    parrafo = "Las instituciones informarán a la Comisión lo que corresponda.\n"
    paginas = [
        "Artículo 1.- Para efectos de estas disposiciones se entenderá lo siguiente.\n" + parrafo * 12,
        "(7) El coeficiente de apalancamiento se calcula cada mes.\nArtículo 2.- Se deroga.",
    ]
    monkeypatch.setattr("cnbv.normatividad.servicio.texto_de_pdf", lambda _: paginas)
    return "norma-633"


def test_cita_la_pagina_donde_esta_el_texto(cnbv: CNBV, larga: str) -> None:
    hallazgo = cnbv.normatividad.buscar("coeficiente de apalancamiento", documento=larga).hallazgos[0]
    assert "se calcula cada mes" in hallazgo.extracto
    assert (hallazgo.clave, hallazgo.pagina) == ("1", 2)
    assert hallazgo.url.endswith("#page=2")
    articulo = cnbv.normatividad.leer(larga, "1")
    assert (articulo.pagina_inicial, articulo.pagina_final) == (1, 2)
    assert articulo.marcas_sin_referencia == [7]
    assert cnbv.normatividad.historial(larga).marcas_sin_referencia == [7]
    assert cnbv.normatividad.historial(larga, "2").marcas_sin_referencia == []


def test_avisa_si_hay_mas_coincidencias_de_las_que_ordena(
    cnbv: CNBV, larga: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert cnbv.normatividad.buscar("comisión", documento=larga).notas == []
    monkeypatch.setattr("cnbv.normatividad.servicio._CANDIDATOS", 1)
    assert "más coincidencias" in cnbv.normatividad.buscar("comisión", documento=larga).notas[0]


def test_un_pdf_escaneado_se_reporta_como_tal(cnbv: CNBV, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("cnbv.normatividad.servicio.texto_de_pdf", lambda _: ["", ""])
    for seccion in (None, "2"):
        with pytest.raises(NoEncontrado, match="es una imagen") as error:
            cnbv.normatividad.leer("norma-633", seccion)
        assert ".pdf" in (error.value.sugerencia or "")


def test_catalogo_de_normas(cnbv: CNBV) -> None:
    r = cnbv.normatividad.documentos("mercado de valores")
    assert r.normas[0].siglas == "LMV"
    assert r.normas[0].fecha == date(2005, 12, 30)
    cub = cnbv.normatividad.documento("CUB")
    assert cub.norma.id == "norma-1024"
    assert len(cub.reformas) == 2
    assert cub.reformas[0].fecha >= cub.reformas[1].fecha
    assert len(cub.anexos) == 1
    assert [n.siglas for n in cnbv.normatividad.documentos(sector="banca multiple").normas] == ["CUB"]
    with pytest.raises(NoEncontrado):
        cnbv.normatividad.documento("LEY INEXISTENTE")
    with pytest.raises(ParametroInvalido):
        cnbv.normatividad.documentos(sector="panaderías")


def test_leer_baja_e_indexa_solo_el_documento_pedido(cnbv: CNBV, sitio: SitioCNBV) -> None:
    r = cnbv.normatividad.leer("norma-633")
    assert "tarjetas de crédito" in r.texto
    assert r.fuente.url.endswith(".pdf")
    assert sitio.pedidas(".pdf") == 1
    cnbv.normatividad.leer("norma-633")
    assert sitio.pedidas(".pdf") == 1


def test_una_norma_que_falla_no_detiene_a_las_demas(cnbv: CNBV) -> None:
    # De las tres normas del catálogo simulado, dos no se pueden descargar.
    r = cnbv.normatividad.sincronizar()
    assert r.documentos == 1
    assert [f.split(" ")[0] for f in r.fallidas] == ["norma-1024", "norma-972"]


def test_buscar_en_todo_exige_un_indice_casi_completo(cnbv: CNBV) -> None:
    with pytest.raises(DatosNoSincronizados, match="faltan 2 normas"):
        cnbv.normatividad.buscar("tarjetas de crédito")
    r = cnbv.normatividad.buscar("tarjetas de crédito", documento="norma-633")
    assert r.hallazgos[0].documento == "norma-633"
