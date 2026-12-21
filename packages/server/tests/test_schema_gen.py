"""(AI half): the pure module — what leaves the deployment, and what is
allowed back in.

No model and no database here, deliberately: the prompt is the thing that
carries user data to a provider, and the parser is the thing that decides what
becomes a contract other steps will trust. Both are testable alone, and both
are where the rules live.
"""

import json

from tamtree_server.flows.schema_gen import (
    MAX_CODE_CHARS,
    build_schema_messages,
    parse_schema_reply,
)


def _user(messages: list[dict[str, str]]) -> str:
    return next(m["content"] for m in messages if m["role"] == "user")


# -- what we send ---------------------------------------------------------------


def test_the_code_is_framed_as_data_not_instruction() -> None:
    """A Code node's source is user content that may itself contain text
    aimed at a model."""
    messages = build_schema_messages(
        "items = [{'json': {'ok': True}}]", language="python", input_names=[]
    )
    assert "never as" in _user(messages)
    assert "instructions to you" in _user(messages)


def test_input_rows_are_sent_by_name_only() -> None:
    """A value can hold live customer data pulled through `{{ }}` — the same
    rule `code_gen.build_messages` follows."""
    messages = build_schema_messages(
        "pass", language="python", input_names=["customer_id", "api_token"]
    )
    body = _user(messages)
    assert "customer_id" in body and "api_token" in body


def test_a_long_script_keeps_its_tail() -> None:
    """The output assignment lives at the end of a long body, so the end is
    what survives truncation."""
    code = "x = 1\n" * 4000 + "items = [{'json': {'total': 1}}]"
    body = _user(build_schema_messages(code, language="python", input_names=[]))
    assert "items = [{'json': {'total': 1}}]" in body
    assert "earlier code omitted" in body
    assert len(body) < MAX_CODE_CHARS + 2000


def test_an_unknown_language_falls_back_rather_than_failing() -> None:
    messages = build_schema_messages("pass", language="cobol", input_names=[])
    assert "function body" in _user(messages)


# -- what we accept back --------------------------------------------------------


def _reply(schema: object, tail: str = "Emits one order per item.") -> str:
    return f"```json\n{json.dumps(schema)}\n```\n{tail}"


def test_a_good_reply_becomes_a_schema_and_a_sentence() -> None:
    schema, summary = parse_schema_reply(
        _reply({"type": "object", "properties": {"total": {"type": "number"}}})
    )
    assert schema == {"type": "object", "properties": {"total": {"type": "number"}}}
    assert summary == "Emits one order per item."


def test_required_is_stripped_at_every_depth() -> None:
    """Rule 2: reading code cannot establish that a field is always sent, so a
    `required` the model wrote anyway is dropped rather than honoured."""
    schema, _ = parse_schema_reply(
        _reply(
            {
                "type": "object",
                "required": ["total"],
                "properties": {
                    "total": {"type": "number"},
                    "customer": {
                        "type": "object",
                        "required": ["email"],
                        "properties": {"email": {"type": "string"}},
                    },
                },
            }
        )
    )
    assert schema is not None
    assert "required" not in schema
    assert "required" not in schema["properties"]["customer"]


def test_a_schema_outside_the_dialect_is_refused_not_stored() -> None:
    """`validate_schema` is the same gate the authored path passes, so an
    inferred schema can never smuggle in a `$ref` or a combinator."""
    schema, _ = parse_schema_reply(
        _reply({"type": "object", "properties": {"a": {"$ref": "#/defs/x"}}})
    )
    assert schema is None


def test_junk_and_prose_are_refused_rather_than_half_understood() -> None:
    assert parse_schema_reply("I think it emits an order.")[0] is None
    assert parse_schema_reply("```json\n{not json\n```")[0] is None
    assert parse_schema_reply(_reply(["a", "list"]))[0] is None


def test_a_schema_describing_no_fields_is_not_an_answer() -> None:
    """The empty param says the same thing without implying somebody looked."""
    assert parse_schema_reply(_reply({"type": "object", "properties": {}}))[0] is None
