from __future__ import annotations

import io
import zipfile

import pytest

from cnbv.documentos import fragmentar, leer_partes


def _leer_todo(nombre: str, contenido: bytes, maximo: int = 5_000) -> str:
    """Sigue `siguiente` hasta el final, como lo haría quien consulta."""
    unidad, partes = leer_partes(nombre, contenido)
    textos = []
    desde: int | None = 1
    while desde:
        fragmento = fragmentar(unidad, partes, desde, maximo)
        assert not fragmento.recortado
        textos.append(fragmento.texto)
        desde = fragmento.siguiente
    return "\n".join(textos)


def _libro(hojas: dict[str, list[list[object]]]) -> bytes:
    """Un .xlsx con lo mínimo que exige el formato."""
    principal = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    relacion = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    paquete = "http://schemas.openxmlformats.org/package/2006/relationships"

    def ligas(destinos: list[tuple[str, str]]) -> str:
        filas = "".join(
            f'<Relationship Id="r{n}" Type="{relacion}/{tipo}" Target="{destino}"/>'
            for n, (tipo, destino) in enumerate(destinos, 1)
        )
        return f'<Relationships xmlns="{paquete}">{filas}</Relationships>'

    salida = io.BytesIO()
    with zipfile.ZipFile(salida, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("_rels/.rels", ligas([("officeDocument", "xl/workbook.xml")]))
        nombres = "".join(f'<sheet name="{h}" sheetId="{n}" r:id="r{n}"/>' for n, h in enumerate(hojas, 1))
        z.writestr(
            "xl/workbook.xml",
            f'<workbook xmlns="{principal}" xmlns:r="{relacion}"><sheets>{nombres}</sheets></workbook>',
        )
        z.writestr(
            "xl/_rels/workbook.xml.rels",
            ligas([("worksheet", f"worksheets/{n}.xml") for n in range(1, len(hojas) + 1)]),
        )
        for n, filas in enumerate(hojas.values(), 1):
            celdas = "".join(
                "<row>" + "".join(f'<c t="inlineStr"><is><t>{c}</t></is></c>' for c in f) + "</row>" for f in filas
            )
            z.writestr(
                f"xl/worksheets/{n}.xml", f'<worksheet xmlns="{principal}"><sheetData>{celdas}</sheetData></worksheet>'
            )
    return salida.getvalue()


def test_una_hoja_larga_se_puede_leer_completa() -> None:
    contenido = _libro({"Cartera": [[f"renglón {n}", n] for n in range(2_000)], "Vacía": []})
    texto = _leer_todo("reporte.xlsx", contenido)
    assert all(f"renglón {n} | {n}" in texto for n in range(2_000))
    assert "Hoja Cartera (2 de " in texto
    assert "Hoja Vacía" in texto


def test_un_word_largo_se_puede_leer_completo() -> None:
    parrafos = [f"Párrafo {n} del documento." for n in range(1_000)]
    cuerpo = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in parrafos)
    espacio = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    salida = io.BytesIO()
    with zipfile.ZipFile(salida, "w") as z:
        z.writestr("word/document.xml", f'<w:document xmlns:w="{espacio}"><w:body>{cuerpo}</w:body></w:document>')
    texto = _leer_todo("aviso.docx", salida.getvalue())
    assert all(p in texto for p in parrafos)


@pytest.mark.parametrize("codificacion", ["utf-8", "utf-8-sig", "cp1252"])
def test_texto_en_cualquiera_de_las_codificaciones_de_la_cnbv(codificacion: str) -> None:
    assert leer_partes("nota.txt", "Año “2026”".encode(codificacion)) == ("parte", ["Año “2026”"])


def test_un_renglon_enorme_no_se_pierde() -> None:
    texto = _leer_todo("nota.txt", b"x" * 9_000 + b" fin")
    assert (texto.count("x"), texto.count("fin")) == (9_000, 1)


def test_una_pagina_de_pdf_enorme_se_entrega_en_partes(monkeypatch: pytest.MonkeyPatch) -> None:
    paginas = ["Portada", "renglón\n" * 5_000]
    monkeypatch.setattr("cnbv.documentos.texto_de_pdf", lambda _: paginas)
    unidad, partes = leer_partes("plano.pdf", b"%PDF-1.7")
    assert unidad == "parte"
    assert partes[0] == "[página 1 de 2]\nPortada"
    assert partes[1].startswith("[página 2 de 2, parte 1 de 3]")
    assert sum(p.count("renglón") for p in partes) == 5_000
    monkeypatch.setattr("cnbv.documentos.texto_de_pdf", lambda _: paginas[:1])
    assert leer_partes("nota.pdf", b"%PDF-1.7") == ("página", ["Portada"])
