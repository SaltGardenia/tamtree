"""The built-in parsers and chunkers, held to their family kits.

Re-registrations with no behaviour change: the parity tests below check each
member returns exactly what the function it wraps always returned.
"""

import pytest
from tamtree_nodes.knowledge.chunking import chunk_document, parse_blocks
from tamtree_nodes.knowledge.pipeline_builtins import (
    AutoChunker,
    FixedChunker,
    HeadingChunker,
    HtmlParser,
    MarkdownParser,
    PdfParser,
    RecordsChunker,
    TextParser,
    WholeChunker,
)
from tamtree_plugin_sdk.pipeline import Block, Chunker, ChunkerConfig, DocumentParser
from tamtree_plugin_sdk.testing import ChunkerContract, DocumentParserContract, FakePipelineContext


def _pdf_with_text(text: str) -> bytes:
    """A one-page PDF whose content stream draws `text` in Helvetica."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R"
        b" /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(out)


class TestMarkdownParser(DocumentParserContract):
    def make_parser(self) -> DocumentParser:
        return MarkdownParser()

    def sample(self) -> tuple[bytes, str, str]:
        return b"# Guide\n\nIntro text.\n\n## Travel\n\nBook early.", "text/markdown", "guide.md"


class TestHtmlParser(DocumentParserContract):
    def make_parser(self) -> DocumentParser:
        return HtmlParser()

    def sample(self) -> tuple[bytes, str, str]:
        return b"<h1>Guide</h1><p>Intro text.</p>", "text/html", "guide.html"


class TestTextParser(DocumentParserContract):
    def make_parser(self) -> DocumentParser:
        return TextParser()


class TestPdfParser(DocumentParserContract):
    def make_parser(self) -> DocumentParser:
        return PdfParser()

    def sample(self) -> tuple[bytes, str, str]:
        pytest.importorskip("pypdf")
        return _pdf_with_text("Hello from page one."), "application/pdf", "doc.pdf"


class TestAutoChunker(ChunkerContract):
    def make_chunker(self) -> Chunker:
        return AutoChunker()


class TestHeadingChunker(ChunkerContract):
    def make_chunker(self) -> Chunker:
        return HeadingChunker()


class TestFixedChunker(ChunkerContract):
    def make_chunker(self) -> Chunker:
        return FixedChunker()


class TestWholeChunker(ChunkerContract):
    def make_chunker(self) -> Chunker:
        return WholeChunker()


class TestRecordsChunker(ChunkerContract):
    """With no field map it chunks like `fixed`, so the shared kit applies."""

    def make_chunker(self) -> Chunker:
        return RecordsChunker()


# -- parity: the members return what the functions always did ------------------------

_MARKDOWN = (
    b"# Handbook\n\nWelcome.\n\n## Expenses\n\nClaim within 30 days.\n\n## Travel\n\nBook early."
)


@pytest.mark.parametrize(
    ("parser", "mime"),
    [
        (MarkdownParser(), "text/markdown"),
        (HtmlParser(), "text/html"),
        (TextParser(), "text/plain"),
    ],
)
async def test_parsers_return_exactly_what_parse_blocks_did(
    parser: DocumentParser, mime: str
) -> None:
    data = _MARKDOWN if mime != "text/html" else b"<h1>A</h1><p>one</p><h2>B</h2><p>two</p>"
    assert await parser.parse(data, mime, "f", FakePipelineContext()) == parse_blocks(data, mime)


@pytest.mark.parametrize("strategy", ["auto", "heading", "fixed", "whole"])
async def test_chunkers_return_exactly_what_chunk_document_did(strategy: str) -> None:
    from tamtree_nodes.knowledge.pipeline_builtins import CHUNKERS

    chunker = next(c() for c in CHUNKERS if c.name == strategy)
    blocks = parse_blocks(_MARKDOWN, "text/markdown")
    config = ChunkerConfig(target_tokens=12, overlap_pct=10, mime_type="text/markdown")
    drafts = await chunker.chunk(blocks, config)
    pieces = chunk_document(
        blocks, strategy=strategy, target_tokens=12, overlap_pct=10, mime_type="text/markdown"
    )
    assert [(d.text, d.metadata) for d in drafts] == [(p.text, p.metadata) for p in pieces]


async def test_the_records_chunker_maps_rows_when_given_source_and_field_map() -> None:
    csv = b"sku,name,country\n1,Kettle,LK\n2,Toaster,AU\n"
    drafts = await RecordsChunker().chunk(
        [],
        ChunkerConfig(
            target_tokens=5,
            mime_type="text/csv",
            source=csv,
            params={"field_map": {"embed": ["name"], "metadata": ["country"]}},
        ),
    )
    assert [d.text for d in drafts] and all("country" in d.metadata for d in drafts)


def test_a_block_is_the_sdk_block() -> None:
    """One type from parser to chunker, plugin or built-in."""
    from tamtree_nodes.knowledge.chunking import Block as NodesBlock

    assert NodesBlock is Block


def _docx() -> bytes:
    import io

    docx = pytest.importorskip("docx")
    document = docx.Document()
    document.add_heading("Handbook", level=1)
    document.add_paragraph("Welcome to the team.")
    document.add_heading("Expenses", level=2)
    document.add_paragraph("Claim within 30 days.")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "Item", "Limit"
    table.cell(1, 0).text, table.cell(1, 1).text = "Hotel", "200"
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


class TestDocxParser(DocumentParserContract):
    def make_parser(self) -> DocumentParser:
        from tamtree_nodes.knowledge.pipeline_builtins import DocxParser

        return DocxParser()

    def sample(self) -> tuple[bytes, str, str]:
        mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        return _docx(), mime, "handbook.docx"


def test_docx_keeps_headings_and_tables() -> None:
    mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    blocks = parse_blocks(_docx(), mime)
    assert [b.headings_path for b in blocks if b.kind != "table"] == [
        ["Handbook"],
        ["Handbook", "Expenses"],
    ]
    (table,) = [b for b in blocks if b.kind == "table"]
    assert "Hotel | 200" in table.text
