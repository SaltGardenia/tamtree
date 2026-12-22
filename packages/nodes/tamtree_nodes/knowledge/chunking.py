"""Chunking v2 — structure-aware splitting.

Until this module, every document met the same fate: `chunk_text`'s sliding
window over whitespace-delimited words, which knows nothing about headings,
pages or even sentences. It splits a table mid-row and a definition mid-clause,
and the resulting chunk retrieves badly for the same reason it reads badly.

Four strategies, chosen per knowledge base:

- `heading` — one piece per heading-bounded section, so a chunk is a thing the
  author actually wrote rather than an arbitrary window. Oversize sections fall
  through to sentence packing rather than being emitted whole.
- `fixed` — sentence-boundary packing to a token target with sentence-level
  overlap. The overlap is what keeps a passage split mid-idea retrievable from
  either side, and doing it in whole sentences means neither side is a fragment.
- `whole` — one piece per document, for the short self-contained things
  (a policy, a FAQ answer) where splitting only destroys context.
- `auto` — `heading` for markdown and HTML, `fixed` for everything else. The
  default, and deliberately the only one most users will ever see.

**An extension family since knowledge-plugins**, reversing ("not an
extension family, on purpose"). Layout-aware parsing and chunking strategies
are per-KB vendor and cost choices, so parsing and chunking are now the
`tamtree.document_parsers` and `tamtree.chunkers` families. The functions here
stay as they were and are what the built-in members (`pipeline_builtins.py`:
`markdown`, `html`, `pdf`, `text`; `auto`, `heading`, `fixed`, `whole`,
`records`) call, so the default pipeline behaves exactly as before.

`parse_document` and `chunk_text` in `knowledge.py` are untouched. They remain
the degenerate path — `fixed` falls back to `chunk_text` for text with no
sentence boundaries at all — which is what keeps provable rather than
argued: the legacy behaviour is still there, still tested, still reachable.

A second entry point sits beside the block one: `chunk_records`, for the
documents that are *rows* rather than prose. A CSV of products or a JSON array
of tickets has no headings and no sentences, and putting it through `fixed`
produces chunks that straddle record boundaries — half of one product and half
of the next, filterable as neither. The record path instead embeds the fields
the user chose to search on and keeps the rest as chunk metadata, which is what
makes `country = LK` a filter rather than a hope.
"""

import json
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from tamtree_kernel.kb_config import CHUNK_STRATEGIES
from tamtree_plugin_sdk.pipeline import Block as SdkBlock

__all__ = [
    "MAX_RECORDS",
    "STRATEGIES",
    "Block",
    "ChunkPiece",
    "DocumentTooLargeError",
    "FieldMap",
    "RecordMappingError",
    "chunk_document",
    "chunk_records",
    "count_tokens",
    "decode_records",
    "extract_title",
    "field_map_from_config",
    "parse_blocks",
    "record_format",
    "records_to_pieces",
    "render_value",
    "scope_html",
]

#: The per-KB `chunk_strategy` vocabulary, mirrored by the migration's CHECK.
#: Defined in the SDK (`kb_config`) so the API can name it without importing
#: this plugin package at boot, and re-exported here because this is
#: where the strategies are implemented and where callers look for them.
STRATEGIES = CHUNK_STRATEGIES

#: Conservative ceiling for `whole`, in estimated tokens. Below every current
#: embedding model's context window rather than tuned to one of them: the cost
#: of being wrong low is a clear error telling the user to pick another
#: strategy, and the cost of being wrong high is a failed ingest with a
#: provider's error message in it. Per-profile limits can refine this later.
WHOLE_DOCUMENT_TOKEN_CAP = 8000

_MARKDOWN_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
# Sentence-ish: a terminator followed by whitespace. Deliberately naive — it
# splits "e.g. this" too — because the consequence is one slightly early chunk
# boundary, and the alternative is a sentence tokenizer with a model download
# behind it (the same objection that ruled out tiktoken).
_SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?])\s+")
PDF_MIME = "application/pdf"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MARKDOWN_MIMES = ("text/markdown", "text/x-markdown")
HTML_MIMES = ("text/html", "application/xhtml+xml")
_HEADING_TAGS = ("h1", "h2", "h3", "h4", "h5", "h6")


#: Ceiling on records mapped from one document. `parse_records` has no
#: cap of its own — it was written for paginated API responses, which are bounded
#: by their own `max_pages` — so a 2 GB CSV would otherwise become one ingest
#: activity holding every row in memory. The refusal names the fix, which is to
#: split the file, because there is no setting that makes this one work.
MAX_RECORDS = 50_000

#: Mime types that carry records rather than prose, in `parse_records`' own
#: response-format vocabulary. The argument 2 is a *format*, not a mime type,
#: so the mapping between the two is owned here.
_RECORD_FORMATS = {
    "text/csv": "csv",
    "application/csv": "csv",
    "application/json": "json",
    "text/json": "json",
    "application/jsonl": "jsonl",
    "application/x-ndjson": "jsonl",
    "application/x-jsonlines": "jsonl",
}
_RECORD_EXTENSIONS = {".csv": "csv", ".json": "json", ".jsonl": "jsonl", ".ndjson": "jsonl"}
#: Mime types that are evidence of nothing. An inline upload defaults to
#: `text/plain`, plenty of static hosts serve a `.csv` as octet-stream, and both
#: are cases where the name is the better witness.
_GENERIC_MIMES = {"", "text/plain", "application/octet-stream", "binary/octet-stream"}


class DocumentTooLargeError(ValueError):
    """`whole` was asked for and the document does not fit one embedding call.

    Its own type rather than a bare `ValueError` because the ingest turns it into
    the document's `error` text verbatim: the user chose a setting that cannot
    work for this document, and the fix is to choose another one."""


class RecordMappingError(ValueError):
    """A structured document could not be mapped onto records.

    Same bargain as `DocumentTooLargeError`: the message becomes the document's
    `error` verbatim, so it names what is wrong with *this file* — too many rows,
    or rows that are not objects and so have no fields to pick from.
    """


# One structural unit of a parsed document: what the *format* gives us — a
# markdown section, an HTML heading's span, a PDF page — not what we will embed.
# Since it is the plugin SDK's `Block`, so the
# built-in parsers and any parser plugin hand the chunkers the same type. Same
# `text` / `headings_path` / `page` as before; `kind`, `bbox` and `metadata` are
# new and default, so every existing construction is unchanged.
Block = SdkBlock


@dataclass(frozen=True)
class ChunkPiece:
    """One unit that will be embedded, plus what is known about where it came
    from. `metadata` merges into the chunk's own metadata at upsert (the document
    adds the document-level half), which is what makes it filterable."""

    text: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class FieldMap:
    """Which fields of a record are searched on, and which are filtered by.

    Two lists rather than one annotated list because the two answers are
    independent: a price is worth filtering on and worthless to embed, a body is
    the opposite, and a title is often both. Nothing here forbids a key appearing
    in both — that is a legitimate choice, not a mistake to reject.
    """

    embed: tuple[str, ...]
    metadata: tuple[str, ...] = ()


def field_map_from_config(value: Any) -> FieldMap | None:
    """A `source_config.field_map` as a `FieldMap`, or `None` for "not mapped".

    Tolerant on purpose: the value arrives from a jsonb column, so it may be a
    string, a half-written object, or a list where a list of strings was meant.
    Anything that does not yield at least one embed key reads as *unmapped*, and
    an unmapped structured document falls back to the prose path — which is
    exactly the earlier behaviour, and so cannot break a document that already
    ingests today.
    """
    if isinstance(value, str) and value:
        try:
            value = json.loads(value)
        except ValueError:
            return None
    if not isinstance(value, dict):
        return None

    def keys(raw: Any) -> tuple[str, ...]:
        if not isinstance(raw, list):
            return ()
        seen: list[str] = []
        for entry in raw:
            key = str(entry).strip()
            if key and key not in seen:
                seen.append(key)
        return tuple(seen)

    embed = keys(value.get("embed"))
    if not embed:
        return None
    return FieldMap(embed=embed, metadata=keys(value.get("metadata")))


def record_format(mime_type: str, *, uri: str = "") -> str | None:
    """`csv` | `json` | `jsonl` for a records-bearing document, else `None`.

    The mime type is asked first and the name second, because the name is a
    guess and the mime type is a claim — but a generic claim (`text/plain` from
    an inline upload) is worth less than a specific name, so `handbook.csv`
    still routes as CSV.
    """
    mime = mime_type.split(";", 1)[0].strip().lower()
    known = _RECORD_FORMATS.get(mime)
    if known is not None:
        return known
    if mime not in _GENERIC_MIMES:
        return None
    name = uri.split("?", 1)[0].split("#", 1)[0].lower()
    for suffix, fmt in _RECORD_EXTENSIONS.items():
        if name.endswith(suffix):
            return fmt
    return None


def count_tokens(text: str) -> int:
    """Estimated tokens — the single seam every strategy sizes against.

    `max(words, chars/4)` rather than a real BPE count: tiktoken fetches its
    encoding files over the network on first use, which breaks the offline
    story, and chunk sizing does not need the precision. Taking the max of
    the two estimates keeps it conservative for both prose (word-dominated) and
    dense or CJK text (character-dominated), where counting words alone would
    badly underestimate.

    One function so that swapping in a real tokenizer later is one edit.
    """
    if not text:
        return 0
    return max(len(text.split()), math.ceil(len(text) / 4))


# -- parse ---------------------------------------------------------------------


def parse_blocks(data: bytes, mime_type: str) -> list[Block]:
    """Parse into structural blocks, keeping what `parse_document` throws away.

    The sibling of `parse_document`, not a replacement: that one answers "what
    does this document say", this one answers "how is it laid out". PDF page
    numbers are the clearest example of the difference — they exist in the file,
    `parse_document` joins them into one string, and a chunk that could have
    said "page 7" cannot.
    """
    if mime_type == PDF_MIME or mime_type.endswith("/pdf"):
        return pdf_blocks(data)
    if mime_type == DOCX_MIME:
        return docx_blocks(data)
    text = data.decode("utf-8", errors="replace")
    if mime_type in MARKDOWN_MIMES:
        return markdown_blocks(text)
    if mime_type in HTML_MIMES:
        return html_blocks(text)
    return [Block(text=text)] if text.strip() else []


def is_html(mime_type: str) -> bool:
    """Whether DOM scoping applies to this document."""
    return mime_type in HTML_MIMES


def scope_html(
    text: str,
    *,
    content_selector: str | None = None,
    exclude_selectors: Sequence[str] = (),
) -> tuple[str, str]:
    """Narrow a page to the part worth indexing, returning
    `(html, warning)`.

    A documentation site puts the same nav, sidebar and footer on every page.
    Indexed as-is, those repeat across every chunk of every document and drown
    the content in boilerplate that matches every query equally. `content_selector`
    keeps only what matches; `exclude_selectors` drops what does not belong even
    inside it.

    **A selector that matches nothing falls back to the whole page and says so.**
    Returning an empty document instead would be defensible — the user did ask
    for `#docs-content` — but a site that renames a wrapper would silently empty
    every document on the next sync, and an empty KB is a much worse failure than
    a noisy one. The warning is what makes the fallback visible rather than
    merely quiet; it rides on the document row for the UI to show.

    Exclusions matching nothing are **not** warned about: `nav, .sidebar, footer`
    is a reasonable list to apply to a whole site, and most pages will not have
    all three. Only the positive selector — the one that decides what is kept —
    is load-bearing enough that its failure needs saying.
    """
    if not content_selector and not exclude_selectors:
        return text, ""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(text, "html.parser")
    warning = ""
    if content_selector:
        try:
            matches = soup.select(content_selector)
        except Exception:
            # Selector syntax is user input arriving from a form. A bad one is
            # the author's mistake to see, not an ingest that dies with a
            # soupsieve stack trace in the document's error field.
            return text, (
                f"“{content_selector}” is not a valid selector, so the whole page was indexed."
            )
        if matches:
            soup = BeautifulSoup("".join(str(match) for match in matches), "html.parser")
        else:
            warning = (
                f"Nothing on the page matched “{content_selector}”, so the whole page was indexed."
            )
    for selector in exclude_selectors:
        try:
            doomed = soup.select(selector)
        except Exception:
            continue
        for element in doomed:
            element.decompose()
    return str(soup), warning


def extract_title(blocks: list[Block], *, uri: str = "", filename: str = "") -> str:
    """A display name for a document, best available source first.

    The document's own first heading, then the filename, then the last
    meaningful segment of the URI. Falls back to `""` rather than to the raw
    URI: the UI already shows the URI when there is no title, and storing it as
    a title would turn a fallback into a fact that a later ingest could not tell
    apart from something the author actually wrote.

    Heading first because it is the only candidate the *author* chose. A
    filename is often `export-final-2.md` and a URL path is often a slug, both
    of which describe the file rather than the content.
    """
    for block in blocks:
        if block.headings_path:
            return block.headings_path[0].strip()
    if filename.strip():
        return filename.strip()
    # Trailing slashes and query strings both produce an empty last segment,
    # which would otherwise beat a perfectly good one earlier in the path.
    path = uri.split("?", 1)[0].split("#", 1)[0]
    for segment in reversed(path.rstrip("/").split("/")):
        if segment and "." not in segment[:1]:
            return segment
    return ""


def markdown_blocks(text: str) -> list[Block]:
    """ATX headings (`# `…`###### `) bound sections; the heading stack is
    maintained so a nested section knows its ancestors.

    Setext headings (`Title\\n=====`) are not recognised. They are rare in
    machine-authored markdown and supporting them means lookahead over every
    line for a payoff of approximately nothing; text under one simply stays in
    the preceding section, which is where it reads anyway.
    """
    blocks: list[Block] = []
    path: list[str] = []
    buffer: list[str] = []

    def flush(at_path: list[str]) -> None:
        body = "\n".join(buffer).strip()
        buffer.clear()
        if body:
            blocks.append(Block(text=body, headings_path=list(at_path)))

    for line in text.splitlines():
        heading = _MARKDOWN_HEADING.match(line)
        if heading is None:
            buffer.append(line)
            continue
        # The preamble (or previous section) belongs to the path as it stood
        # *before* this heading — flush first, then descend.
        flush(path)
        depth = len(heading.group(1))
        title = heading.group(2).strip()
        del path[depth - 1 :]
        path.append(title)
        # The heading line stays in its own section's text: it is usually the
        # best one-line summary of what follows, and dropping it would cost a
        # keyword search the most on-topic words in the section.
        buffer.append(line)
    flush(path)
    return blocks


def html_blocks(text: str) -> list[Block]:
    """h1-h6 sectioning, through BeautifulSoup since.

    This was written on `html.parser` because bs4 was not yet a dependency;
    added it for DOM scoping and this moved onto it, deliberately rather than
    for tidiness. The stdlib version tracked headings by *matching end tags*, so
    an unclosed `<h2>` swallowed the rest of the page as heading text — rare in
    hand-written HTML and routine in the wild, which is exactly the input a
    crawl feeds it. bs4 closes the tag for us and the question stops
    arising.

    Output is unchanged for well-formed input: one block per heading section,
    the heading text opening its own section (mirroring the markdown reader),
    `script`/`style` dropped.
    """
    from bs4 import BeautifulSoup, Tag
    from bs4.element import Comment, NavigableString

    soup = BeautifulSoup(text, "html.parser")
    for noise in soup(["script", "style"]):
        noise.decompose()

    blocks: list[Block] = []
    path: list[str] = []
    buffer: list[str] = []

    def flush(at_path: list[str]) -> None:
        body = " ".join(" ".join(buffer).split())
        buffer.clear()
        if body:
            blocks.append(Block(text=body, headings_path=list(at_path)))

    for node in soup.descendants:
        element: Any = node
        if isinstance(element, Tag) and element.name in _HEADING_TAGS:
            flush(path)
            depth = int(element.name[1])
            title = " ".join(element.get_text(" ").split())
            # A deeper heading nests under the current path; a shallower or
            # equal one replaces everything from its own level down.
            del path[depth - 1 :]
            path.append(title)
            buffer.append(title)
        elif isinstance(element, NavigableString) and not isinstance(element, Comment):
            # A heading's own strings are descendants too, and were already
            # taken by `get_text` above — without this they would be counted
            # into the section a second time.
            if element.find_parent(_HEADING_TAGS) is None:
                buffer.append(str(element))
    flush(path)
    return blocks


def pdf_blocks(data: bytes) -> list[Block]:
    """One block per page, keeping the page number `parse_document` discards.

    pypdf is imported lazily, as it is there — the dependency is only needed
    when a PDF is actually ingested."""
    import io

    import pypdf

    reader = pypdf.PdfReader(io.BytesIO(data))
    blocks = []
    for number, page in enumerate(reader.pages, start=1):
        body = (page.extract_text() or "").strip()
        if body:
            blocks.append(Block(text=body, page=number))
    return blocks


# -- chunk ---------------------------------------------------------------------


def docx_blocks(data: bytes) -> list[Block]:
    """Word paragraphs under their heading trail.

    Headings are paragraphs styled `Heading N`; each one resets the trail at its
    level, as a markdown heading does. Tables become one block per table, rows
    joined by newlines and cells by ` | `, so a row's facts stay together.
    """
    import io

    import docx

    document = docx.Document(io.BytesIO(data))
    blocks: list[Block] = []
    path: list[str] = []
    buffer: list[str] = []

    def flush() -> None:
        text = "\n".join(line for line in buffer if line.strip())
        if text:
            blocks.append(Block(text=text, headings_path=list(path)))
        buffer.clear()

    for paragraph in document.paragraphs:
        style = paragraph.style.name if paragraph.style is not None else ""
        if style.startswith("Heading ") and style[8:].strip().isdigit():
            flush()
            level = int(style[8:].strip())
            path[level - 1 :] = [paragraph.text.strip()]
            continue
        buffer.append(paragraph.text)
    flush()
    for table in document.tables:
        rows = [" | ".join(cell.text.strip() for cell in row.cells) for row in table.rows]
        text = "\n".join(row for row in rows if row.strip(" |"))
        if text:
            blocks.append(Block(text=text, kind="table", headings_path=list(path)))
    return blocks


def resolve_strategy(strategy: str, mime_type: str) -> str:
    """`auto` → a concrete strategy for this mime type; anything else unchanged.

    Structured formats get `heading` because they *have* headings to respect;
    everything else gets `fixed`, which needs nothing from the format. PDFs are
    deliberately in the second group: their page blocks carry no heading
    structure, so `heading` would degenerate to one piece per page — which is a
    size accident, not a semantic boundary.
    """
    if strategy != "auto":
        return strategy
    if mime_type in MARKDOWN_MIMES or mime_type in HTML_MIMES:
        return "heading"
    return "fixed"


def chunk_document(
    blocks: list[Block],
    *,
    strategy: str = "auto",
    target_tokens: int = 800,
    overlap_pct: int = 15,
    mime_type: str = "text/plain",
) -> list[ChunkPiece]:
    """Blocks → the pieces that will be embedded, per strategy.

    An unknown strategy resolves to `fixed` rather than raising. The column has a
    CHECK constraint and the API validates, so an unknown value here means data
    written before this vocabulary existed or by something bypassing both —
    cases where indexing the document adequately beats failing the ingest.
    """
    resolved = resolve_strategy(strategy, mime_type)
    if not blocks:
        return []
    if resolved == "whole":
        return _whole(blocks)
    if resolved == "heading":
        return _by_heading(blocks, target_tokens=target_tokens, overlap_pct=overlap_pct)
    return _fixed(blocks, target_tokens=target_tokens, overlap_pct=overlap_pct)


def _piece(text: str, block: Block) -> ChunkPiece:
    """One piece carrying its block's provenance.

    Empty values are omitted rather than written as `[]`/`None`: chunk metadata
    is queried with jsonb `@>`, so a key that is present-but-empty on every
    chunk of every unstructured document is pure index weight for a filter that
    can never match it.
    """
    metadata: dict[str, Any] = {}
    if block.headings_path:
        metadata["headings_path"] = list(block.headings_path)
    if block.page is not None:
        metadata["page"] = block.page
    return ChunkPiece(text=text, metadata=metadata)


def _whole(blocks: list[Block]) -> list[ChunkPiece]:
    """One piece for the whole document, or a refusal naming the fix.

    The guard is the point of the strategy having one: `whole` is the only
    setting whose failure mode is a provider-side context-length error halfway
    through an ingest, and "Unable to determine bedrock embedding provider" is
    not a message anyone can act on. Estimated tokens are enough to catch it —
    the cap is far enough below every real limit to absorb the estimate's error.
    """
    text = "\n\n".join(block.text for block in blocks if block.text.strip()).strip()
    if not text:
        return []
    tokens = count_tokens(text)
    if tokens > WHOLE_DOCUMENT_TOKEN_CAP:
        raise DocumentTooLargeError(
            f"This document is too large to embed without splitting "
            f"(about {tokens:,} tokens, limit {WHOLE_DOCUMENT_TOKEN_CAP:,}) — "
            "choose another split setting."
        )
    # The merged text spans every block, so no single block's headings or page
    # describe it. Claiming one would be worse than claiming none.
    return [ChunkPiece(text=text)]


def _by_heading(blocks: list[Block], *, target_tokens: int, overlap_pct: int) -> list[ChunkPiece]:
    """One piece per heading-bounded section, splitting only the oversize ones.

    A section that fits is emitted whole even when it is far under target — its
    boundaries are the author's, and packing two sections together to hit a size
    number is exactly the structure-blindness this strategy exists to fix.
    """
    pieces: list[ChunkPiece] = []
    for block in blocks:
        body = block.text.strip()
        if not body:
            continue
        if count_tokens(body) <= target_tokens:
            pieces.append(_piece(body, block))
            continue
        # Oversize: pack it by sentence, but every resulting piece keeps the
        # section's heading path — which is what makes the fallback lossless in
        # the way that matters for filtering.
        pieces.extend(
            _piece(text, block)
            for text in _pack_sentences(body, target_tokens=target_tokens, overlap_pct=overlap_pct)
        )
    return pieces


def _fixed(blocks: list[Block], *, target_tokens: int, overlap_pct: int) -> list[ChunkPiece]:
    """Sentence-boundary packing, per block.

    Per block rather than over the concatenated document so that a PDF's page
    numbers survive: a piece cannot say "page 7" if it was packed across the
    boundary between pages 7 and 8. The cost is a short final piece per block,
    which is the right trade — an accurate small chunk beats an inaccurately
    labelled large one.
    """
    pieces: list[ChunkPiece] = []
    for block in blocks:
        body = block.text.strip()
        if not body:
            continue
        pieces.extend(
            _piece(text, block)
            for text in _pack_sentences(body, target_tokens=target_tokens, overlap_pct=overlap_pct)
        )
    return pieces


def _pack_sentences(text: str, *, target_tokens: int, overlap_pct: int) -> list[str]:
    """Greedy sentence packing to `target_tokens`, with sentence-level overlap.

    Falls back to `chunk_text` when the text has no sentence boundaries at all —
    a CSV dump, a wall of log lines, minified anything. That is the path:
    the legacy window is still what handles the text it was the only option for.

    Overlap is expressed in whole trailing sentences (at least one whenever
    `overlap_pct` is non-zero), because half a sentence carried into the next
    chunk helps neither retrieval nor a reader.
    """
    target = max(1, target_tokens)
    sentences = [part.strip() for part in _SENTENCE_BOUNDARY.split(text) if part.strip()]
    if len(sentences) <= 1:
        from tamtree_nodes.knowledge.sources import chunk_text

        return chunk_text(text, target_tokens=target, overlap_pct=overlap_pct)

    chunks: list[str] = []
    current: list[str] = []
    current_tokens = 0
    for sentence in sentences:
        tokens = count_tokens(sentence)
        if current and current_tokens + tokens > target:
            chunks.append(" ".join(current))
            current = _overlap_tail(current, target_tokens=target, overlap_pct=overlap_pct)
            current_tokens = sum(count_tokens(part) for part in current)
        current.append(sentence)
        current_tokens += tokens
    if current:
        chunks.append(" ".join(current))
    return chunks


def _overlap_tail(sentences: list[str], *, target_tokens: int, overlap_pct: int) -> list[str]:
    """The trailing sentences to carry into the next chunk.

    Capped at half the chunk, mirroring `chunk_text`'s clamp: an overlap
    approaching the target would make each chunk mostly a repeat of the last,
    and the pack loop would stop making progress.
    """
    budget = min(max(overlap_pct, 0), 50) * target_tokens // 100
    if budget <= 0:
        return []
    tail: list[str] = []
    used = 0
    for sentence in reversed(sentences):
        tokens = count_tokens(sentence)
        if used + tokens > budget:
            break
        tail.insert(0, sentence)
        used += tokens

    if tail:
        return tail
    # Nothing fit — every candidate sentence is longer than the overlap budget.
    # Carry the last one anyway when it is smaller than a whole chunk, so a
    # configured overlap does not silently become no overlap on long-sentence
    # prose. Beyond that, decline: duplicating a sentence bigger than the target
    # would make the next chunk mostly a repeat of this one, which costs an
    # embedding call and buys no recall.
    last = sentences[-1]
    return [last] if count_tokens(last) <= target_tokens else []


# -- records ------------------------------------------------------------


def chunk_records(
    data: bytes,
    *,
    response_format: str,
    field_map: FieldMap,
    target_tokens: int = 800,
    where: str = "document",
) -> list[ChunkPiece]:
    """Structured bytes → pieces, through the shared record decoder.

    `parse_records` comes from `declarative` rather than being written again
    here, deliberately: `json`/`jsonl`/`csv` must mean the same thing whether the
    bytes came from an uploaded file or a declarative API operation, and two
    decoders that drift is a bug that gets reported as "the same file imports
    differently depending on where it came from". What this adds is the cap it
    has no reason to carry — a paginated operation is bounded by `max_pages`, an
    uploaded file by nothing.
    """
    records = decode_records(data, response_format, where=where)
    if len(records) > MAX_RECORDS:
        raise RecordMappingError(
            f"This file has more than {MAX_RECORDS:,} records "
            f"({len(records):,}) — split it into smaller files to index it."
        )
    return records_to_pieces(records, field_map, target_tokens=target_tokens)


def decode_records(data: bytes, response_format: str, *, where: str = "document") -> list[Any]:
    """`parse_records`, plus the one adjustment a *file* needs.

    A `json` body decodes to exactly one value — the document — so an array of
    records arrives wrapped in a list of one, which is right for an API response
    (whose records may be nested under a `record_path`) and wrong for a file
    someone uploaded because it *is* the list. Unwrapping a top-level array here
    is the whole difference; a `record_path` into a nested one stays /
    the job.
    """
    from tamtree_nodes.declarative import parse_records

    records = parse_records(data, response_format, where=where)
    if response_format == "json" and len(records) == 1 and isinstance(records[0], list):
        return list(records[0])
    return records


def records_to_pieces(
    records: Sequence[Any], field_map: FieldMap, *, target_tokens: int = 800
) -> list[ChunkPiece]:
    """Records → embeddable pieces, per the user's field map.

    The embed text is the chosen keys as `"key: value"` lines. That exact format
    is shared with the API source, and it is lines rather than prose because
    the key is part of what makes the value findable: a bare `"LK"` retrieves for
    nothing, `"country: LK"` retrieves for a question about countries.

    Small records are packed together up to `target_tokens` — a hundred one-line
    rows as a hundred embedding calls is a hundred times the cost for worse
    retrieval — **but only records whose metadata is identical**. Packing two
    rows with different `country` values would give the resulting chunk one of
    them, so a filter on the other would silently miss text it contains.
    Correctness of filtering beats density.
    """
    target = max(1, target_tokens)
    pieces: list[ChunkPiece] = []
    current: list[str] = []
    current_metadata: dict[str, Any] = {}
    current_tokens = 0

    def flush() -> None:
        nonlocal current, current_tokens
        if current:
            # Blank line between records so a packed chunk still reads as
            # several things rather than one run-on one.
            pieces.append(ChunkPiece(text="\n\n".join(current), metadata=dict(current_metadata)))
            current = []
            current_tokens = 0

    for index, record in enumerate(records):
        if not isinstance(record, dict):
            raise RecordMappingError(
                f"Record {index + 1} is a {type(record).__name__}, not an object with fields — "
                "field mapping needs records with named fields (a CSV row, a JSON object)."
            )
        text = _record_text(record, field_map.embed)
        if not text:
            # Every chosen field empty on this row: there is nothing to embed,
            # and a chunk of pure metadata would match every dense query weakly
            # and no keyword query at all.
            continue
        metadata = _record_metadata(record, field_map.metadata)
        tokens = count_tokens(text)
        if current and (metadata != current_metadata or current_tokens + tokens > target):
            flush()
        current_metadata = metadata
        current.append(text)
        current_tokens += tokens
    flush()
    return pieces


def _record_text(record: dict[str, Any], keys: Sequence[str]) -> str:
    """The chosen fields as `"key: value"` lines, skipping the empty ones.

    A missing key is skipped rather than written as `"key: "`: records in one
    file are often ragged, and a line asserting a field is blank is noise in
    both the embedding and the chunk a human reads.
    """
    lines = []
    for key in keys:
        value = render_value(record.get(key))
        if value:
            lines.append(f"{key}: {value}")
    return "\n".join(lines)


def _record_metadata(record: dict[str, Any], keys: Sequence[str]) -> dict[str, Any]:
    """The chosen fields as chunk metadata — scalars kept, everything else
    stringified.

    Scalars survive as themselves so `@>` matching compares like with like.
    Floats are kept faithfully even though the filter API accepts only
    string/integer/boolean (a float equality filter is fragile, and one store's
    match value rejects them outright): storing `19.99` as `"19.99"` would be a
    lie about the data to make a filter possible that should not be encouraged.

    Absent and null fields are omitted rather than written as `null`, matching
    what `_piece` does with empty block metadata and for the same reason — a key
    present-but-empty on every chunk is index weight for a filter that can never
    match it.
    """
    metadata: dict[str, Any] = {}
    for key in keys:
        value = record.get(key)
        if value is None:
            continue
        metadata[key] = (
            value if isinstance(value, str | int | float | bool) else render_value(value)
        )
    return metadata


def render_value(value: Any) -> str:
    """One value as text. Lists of scalars join with commas because that is how
    a tag list reads; anything else falls back to compact JSON, which at least
    keeps the structure legible to whoever has to debug the mapping."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return str(value)
    if isinstance(value, list) and all(
        isinstance(entry, str | int | float | bool) for entry in value
    ):
        return ", ".join(render_value(entry) for entry in value)
    return json.dumps(value, separators=(",", ":"), sort_keys=True, default=str)
