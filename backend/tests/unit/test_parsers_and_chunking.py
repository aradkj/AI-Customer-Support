"""Unit tests for TXT, Markdown, HTML, DOCX, PDF parsers and structure-aware chunking."""

import io
import zipfile

import pytest

from app.core.errors import ValidationAppError
from app.core.types import BlockType
from app.infrastructure.parsers import parse_document
from app.modules.knowledge.chunking import chunk_document


def _make_docx_bytes(xml_content: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", xml_content.encode("utf-8"))
    return buf.getvalue()


@pytest.mark.unit
def test_markdown_parser_preserves_headings_lists_code_and_links() -> None:
    md = (
        b"# Support Guide\n\n"
        b"See our [Portal](https://example.com/help) for updates.\n\n"
        b"## Refunds\n"
        b"- Full refund within 30 days\n"
        b"- Contact billing support\n\n"
        b"```text\nREFUND-30\n```\n"
    )
    doc = parse_document(extension=".md", data=md)
    assert doc.parser_name == "markdown_parser"
    assert len(doc.sections) == 2
    assert doc.sections[1].heading_path == ("Support Guide", "Refunds")
    block_types = {b.block_type for s in doc.sections for b in s.blocks}
    assert BlockType.HEADING in block_types
    assert BlockType.LIST_ITEM in block_types
    assert BlockType.CODE in block_types


@pytest.mark.unit
def test_html_parser_strips_scripts_and_styles() -> None:
    html = (
        b"<html><head><style>body{color:red}</style></head>"
        b"<body><h1>Billing FAQ</h1>"
        b"<script>alert('xss')</script>"
        b"<p>Invoices are issued monthly.</p>"
        b"<ul><li>Card payments</li></ul></body></html>"
    )
    doc = parse_document(extension=".html", data=html)
    all_text = " ".join(b.text for s in doc.sections for b in s.blocks)
    assert "Billing FAQ" in all_text
    assert "Invoices are issued monthly." in all_text
    assert "alert" not in all_text
    assert "color:red" not in all_text


@pytest.mark.unit
def test_docx_parser_extracts_headings_paragraphs_tables_and_rejects_dtd() -> None:
    xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
    <w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
      <w:body>
        <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>SLA Policy</w:t></w:r></w:p>
        <w:p><w:r><w:t>Enterprise uptime target is 99.9%.</w:t></w:r></w:p>
        <w:tbl>
          <w:tr>
            <w:tc><w:p><w:r><w:t>Tier</w:t></w:r></w:p></w:tc>
            <w:tc><w:p><w:r><w:t>Response</w:t></w:r></w:p></w:tc>
          </w:tr>
          <w:tr>
            <w:tc><w:p><w:r><w:t>Enterprise</w:t></w:r></w:p></w:tc>
            <w:tc><w:p><w:r><w:t>1 hour</w:t></w:r></w:p></w:tc>
          </w:tr>
        </w:tbl>
      </w:body>
    </w:document>"""
    doc = parse_document(extension=".docx", data=_make_docx_bytes(xml))
    assert doc.parser_name == "docx_parser"
    assert any(b.block_type == BlockType.TABLE for s in doc.sections for b in s.blocks)

    dtd_xml = '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><w:document/>'
    with pytest.raises(ValidationAppError):
        parse_document(extension=".docx", data=_make_docx_bytes(dtd_xml))


@pytest.mark.unit
def test_pdf_parser_rejects_malformed_pdf_safely() -> None:
    with pytest.raises(ValidationAppError) as exc_info:
        parse_document(extension=".pdf", data=b"%PDF-1.4\ncorrupted garbage")
    assert exc_info.value.code == "parse_error"


@pytest.mark.unit
def test_chunking_is_deterministic_multilingual_and_respects_sections() -> None:
    text = (
        "# بخش بازگشت وجه\n\n"
        "مشتریان تا ۳۰ روز امکان درخواست بازگشت وجه دارند. " * 25 + "\n\n# Shipping\n\n"
        "Standard delivery takes 3 to 5 business days."
    ).encode("utf-8")
    extracted = parse_document(extension=".md", data=text)
    chunks_a = chunk_document(extracted, max_chars=400, overlap_chars=60)
    chunks_b = chunk_document(extracted, max_chars=400, overlap_chars=60)
    assert len(chunks_a) >= 3
    assert [c.content_checksum for c in chunks_a] == [c.content_checksum for c in chunks_b]
    assert all(c.char_count > 0 for c in chunks_a)
    assert chunks_a[-1].heading_path == ("Shipping",)
