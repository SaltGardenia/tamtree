"""The built-in document parsers and chunkers, as members of their families.

Re-registrations, not rewrites: each class calls the function `chunking.py`
always had, so a knowledge base on the default pipeline parses and chunks
exactly as before. What changes is that they are now *named* members of
`tamtree.document_parsers` and `tamtree.chunkers`, beside any plugin, held to the
same contract kits, and selectable per KB once the pipeline is configurable.

Parsing and chunking are CPU-bound (a several-thousand-page PDF is minutes of
pypdf), so each runs off the event loop, as the ingest pipeline always did.
"""

from __future__ import annotations

import asyncio
from typing import ClassVar, override

from tamtree_plugin_sdk import Chunker, DocumentParser
from tamtree_plugin_sdk.pipeline import Block, ChunkDraft, ChunkerConfig, PipelineContext

from tamtree_nodes.chunking import (
    _DOCX_MIME,
    _HTML_MIMES,
    _MARKDOWN_MIMES,
    _PDF_MIME,
    ChunkPiece,
    _docx_blocks,
    _html_blocks,
    _markdown_blocks,
    _pdf_blocks,
    chunk_document,
    chunk_records,
    field_map_from_config,
    record_format,
)

__all__ = [
    "CHUNKERS",
    "DOCUMENT_PARSERS",
    "DocxParser",
    "HtmlParser",
    "MarkdownParser",
    "PdfParser",
    "RecordsChunker",
    "TextParser",
]


class _TextualParser:
    name: ClassVar[str]
    mime_types: ClassVar[tuple[str, ...]]

    async def parse(
        self, data: bytes, mime_type: str, filename: str, ctx: PipelineContext
    ) -> list[Block]:
        if not data.strip():
            return []
        text = data.decode("utf-8", errors="replace")
        return await asyncio.to_thread(self._blocks, text)

    def _blocks(self, text: str) -> list[Block]:
        raise NotImplementedError


class MarkdownParser(_TextualParser):
    """Sections under their heading trail."""

    name: ClassVar[str] = "markdown"
    mime_types: ClassVar[tuple[str, ...]] = _MARKDOWN_MIMES

    @override
    def _blocks(self, text: str) -> list[Block]:
        return _markdown_blocks(text)


class HtmlParser(_TextualParser):
    """Text under its heading trail; DOM scoping is applied before parsing."""

    name: ClassVar[str] = "html"
    mime_types: ClassVar[tuple[str, ...]] = _HTML_MIMES

    @override
    def _blocks(self, text: str) -> list[Block]:
        return _html_blocks(text)


class TextParser(_TextualParser):
    """One block of the whole text: the fallback for any type nothing else reads."""

    name: ClassVar[str] = "text"
    mime_types: ClassVar[tuple[str, ...]] = ("text/plain", "*/*")

    @override
    def _blocks(self, text: str) -> list[Block]:
        return [Block(text=text)] if text.strip() else []


class PdfParser:
    """One block per page with text, carrying its page number (pypdf)."""

    name: ClassVar[str] = "pdf"
    mime_types: ClassVar[tuple[str, ...]] = (_PDF_MIME,)

    async def parse(
        self, data: bytes, mime_type: str, filename: str, ctx: PipelineContext
    ) -> list[Block]:
        if not data:
            return []
        return await asyncio.to_thread(_pdf_blocks, data)


class DocxParser:
    """Word documents: paragraphs under their heading trail, tables as blocks."""

    name: ClassVar[str] = "docx"
    mime_types: ClassVar[tuple[str, ...]] = (_DOCX_MIME,)

    async def parse(
        self, data: bytes, mime_type: str, filename: str, ctx: PipelineContext
    ) -> list[Block]:
        if not data:
            return []
        return await asyncio.to_thread(_docx_blocks, data)


def _draft(piece: ChunkPiece) -> ChunkDraft:
    return ChunkDraft(text=piece.text, metadata=dict(piece.metadata))


class _StrategyChunker:
    """`chunk_document` under one fixed strategy."""

    name: ClassVar[str]

    async def chunk(self, blocks: list[Block], config: ChunkerConfig) -> list[ChunkDraft]:
        pieces = await asyncio.to_thread(
            chunk_document,
            blocks,
            strategy=self.name,
            target_tokens=config.target_tokens,
            overlap_pct=config.overlap_pct,
            mime_type=config.mime_type,
        )
        return [_draft(piece) for piece in pieces]


class AutoChunker(_StrategyChunker):
    """`heading` for markdown and HTML, `fixed` for everything else."""

    name: ClassVar[str] = "auto"


class HeadingChunker(_StrategyChunker):
    name: ClassVar[str] = "heading"


class FixedChunker(_StrategyChunker):
    name: ClassVar[str] = "fixed"


class WholeChunker(_StrategyChunker):
    name: ClassVar[str] = "whole"


class RecordsChunker:
    """Rows of a CSV or JSON array, embedded on the fields a field map names.

    Reads `config.source` (the raw bytes) and `config.params["field_map"]`.
    Without both — or for a format that is not records — it chunks the blocks
    the way `fixed` would, which is exactly what the ingest pipeline does for a
    document with no usable field map.
    """

    name: ClassVar[str] = "records"

    async def chunk(self, blocks: list[Block], config: ChunkerConfig) -> list[ChunkDraft]:
        field_map = field_map_from_config(config.params.get("field_map"))
        response_format = record_format(config.mime_type, uri=str(config.params.get("uri", "")))
        if config.source is None or field_map is None or response_format is None:
            return await FixedChunker().chunk(blocks, config)
        pieces = await asyncio.to_thread(
            chunk_records,
            config.source,
            response_format=response_format,
            field_map=field_map,
            target_tokens=config.target_tokens,
            where=str(config.params.get("uri") or "document"),
        )
        return [_draft(piece) for piece in pieces]


#: Entry-point targets (`packages/nodes/pyproject.toml`).
DOCUMENT_PARSERS: list[type[DocumentParser]] = [
    MarkdownParser,
    HtmlParser,
    PdfParser,
    DocxParser,
    TextParser,
]
CHUNKERS: list[type[Chunker]] = [
    AutoChunker,
    HeadingChunker,
    FixedChunker,
    WholeChunker,
    RecordsChunker,
]
