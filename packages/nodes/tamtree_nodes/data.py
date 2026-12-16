"""Data-shaping nodes — the array↔items conversion pair the item-based
engine reaches for most often.

`Split Out` fans one item's list field into one item per element; `Aggregate`
is its inverse. Both are spec-committed's launch utility set and were
simply never built, so until now an HTTP response with an array body could
only be fanned out through the Code node — a sandbox subprocess and an
unreadable flow for what is a one-line shape change. `Sort` completes the set:
between fanning out and rejoining is where an order is worth imposing.

Dot paths here are the same read-only walk the expression scope does:
a missing key resolves to nothing, not an error.
"""

from collections.abc import Callable
from typing import Any, ClassVar, override

from tamtree_plugin_sdk import ExecutionContext, Item, Node, NodeConfigurationError, NodeManifest

from tamtree_nodes._support import make_item, node_manifest

__all__ = ["AddToDigestNode", "AggregateNode", "SetVariableNode", "SortNode", "SplitOutNode"]

_MISSING = object()  # a path that does not resolve, distinct from a stored None


def _dig(json_: dict[str, Any], path: str) -> Any:
    """The value at a dot path, or `_MISSING` when the path does not resolve.

    A stored `None` and an absent key are different answers here — Split Out
    skips the item for one and raises for the other — which is why this returns
    a sentinel rather than `None` (resolves both to `None`, but only
    because an expression has no third thing to say)."""
    current: Any = json_
    for segment in path.split("."):
        if not isinstance(current, dict) or segment not in current:
            return _MISSING
        current = current[segment]
    return current


def _without_path(json_: dict[str, Any], path: str) -> dict[str, Any]:
    """A shallow copy of `json_` with the leaf at `path` removed.

    Only the walked spine is copied — untouched branches are shared, which is
    safe because nothing here mutates what it emits."""
    segments = path.split(".")
    root = dict(json_)
    current: dict[str, Any] = root
    for segment in segments[:-1]:
        nested = current.get(segment)
        if not isinstance(nested, dict):
            return root
        copied = dict(nested)
        current[segment] = copied
        current = copied
    current.pop(segments[-1], None)
    return root


class SplitOutNode(Node):
    name: ClassVar[str] = "tamtree.split_out"
    manifest: ClassVar[NodeManifest] = node_manifest(
        name="tamtree.split_out",
        display_name="Split Out",
        description="Turns one item's list field into one item per element.",
        category="Data",
        params=[
            {
                "name": "field",
                "label": "Field to split out",
                "type": "string",
                "required": True,
                "description": (
                    "Dot path into the item's data, e.g. `results` or `data.rows`. "
                    "An item where the path does not resolve is skipped."
                ),
            },
            {
                "name": "include",
                "label": "Include other fields",
                "type": "options",
                "default": "no_other_fields",
                "options": [
                    {"value": "no_other_fields", "label": "No other fields"},
                    {"value": "all_other_fields", "label": "All other fields"},
                ],
                "description": (
                    "Whether the source item's remaining fields ride along on "
                    "every emitted item. The element's own fields win a clash."
                ),
            },
            {
                "name": "destination_field",
                "label": "Store element under",
                "type": "string",
                "default": "",
                "description": (
                    "Leave blank to let an object element become the emitted item "
                    "itself. A non-object element always needs a name; blank "
                    "defaults it to `value`."
                ),
            },
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        outputs: list[Item] = []
        for item in ctx.input_items():
            path = str(ctx.param("field", item=item) or "")
            if not path:
                raise ValueError("'field' must resolve to a dot path into the item")
            value = _dig(item.json_, path)
            if value is _MISSING:
                continue
            if not isinstance(value, list):
                raise ValueError(
                    f"'{path}' is a {type(value).__name__}, not a list — "
                    "Split Out needs a list to split"
                )
            include_others = ctx.param("include", item=item) == "all_other_fields"
            destination = str(ctx.param("destination_field", item=item) or "")
            others = _without_path(item.json_, path) if include_others else {}
            for element in value:
                if destination:
                    json_ = {**others, destination: element}
                elif isinstance(element, dict):
                    json_ = {**others, **element}
                else:
                    json_ = {**others, "value": element}
                outputs.append(make_item(json_, item))
        return {"main": outputs}


_AGGREGATION_OPS = ("sum", "avg", "min", "max", "count", "first", "last")


def _numbers(values: list[Any]) -> list[float | int]:
    """The numeric values, non-numerics skipped. `bool` is not a number here —
    summing a column of flags is far more likely a mistake than an intent."""
    return [v for v in values if isinstance(v, int | float) and not isinstance(v, bool)]


def _aggregate(op: str, values: list[Any]) -> Any:
    """One aggregation over the values a group's items resolved at a path.

    `values` holds `_MISSING` for items where the path did not resolve — `count`
    is the only op that needs to tell those from a stored `None`."""
    present = [v for v in values if v is not _MISSING]
    if op == "count":
        return sum(1 for v in present if v is not None)
    if op == "first":
        return present[0] if present else None
    if op == "last":
        return present[-1] if present else None
    numbers = _numbers(present)
    if not numbers:
        return None
    if op == "sum":
        return sum(numbers)
    if op == "avg":
        return sum(numbers) / len(numbers)
    if op == "min":
        return min(numbers)
    return max(numbers)  # "max" — the op set is validated before we get here


class AggregateNode(Node):
    name: ClassVar[str] = "tamtree.aggregate"
    manifest: ClassVar[NodeManifest] = node_manifest(
        name="tamtree.aggregate",
        display_name="Aggregate",
        description=(
            "Combines many items into one, or one per group. "
            "Attachments are not carried: many items' binary maps cannot merge."
        ),
        category="Data",
        params=[
            {
                "name": "mode",
                "label": "Mode",
                "type": "options",
                "default": "all_items",
                "options": [
                    {"value": "all_items", "label": "All items into one"},
                    {"value": "group_by", "label": "One item per group"},
                ],
            },
            {
                "name": "group_field",
                "label": "Group by",
                "type": "string",
                "default": "",
                "display_options": {"show": {"mode": ["group_by"]}},
                "description": "Dot path whose value keys the groups.",
            },
            {
                "name": "output_field",
                "label": "Collected items field",
                "type": "string",
                "default": "items",
                "description": "Where the collected item payloads land on the output item.",
            },
            {
                "name": "fields",
                "label": "Aggregations",
                "type": "json",
                "default": {},
                "description": (
                    'Optional, e.g. {"total": {"field": "amount", "op": "sum"}}. '
                    f"Ops: {', '.join(_AGGREGATION_OPS)}."
                ),
            },
            {
                "name": "include_items",
                "label": "Include the collected items",
                "type": "boolean",
                "default": True,
                "description": (
                    "Off emits only the group key and the aggregations — the "
                    "summary-table shape. To dedupe: group by the key with this off."
                ),
            },
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        items = ctx.input_items()
        mode = ctx.param("mode") or "all_items"
        output_field = str(ctx.param("output_field") or "items")
        include_items = ctx.param("include_items")
        include_items = True if include_items is None else bool(include_items)
        specs = self._aggregation_specs(ctx.param("fields"))

        if mode != "group_by":
            # An aggregate of nothing is an empty aggregate, not nothing: this
            # emits one item even for zero input, so a downstream step still runs.
            return {"main": [make_item(self._collect(items, specs, output_field, include_items))]}

        group_field = str(ctx.param("group_field") or "")
        if not group_field:
            raise ValueError("'group_field' is required when mode is 'group_by'")
        key_name = group_field.split(".")[-1]
        groups: dict[Any, list[Item]] = {}
        for item in items:
            value = _dig(item.json_, group_field)
            key = None if value is _MISSING else value
            groups.setdefault(_group_key(key), []).append(item)
        outputs = []
        for keyed, members in groups.items():  # first-seen order; never sorted
            json_ = {key_name: _group_value(keyed)}
            json_.update(self._collect(members, specs, output_field, include_items))
            outputs.append(make_item(json_))
        return {"main": outputs}

    def _aggregation_specs(self, raw: Any) -> list[tuple[str, str, str]]:
        """`(output name, dot path, op)` per requested aggregation, validated."""
        if not raw:
            return []
        if not isinstance(raw, dict):
            raise ValueError("'fields' must resolve to an object of name -> {field, op}")
        specs: list[tuple[str, str, str]] = []
        for name, spec in raw.items():
            if not isinstance(spec, dict) or "field" not in spec or "op" not in spec:
                raise ValueError(f"aggregation {name!r} needs both 'field' and 'op'")
            op = str(spec["op"])
            if op not in _AGGREGATION_OPS:
                raise ValueError(
                    f"aggregation {name!r} has op {op!r}; expected one of "
                    f"{', '.join(_AGGREGATION_OPS)}"
                )
            specs.append((str(name), str(spec["field"]), op))
        return specs

    def _collect(
        self,
        items: list[Item],
        specs: list[tuple[str, str, str]],
        output_field: str,
        include_items: bool,
    ) -> dict[str, Any]:
        json_: dict[str, Any] = {}
        if include_items:
            json_[output_field] = [item.json_ for item in items]
        for name, path, op in specs:
            json_[name] = _aggregate(op, [_dig(item.json_, path) for item in items])
        return json_


def _group_key(value: Any) -> Any:
    """A hashable stand-in for a group value — lists and objects are legal JSON
    at a dot path, and grouping must not blow up on one."""
    if isinstance(value, list | dict):
        return ("__json__", repr(value))
    return value


def _group_value(keyed: Any) -> Any:
    """The group value to publish, undoing `_group_key`'s hashable stand-in."""
    if isinstance(keyed, tuple) and len(keyed) == 2 and keyed[0] == "__json__":
        return keyed[1]
    return keyed


def _sort_key(value: Any) -> tuple[int, Any]:
    """A total order over anything a dot path can hold.

    Sorting a column with one stray `null` — or one row where a number arrived
    as a string — is the likeliest way this node could take a production run
    down, so unlike Python's `<` it never raises: values of different kinds
    order by kind, and only ever compare against their own kind."""
    if value is _MISSING or value is None:
        return (0, 0)
    if isinstance(value, bool):
        return (1, int(value))
    if isinstance(value, int | float):
        return (2, float(value))
    if isinstance(value, str):
        return (3, value)
    return (4, repr(value))


def _by_path(path: str) -> Callable[[Item], tuple[int, Any]]:
    """A `sorted` key function reading one dot path off an item."""

    def key(item: Item) -> tuple[int, Any]:
        return _sort_key(_dig(item.json_, path))

    return key


class SortNode(Node):
    name: ClassVar[str] = "tamtree.sort"
    manifest: ClassVar[NodeManifest] = node_manifest(
        name="tamtree.sort",
        display_name="Sort",
        description="Reorders items by one or more fields.",
        category="Data",
        params=[
            {
                "name": "keys",
                "label": "Sort by",
                "type": "json",
                "default": [],
                "required": True,
                "description": (
                    'A list of {"field": "<dot path>", "order": "asc" | "desc"}, '
                    "applied left to right. An empty list passes items through."
                ),
            }
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        keys = ctx.param("keys") or []
        if not isinstance(keys, list):
            raise ValueError("'keys' must resolve to a list of {field, order}")
        ordered = list(ctx.input_items())
        # Right to left over a stable sort: the leftmost key ends up dominant and
        # equal rows keep their input order, per key direction.
        for key in reversed(keys):
            if not isinstance(key, dict) or not key.get("field"):
                raise ValueError("each sort key needs a 'field'")
            order = str(key.get("order") or "asc")
            if order not in ("asc", "desc"):
                raise ValueError(f"sort order {order!r} is neither 'asc' nor 'desc'")
            ordered.sort(key=_by_path(str(key["field"])), reverse=order == "desc")
        return {"main": ordered}


class SetVariableNode(Node):
    """Registered as `tamtree.set_variable` — the `$vars` writer.

    An **ordinary activity node**, deliberately, and this is the load-bearing
    decision of the whole feature. Wait, Crew and Sub-workflow are reserved
    types intercepted in *workflow* code, which cannot resolve `{{ }}` at all
    (it is why `Wait`'s `until` is read raw). A variable that could not be set
    from upstream data would be useless — `draft_ready = {{ $json['approved'] }}`
    is the entire use case — so this runs where expressions resolve, and
    reports its writes back through the step result for the workflow to merge.
    """

    name: ClassVar[str] = "tamtree.set_variable"
    manifest: ClassVar[NodeManifest] = node_manifest(
        name="tamtree.set_variable",
        display_name="Set Variable",
        description="Updates workflow variables for the rest of the run; items pass through.",
        category="Data",
        params=[
            {
                "name": "assignments",
                "label": "Set",
                "type": "json",
                "default": {},
                "required": True,
                "description": (
                    'Variable name to value, e.g. {"draft_ready": "{{ $json[\'approved\'] }}"}. '
                    "Every name must be declared in the flow's variables. Values resolve "
                    "against the LAST input item: a variable is one value for the run, and "
                    "after a sort or a filter the last item is the one an author means. For "
                    "per-item data use Set Fields instead."
                ),
            }
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        items = ctx.input_items()
        # No items is not nothing to do: a Set Variable at the top of a flow
        # initialises state, and it resolves against an empty item.
        last = items[-1] if items else None
        # One resolve for the whole object: `ctx.param` walks containers, so the
        # `{{ }}` in every value has already run against that same last item.
        assignments = ctx.param("assignments", item=last) or {}
        if not isinstance(assignments, dict):
            raise ValueError("'assignments' must resolve to an object of variable name -> value")
        for name, value in assignments.items():
            ctx.set_variable(str(name), value)
        # The engine checks these against the flow's declared types before the
        # workflow merges them, so a wrong type fails this step rather than
        # poisoning the run's state for everything downstream.
        return {"main": items}


class AddToDigestNode(Node):
    """Digest: drop each input item into a named digest, under a key.
    The step finishes straight away — the run does not wait. The digest's own
    flow (the one starting with that Digest Trigger) runs later, once, with
    every item collected for the key. Aggregate works within one run; this
    works across runs.

    The add is the engine's `ctx.digests` — first-party, not part of the
    plugin SDK — so a context without one (a third-party test harness) fails
    the step with a sentence instead of an AttributeError."""

    name: ClassVar[str] = "tamtree.digest_add"
    manifest: ClassVar[NodeManifest] = node_manifest(
        name="tamtree.digest_add",
        display_name="Add to Digest",
        description=(
            "Collects items across runs. A Digest Trigger flow then runs once with "
            "everything collected, after the items stop arriving."
        ),
        category="Data",
        params=[
            {
                "name": "digest",
                "label": "Digest",
                "type": "options",
                "required": True,
                # First-party lookup against Tamtree's own API (the active Digest
                # Triggers), so the frontend registry, like the App picker. The
                # stored value is the digest's *name*: trigger ids change on
                # every republish.
                "load_options_method": "digests",
                "description": "The Digest Trigger to send items to.",
            },
            {
                "name": "key",
                "label": "Group by",
                "type": "string",
                "default": "",
                "description": (
                    "Items with the same key are collected together and released "
                    "together, e.g. {{ $json['body']['share']['id'] }}. Leave empty "
                    "to collect everything in one group."
                ),
            },
            {
                "name": "item",
                "label": "Item to add",
                "type": "string",
                "default": "{{ $json }}",
                "description": (
                    "What to store for this item (at most 64 KB). The whole item by default."
                ),
            },
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        digests = getattr(ctx, "digests", None)
        if digests is None:
            raise NodeConfigurationError("Add to Digest can only run inside Tamtree")
        out: list[Item] = []
        for index, item in enumerate(ctx.input_items() or [Item()]):
            key = ctx.param("key", item)
            result = await digests.add(
                ctx.param("digest", item),
                "" if key is None else str(key),
                ctx.param("item", item),
                index=index,
            )
            out.append(make_item(result, item))
        return {"main": out}
