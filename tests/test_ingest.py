import hashlib
from pathlib import Path

import pytest
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Table, TableStyle

from auditor.errors import InputError
from auditor.evidence import SourceIndex
from auditor.ingest.document import read_document
from auditor.policy import authorize_external
from auditor.schemas import Classification, QuoteRef


def test_markdown_structure_original_text_and_lines(tmp_path):
    source = tmp_path / "русский пример.md"
    raw = (
        "# Выгрузка\r\n\r\n## REQ-07. Лимит\r\n\r\n"
        "- Доступно до 10 операций.\r\n  Лимит применяется на пользователя.\r\n\r\n"
        "| Поле | Формат |\r\n| --- | --- |\r\n| count | integer |\r\n\r\n"
        "~~~text\r\nпример\r\n~~~\r\n"
    ).encode("utf-8")
    source.write_bytes(raw)

    document = read_document(source)
    assert document.sha256 == hashlib.sha256(raw).hexdigest()
    assert [block.kind for block in document.blocks] == [
        "heading", "heading", "list", "table_header", "table_row", "code",
    ]
    requirement, header, row = document.blocks[2:5]
    assert requirement.section == ["Выгрузка", "REQ-07. Лимит"]
    assert (header.table_id, header.table_row) == (row.table_id, 1)
    assert (row.line_start, row.table_row) == (10, 2)
    quote = "10 операций.\r\n  Лимит применяется"
    evidence = SourceIndex(document).locate(QuoteRef(block_id=requirement.id, quote=quote))
    assert evidence is not None
    assert evidence.quote == quote
    assert (evidence.line_start, evidence.line_end) == (5, 6)
    assert SourceIndex(document).locate(QuoteRef(block_id=requirement.id, quote=quote.replace("\r", ""))) is None
    assert source.read_bytes() == raw


def test_pdf_heading_list_table_and_unreadable_page(tmp_path):
    source = tmp_path / "example.pdf"
    canvas = Canvas(str(source))
    canvas.setFont("Helvetica-Bold", 18)
    canvas.drawString(54, 790, "Service limits")
    canvas.setFont("Helvetica", 11)
    canvas.drawString(54, 748, "1. The service shall accept 10 items.")
    table = Table([["Field", "Type"], ["limit", "integer"]], colWidths=[90, 100])
    table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 1, "black")]))
    table.wrapOn(canvas, 300, 200)
    table.drawOn(canvas, 54, 660)
    canvas.showPage()
    canvas.rect(20, 40, 40, 50)
    canvas.showPage()
    canvas.save()

    document = read_document(source)
    assert document.page_count == 2
    assert document.unreadable_pages == [2]
    assert any(block.kind == "heading" and block.text == "Service limits"
               for block in document.blocks)
    target = next(block for block in document.blocks if block.kind == "list")
    evidence = SourceIndex(document).locate(
        QuoteRef(block_id=target.id, quote="shall accept 10 items.")
    )
    assert evidence is not None and evidence.page == 1 and evidence.bbox is not None
    cells = [block for block in document.blocks if block.kind == "table_row"]
    assert {(block.text, block.table_row, block.table_column) for block in cells} == {
        ("limit", 2, 1), ("integer", 2, 2),
    }


@pytest.mark.parametrize(
    ("name", "data", "message"),
    [
        ("broken.pdf", b"%PDF-1.7\nbroken", "PDF повреждён"),
        ("wrong.pdf", b"not a pdf", "сигнатуру"),
        ("invalid.md", b"\xff!", "UTF-8"),
        ("empty.md", b"\n   \n", "нет читаемого текста"),
        ("document.txt", b"some text", "Поддерживаются"),
    ],
)
def test_bad_inputs_have_safe_errors(tmp_path, name, data, message):
    path = tmp_path / name
    path.write_bytes(data)
    with pytest.raises(InputError, match=message):
        read_document(path)


def test_pdf_without_text_layer(tmp_path):
    path = tmp_path / "scan.pdf"
    canvas = Canvas(str(path))
    canvas.rect(30, 50, 50, 100)
    canvas.save()
    with pytest.raises(InputError, match="OCR"):
        read_document(path)


def test_unmodified_organizer_document_offline():
    source = Path(__file__).resolve().parents[1] / "docs" / "requirements.md"
    document = read_document(source)
    assert document.sha256 == "e7dae55e5453a250d93e335f5ff9c7f775f4457ccddd333f4a67e47b20d74381"
    assert authorize_external(document, None) == Classification.PUBLIC
    headings = {block.text for block in document.blocks if block.kind == "heading"}
    assert {"## Часть A. Новый функционал", "## Часть B. REST API"} <= headings
    assert sum(block.kind == "table_row" for block in document.blocks) > 10
    assert any(block.kind == "code" for block in document.blocks)
    for block in document.blocks:
        assert block.line_start and block.line_end and block.line_start <= block.line_end
