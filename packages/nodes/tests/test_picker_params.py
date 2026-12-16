"""The other half of the editor's data-picker sweep.

`packages/frontend/src/editor/params/ParamPanel.test.tsx` ("the data picker, on every
node type that maps upstream data") renders each of these params and checks the
picker opens on it, names it, and spells a `{{ }}` reference into it. It has to
transcribe the params to do that — the frontend has no generated copy of a
manifest — so on its own it would keep passing while a param here moved to a
control that has no picker at all: a dropdown, a plain box, a JSON textarea.

This is the pin. Change a param below and the sweep has to change with it.
"""

from tamtree_kernel import PluginRegistry

# node type -> param -> declared type. A `string` param gets
# `ExpressionModeField` directly; a `json`/`collection` one named in the
# frontend's `key-value-params.ts` gets `KeyValueEditor` rows whose value
# control is that same field — as a name->value map, or, for
# `google_sheets_append.values`, as a bare array of cells addressed by position.
# Both routes carry `{ } Insert data`.
#
# `knowledge_search.filters` is a json param that is deliberately absent: it has
# `FilterBuilder`, which offers the knowledge base's own metadata keys,
# plus its own "Use an expression" escape. Rows would be a worse control there,
# not a missing one.
PICKER_PARAMS: dict[str, dict[str, str]] = {
    "tamtree.http_request": {
        "url": "string",
        "headers": "json",
        "query": "json",
        "body": "json",
    },
    "tamtree.code": {"input_data": "collection"},
    "tamtree.set": {"fields": "json"},
    "tamtree.if": {"condition": "string"},
    "tamtree.filter": {"condition": "string"},
    "tamtree.switch": {"value": "string"},
    "tamtree.gmail_send": {"body": "string"},
    "tamtree.agent_step": {"prompt": "string"},
    "tamtree.llm_chat": {"prompt": "string"},
    "tamtree.knowledge_upsert": {"metadata": "json"},
    # `data` is shown only when `source` is "json" — the display option is the
    # editor's business, but the type and the expression it may hold are this
    # test's.
    "tamtree.return": {"data": "json"},
    "tamtree.google_sheets_append": {"values": "json"},
}


def test_picker_params_keep_the_types_the_editor_sweep_renders() -> None:
    registry = PluginRegistry()
    registry.discover()
    nodes = registry.nodes()
    for node_type, params in PICKER_PARAMS.items():
        assert node_type in nodes, f"{node_type} is no longer registered"
        declared = {field.name: field for field in nodes[node_type].manifest.params}
        for name, expected in params.items():
            assert name in declared, f"{node_type} no longer declares {name!r}"
            field = declared[name]
            assert field.type == expected, (
                f"{node_type}.{name} is {field.type!r}, not {expected!r} — the editor sweep "
                "renders it as the other one"
            )
            # `literal_only` is the manifest's own way of saying "no expression
            # here", and `ParamPanel` honours it before the type switch: a plain
            # box, no ƒx, no picker. Setting it on one of these is a product
            # decision, not a refactor.
            assert not field.literal_only, f"{node_type}.{name} became literal-only"
