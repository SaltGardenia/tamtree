"""SKILL.md frontmatter parsing."""

import pytest
from tamtree_ai.skills.markdown import NAME_MAX_LENGTH, SkillMarkdownError, parse_skill_markdown

VALID = """---
name: refund-workflow
description: How to process refunds.
---

# Refund workflow

Process refunds within 30 days.
"""


def test_parses_name_description_and_body() -> None:
    parsed = parse_skill_markdown(VALID)
    assert parsed.name == "refund-workflow"
    assert parsed.description == "How to process refunds."
    assert parsed.body.startswith("# Refund workflow")
    assert "30 days" in parsed.body


def test_quoted_values_are_unquoted() -> None:
    parsed = parse_skill_markdown('---\nname: "quoted name"\n---\nbody')
    assert parsed.name == "quoted name"


def test_unknown_frontmatter_keys_are_ignored() -> None:
    parsed = parse_skill_markdown("---\nname: x\nversion: 3\nauthor: someone\n---\nbody")
    assert parsed.name == "x"


def test_description_defaults_empty() -> None:
    assert parse_skill_markdown("---\nname: x\n---\nbody").description == ""


def test_missing_frontmatter_rejected() -> None:
    with pytest.raises(SkillMarkdownError, match="must start with"):
        parse_skill_markdown("# Just markdown\n")


def test_unterminated_frontmatter_rejected() -> None:
    with pytest.raises(SkillMarkdownError, match="not terminated"):
        parse_skill_markdown("---\nname: x\ndescription: never closed")


def test_missing_name_rejected() -> None:
    with pytest.raises(SkillMarkdownError, match="non-empty 'name'"):
        parse_skill_markdown("---\ndescription: no name\n---\nbody")


def test_an_over_long_name_is_a_skill_markdown_error_not_a_validation_error() -> None:
    """`ParsedSkill` bounds the name, but every caller catches
    `SkillMarkdownError` alone — a bare pydantic `ValidationError` escaping here
    is a 500 on the API and an aborted walk in the upstream refetch."""
    with pytest.raises(SkillMarkdownError, match="the limit is 200"):
        parse_skill_markdown(f"---\nname: {'a' * (NAME_MAX_LENGTH + 1)}\n---\nbody")


def test_a_name_exactly_at_the_limit_is_accepted() -> None:
    name = "a" * NAME_MAX_LENGTH
    assert parse_skill_markdown(f"---\nname: {name}\n---\nbody").name == name


def test_non_key_value_line_rejected() -> None:
    with pytest.raises(SkillMarkdownError, match="key: value"):
        parse_skill_markdown("---\nname: x\n- a list item\n---\nbody")


def test_golden_corpus_files_parse() -> None:
    from pathlib import Path

    corpus = Path(__file__).parent / "data" / "skillscan"
    for path in sorted(corpus.rglob("*.md")):
        parsed = parse_skill_markdown(path.read_text())
        assert parsed.name
