"""Turn counting and the passages a crew's answer may cite."""

import json
import re
from typing import Any


class _TurnClock:
    """Segment state every tool shim shares: the turn counter (the segment
    loop advances it, shims read it for the idempotency key) and,
    the citation book the knowledge tool's passages are numbered in."""

    def __init__(self, start: int = 0) -> None:
        self.turn = start
        self.citations = CitationBook()


#: `[3]`, the citation marker the agent is told to use.
_CITATION_MARKER = re.compile(r"\[(\d{1,3})\]")


#: How much of a cited passage travels with the citation, for a popover.
_SNIPPET_CHARS = 300


#: How much travels for the groundedness check of the claims that cite it.
_CITED_TEXT_CHARS = 2000


class CitationBook:
    """Every passage a citing tool returned in this
    thread, numbered in the order first seen.

    The numbers are the platform's, written into the tool output the model
    reads (`"n": 3`), so a `[3]` in the answer can be resolved to the passage
    it names — and a number the agent was never shown resolves to nothing,
    rather than to an invented source. The same passage returned twice keeps
    its first number.

    Every crew run steps, and a step is one model call: the search runs
    in one step and the answer citing it comes in a later one. So the book is
    `seed`ed at the start of each step from the thread's own tool messages,
    which carry the numbers the model was shown, rather than kept in memory."""

    def __init__(self) -> None:
        self._numbers: dict[str, int] = {}
        self._entries: dict[int, dict[str, Any]] = {}

    @staticmethod
    def _key(chunk: dict[str, Any]) -> str:
        return f"{chunk.get('kb_id') or ''}\x1f{chunk['id']}"

    def seed(self, messages: list[Any]) -> None:
        """Take back the numbers earlier steps wrote into tool results."""
        for message in messages:
            if str(getattr(message, "type", "")) != "tool":
                continue
            content = getattr(message, "content", None)
            if not isinstance(content, str) or '"n"' not in content:
                continue
            try:
                output = json.loads(content).get("output")
            except (ValueError, AttributeError):
                continue
            chunks = output.get("chunks") if isinstance(output, dict) else None
            for chunk in chunks if isinstance(chunks, list) else []:
                n = chunk.get("n") if isinstance(chunk, dict) else None
                if not isinstance(n, int) or isinstance(n, bool) or n < 1 or not chunk.get("id"):
                    continue
                if n not in self._entries:
                    self._numbers.setdefault(self._key(chunk), n)
                    self._entries[n] = _citation_entry(n, chunk)

    def number(self, output: dict[str, Any]) -> dict[str, Any]:
        chunks = output.get("chunks")
        if not isinstance(chunks, list):
            return output
        numbered: list[Any] = []
        for chunk in chunks:
            if not isinstance(chunk, dict) or not chunk.get("id"):
                numbered.append(chunk)
                continue
            key = self._key(chunk)
            n = self._numbers.get(key)
            if n is None:
                n = max(self._entries, default=0) + 1
                self._numbers[key] = n
                self._entries[n] = _citation_entry(n, chunk)
            numbered.append({**chunk, "n": n})
        return {**output, "chunks": numbered}

    def resolve(self, answer: str) -> list[dict[str, Any]]:
        """The passages `answer` cites, in the order first cited."""
        cited: list[int] = []
        for match in _CITATION_MARKER.finditer(answer):
            n = int(match.group(1))
            if n in self._entries and n not in cited:
                cited.append(n)
        return [self._entries[n] for n in cited]


def _citation_entry(n: int, chunk: dict[str, Any]) -> dict[str, Any]:
    raw = chunk.get("citation")
    citation: dict[str, Any] = raw if isinstance(raw, dict) else {}
    entry = {
        "n": n,
        "chunk_id": chunk.get("id"),
        "kb_id": chunk.get("kb_id"),
        "document_id": chunk.get("document_id"),
        "title": citation.get("title"),
        "uri": citation.get("uri"),
        "page": citation.get("page"),
        "bbox": citation.get("bbox"),
        "image_ref": citation.get("image_ref"),
        "provider_doc_id": citation.get("provider_doc_id"),
        "snippet": " ".join(str(chunk.get("text") or "").split())[:_SNIPPET_CHARS],
        # Enough of the passage for groundedness to check what cites it.
        "text": str(chunk.get("text") or "")[:_CITED_TEXT_CHARS],
    }
    return {key: value for key, value in entry.items() if value not in (None, "", [])}
