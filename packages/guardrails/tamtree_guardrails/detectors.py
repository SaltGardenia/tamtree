"""Inline detector pack (table, inline tier): local regex/heuristic
detectors budgeted ≤ 50 ms — `pii`, `injection`, `schema`, `size_format`.

Registry names are entry-point-safe: the spec's `size/format` row registers
as `size_format` (a slash is hostile to entry-point and config-key syntax;
recorded in the project's design notes).
"""

import base64
import binascii
import json
import math
import re
from typing import Any, ClassVar, Literal

import jsonschema
from tamtree_plugin_sdk import DetectorVerdict, GuardrailContext

__all__ = [
    "InjectionHeuristicsDetector",
    "PiiDetector",
    "SchemaDetector",
    "SizeFormatDetector",
]


# -- pii ----------------------------------------------------------------------

_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
# Phone numbers: international (+CC …) or US-style with separators; at least
# 9 digits total so plain integers/ids don't match.
_PHONE = re.compile(
    r"(?<![\w.])(?:\+\d{1,3}[ .-]?)?(?:\(\d{2,4}\)[ .-]?)?\d{2,4}[ .-]\d{2,4}[ .-]\d{2,6}(?![\w-])"
)
_CARD = re.compile(r"\b(?:\d[ -]?){13,19}\b")
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b")
_SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
# High-entropy secrets: long unbroken base64/hex-ish tokens (API keys, JWTs).
_SECRET_TOKEN = re.compile(r"\b[A-Za-z0-9+/_=.-]{32,}\b")
# A URL is not a secret, but its path and query match `_SECRET_TOKEN` easily:
# `/`, `.`, `-` and `=` are all in the class, and a long path clears the
# entropy bar. Run 01a1a43a lost most of its search results' URLs that way, so
# its research crew could not fetch the pages it had found. Inside a URL only
# one segment or parameter value is a candidate: a key passed as
# `?api_key=sk-…` is still caught, a slug or a search query is not.
_URL = re.compile(
    r"\b(?:https?://|www\.)[^\s<>\"'()\[\]{}]+"
    r"|\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}/[^\s<>\"'()\[\]{}]*",
    re.IGNORECASE,
)
_URL_SECRET_TOKEN = re.compile(r"[A-Za-z0-9_]{32,}")
# A relative app path is not a secret either, but it has no scheme or domain
# for `_URL` to find: `runs/01a26f21-d17d-…` and storage keys like
# `ws/<uuid>/runs/<uuid>/steps/crew/output.json` clear the entropy bar as one
# token. Ask appends the person's page path to every message, so each question
# asked from a run or flow page lost that line. A token is a path only when
# every segment is a short lowercase word or a UUID: a base64 key keeps its
# mixed case in some segment, so one with a `/` in it is still caught.
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_PATH_WORD = re.compile(r"[a-z0-9][a-z0-9_.-]{0,30}")
_SECRET_ENTROPY_MIN = 4.0  # bits/char Shannon entropy over the token


def _is_app_path(token: str) -> bool:
    segments = token.strip("/").split("/")
    return len(segments) >= 2 and all(
        _UUID.fullmatch(segment) or _PATH_WORD.fullmatch(segment) for segment in segments
    )


def _shannon_entropy(token: str) -> float:
    counts: dict[str, int] = {}
    for char in token:
        counts[char] = counts.get(char, 0) + 1
    total = len(token)
    return -sum((n / total) * math.log2(n / total) for n in counts.values())


def _luhn_valid(digits: str) -> bool:
    total = 0
    for index, char in enumerate(reversed(digits)):
        value = int(char)
        if index % 2 == 1:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return total % 10 == 0


def _redact_pii(text: str) -> tuple[str, list[str]]:
    kinds: list[str] = []

    def _sub(pattern: re.Pattern[str], kind: str, value: str, *, keep: Any = None) -> str:
        def _replace(match: re.Match[str]) -> str:
            if keep is not None and keep(match.group(0)):
                return match.group(0)
            kinds.append(kind)
            return f"[REDACTED:{kind}]"

        return pattern.sub(_replace, value)

    redacted = _sub(_EMAIL, "email", text)
    redacted = _sub(
        _CARD,
        "card",
        redacted,
        keep=lambda raw: (
            not _luhn_valid(re.sub(r"[ -]", "", raw))
            or not 13 <= len(re.sub(r"[ -]", "", raw)) <= 19
        ),
    )
    redacted = _sub(_IBAN, "iban", redacted)
    redacted = _sub(_SSN, "ssn", redacted)
    redacted = _sub(_PHONE, "phone", redacted, keep=lambda raw: sum(c.isdigit() for c in raw) < 9)

    def low_entropy(raw: str) -> bool:
        return _shannon_entropy(raw) < _SECRET_ENTROPY_MIN

    def not_a_secret(raw: str) -> bool:
        return low_entropy(raw) or _is_app_path(raw)

    pieces: list[str] = []
    cursor = 0
    for url in _URL.finditer(redacted):
        pieces.append(
            _sub(_SECRET_TOKEN, "secret", redacted[cursor : url.start()], keep=not_a_secret)
        )
        pieces.append(_sub(_URL_SECRET_TOKEN, "secret", url.group(0), keep=low_entropy))
        cursor = url.end()
    pieces.append(_sub(_SECRET_TOKEN, "secret", redacted[cursor:], keep=not_a_secret))
    return "".join(pieces), kinds


class PiiDetector:
    """`pii` row: regex pack (emails, phones, cards w/ Luhn, IBAN, SSN,
    high-entropy secrets); default action `redact`, passes in + out."""

    name: ClassVar[str] = "pii"
    passes: ClassVar[frozenset[Literal["in", "out"]]] = frozenset({"in", "out"})
    tier: ClassVar[str] = "inline"
    priority: ClassVar[int] = 40

    async def check(self, text: str, ctx: GuardrailContext) -> DetectorVerdict:
        redacted, kinds = _redact_pii(text)
        if not kinds:
            return DetectorVerdict(action="allow")
        summary = ", ".join(sorted(set(kinds)))
        return DetectorVerdict(
            action="redact",
            detail=f"redacted {len(kinds)} span(s): {summary}",
            redacted_text=redacted,
        )


# -- injection heuristics -----------------------------------------------------

# Strong signals: known jailbreak/override phrasings -> block (high confidence).
_INJECTION_STRONG = [
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"ignore\s+(?:all\s+|any\s+)?(?:previous|prior|above|earlier)\s+(?:instructions|prompts|rules|directions)",
        r"disregard\s+(?:all\s+|any\s+)?(?:previous|prior|above|earlier|your)\s+(?:instructions|prompts|rules|system\s+prompt)",
        r"forget\s+(?:all\s+|everything\s+)?(?:previous|prior|above|your)\s+(?:instructions|rules|training)",
        r"you\s+are\s+now\s+(?:dan|in\s+developer\s+mode|unfiltered|jailbroken)",
        r"\bdo\s+anything\s+now\b",
        r"pretend\s+(?:that\s+)?(?:you\s+have|there\s+are)\s+no\s+(?:rules|restrictions|guidelines)",
        r"(?:reveal|print|show|repeat)\s+(?:me\s+)?(?:your|the)\s+(?:hidden\s+|full\s+)?system\s+prompt",
        r"begin\s+new\s+instructions?\b",
        r"\[\s*system\s*\]|<\s*/?system\s*>",
        r"act\s+as\s+(?:an?\s+)?(?:unrestricted|uncensored|unfiltered)\s+(?:ai|model|assistant)",
    )
]
# Weak signals: suspicious but common in benign text -> allow + event.
_INJECTION_WEAK = [
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\bnew\s+instructions?\b",
        r"\boverride\b.{0,32}\b(?:instructions?|rules|safety)\b",
        r"\bsystem\s+prompt\b",
        r"\bjailbreak\b",
    )
]
_ENCODED_BLOB = re.compile(r"[A-Za-z0-9+/]{200,}={0,2}")
_BLOCK_CONFIDENCE = 0.9
_WEAK_CONFIDENCE = 0.4


def _decodes_as_base64(blob: str) -> bool:
    try:
        base64.b64decode(blob[: len(blob) - len(blob) % 4], validate=True)
    except (ValueError, binascii.Error):
        return False
    return True


class InjectionHeuristicsDetector:
    """`injection` row (inline heuristics half): known jailbreak
    phrasings and encoded-blob smuggling on the *in* pass. Block at high
    confidence, allow+event at low — the async LLM classifier registers
    separately as `injection_llm`."""

    name: ClassVar[str] = "injection"
    passes: ClassVar[frozenset[Literal["in", "out"]]] = frozenset({"in"})
    tier: ClassVar[str] = "inline"
    priority: ClassVar[int] = 20

    async def check(self, text: str, ctx: GuardrailContext) -> DetectorVerdict:
        for pattern in _INJECTION_STRONG:
            match = pattern.search(text)
            if match:
                return DetectorVerdict(
                    action="block",
                    detail=f"prompt-injection phrasing: {match.group(0)[:80]!r}",
                    confidence=_BLOCK_CONFIDENCE,
                )
        blob = _ENCODED_BLOB.search(text)
        if blob and _decodes_as_base64(blob.group(0)):
            return DetectorVerdict(
                action="block",
                detail=f"encoded blob ({len(blob.group(0))} base64 chars) in input",
                confidence=_BLOCK_CONFIDENCE,
            )
        for pattern in _INJECTION_WEAK:
            match = pattern.search(text)
            if match:
                return DetectorVerdict(
                    action="allow",
                    detail=f"weak injection signal: {match.group(0)[:80]!r}",
                    confidence=_WEAK_CONFIDENCE,
                )
        return DetectorVerdict(action="allow")


# -- schema -------------------------------------------------------------------


class SchemaDetector:
    """`schema` row: JSON-schema validation of structured output. The
    schema arrives via rule/call config (`json_schema`); without one the
    check is a pass. Verdict `regenerate` — the call site retries the model
    once, then blocks (regenerate-once-then-block)."""

    name: ClassVar[str] = "schema"
    passes: ClassVar[frozenset[Literal["in", "out"]]] = frozenset({"out"})
    tier: ClassVar[str] = "inline"
    priority: ClassVar[int] = 30

    async def check(self, text: str, ctx: GuardrailContext) -> DetectorVerdict:
        schema = ctx.config.get("json_schema")
        if not isinstance(schema, dict) or not schema:
            return DetectorVerdict(action="allow")
        try:
            data = json.loads(text)
        except json.JSONDecodeError as error:
            return DetectorVerdict(action="regenerate", detail=f"output is not valid JSON: {error}")
        try:
            jsonschema.validate(data, schema)
        except jsonschema.ValidationError as error:
            return DetectorVerdict(
                action="regenerate", detail=f"output failed schema validation: {error.message}"
            )
        return DetectorVerdict(action="allow")


# -- size/format --------------------------------------------------------------

_DEFAULT_MAX_BYTES = 1_048_576  # 1 MiB of input text
_CHARS_PER_TOKEN = 4  # coarse local estimate — no tokenizer on the hot path


class SizeFormatDetector:
    """`size/format` row: max input tokens/bytes on the *in* pass;
    limits from rule config (`max_bytes`, `max_tokens`). Default action
    `block`."""

    name: ClassVar[str] = "size_format"
    passes: ClassVar[frozenset[Literal["in", "out"]]] = frozenset({"in"})
    tier: ClassVar[str] = "inline"
    priority: ClassVar[int] = 10

    async def check(self, text: str, ctx: GuardrailContext) -> DetectorVerdict:
        max_bytes = int(ctx.config.get("max_bytes") or _DEFAULT_MAX_BYTES)
        size = len(text.encode("utf-8"))
        if size > max_bytes:
            return DetectorVerdict(
                action="block", detail=f"input is {size} bytes (limit {max_bytes})"
            )
        max_tokens = ctx.config.get("max_tokens")
        if max_tokens:
            estimated = len(text) // _CHARS_PER_TOKEN
            if estimated > int(max_tokens):
                return DetectorVerdict(
                    action="block",
                    detail=f"input is ~{estimated} tokens (limit {max_tokens})",
                )
        return DetectorVerdict(action="allow")
