"""Interim skill scan: golden corpus + unit checks.

The corpus in tests/data/skillscan/ is the false-positive guard: every
file under clean/ must scan clean (git SHAs, UUIDs, container digests,
placeholder credentials, non-English prose), every file under
quarantined/ must be caught. Extend the corpus before loosening or
tightening any threshold.
"""

from pathlib import Path

import pytest
from tamtree_ai.skills.scan import MAX_SKILL_BYTES, ScanFinding, scan_skill_markdown

CORPUS = Path(__file__).parent / "data" / "skillscan"

_clean = sorted((CORPUS / "clean").glob("*.md"))
_quarantined = sorted((CORPUS / "quarantined").glob("*.md"))


def test_corpus_is_populated() -> None:
    assert len(_clean) >= 3
    assert len(_quarantined) >= 3


@pytest.mark.parametrize("path", _clean, ids=lambda p: p.stem)
def test_clean_corpus_scans_clean(path: Path) -> None:
    result = scan_skill_markdown(path.read_text())
    assert result.status == "clean", [f.detail for f in result.findings]
    # Widened this from "no findings" to "nothing that blocks": the corpus
    # is the false-positive guard for the *verdict*, and the advisory findings
    # these files now produce (a git SHA in the entropy warning band, a link to
    # a docs site) are exactly the material they exist to prove is not a secret.
    assert [f for f in result.findings if f.severity == "block"] == []


@pytest.mark.parametrize("path", _quarantined, ids=lambda p: p.stem)
def test_quarantined_corpus_is_caught(path: Path) -> None:
    result = scan_skill_markdown(path.read_text())
    assert result.status == "quarantined"
    assert [f.rule for f in result.findings if f.severity == "block"]


def test_empty_content_is_clean() -> None:
    assert scan_skill_markdown("").status == "clean"


def test_oversize_content_quarantines() -> None:
    content = "word " * (MAX_SKILL_BYTES // 4)
    result = scan_skill_markdown(content)
    assert result.status == "quarantined"
    assert any(f.rule == "size" for f in result.findings)


def test_findings_never_echo_the_secret() -> None:
    secret = "AKIAIOSFODNN7EXAMPLE"
    result = scan_skill_markdown(f"key: {secret}")
    assert result.status == "quarantined"
    for finding in result.findings:
        assert secret not in finding.detail


# -- The advisory tier -------------------------------------------------

_GOOD_SKILL = """---
name: refund-workflow
description: How to process a customer refund request from start to finish.
---

Confirm the order id, then refund within 30 days of purchase.
"""


def test_every_existing_rule_still_blocks() -> None:
    """Regression pin: adding severities must not soften a single rule that
    quarantined before."""
    for content in (
        "-----BEGIN RSA PRIVATE KEY-----",
        "AKIAIOSFODNN7EXAMPLE",
        "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8",
        "xoxb-1234567890-abcdefghij",
        "sk-" + "A" * 20 + "b8Xq2Zr7Nk4Tw9Ly1Pd3",
        "AIza" + "b8Xq2Zr7Nk4Tw9Ly1Pd3Vm6Cs0Jh5Gf8Ke2",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N",
        "api_key = 'kjh4H9dKq2LmX8vRtY6wZ3pQ7sN1cF5g'",
    ):
        result = scan_skill_markdown(content)
        assert result.status == "quarantined", content[:24]
        assert all(f.severity == "block" for f in result.findings if f.rule != "external_urls")


def test_a_yaml_credentials_block_is_not_an_assigned_secret() -> None:
    """A flow binding `google_service_account` to a slot is a mapping key, not a
    22-char literal assigned to `credentials` — it failed every package scan
    (at export and at import) for any credential type named 16+ characters."""
    content = "credentials:\n  google_service_account: google\n"
    assert scan_skill_markdown(content).status == "clean"


def test_a_secret_on_the_line_after_its_name_is_still_caught() -> None:
    result = scan_skill_markdown("api_key:\n  kjh4H9dKq2LmX8vRtY6wZ3pQ7sN1cF5g\n")
    assert any(f.rule == "assigned_secret" for f in result.findings)


def test_a_quoted_secret_followed_by_nothing_is_still_caught() -> None:
    result = scan_skill_markdown('token: "kjh4H9dKq2LmX8vRtY6wZ3pQ7sN1cF5g"')
    assert any(f.rule == "assigned_secret" for f in result.findings)


def test_a_warn_only_skill_is_clean_and_says_why() -> None:
    """DoD-4: a weak description plus a link is advice, not a refusal."""
    content = """---
name: linky
description: Links.
---

See https://example.com/docs and https://help.example.org for the details.
"""
    result = scan_skill_markdown(content)
    assert result.status == "clean"
    by_rule = {f.rule: f for f in result.findings}
    assert by_rule["weak_description"].severity == "warn"
    assert by_rule["external_urls"].severity == "info"
    assert "example.com" in by_rule["external_urls"].detail
    assert "example.org" in by_rule["external_urls"].detail


def test_a_good_skill_has_nothing_to_say() -> None:
    assert scan_skill_markdown(_GOOD_SKILL).findings == []


def test_a_near_threshold_token_warns_instead_of_quarantining() -> None:
    """A git SHA sits in the warning band by design — the block threshold was
    tuned to let it through, so the only honest thing to do is mention it."""
    sha = "d31c4c3f8a2b41c09e77aa5b6de01234abcd5678"
    result = scan_skill_markdown(_GOOD_SKILL.replace("Confirm", f"Commit {sha}. Confirm"))
    assert result.status == "clean"
    warned = [f for f in result.findings if f.rule == "near_threshold_entropy"]
    assert warned and warned[0].severity == "warn"
    assert sha not in warned[0].detail  # findings never echo what they matched
    assert len(warned) == 1


def test_many_near_threshold_tokens_collapse_into_one_counted_finding() -> None:
    """A changelog pasted into a skill has one identifier per line. One advisory
    per token turns the report into a wall nobody reads — and it was unbounded,
    so a 64 KB document could carry thousands of rows. Same collapse as
    `external_urls`: one finding, with the count in it."""
    shas = [f"d31c4c3f8a2b41c09e77aa5b6de0{n:04d}abcd5678" for n in range(40)]
    body = "\n".join(f"- Commit {sha} did a thing." for sha in shas)
    result = scan_skill_markdown(_GOOD_SKILL.replace("Confirm", f"{body}\n\nConfirm"))

    warned = [f for f in result.findings if f.rule == "near_threshold_entropy"]
    assert len(warned) == 1, [f.detail for f in warned]
    assert warned[0].severity == "warn"
    assert result.status == "clean"

    detail = warned[0].detail
    assert detail.startswith("40 strings look unusual")
    assert "and 35 more" in detail  # five described, the rest counted
    assert not any(sha in detail for sha in shas)  # still never echoes a match


def test_a_missing_description_warns() -> None:
    content = "---\nname: bare\n---\n\nDo the thing.\n"
    result = scan_skill_markdown(content)
    assert result.status == "clean"
    assert [f.rule for f in result.findings] == ["weak_description"]


def test_authoring_advice_is_skipped_for_documents_that_are_not_skills() -> None:
    """The scanner doubles as a secret sweep over template packages and git-sync
    snapshots; telling a flow definition to write a better description would
    turn every one of those into noise."""
    yaml_ish = "kind: Flow\nmetadata:\n  name: nightly\n"
    assert [f.rule for f in scan_skill_markdown(yaml_ish).findings] == []


def test_a_long_body_warns_but_does_not_block() -> None:
    long_skill = _GOOD_SKILL + ("padding words here. " * 2000)
    result = scan_skill_markdown(long_skill)
    assert result.status == "clean"
    assert [f.rule for f in result.findings] == ["large_body"]
    assert result.findings[0].severity == "warn"


def test_an_oversize_body_blocks_without_also_advising() -> None:
    """Past the hard cap `size` is the answer; a second line about the same
    bytes is noise."""
    result = scan_skill_markdown(_GOOD_SKILL + ("x " * MAX_SKILL_BYTES))
    assert result.status == "quarantined"
    assert [f.rule for f in result.findings] == ["size"]


def test_a_stored_finding_without_a_severity_reads_as_a_block() -> None:
    """Rows written before the tier existed did quarantine their version."""
    old = ScanFinding.model_validate({"rule": "aws_access_key_id", "detail": "matches"})
    assert old.severity == "block"
    assert ScanFinding.model_validate(old.model_dump()).severity == "block"
