"""Codegen prompt assembly, redaction, and reply parsing.

No model and no database: this is the part of AI generation that decides *what
leaves the deployment*, and it is worth testing where it can be read directly.
The endpoint's gates live in `test_studio_code.py`.
"""

from typing import Any

import pytest
from tamtree_server.code.gen import (
    MAX_SAMPLE_CHARS,
    CodeGenIn,
    apply_redactor,
    build_messages,
    parse_reply,
    redact_sample,
)


def _user(messages: list[dict[str, str]]) -> str:
    return next(m["content"] for m in messages if m["role"] == "user")


# -- what goes into the prompt --------------------------------------------------


def test_input_data_contributes_names_but_never_values() -> None:
    # The load-bearing assertion of this module. A row's value can hold live
    # customer data pulled through `{{ }}`; only its name teaches the model
    # anything, so only the name may travel.
    body = CodeGenIn(prompt="sum the amounts", language="python")
    text = _user(build_messages(body, input_names=["amount", "currency"], packages=[]))
    assert "amount" in text and "currency" in text


def test_the_contract_matches_the_language() -> None:
    python = _user(build_messages(CodeGenIn(prompt="x"), input_names=[], packages=[]))
    assert "list of dicts" in python

    js = _user(
        build_messages(CodeGenIn(prompt="x", language="javascript"), input_names=[], packages=[])
    )
    # The npm import form that actually runs — the bug, taught to the model
    # so generated code does not reproduce it.
    assert 'await import("npm:name")' in js
    assert "Top-level `import` is a syntax error" in js


def test_declared_packages_are_listed_and_absence_is_stated() -> None:
    with_pkgs = _user(
        build_messages(CodeGenIn(prompt="x"), input_names=[], packages=["python-slugify==8.0.4"])
    )
    assert "python-slugify==8.0.4" in with_pkgs
    assert "nothing else is installed" in with_pkgs

    without = _user(build_messages(CodeGenIn(prompt="x"), input_names=[], packages=[]))
    # Saying "none" beats saying nothing: silence invites invented imports.
    assert "standard library only" in without


def test_current_code_travels_only_in_modify_and_fix() -> None:
    for mode in ("modify", "fix"):
        body = CodeGenIn(prompt="x", mode=mode, current_code="items = broken()")
        assert "items = broken()" in _user(build_messages(body, input_names=[], packages=[]))

    write = CodeGenIn(prompt="x", mode="write", current_code="items = broken()")
    assert "items = broken()" not in _user(build_messages(write, input_names=[], packages=[]))


def test_fix_mode_carries_the_error_and_logs() -> None:
    body = CodeGenIn(
        prompt="fix it",
        mode="fix",
        current_code="items = items['x']",
        error="TypeError: list indices must be integers",
        logs=["about to index"],
    )
    text = _user(build_messages(body, input_names=[], packages=[]))
    assert "TypeError: list indices" in text
    assert "about to index" in text
    assert "Change as little as possible" in text


def test_write_mode_never_carries_an_error_even_if_one_is_sent() -> None:
    # A client that reuses its state object must not leak the last failure into
    # an unrelated generation.
    body = CodeGenIn(prompt="x", mode="write", error="TypeError: boom", logs=["noise"])
    text = _user(build_messages(body, input_names=[], packages=[]))
    assert "boom" not in text and "noise" not in text


def test_an_unknown_language_falls_back_rather_than_omitting_the_contract() -> None:
    # The endpoint rejects unknown languages first; this is the belt-and-braces
    # case, and a prompt with no contract at all would produce module-style code.
    text = _user(
        build_messages(CodeGenIn(prompt="x", language="ruby"), input_names=[], packages=[])
    )
    assert "already bound" in text


# -- sample data ---------------------------------------------------------


def test_only_the_first_sample_item_is_sent() -> None:
    sample = redact_sample([{"json": {"a": 1}}, {"json": {"secret": "second"}}])
    assert sample is not None
    assert "second" not in sample


def test_a_large_sample_is_truncated() -> None:
    sample = redact_sample([{"json": {"blob": "x" * 10_000}}])
    assert sample is not None
    assert len(sample) <= MAX_SAMPLE_CHARS + len("…(truncated)")


def test_no_sample_is_not_an_empty_string_slot() -> None:
    assert redact_sample([]) is None
    assert redact_sample(None) is None


async def test_the_sample_is_dropped_when_no_pii_detector_is_wired() -> None:
    # Fail closed. Without a redactor there is no way to know whether these are
    # customer values, and worse generated code is a cheaper failure than a leak.
    assert await apply_redactor('{"json": {"email": "a@b.com"}}', None, "ws") == ""


async def test_the_sample_is_redacted_when_a_detector_is_wired() -> None:
    class _Detector:
        async def check(self, text: str, ctx: Any) -> Any:
            class _Verdict:
                redacted_text = text.replace("a@b.com", "[email]")

            return _Verdict()

    out = await apply_redactor('{"json": {"email": "a@b.com"}}', _Detector(), "ws")
    assert "a@b.com" not in out
    assert "[email]" in out


def test_the_sample_slot_says_names_not_values() -> None:
    text = _user(
        build_messages(CodeGenIn(prompt="x"), input_names=[], packages=[], sample='{"json": {}}')
    )
    assert "Use it for field" in text


# -- parsing the reply ----------------------------------------------------------


def test_a_fenced_reply_splits_into_code_and_summary() -> None:
    code, summary = parse_reply(
        "```python\nitems = [{'json': {}}]\n```\nEmpties every item's payload."
    )
    assert code == "items = [{'json': {}}]"
    assert summary == "Empties every item's payload."


def test_an_unfenced_reply_is_treated_as_code_rather_than_rejected() -> None:
    # The user previews everything, so a mangled reply costs a Discard; a hard
    # failure costs them the whole generation.
    code, summary = parse_reply("items = items")
    assert code == "items = items"
    assert summary == ""


def test_only_the_first_line_after_the_fence_becomes_the_summary() -> None:
    _, summary = parse_reply("```\nx = 1\n```\nFirst line.\nSecond line.")
    assert summary == "First line."


@pytest.mark.parametrize("fence", ["```", "```py", "```javascript"])
def test_any_fence_label_parses(fence: str) -> None:
    code, _ = parse_reply(f"{fence}\nitems = items\n```")
    assert code == "items = items"
