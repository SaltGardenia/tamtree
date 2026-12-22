"""Bytes to text.

This module is the join that makes indexing work. `tamtree.knowledge_chunk`
reads a **text** field off an item; an object store hands you **bytes**; and no
built-in node converts one to the other, so a bucket-to-vector-store flow
currently needs a Code node in the middle. `extract_text` removes that step.

`pypdf` and `beautifulsoup4` are imported **lazily, inside the branch that needs
them**, so a plain-text or Markdown object never pays for either — the same
posture `tamtree_nodes.knowledge.chunking` takes. They are vendored as dependencies of
this distribution rather than reused from `tamtree_nodes` because a plugin
reaches the platform through the SDK, never by importing another package.
"""

from __future__ import annotations

from typing import Final

__all__ = ["extract_text", "is_extractable"]

_PDF_MIMES: Final = frozenset({"application/pdf", "application/x-pdf"})
_HTML_MIMES: Final = frozenset({"text/html", "application/xhtml+xml"})

# Everything else is decoded as UTF-8. Restricting the decode path to types we
# can name would reject `application/x-ndjson`, `text/x-python` and every other
# textual type nobody thought to list, so the rule is inverted: decode unless
# the bytes are recognisably a binary container.
_OPAQUE_PREFIXES: Final = ("image/", "audio/", "video/", "font/")
_OPAQUE_MIMES: Final = frozenset(
    {
        "application/octet-stream",
        "application/zip",
        "application/gzip",
        "application/x-tar",
        "application/vnd.ms-excel",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    }
)


def is_extractable(mime_type: str) -> bool:
    """Whether `extract_text` can produce anything useful for this type."""
    mime = mime_type.split(";", 1)[0].strip().lower()
    if mime in _PDF_MIMES or mime in _HTML_MIMES:
        return True
    return not (mime in _OPAQUE_MIMES or mime.startswith(_OPAQUE_PREFIXES))


def extract_text(data: bytes, mime_type: str) -> str:
    """The readable text of an object, or `""` when there is none.

    **Never raises.** A corrupt PDF in the middle of a 10 000-object bucket must
    cost that one document its text, not the whole run its progress — and the
    empty string is a signal the caller can act on (skip the chunk) where an
    exception is only a stack trace. The same posture `chunk_document`'s callers
    take with unparseable metadata.
    """
    mime = mime_type.split(";", 1)[0].strip().lower()

    if mime in _PDF_MIMES:
        return _pdf_text(data)
    if mime in _HTML_MIMES:
        return _html_text(data)
    if not is_extractable(mime):
        return ""
    return data.decode("utf-8", errors="replace")


def _pdf_text(data: bytes) -> str:
    import io

    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        # Page order is the reading order; joined with blank lines so a
        # paragraph-aware chunker still sees page boundaries as breaks.
        pages = [(page.extract_text() or "").strip() for page in reader.pages]
    except Exception:
        return ""
    return "\n\n".join(page for page in pages if page)


def _html_text(data: bytes) -> str:
    try:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(data.decode("utf-8", errors="replace"), "html.parser")
        # Script and style content is text to a parser and noise to an index;
        # dropping it here is cheaper than filtering embeddings later.
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        return soup.get_text(separator="\n").strip()
    except Exception:
        return ""
