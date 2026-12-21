"""Acceptance: escape suite (dunders, import, lambda, comprehension,
walrus, builtins reach-through, unknown names -> ExpressionError);
whole-string type preservation; missing keys -> None; whitelist
functions/methods exactly"""

import dataclasses
from datetime import UTC, date, datetime
from typing import Any

import pytest
from tamtree_engine.expressions import (
    ExpressionError,
    ExpressionScope,
    evaluate,
    resolve,
    resolve_string,
)
from tamtree_plugin_sdk import BinaryRef, Item

NOW = datetime(2026, 7, 5, 12, 30, 0, tzinfo=UTC)

BASE_SCOPE = ExpressionScope(
    item=Item.model_validate(
        {
            "json": {
                "name": "Ada",
                "age": 36,
                "flag": True,
                "tags": ["b", "a", "b"],
                "nums": [1, 2, 3],
                "address": {"city": "Colombo", "zip": "00300"},
            },
            "binary": {
                "file": {
                    "id": "bin-1",
                    "mime_type": "application/pdf",
                    "size_bytes": 2048,
                    "storage_key": "ws/ws-1/binary/bin-1",
                }
            },
        }
    ),
    item_index=2,
    node_items={
        "Fetch": {
            "main": [
                Item.model_validate({"json": {"id": 1, "ok": True}}),
                Item.model_validate({"json": {"id": 2, "ok": False}}),
            ]
        },
        "Empty": {"main": []},
        # A step with named outputs and no `main` at all — an If, a Switch, any
        # node whose manifest declares its own ports.
        "Gate": {
            "true": [Item.model_validate({"json": {"id": 3}})],
            "false": [],
        },
    },
    workflow_id="wf-1",
    workflow_name="My Flow",
    execution_id="run-1",
    params={"channel": "#general", "limit": 10},
    env={"API_BASE": "https://api.example.com", "SECRET_TOKEN": "hush"},
    env_allowlist=frozenset({"API_BASE", "UNSET_BUT_ALLOWED"}),
    now=NOW,
)


def scope(**overrides: Any) -> ExpressionScope:
    return dataclasses.replace(BASE_SCOPE, **overrides)


def raises_expr_error_with(expression: str, variables: dict[str, Any]) -> ExpressionError:
    with pytest.raises(ExpressionError) as excinfo:
        evaluate(expression, scope(variables=variables))
    return excinfo.value


def raises_expr_error(expression: str) -> ExpressionError:
    with pytest.raises(ExpressionError) as excinfo:
        evaluate(expression, scope())
    return excinfo.value


class TestEscapeSuite:
    """Every forbidden construct must raise ExpressionError."""

    @pytest.mark.parametrize(
        "expression",
        [
            # dunder access, direct and via whitelisted surfaces
            '$json["name"].__class__',
            '"".__class__',
            '"".__class__.__mro__',
            "str.__subclasses__()",
            '"".join.__globals__',
            "len.__globals__",
            "$json.get.__self__",
            # import machinery
            '__import__("os")',
            '__import__("os").system("true")',
            # lambdas / comprehensions / generators
            "(lambda: 1)()",
            "[x for x in [1, 2]]",
            "{x for x in [1]}",
            "{x: 1 for x in [1]}",
            "(x for x in [1])",
            # walrus / assignment
            "(x := 5)",
            # f-strings inside expressions
            'f"{1}"',
            # builtins reach-through by name
            'open("/etc/passwd")',
            'eval("1")',
            'exec("x = 1")',
            'getattr($json, "keys")',
            "globals()",
            "type(1)",
            "any([True])",
            # unknown names
            "os",
            "unknown_name",
            "$secrets",
            # container literals & forbidden operators
            "[1, 2]",
            "(1, 2)",
            '{"a": 1}',
            "{1, 2}",
            "1 | 2",
            "1 << 8",
            "~1",
            # attribute access outside wrappers (datetime is not a wrapper)
            "$now.year",
            "$now.isoformat()",
            # non-whitelisted methods on whitelisted types
            '"x".zfill(3)',
            '$json.pop("name")',
            '$json["tags"].append(1)',
            '"abc".encode()',
            # argument unpacking
            "max(*$json['tags'])",
            "dict(**$json['address'])",
            # reserved mangle prefix must not be reachable from source text
            "_TT_DOLLAR_json",
        ],
    )
    def test_forbidden(self, expression: str) -> None:
        raises_expr_error(expression)

    def test_error_carries_expression_and_code(self) -> None:
        error = raises_expr_error("(lambda: 1)()")
        assert error.code == "EXPR_ERROR"
        assert error.expression == "(lambda: 1)()"
        node_error = error.as_node_error()
        assert node_error["code"] == "EXPR_ERROR"
        assert node_error["expression"] == "(lambda: 1)()"
        assert node_error["message"]

    def test_unknown_dollar_variable_named_in_message(self) -> None:
        error = raises_expr_error("$bogus")
        assert "$bogus" in error.message

    def test_dollar_inside_string_literal_is_data(self) -> None:
        assert evaluate('"$json"', scope()) == "$json"


class TestTypePreservation:
    """Whole-string single expressions keep their native type."""

    def test_int(self) -> None:
        assert resolve_string("{{ 1 + 1 }}", scope()) == 2

    def test_bool(self) -> None:
        assert resolve_string('{{ $json["flag"] }}', scope()) is True

    def test_list(self) -> None:
        assert resolve_string('{{ $json["tags"] }}', scope()) == ["b", "a", "b"]

    def test_dict(self) -> None:
        assert resolve_string('{{ $json["address"] }}', scope()) == {
            "city": "Colombo",
            "zip": "00300",
        }

    def test_none(self) -> None:
        assert resolve_string('{{ $json["missing"] }}', scope()) is None

    def test_datetime(self) -> None:
        assert resolve_string("{{ $now }}", scope()) == NOW

    def test_interpolation_stringifies(self) -> None:
        assert resolve_string("n={{ 1 + 1 }}!", scope()) == "n=2!"

    def test_surrounding_whitespace_means_interpolation(self) -> None:
        assert resolve_string(" {{ 1 + 1 }} ", scope()) == " 2 "


class TestVariables:
    def test_json_subscript(self) -> None:
        assert evaluate('$json["name"]', scope()) == "Ada"

    def test_json_nested(self) -> None:
        assert evaluate('$json["address"]["city"]', scope()) == "Colombo"

    def test_missing_key_is_none(self) -> None:
        assert evaluate('$json["nope"]', scope()) is None

    def test_missing_nested_key_is_none(self) -> None:
        assert evaluate('$json["address"]["nope"]', scope()) is None

    def test_binary_refs(self) -> None:
        assert evaluate('$binary["file"]["mime_type"]', scope()) == "application/pdf"
        assert evaluate('$binary["file"]["size_bytes"]', scope()) == 2048

    def test_item_index(self) -> None:
        assert evaluate("$item", scope()) == 2

    def test_node_json_is_first_item(self) -> None:
        assert evaluate('$node("Fetch").json["id"]', scope()) == 1

    def test_node_items_all(self) -> None:
        assert evaluate('len($node("Fetch").items)', scope()) == 2
        assert evaluate('$node("Fetch").items[1].json["id"]', scope()) == 2

    def test_node_empty_output_json_is_none(self) -> None:
        assert evaluate('$node("Empty").json', scope()) is None

    def test_node_unknown_raises(self) -> None:
        raises_expr_error('$node("Nope").json')

    def test_node_port_resolves_a_named_output(self) -> None:
        assert evaluate('$node("Gate", "true").json["id"]', scope()) == 3
        assert evaluate('len($node("Gate", "true").items)', scope()) == 1

    def test_declared_port_that_received_nothing_is_empty_not_an_error(self) -> None:
        # A routing node drops its empty ports from the doc it writes, so for a
        # *declared* port "absent" means "zero". Only an undeclared one raises.
        assert evaluate('$node("Gate", "false").json', scope()) is None
        assert evaluate('len($node("Gate", "false").items)', scope()) == 0

    def test_undeclared_port_names_the_ones_that_exist(self) -> None:
        with pytest.raises(ExpressionError) as error:
            evaluate('$node("Gate", "yes").json', scope())
        assert "no 'yes' output" in str(error.value)
        assert "false, true" in str(error.value)

    def test_no_main_output_says_so_rather_than_resolving_to_nothing(self) -> None:
        # The whole point: this used to be an empty proxy and a run that quietly
        # did nothing. It now names the branches the step actually has.
        with pytest.raises(ExpressionError) as error:
            evaluate('$node("Gate").json', scope())
        assert "has no 'main' output" in str(error.value)
        assert "$node('Gate', 'false')" in str(error.value)

    def test_a_main_only_node_is_byte_identical_without_a_port(self) -> None:
        assert evaluate('$node("Fetch").json["id"]', scope()) == 1
        assert evaluate('$node("Fetch", "main").json["id"]', scope()) == 1

    def test_port_must_be_a_string(self) -> None:
        raises_expr_error('$node("Fetch", 0).json')

    def test_now_and_today(self) -> None:
        assert evaluate("$now", scope()) == NOW
        assert evaluate("$today", scope()) == date(2026, 7, 5)

    def test_now_defaults_to_utc_wall_clock(self) -> None:
        value = evaluate("$now", ExpressionScope())
        assert isinstance(value, datetime)
        assert value.tzinfo is UTC

    def test_env_allowlisted(self) -> None:
        assert evaluate('$env("API_BASE")', scope()) == "https://api.example.com"

    def test_env_not_allowlisted_raises(self) -> None:
        error = raises_expr_error('$env("SECRET_TOKEN")')
        assert "TAMTREE_EXPR_ENV_ALLOWLIST" in error.message

    def test_env_allowlisted_but_unset_is_none(self) -> None:
        assert evaluate('$env("UNSET_BUT_ALLOWED")', scope()) is None

    def test_workflow_and_execution(self) -> None:
        assert evaluate("$workflow.id", scope()) == "wf-1"
        assert evaluate("$workflow.name", scope()) == "My Flow"
        assert evaluate("$execution.id", scope()) == "run-1"

    def test_params(self) -> None:
        assert evaluate('$params["channel"]', scope()) == "#general"
        assert evaluate('$params.get("nope")', scope()) is None


class TestWhitelistedFunctions:
    @pytest.mark.parametrize(
        ("expression", "expected"),
        [
            ('len($json["tags"])', 3),
            ("min(3, 1, 2)", 1),
            ("max(3, 1, 2)", 3),
            ('sum($json["nums"])', 6),
            ("abs(-4)", 4),
            ("round(1.567, 2)", 1.57),
            ('sorted($json["tags"])', ["a", "b", "b"]),
            ("str(42)", "42"),
            ('int("7")', 7),
            ('float("1.5")', 1.5),
            ("bool(0)", False),
            ('list($json["tags"])', ["b", "a", "b"]),
            ('dict($json["address"])', {"city": "Colombo", "zip": "00300"}),
        ],
    )
    def test_functions(self, expression: str, expected: object) -> None:
        assert evaluate(expression, scope()) == expected

    def test_sorted_with_key_function(self) -> None:
        # a whitelisted function passed by name as a key= value is allowed
        assert evaluate('sorted($json["tags"], key=len)', scope()) == ["b", "a", "b"]

    def test_sorted_reverse_keyword(self) -> None:
        assert evaluate('sorted($json["tags"], reverse=True)', scope()) == ["b", "b", "a"]


class TestWhitelistedMethods:
    @pytest.mark.parametrize(
        ("expression", "expected"),
        [
            ('"abc".upper()', "ABC"),
            ('"ABC".lower()', "abc"),
            ('" x ".strip()', "x"),
            ('"a,b".split(",")', ["a", "b"]),
            ('"-".join($json["tags"])', "b-a-b"),
            ('"abc".replace("a", "z")', "zbc"),
            ('"abc".startswith("ab")', True),
            ('"abc".endswith("bc")', True),
            ('"war and peace".title()', "War And Peace"),
            ('$json.get("name")', "Ada"),
            ('$json.get("nope", "fallback")', "fallback"),
            ('"name" in $json.keys()', True),
            ('"Colombo" in $json["address"].values()', True),
            ("len($json.items())", 6),
            ('$json["tags"].index("a")', 1),
            ('$json["tags"].count("b")', 2),
        ],
    )
    def test_methods(self, expression: str, expected: object) -> None:
        assert evaluate(expression, scope()) == expected

    def test_methods_chain_across_plain_results(self) -> None:
        # split() returns a plain list; its list methods stay available
        assert evaluate('"a b a".split(" ").count("a")', scope()) == 2
        assert evaluate('dict($json["address"]).get("city")', scope()) == "Colombo"
        assert evaluate('" x ".strip().upper()', scope()) == "X"


class TestOperators:
    @pytest.mark.parametrize(
        ("expression", "expected"),
        [
            ("2 ** 10", 1024),
            ("7 // 2", 3),
            ("7 % 2", 1),
            ("-$item", -2),
            ("+$item", 2),
            ("not $json['flag']", False),
            ("1 < $item < 5", True),
            ("$item == 2 and $json['flag']", True),
            ("$item == 3 or $json['flag']", True),
            ('"a" in $json["tags"]', True),
            ('"z" not in $json["tags"]', True),
            ('$json["missing"] is None', True),
            ('$json["name"] is not None', True),
            ('"yes" if $json["flag"] else "no"', "yes"),
            ('$json["tags"][0]', "b"),
            ('$json["tags"][1:]', ["a", "b"]),
            ('"hello"[0]', "h"),
        ],
    )
    def test_operators(self, expression: str, expected: object) -> None:
        assert evaluate(expression, scope()) == expected

    def test_and_short_circuits(self) -> None:
        # $node("Nope") raises when evaluated; short-circuit must skip it
        assert evaluate('False and $node("Nope").json', scope()) is False
        assert evaluate('True or $node("Nope").json', scope()) is True

    def test_division_by_zero_is_expression_error(self) -> None:
        raises_expr_error("1 / 0")

    def test_list_index_out_of_range_is_expression_error(self) -> None:
        raises_expr_error('$json["tags"][99]')

    def test_type_mismatch_is_expression_error(self) -> None:
        raises_expr_error('1 + "a"')


class TestInterpolation:
    def test_multiple_expressions(self) -> None:
        text = 'Hi {{ $json["name"] }}, you have {{ 1 + 2 }} tasks'
        assert resolve_string(text, scope()) == "Hi Ada, you have 3 tasks"

    def test_none_renders_empty(self) -> None:
        assert resolve_string('[{{ $json["missing"] }}]', scope()) == "[]"

    def test_plain_text_untouched(self) -> None:
        assert resolve_string("no expressions here", scope()) == "no expressions here"

    def test_unmatched_open_stays_literal(self) -> None:
        assert resolve_string("a {{ not closed", scope()) == "a {{ not closed"

    def test_close_braces_inside_string_constant(self) -> None:
        assert resolve_string('{{ "}}" }}', scope()) == "}}"

    def test_empty_expression_raises(self) -> None:
        with pytest.raises(ExpressionError):
            resolve_string("{{ }}", scope())

    def test_resolve_recurses_containers(self) -> None:
        params = {
            "text": "Hello {{ $json['name'] }}",
            "count": "{{ 1 + 1 }}",
            "nested": {"tags": ["{{ $json['tags'][0] }}", "literal"]},
            "number": 7,
        }
        assert resolve(params, scope()) == {
            "text": "Hello Ada",
            "count": 2,
            "nested": {"tags": ["b", "literal"]},
            "number": 7,
        }

    def test_resolve_passes_non_strings_through(self) -> None:
        assert resolve(42, scope()) == 42
        assert resolve(None, scope()) is None


class TestDeterminismAndScope:
    def test_same_expression_same_result(self) -> None:
        for _ in range(3):
            assert evaluate('sorted($json["tags"])', scope()) == ["a", "b", "b"]

    def test_default_scope_is_empty_but_valid(self) -> None:
        assert evaluate('$json["anything"]') is None
        assert evaluate("$item") == 0
        assert evaluate("$workflow.id") == ""

    def test_binary_defaults_to_empty(self) -> None:
        assert evaluate('$binary.get("file")') is None

    def test_binary_ref_model_roundtrip(self) -> None:
        item = Item(
            binary={
                "doc": BinaryRef(
                    id="b1",
                    mime_type="text/plain",
                    size_bytes=1,
                    storage_key="ws/w/binary/b1",
                )
            }
        )
        value = evaluate('$binary["doc"]["storage_key"]', scope(item=item))
        assert value == "ws/w/binary/b1"


class TestWorkflowVariables:
    """`$vars` — the run's declared, run-scoped state.

    Access is **subscript**, exactly as for `$json`: this evaluator exposes a
    wrapped mapping's declared methods as attributes and nothing else, so
    `$vars["draft_ready"]` reads a variable and `$vars.draft_ready` is an
    error naming the attribute it could not find. Same rule everywhere, and
    the reason the docs say so out loud."""

    def test_reads_a_variable(self) -> None:
        assert evaluate('$vars["draft_ready"]', scope(variables={"draft_ready": "YES"})) == "YES"
        assert evaluate('$vars["retries"]', scope(variables={"retries": 3})) == 3

    def test_walks_into_a_json_variable(self) -> None:
        vars_ = {"config": {"retry": {"limit": 5}, "tags": ["a", "b"]}}
        assert evaluate('$vars["config"]["retry"]["limit"]', scope(variables=vars_)) == 5
        assert evaluate('$vars["config"]["tags"][1]', scope(variables=vars_)) == "b"

    def test_missing_variable_is_none_not_an_error(self) -> None:
        # The standing rule: missing keys resolve to None to keep authoring
        # forgiving. A declared-but-unwritten variable reads as its default,
        # because the run seeds the dict from the declarations.
        assert evaluate('$vars["nothing"]', scope(variables={"something": 1})) is None
        assert evaluate('$vars["nothing"]', scope()) is None

    def test_dotted_access_is_an_error_like_every_other_mapping(self) -> None:
        error = raises_expr_error_with("$vars.draft_ready", {"draft_ready": "YES"})
        assert "draft_ready" in str(error)

    def test_the_mapping_methods_are_available(self) -> None:
        vars_ = {"a": 1, "b": 2}
        assert evaluate('$vars.get("a")', scope(variables=vars_)) == 1
        assert evaluate("sorted($vars.keys())", scope(variables=vars_)) == ["a", "b"]

    def test_is_usable_in_a_condition(self) -> None:
        # The while-recipe's condition shape, which is the point of Phase 6.
        assert evaluate('$vars["draft_ready"] != "YES"', scope(variables={"draft_ready": "NO"}))
        assert evaluate('$vars["count"] + 1', scope(variables={"count": 4})) == 5

    @pytest.mark.parametrize(
        "expression",
        [
            '$vars["x"] = 1',
            '($vars["x"] := 1)',
            "$vars.__class__",
            "$vars.items.__globals__",
        ],
    )
    def test_stays_read_only_and_unreachable(self, expression: str) -> None:
        # The allowlist has no assignment form and the wrapper exposes no
        # dunders, so none of these can parse or resolve. Asserted anyway: if
        # the allowlist is ever loosened, this is the test that fails first.
        with pytest.raises(ExpressionError):
            evaluate(expression, scope(variables={"x": 0}))

    def test_interpolates_into_a_string_parameter(self) -> None:
        resolved = resolve_string(
            'draft is {{ $vars["draft_ready"] }}', scope(variables={"draft_ready": "NO"})
        )
        assert resolved == "draft is NO"


class TestErrorsAreReadableByAuthors:
    """The message a flow author reads when an expression does not work out.

    The forgiving missing-key rule means a typo or an absent field surfaces
    one step *later* in the path, as an operation on `None`. Left alone, that
    reaches the run page as the interpreter's own words ("'NoneType' object is
    not subscriptable") — which name no parameter, no expression and no next
    move. These assert the translation, because the whole value of the feature
    is in the wording.
    """

    NO_PYTHON = ("NoneType", "subscriptable", "not iterable", "unsupported operand")

    def assert_readable(self, error: ExpressionError) -> None:
        for leak in self.NO_PYTHON:
            assert leak not in str(error), f"interpreter wording leaked: {error}"

    def test_empty_step_of_a_path_names_the_step_that_was_empty(self) -> None:
        error = raises_expr_error_with('$vars["data"]["items"]', {"data": None})
        self.assert_readable(error)
        # The *base* is named, not the subscript that raised: the author has to
        # know which half of the path came back with nothing.
        # `ast.unparse` normalizes quoting, so the quoted text is the author's
        # expression re-rendered — `expression` on the error keeps it verbatim.
        assert "$vars['data'] is empty" in error.message
        assert "['items']" in error.message
        assert error.hint is not None

    def test_hint_offers_a_guard_the_author_can_paste(self) -> None:
        error = raises_expr_error_with('$vars["data"]["items"]', {"data": None})
        assert error.hint is not None
        assert "{{ $vars['data']['items'] if $vars['data'] else '' }}" in error.hint

    def test_indexing_a_list_by_name_suggests_a_position(self) -> None:
        error = raises_expr_error("$json['tags']['name']")
        self.assert_readable(error)
        assert "is a list" in error.message
        assert "$json['tags'][0]['name']" in error.message

    def test_position_past_the_end_says_how_many_there_are(self) -> None:
        error = raises_expr_error("$json['tags'][9]")
        self.assert_readable(error)
        assert "has only 3 items" in error.message
        assert error.hint is not None and "[2]" in error.hint

    def test_position_into_an_empty_list_says_it_is_empty(self) -> None:
        error = raises_expr_error("$node('Empty').items[0]")
        self.assert_readable(error)
        assert "is empty" in error.message

    def test_attribute_on_an_empty_node_names_the_node(self) -> None:
        # `$node("Empty").json` is None (the node emitted nothing), so the
        # author's next `.` is where they find out.
        error = raises_expr_error("$node('Empty').json['id']")
        self.assert_readable(error)
        assert "$node('Empty').json is empty" in error.message

    @pytest.mark.parametrize(
        "expression",
        [
            '$vars["count"] + 1',
            '$vars["count"] > 5',
            'len($vars["count"])',
            '-$vars["count"]',
        ],
    )
    def test_arithmetic_and_calls_name_the_empty_operand(self, expression: str) -> None:
        error = raises_expr_error_with(expression, {"count": None})
        self.assert_readable(error)
        assert "$vars['count'] is empty (null)" in error.message

    def test_scalar_subscript_says_what_the_value_actually_is(self) -> None:
        error = raises_expr_error("$json['name']['first']")
        self.assert_readable(error)
        assert "$json['name'] is text" in error.message

    def test_error_reports_the_parameter_and_expression_it_came_from(self) -> None:
        error = raises_expr_error_with('$vars["data"]["items"]', {"data": None})
        error.field = "url"  # what ctx.param attaches
        bag = error.as_node_error()
        assert bag["code"] == "EXPR_ERROR"
        assert bag["field"] == "url"
        assert bag["expression"] == '$vars["data"]["items"]'
        assert bag["hint"]
        # One line for the readers that only get one — parameter, expression,
        # what went wrong and what to do, in that order.
        assert str(error).startswith('The \'url\' parameter ({{ $vars["data"]["items"] }}): ')
        assert error.hint is not None and error.hint in str(error)
        # …as two sentences, not one run-on.
        assert ". Check that" in str(error)

    def test_expression_only_errors_still_say_where(self) -> None:
        error = raises_expr_error("$json['tags']['name']")
        assert error.field is None
        assert str(error).startswith("The expression {{ $json['tags']['name'] }}: ")

    def test_a_container_parameter_names_the_entry_that_failed(self) -> None:
        # Set's `fields` and HTTP's `headers` are maps: "the 'fields' parameter
        # is wrong" is not a place to look when there are a dozen rows in it.
        with pytest.raises(ExpressionError) as excinfo:
            resolve(
                {"greeting": "hi", "oops": "{{ $vars['data']['items'] }}"},
                scope(variables={"data": None}),
            )
        assert excinfo.value.field == "oops"

        with pytest.raises(ExpressionError) as excinfo:
            resolve([{"deep": "{{ $vars['data']['items'] }}"}], scope(variables={"data": None}))
        assert excinfo.value.field == "0.deep"


# -- Work budgets ------------------------------------------------------------


@pytest.mark.parametrize(
    "expression",
    [
        "9 ** 9 ** 9",
        "2 ** 1000000",
        "'x' * 10 ** 9",
        "10 ** 9 * 'x'",
        "$json['tags'] * 10 ** 7",
        "(10 ** 30000) * (10 ** 30000)",
        "round(5, -10 ** 9)",
        "('a' * 900000).replace('a', 'bb')",
        "('a' * 600000) + ('b' * 600000)",
    ],
)
def test_expressions_that_would_blow_the_budget_are_refused(expression: str) -> None:
    with pytest.raises(ExpressionError, match="too large"):
        evaluate(expression, BASE_SCOPE)


def test_an_expression_over_the_node_budget_is_refused() -> None:
    with pytest.raises(ExpressionError, match="too long"):
        evaluate(" + ".join(["1"] * 400))


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("2 ** 64", 2**64),
        ("(-1) ** 10 ** 9", 1),
        ("'ab' * 3", "ababab"),
        ("$json['name'].replace('a', 'aa')", "Adaa"),
        ("round(3.14159, 2)", 3.14),
        ("True * 5", 5),
    ],
)
def test_ordinary_arithmetic_is_inside_the_budget(expression: str, expected: Any) -> None:
    assert evaluate(expression, BASE_SCOPE) == expected


def _shipped_expressions() -> list[str]:
    """Every `{{ }}` in the examples, templates and the first-party seed."""
    import json
    import re
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[3]
    found: list[str] = []

    def walk(value: Any) -> None:
        if isinstance(value, str):
            found.extend(re.findall(r"\{\{(.*?)\}\}", value, flags=re.DOTALL))
        elif isinstance(value, dict):
            for inner in value.values():
                walk(inner)
        elif isinstance(value, list):
            for inner in value:
                walk(inner)

    for path in sorted((root / "examples").rglob("*")):
        if path.suffix == ".json":
            walk(json.loads(path.read_text()))
        elif path.suffix in (".yaml", ".yml"):
            for document in yaml.safe_load_all(path.read_text()):
                walk(document)
    walk((root / "packages/server/tamtree_server/templates/seed.py").read_text())
    return [expression.strip() for expression in found if expression.strip()]


def test_no_shipped_expression_hits_a_budget() -> None:
    """The budgets refuse nothing a real flow writes. Evaluated against an
    empty scope, so most fail for missing data — only a budget refusal counts."""
    expressions = _shipped_expressions()
    assert len(expressions) > 20, "the corpus went missing"
    refused = []
    for expression in expressions:
        try:
            evaluate(expression)
        except ExpressionError as error:
            if "too large" in error.message or "too long" in error.message:
                refused.append(expression)
    assert refused == []
