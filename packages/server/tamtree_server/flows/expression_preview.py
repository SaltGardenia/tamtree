"""Live expression preview.

Each field of a step's settings shows what it resolves to against one input
item: `= ada@acme.io`, or a warning — a field the item does not have (with
"did you mean"), or a value whose type the param does not take. Resolved by
the **engine's** evaluator (`tamtree_engine.expressions.resolve`), against the
same editor scope Run Code uses (`build_editor_scope`), so the preview and the
run cannot disagree: there is no second evaluator in the browser.
"""

import difflib
import re
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, Field
from tamtree_engine.expressions import ExpressionError, ExpressionScope, resolve
from tamtree_plugin_sdk import Item, NodeManifest

__all__ = ["ExpressionFieldPreview", "PreviewIn", "PreviewOut", "json_refs", "preview_fields"]

#: Characters of a resolved value returned to the editor.
_VALUE_CAP = 2_000

#: `$json['a']`, `$json["a"]`, `$json.a` — the first key read off the item.
_JSON_REF = re.compile(r"""\$json(?:\[\s*['"]([^'"]+)['"]\s*\]|\.([A-Za-z_][\w]*))""")


class PreviewIn(BaseModel):
    #: param name -> raw stored value (`{{ }}` strings preserved).
    fields: dict[str, Any]
    #: The open run (Test with), as Run Code takes it.
    run_id: str | None = None
    #: The item stepper: which input item, 0-based.
    item: int = 0
    #: Items passed inline (the previous step's attempt). Set, it wins.
    sample_items: list[dict[str, Any]] | None = None


class ExpressionFieldPreview(BaseModel):
    status: Literal["ok", "warning", "error", "static"]
    value: Any = None
    #: `string` | `number` | `boolean` | `object` | `array` | `null`.
    type: str | None = None
    message: str | None = None
    #: The closest field the item does have, for a missing one.
    suggestion: str | None = None


class PreviewOut(BaseModel):
    fields: dict[str, ExpressionFieldPreview] = Field(default_factory=dict)
    item: int = 0
    items: int = 0


def json_refs(value: Any) -> list[str]:
    """The first-level `$json` keys an expression (or a container of them) reads."""
    found: list[str] = []
    if isinstance(value, str):
        if "{{" in value:
            for a, b in _JSON_REF.findall(value):
                found.append(a or b)
    elif isinstance(value, Mapping):
        for child in value.values():
            found.extend(json_refs(child))
    elif isinstance(value, list):
        for child in value:
            found.extend(json_refs(child))
    return found


def _has_expression(value: Any) -> bool:
    if isinstance(value, str):
        return "{{" in value
    if isinstance(value, Mapping):
        return any(_has_expression(v) for v in value.values())
    if isinstance(value, list):
        return any(_has_expression(v) for v in value)
    return False


def _type_of(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int | float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    return "object"


#: Which resolved types a param type takes. `json` and `options` take anything
#: the node itself validates; a mismatch here is a warning, not a refusal.
_ACCEPTS: dict[str, set[str]] = {
    "string": {"string", "number", "boolean", "null"},
    "number": {"number", "null"},
    "boolean": {"boolean", "null"},
}


def _cap(value: Any) -> Any:
    if isinstance(value, str) and len(value) > _VALUE_CAP:
        return value[:_VALUE_CAP] + "…"
    return value


def preview_fields(
    fields: Mapping[str, Any],
    *,
    scope: ExpressionScope,
    item_json: Mapping[str, Any],
    manifest: NodeManifest | None,
) -> dict[str, ExpressionFieldPreview]:
    params = {p.name: p for p in manifest.params} if manifest is not None else {}
    out: dict[str, ExpressionFieldPreview] = {}
    keys = [str(k) for k in item_json]
    for name, raw in fields.items():
        if not _has_expression(raw):
            out[name] = ExpressionFieldPreview(status="static", value=_cap(raw), type=_type_of(raw))
            continue
        try:
            value = resolve(raw, scope)
        except ExpressionError as error:
            out[name] = ExpressionFieldPreview(status="error", message=str(error))
            continue
        kind = _type_of(value)
        missing = [ref for ref in json_refs(raw) if ref not in item_json]
        if missing:
            close = difflib.get_close_matches(missing[0], keys, n=1)
            out[name] = ExpressionFieldPreview(
                status="warning",
                value=_cap(value),
                type=kind,
                message=f"`{missing[0]}` is not on this item",
                suggestion=close[0] if close else None,
            )
            continue
        spec = params.get(name)
        accepts = _ACCEPTS.get(spec.type) if spec is not None else None
        if accepts is not None and kind not in accepts:
            out[name] = ExpressionFieldPreview(
                status="warning",
                value=_cap(value),
                type=kind,
                message=f"resolves to {kind}; this field takes {spec.type if spec else ''}",
            )
            continue
        out[name] = ExpressionFieldPreview(status="ok", value=_cap(value), type=kind)
    return out


def item_json(item: Mapping[str, Any]) -> Mapping[str, Any]:
    payload = Item.model_validate(item).json_
    return payload if isinstance(payload, Mapping) else {}
