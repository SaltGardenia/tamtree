"""Companion — what a step *emits*, and where that knowledge comes from.

A manifest has always described what a step takes (`params`) and never what it
produces: `PortSpec` carried a name, a type and a connection count, so nothing
downstream could know that a substring step emits a string, or what a
connector's response looks like. Every consumer that wanted to offer fields —
the `{{ }}` pill menu, a form that seeds itself, a validator — had to wait for a
run and then read one item's top-level keys.

This module is the shared vocabulary that replaces that. A step has one
**resolved output contract**, computed from the best source available and
tagged with where it came from:

- **declared** — `PortSpec.output_schema` on the node manifest.
- **authored** — built by the user (a trigger's `input_schema`, a sub-workflow's
  contract). Typed rows in the editor; JSON Schema on the wire.
- **inferred** — derived from the step's own configuration rather than declared
  by anyone (a Code node's return shape).
- **observed** — the actual shape of the last run's output, inferred here.

The rules the whole pipeline rests on, in one place because two copies would be
two chances to disagree:

1. **Inference never invents a requirement.** `required` is not emitted from
   observed data. One payload that happened to carry `nickname` does not make
   `nickname` required, and Power Automate's generate-from-sample marking every
   non-null field required is the trap this avoids.
2. **A null is unknown, not absent.** `{"tag": null}` yields a field with no
   type rather than no field — the opposite of the same generator, which drops
   nulls and leaves the author mapping a field the schema denies exists.
3. **Observed never silently overrides a declaration.** Where both exist they
   are cross-checked and the differences are reported as drift, which is what
   turns "your schema went stale" from a failed run into a badge.

The schema dialect is JSON Schema's object vocabulary — `type`, `properties`,
`items`, `required` — and deliberately nothing more: no `$ref`, no
`oneOf`/`allOf`, no remote resolution. Everything here has to survive a round
trip through a typed-row editor that a non-developer uses, and a construct the
editor cannot render is a construct that would be silently dropped on save.
"""

import json
from collections.abc import Mapping, Sequence
from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict
from tamtree_plugin_sdk.contract import MAX_DEPTH, validate_schema

from tamtree_kernel.errors import TamtreeRunError

SchemaProvenance = Literal["declared", "authored", "inferred", "observed"]

#: Precedence for the *structure* of a resolved contract, strongest first.
#: A statement about the shape beats a sighting of it: a declaration describes
#: every run, an observation describes one of them, and the newest one may be
#: atypical — the rule already applies to a trigger's fields,
#: generalized to every step. Authored leads declared because the person editing
#: this flow is closer to this webhook's payload than the node's author is, and
#: someone who types a schema over a manifest's is correcting it on purpose.
#: Samples run the other way: only observed data has values, so it always
#: supplies them (`tamtree_server.flows.step_contract` is where this is applied).
PROVENANCE_ORDER: Final[tuple[SchemaProvenance, ...]] = (
    "authored",
    "declared",
    "inferred",
    "observed",
)

#: How many array elements inference merges before it trusts what it has seen.
MAX_ARRAY_SAMPLE: Final = 20
#: Ceiling on flattened rows, so one pathological payload cannot hand the
#: browser a hundred thousand fields to render.
MAX_FIELDS: Final = 500
#: Ceiling on drift entries — past a few, the answer is "this is a different
#: shape", and a list that long is noise rather than a report.
MAX_DRIFT: Final = 50
#: Sample values are a hint, not the data: long ones are truncated here rather
#: than in each renderer.
SAMPLE_CHARS: Final = 120


# -- inference ------------------------------------------------------------------


def infer_schema(value: Any) -> dict[str, Any]:
    """A JSON value → the schema it satisfies.

    Never emits `required` (rule 1) and yields `{}` — "something, we don't know
    what" — for `None` and for anything outside JSON (rule 2). An empty schema
    is the honest answer to an unknown, and every consumer here treats it as
    "compatible with everything", so an unknown never manufactures drift.
    """
    return _infer(value, depth=0)


def _infer(value: Any, *, depth: int = 0) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, bool):  # before int — bool is an int in Python
        return {"type": "boolean"}
    if isinstance(value, int):
        return {"type": "integer"}
    if isinstance(value, float):
        return {"type": "number"}
    if isinstance(value, str):
        return {"type": "string"}
    if isinstance(value, Mapping):
        if depth >= MAX_DEPTH:
            return {"type": "object"}
        properties: dict[str, Any] = {}
        for key, child in value.items():
            if isinstance(key, str):
                properties[key] = _infer(child, depth=depth + 1)
        schema: dict[str, Any] = {"type": "object"}
        if properties:
            schema["properties"] = properties
        return schema
    if isinstance(value, Sequence):  # str is handled above
        if depth >= MAX_DEPTH:
            return {"type": "array"}
        items: dict[str, Any] = {}
        for element in list(value)[:MAX_ARRAY_SAMPLE]:
            items = merge_schemas(items, _infer(element, depth=depth + 1))
        array: dict[str, Any] = {"type": "array"}
        if items:
            array["items"] = items
        return array
    return {}


def infer_schema_from_items(items: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The shape of a step's output port — a list of items — as one schema
    of the `json` payload they carry.

    Every item is merged, not just the first: a step whose second item carries a
    field the first did not is a step that produces that field, and offering it
    only when it happens to lead is how a mapping breaks on the next run.
    """
    schema: dict[str, Any] = {}
    for item in items[:MAX_ARRAY_SAMPLE]:
        payload = item.get("json") if isinstance(item, Mapping) else None
        if isinstance(payload, Mapping):
            schema = merge_schemas(schema, _infer(payload, depth=0))
    return schema


def merge_schemas(left: Mapping[str, Any], right: Mapping[str, Any]) -> dict[str, Any]:
    """Union of two schemas for the same position.

    Unknown (`{}`) is absorbed by anything known — an item that carried `null`
    where another carried a string describes an optional string, not a conflict.
    Genuinely different types widen to a list (`["integer", "string"]`) rather
    than collapsing to unknown, because "sometimes a number, sometimes a string"
    is a fact worth showing the person doing the mapping.
    """
    if not left:
        return dict(right)
    if not right:
        return dict(left)
    merged: dict[str, Any] = {}
    kind = _merge_types(left.get("type"), right.get("type"))
    if kind is not None:
        merged["type"] = kind
    left_properties = left.get("properties")
    right_properties = right.get("properties")
    if isinstance(left_properties, Mapping) or isinstance(right_properties, Mapping):
        properties: dict[str, Any] = {}
        first = left_properties if isinstance(left_properties, Mapping) else {}
        second = right_properties if isinstance(right_properties, Mapping) else {}
        for name in list(first) + [name for name in second if name not in first]:
            properties[name] = merge_schemas(
                first.get(name) or {},
                second.get(name) or {},
            )
        if properties:
            merged["properties"] = properties
    left_items = left.get("items")
    right_items = right.get("items")
    if isinstance(left_items, Mapping) or isinstance(right_items, Mapping):
        items = merge_schemas(
            left_items if isinstance(left_items, Mapping) else {},
            right_items if isinstance(right_items, Mapping) else {},
        )
        if items:
            merged["items"] = items
    # `required` survives a merge only where both sides agree — a field one
    # side never promised is not required of the union.
    required = [
        name
        for name in _as_list(left.get("required"))
        if name in set(_as_list(right.get("required")))
    ]
    if required:
        merged["required"] = required
    return merged


def _merge_types(left: Any, right: Any) -> Any:
    if left is None:
        return right
    if right is None:
        return left
    names = sorted({*_as_list(left), *_as_list(right)})
    # An integer is a number: a field seen as both is a number, not a union.
    if names == ["integer", "number"]:
        return "number"
    if len(names) == 1:
        return names[0]
    return names


def _as_list(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [name for name in value if isinstance(name, str)]
    return []


# -- flattening to rows ---------------------------------------------------------


class ContractField(BaseModel):
    """One insertable field of a resolved contract.

    `expression` is the subscript path to append to a `$json` / `$node(...).json`
    reference — expressions have no dot access, so it is `["customer"]["name"]`, never
    `.customer.name`. `path` is the same thing for a human to read.
    """

    model_config = ConfigDict(extra="forbid")

    name: str
    path: str
    expression: str
    #: `string` / `number` / … , `integer | string` for a widened union, or
    #: `any` where nothing is known.
    type: str
    required: bool = False
    #: A value from observed data, truncated. `None` where the contract is a
    #: declaration with nothing to show.
    sample: str | None = None
    #: What the schema's author said this field is, carried through from
    #: JSON Schema `description`. A name and a type answer "what shape is it";
    #: only this answers "which one of the three ids is this", which is the
    #: question an author picking a field from a menu is actually asking.
    description: str | None = None
    children: list["ContractField"] = []


def contract_fields(
    schema: Mapping[str, Any],
    *,
    sample: Any = None,
) -> list[ContractField]:
    """A schema (plus, where there is one, an observed value) → the field rows
    the pill menu, the form seeder and the validator all read.

    The sample walks alongside the schema rather than driving it, so a declared
    field the last run happened not to send is still offered — with no sample —
    instead of disappearing the moment the data disagrees with the promise.
    """
    budget = [MAX_FIELDS]
    return _fields(schema, sample=sample, prefix="", display="", depth=0, budget=budget)


def _fields(
    schema: Mapping[str, Any],
    *,
    sample: Any,
    prefix: str,
    display: str,
    depth: int,
    budget: list[int],
) -> list[ContractField]:
    if depth >= MAX_DEPTH or budget[0] <= 0:
        return []
    properties = schema.get("properties")
    if not isinstance(properties, Mapping):
        return []
    required = set(_as_list(schema.get("required")))
    rows: list[ContractField] = []
    for name, child in properties.items():
        if budget[0] <= 0:
            break
        budget[0] -= 1
        if not isinstance(child, Mapping):
            child = {}
        value = sample.get(name) if isinstance(sample, Mapping) else None
        expression = f"{prefix}[{json.dumps(name)}]"
        path = f"{display}.{name}" if display else name
        rows.append(
            ContractField(
                name=name,
                path=path,
                expression=expression,
                type=type_label(child),
                required=name in required,
                sample=render_sample(value),
                description=_description(child),
                children=_children(
                    child,
                    sample=value,
                    prefix=expression,
                    display=path,
                    depth=depth,
                    budget=budget,
                ),
            )
        )
    return rows


def _children(
    schema: Mapping[str, Any],
    *,
    sample: Any,
    prefix: str,
    display: str,
    depth: int,
    budget: list[int],
) -> list[ContractField]:
    """Rows under one field: an object's properties, or — for an array of
    objects — the first element's, addressed with `[0]`.

    An array child is addressed by index because that is what the expression
    language can say. It reads "the first one", which is what a mapping against
    a list means until per-item execution takes over."""
    kinds = _as_list(schema.get("type"))
    if "object" in kinds or (not kinds and isinstance(schema.get("properties"), Mapping)):
        return _fields(
            schema,
            sample=sample,
            prefix=prefix,
            display=display,
            depth=depth + 1,
            budget=budget,
        )
    if "array" in kinds:
        items = schema.get("items")
        if isinstance(items, Mapping):
            first = sample[0] if isinstance(sample, list) and sample else None
            return _fields(
                items,
                sample=first,
                prefix=f"{prefix}[0]",
                display=f"{display}[0]",
                depth=depth + 1,
                budget=budget,
            )
    return []


def _description(schema: Mapping[str, Any]) -> str | None:
    """JSON Schema `description`, when it is a non-empty string.

    Kept narrow on purpose — a `description` that is a dict or a number is a
    hand-written schema's mistake, and rendering `str(...)` of it into a menu
    would be worse than showing nothing.
    """
    value = schema.get("description")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def type_label(schema: Mapping[str, Any]) -> str:
    """The type as a person reads it — `any` for an unknown, `a | b` for a union."""
    kinds = _as_list(schema.get("type"))
    if not kinds:
        return "any"
    return " | ".join(kinds)


def render_sample(value: Any) -> str | None:
    """A value as a one-line hint. Strings show themselves (a quoted string in a
    sample column reads as part of the value); everything else shows its JSON."""
    if value is None:
        return None
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value)
        except (TypeError, ValueError):
            text = str(value)
    text = text.replace("\n", " ")
    return text if len(text) <= SAMPLE_CHARS else f"{text[: SAMPLE_CHARS - 1]}…"


# -- drift ----------------------------------------------------------------------


class SchemaDrift(BaseModel):
    """One way the last run disagreed with what the step promised.

    Nothing here fails a run: `input_schema` is descriptive, not enforced,
    and a declaration that has fallen behind reality is a thing to tell
    the author about, not a reason to refuse their data. It is a badge because
    the alternative — the state of the market — is a silently stale schema and a
    mapping that breaks somewhere downstream, hours later.
    """

    model_config = ConfigDict(extra="forbid")

    path: str
    kind: Literal["missing", "extra", "type_changed"]
    expected: str | None = None
    observed: str | None = None
    detail: str


def detect_drift(
    expected: Mapping[str, Any],
    observed: Mapping[str, Any],
) -> list[SchemaDrift]:
    """Cross-check a declared/authored schema against what actually came out.

    Two things never drift, and both exist to keep the badge worth reading:

    - **Unknowns.** A field the schema left untyped, or one the run saw only as
      `null`, is compatible with anything.
    - **An optional field that simply did not arrive.** `required` is what a
      schema uses to say "always" — a declared-but-optional field missing from
      one run is that field being optional, not a promise broken. Without this,
      every node that declares a conditional field (an HTTP step with a binary
      response has no `body`) would badge itself on a perfectly good run, and a
      badge that cries wolf is a badge nobody reads.

    What is left is the pair worth interrupting someone for: a promised field
    that stopped arriving, and a field whose type changed under a mapping that
    still points at it.
    """
    drift: list[SchemaDrift] = []
    _walk_drift(expected, observed, path="", depth=0, drift=drift)
    return drift[:MAX_DRIFT]


def _walk_drift(
    expected: Mapping[str, Any],
    observed: Mapping[str, Any],
    *,
    path: str,
    depth: int,
    drift: list[SchemaDrift],
) -> None:
    if depth >= MAX_DEPTH or len(drift) >= MAX_DRIFT:
        return
    if not _types_compatible(expected.get("type"), observed.get("type")) and path:
        drift.append(
            SchemaDrift(
                path=path,
                kind="type_changed",
                expected=type_label(expected),
                observed=type_label(observed),
                detail=(
                    f"{path} was declared {type_label(expected)} but the last run "
                    f"produced {type_label(observed)}."
                ),
            )
        )
        return
    expected_properties = expected.get("properties")
    observed_properties = observed.get("properties")
    required = set(_as_list(expected.get("required")))
    if isinstance(expected_properties, Mapping) and isinstance(observed_properties, Mapping):
        for name, child in expected_properties.items():
            child_path = f"{path}.{name}" if path else name
            if name not in observed_properties:
                if name in required:
                    drift.append(
                        SchemaDrift(
                            path=child_path,
                            kind="missing",
                            expected=type_label(child if isinstance(child, Mapping) else {}),
                            detail=(
                                f"{child_path} is declared as always sent, but the last run "
                                "did not produce it."
                            ),
                        )
                    )
                continue
            _walk_drift(
                child if isinstance(child, Mapping) else {},
                observed_properties[name] if isinstance(observed_properties[name], Mapping) else {},
                path=child_path,
                depth=depth + 1,
                drift=drift,
            )
        for name in observed_properties:
            if name not in expected_properties:
                child_path = f"{path}.{name}" if path else name
                observed_child = observed_properties[name]
                drift.append(
                    SchemaDrift(
                        path=child_path,
                        kind="extra",
                        observed=type_label(
                            observed_child if isinstance(observed_child, Mapping) else {}
                        ),
                        detail=(
                            f"{child_path} arrived in the last run but is not declared. "
                            "Add it to the schema so later steps can offer it."
                        ),
                    )
                )
    expected_items = expected.get("items")
    observed_items = observed.get("items")
    if isinstance(expected_items, Mapping) and isinstance(observed_items, Mapping):
        _walk_drift(
            expected_items,
            observed_items,
            path=f"{path}[0]" if path else "[0]",
            depth=depth + 1,
            drift=drift,
        )


def _types_compatible(expected: Any, observed: Any) -> bool:
    left = set(_as_list(expected))
    right = set(_as_list(observed))
    if not left or not right:  # an unknown on either side is compatible (rule 2)
        return True
    if "integer" in left:  # a declared integer is satisfied by a number-shaped read
        left.add("number")
    if "integer" in right:
        right.add("number")
    return bool(left & right)


def output_schema(raw: Any, *, where: str = "output_schema") -> dict[str, Any] | None:
    """An Agent or Crew step's `output_schema` param as a schema, or
    None when it is unset.

    A value outside the editor's dialect (`tamtree_plugin_sdk.contract`) is
    refused as an authoring error, not read as "no schema": an author who set
    a shape meant to get one. A schema with no `type` is taken as an object,
    since the agent answers with tool-call arguments, which are one."""
    if raw in (None, "", {}):
        return None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as error:
            raise TamtreeRunError.of(
                "workflow.invalid_definition", f"{where} is not valid JSON: {error.msg}"
            ) from error
    try:
        schema = validate_schema(raw, where=where)
    except ValueError as error:
        raise TamtreeRunError.of("workflow.invalid_definition", str(error)) from error
    kind = schema.get("type", "object")
    if kind != "object":
        raise TamtreeRunError.of(
            "workflow.invalid_definition",
            f"{where} has to describe an object (named fields), not {kind!r}",
        )
    return {"type": "object", **schema}


#: The shortest string `answer_text` takes as the prose of an answer when the
#: schema names no markdown field: shorter is a label or an id, not a reply.
ANSWER_TEXT_MIN: Final = 200


def answer_text(structured: Any, schema: Mapping[str, Any] | None = None) -> str:
    """The chat text of a structured answer — what a person reads where
    the next step reads the object.

    1. A top-level string field whose schema `description` mentions markdown:
       the author said which field is the reply.
    2. Otherwise the longest top-level string of `ANSWER_TEXT_MIN` characters
       or more, which is the brief in any shape that carries one.
    3. Otherwise the object as indented JSON: a record with no prose in it.

    Pure, and shared by the harness (the live chat) and the API (a finished
    turn's transcript), so both show the same text."""
    if not isinstance(structured, dict):
        return json.dumps(structured, indent=2, ensure_ascii=False, default=str)
    properties = (schema or {}).get("properties")
    if isinstance(properties, Mapping):
        for name, spec in properties.items():
            value = structured.get(name)
            description = spec.get("description") if isinstance(spec, Mapping) else None
            if (
                isinstance(value, str)
                and value.strip()
                and isinstance(description, str)
                and "markdown" in description.lower()
            ):
                return value
    longest = max(
        (value for value in structured.values() if isinstance(value, str)),
        key=len,
        default="",
    )
    if len(longest) >= ANSWER_TEXT_MIN:
        return longest
    return json.dumps(structured, indent=2, ensure_ascii=False, default=str)
