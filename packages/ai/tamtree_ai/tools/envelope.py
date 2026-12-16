"""The tool-call envelope repair, shared by the crew and the Agent step.

Both advertise a runtime tool behind the `input` envelope (`harness._args_schema`,
`nodes._tool_schema`), and both meet models that get it wrong. The crew
answers through `tool_arguments.ToolArgumentsMiddleware`; the Agent step reads
the streamed arguments in `nodes._tool_arguments`. Both reshape with
`normalize_envelope`, so a call means the same on either path.

No langchain here: `nodes.py` speaks LiteLLM only, and the API role
imports it for node discovery.
"""

from typing import Any

from tamtree_plugin_sdk.tools import ToolSpec

__all__ = ["ENVELOPE", "advertised_properties", "normalize_envelope"]

ENVELOPE = "input"
_ENVELOPE = ENVELOPE


def normalize_envelope(args: dict[str, Any], spec: ToolSpec) -> dict[str, Any]:
    """`args` reshaped into `{"input": {...}}` when the model's mistake has
    one reading; `args` itself (the same object) when it is fine or when it
    does not."""
    original = args
    inner = args.get(_ENVELOPE)
    if isinstance(inner, dict):
        return args
    properties = advertised_properties(spec)
    if _ENVELOPE in properties or _ENVELOPE not in args:
        # Flat: the tool's own fields at the top level. A tool with a field
        # literally named `input` can only be read this way.
        if properties and _ENVELOPE not in properties:
            args = {_unmerged(key, properties): value for key, value in args.items()}
        flat = not properties or set(args) <= set(properties)
        return {_ENVELOPE: args} if flat else original
    field = _sole_field(spec)
    if isinstance(inner, str) and len(args) == 1 and field is not None:
        value = inner.strip()
        if value.startswith(f"{field}>"):
            value = value[len(field) + 1 :].strip()
        return {_ENVELOPE: {field: value}}
    return args


def _unmerged(key: str, properties: dict[str, Any]) -> str:
    """`inputtimezone` → `timezone`: the envelope and a field run together
    into one key (seen in run 01a1a43a), also as `input_timezone` or
    `input.timezone`. Any other key is returned as it is."""
    if key in properties or not key.startswith(_ENVELOPE):
        return key
    rest = key[len(_ENVELOPE) :].lstrip("_.")
    return rest if rest in properties else key


def advertised_properties(spec: ToolSpec) -> dict[str, Any]:
    properties = spec.advertised_input_schema().get("properties")
    return properties if isinstance(properties, dict) else {}


def _sole_field(spec: ToolSpec) -> str | None:
    """The one string field a bare value can only mean: the single required
    field, or the single field when none is required."""
    properties = advertised_properties(spec)
    required = spec.advertised_input_schema().get("required") or []
    candidates = list(required) if required else list(properties)
    if len(candidates) != 1:
        return None
    field = str(candidates[0])
    kind = (properties.get(field) or {}).get("type")
    return field if kind in (None, "string") else None
