"""Interim synchronous skill scan.

Checks = secret/credential patterns + entropy + size. Runs inline on
skill create/edit and sets `scan_status` to `clean` or `quarantined`
immediately; the full async `SkillScanWorkflow` (injection heuristics
reusing the guardrail detectors, re-scan on policy change) lands
and reuses these checks.

Findings never contain the matched secret itself — they are stored in
`skill_versions.scan_findings` and rendered in the Skills UI, so echoing
the credential back would defeat the scan (spirit: secrets never
in API responses).

**Severity.** A finding carries `block`, `warn` or `info`, and only
`block` findings quarantine. The advisory tiers exist because the honest answer
to "is this skill safe?" is not always yes/no: a skill with a one-word
description or a link to a page the agent will be told to read is not something
to refuse, but it is something the author should see. Keeping them out of the
verdict is what makes the verdict trustworthy — a scanner that quarantines on
style loses the argument the first time someone needs their skill back, and the
answer to "let me override it" is that there is nothing to override, because
nothing blocks that is not genuinely a block.

`severity` defaults to `block` so every stored finding — written before this
field existed — deserializes as one, which is correct: those findings did
quarantine their version.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Literal

from pydantic import BaseModel

__all__ = [
    "ENTROPY_MIN_LENGTH",
    "ENTROPY_THRESHOLD",
    "ENTROPY_WARN_THRESHOLD",
    "MAX_SKILL_BYTES",
    "MIN_DESCRIPTION_CHARS",
    "SOFT_BODY_BYTES",
    "ScanFinding",
    "ScanResult",
    "Severity",
    "scan_skill_markdown",
]

# Size limit for one SKILL.md version. Prompt modules are prose;
# anything bigger is either data smuggling or a mistake.
MAX_SKILL_BYTES = 64 * 1024

# Advisory size line, half the hard cap. Not a limit — a skill this long is
# usually a document that wanted to be three skills, and an agent reads all of
# it on every turn.
SOFT_BODY_BYTES = 32 * 1024

# High-entropy detection: candidate tokens of at least this length from a
# base64/hex-ish alphabet, flagged above this Shannon entropy (bits/char).
# 4.2 sits above pure-hex content (git SHAs, UUIDs ≈ 4.0) but below random
# base64 secrets (≈ 4.6+) — validated against the golden corpus in
# tests/data/skillscan/.
ENTROPY_MIN_LENGTH = 24
ENTROPY_THRESHOLD = 4.2

# The advisory band below it. 3.8 is where hex identifiers live, so this fires
# on exactly the material the block threshold was tuned to let through — which
# is the point: a git SHA is fine, and the author is the one who can tell a SHA
# from a token at a glance.
ENTROPY_WARN_THRESHOLD = 3.8

# A `description` shorter than this is not a description. It is the field agents
# read to decide *whether* to use a skill, so a blank one makes the skill
# invisible in practice.
MIN_DESCRIPTION_CHARS = 10

# Entropy required on the value of a `key = "..."`-style assignment before
# it counts as a credential (placeholders like `your-api-key-here` stay
# clean).
_ASSIGNMENT_ENTROPY_THRESHOLD = 3.5

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("aws_access_key_id", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    (
        "github_token",
        re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36}\b|\bgithub_pat_[A-Za-z0-9_]{22,}\b"),
    ),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("openai_api_key", re.compile(r"\bsk-[A-Za-z0-9_-]{32,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    (
        "jwt",
        re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    ),
)

# No leading \b: env-style names (ACME_API_KEY) put a word char before the
# keyword, which a boundary anchor would miss.
# The value is taken whole — the first lookahead stops a backtrack to a
# 16-char prefix — and is not a secret when a colon follows it, because then
# it is a YAML *key*: `credentials:\n  google_service_account: google` is a
# block mapping from a credential type to a slot, not a 22-char literal
# assigned to `credentials`. `\s*` still spans the newline, so a value on the
# next line (`token:\n  <secret>`) is still caught.
_ASSIGNMENT_PATTERN = re.compile(
    r"(?i)(?:api[_-]?key|secret|password|passwd|token|credential)s?"
    r"[\"']?\s*[:=]\s*[\"']?([A-Za-z0-9+/=_-]{16,})(?![A-Za-z0-9+/=_-])"
    r"(?![\"']?[ \t]*:)[\"']?"
)

_WORD_PATTERN = re.compile(r"\S+")
_TOKEN_PATTERN = re.compile(rf"[A-Za-z0-9+/=_-]{{{ENTROPY_MIN_LENGTH},}}")

# Host out of an http(s) URL. Deliberately generous about what ends a host so a
# link inside markdown syntax (`[text](https://host/path)`) still resolves.
_URL_HOST_PATTERN = re.compile(r"https?://([A-Za-z0-9.\-]+)", re.IGNORECASE)

#: How many domains the `external_urls` detail names before it stops listing.
_MAX_LISTED_DOMAINS = 5

#: How many tokens the `near_threshold_entropy` detail describes before it stops
#: listing. Same reason as the domains cap: a finding is a sentence, not a dump.
_MAX_LISTED_TOKENS = 5

Severity = Literal["block", "warn", "info"]


class ScanFinding(BaseModel):
    rule: str
    detail: str  # human-readable; never contains the matched content
    #: `block` quarantines; `warn`/`info` are advisory and never affect the
    #: verdict. Defaults to `block` so findings stored before this field
    #: existed deserialize as what they were.
    severity: Severity = "block"


class ScanResult(BaseModel):
    status: Literal["clean", "quarantined"]
    findings: list[ScanFinding]


def _shannon_entropy(value: str) -> float:
    """Empirical Shannon entropy in bits per character."""
    if not value:
        return 0.0
    counts = Counter(value)
    total = len(value)
    return -sum((n / total) * math.log2(n / total) for n in counts.values())


def _entropy_findings(content: str) -> tuple[list[ScanFinding], list[ScanFinding]]:
    """`(blocking, advisory)` entropy findings from one pass over the content.

    One loop, two thresholds: the block band is unchanged, and the band just
    below it — where hex identifiers live — becomes a warning instead of the
    silence it was, so an author who pasted a real token that happens to look
    like a SHA at least sees it named."""
    blocking: list[ScanFinding] = []
    near: list[tuple[int, float]] = []
    for word_match in _WORD_PATTERN.finditer(content):
        word = word_match.group()
        if "://" in word:  # URLs carry long low-signal path/query segments
            continue
        for token_match in _TOKEN_PATTERN.finditer(word):
            token = token_match.group()
            entropy = _shannon_entropy(token)
            if entropy >= ENTROPY_THRESHOLD:
                blocking.append(
                    ScanFinding(
                        rule="high_entropy",
                        detail=(
                            f"high-entropy string ({len(token)} chars, "
                            f"{entropy:.2f} bits/char) looks like a credential"
                        ),
                    )
                )
            elif entropy >= ENTROPY_WARN_THRESHOLD:
                near.append((len(token), entropy))
    return blocking, _near_threshold_findings(near)


def _near_threshold_findings(near: list[tuple[int, float]]) -> list[ScanFinding]:
    """One advisory for the whole document, not one per token.

    A document full of hex identifiers — a changelog, a lockfile pasted into a
    skill — has hundreds of tokens in the warning band, and a report with
    hundreds of identical rows says less than a report with one row saying
    "hundreds". `_external_url_findings` collapses the same way, and for the
    same reason: an advisory exists to be read."""
    if not near:
        return []
    if len(near) == 1:
        length, entropy = near[0]
        return [
            ScanFinding(
                rule="near_threshold_entropy",
                severity="warn",
                detail=(
                    f"a {length}-char string ({entropy:.2f} bits/char) looks "
                    "unusual — double-check it isn't a credential"
                ),
            )
        ]
    listed = ", ".join(
        f"{length} chars at {entropy:.2f} bits/char"
        for length, entropy in sorted(near, key=lambda item: (-item[1], -item[0]))[
            :_MAX_LISTED_TOKENS
        ]
    )
    more = len(near) - _MAX_LISTED_TOKENS
    suffix = f" and {more} more" if more > 0 else ""
    return [
        ScanFinding(
            rule="near_threshold_entropy",
            severity="warn",
            detail=(
                f"{len(near)} strings look unusual — double-check none is a "
                f"credential: {listed}{suffix}"
            ),
        )
    ]


def _description_findings(content_md: str) -> list[ScanFinding]:
    """Advise on a `description` an agent cannot act on."""
    from tamtree_ai.skills.markdown import SkillMarkdownError, parse_skill_markdown

    try:
        parsed = parse_skill_markdown(content_md)
    except SkillMarkdownError:
        # Not a SKILL.md at all. The strict parser rejects it upstream of any
        # write, and this scanner is also used as a general secret sweep over
        # non-skill files (template packages, git-sync snapshots) where
        # authoring advice would be noise.
        return []
    if len(parsed.description.strip()) >= MIN_DESCRIPTION_CHARS:
        return []
    return [
        ScanFinding(
            rule="weak_description",
            severity="warn",
            detail=(
                "the description is how agents decide when to use a skill — "
                "add one or two sentences"
            ),
        )
    ]


def _body_bytes(content_md: str, total: int) -> int:
    from tamtree_ai.skills.markdown import SkillMarkdownError, parse_skill_markdown

    try:
        return len(parse_skill_markdown(content_md).body.encode("utf-8"))
    except SkillMarkdownError:
        return total


def _external_url_findings(content_md: str) -> list[ScanFinding]:
    """Inventory the outside content a skill points an agent at.

    Never a block, and not a judgement: dynamic context loading — a skill that
    tells the agent to go read a page at use time — is the supply-chain vector
    Datadog's teardown found first, and the useful thing a scanner can do about
    it is make sure the author *knows* the links are there."""
    domains: list[str] = []
    for match in _URL_HOST_PATTERN.finditer(content_md):
        host = match.group(1).lower().rstrip(".")
        if host and host not in domains:
            domains.append(host)
    if not domains:
        return []
    listed = ", ".join(sorted(domains)[:_MAX_LISTED_DOMAINS])
    more = len(domains) - _MAX_LISTED_DOMAINS
    suffix = f" and {more} more" if more > 0 else ""
    plural = "site" if len(domains) == 1 else "sites"
    return [
        ScanFinding(
            rule="external_urls",
            severity="info",
            detail=f"links to {len(domains)} outside {plural}: {listed}{suffix}",
        )
    ]


def scan_skill_markdown(content_md: str) -> ScanResult:
    """Scan one SKILL.md version (frontmatter included) synchronously.

    The verdict is decided by `block` findings alone; `warn`/`info` findings ride
    along for the author to read and never quarantine anything."""
    findings: list[ScanFinding] = []

    size = len(content_md.encode("utf-8"))
    if size > MAX_SKILL_BYTES:
        findings.append(
            ScanFinding(
                rule="size",
                detail=f"content is {size} bytes; the limit is {MAX_SKILL_BYTES} bytes",
            )
        )

    for rule, pattern in _SECRET_PATTERNS:
        if pattern.search(content_md):
            findings.append(
                ScanFinding(rule=rule, detail=f"matches the {rule.replace('_', ' ')} pattern")
            )

    for match in _ASSIGNMENT_PATTERN.finditer(content_md):
        value = match.group(1)
        if _shannon_entropy(value) >= _ASSIGNMENT_ENTROPY_THRESHOLD:
            findings.append(
                ScanFinding(
                    rule="assigned_secret",
                    detail=f"a credential-named field is assigned a {len(value)}-char literal",
                )
            )

    entropy_blocking, entropy_advisory = _entropy_findings(content_md)
    findings.extend(entropy_blocking)

    findings.extend(_description_findings(content_md))

    body_bytes = _body_bytes(content_md, size)
    if size <= MAX_SKILL_BYTES and body_bytes > SOFT_BODY_BYTES:
        findings.append(
            ScanFinding(
                rule="large_body",
                severity="warn",
                detail=(
                    f"the skill body is {body_bytes} bytes; the hard limit is "
                    f"{MAX_SKILL_BYTES} bytes, and agents work better with shorter, "
                    "more focused skills"
                ),
            )
        )

    findings.extend(entropy_advisory)
    findings.extend(_external_url_findings(content_md))

    blocked = any(finding.severity == "block" for finding in findings)
    return ScanResult(status="quarantined" if blocked else "clean", findings=findings)
