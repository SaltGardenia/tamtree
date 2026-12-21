"""One step's **resolved output contract**, from the best source there is.

`tamtree_kernel.contract` holds the vocabulary; this holds the resolution: given a
step (its manifest, its params) and whatever data has actually come out of it,
which schema wins, where it came from, and how far the last run has drifted from
what was promised.

The precedence, strongest first, and why:

1. **authored** — the person editing *this flow* typed it (a trigger's
   `input_schema`, or a Code node's adopted shape). They are closer
   to this webhook's payload than anyone, and if they disagree with a manifest
   they are correcting it on purpose.
2. **declared** — the node's author shipped it (`PortSpec.output_schema`). True
   of every instance of the node, everywhere, with no run and no credentials —
   this is what lets a fresh flow offer real fields (n8n's Schema Preview, which
   is the state of the art, and which is *all* n8n does here).
3. **inferred** — worked out from the step's own configuration rather than
   stated by anyone.
4. **observed** — what the last run actually produced.

Structure follows that order; **samples always come from observed data**, because
it is the only source that has values. So a declared contract with a run behind
it renders declared fields carrying real examples — and where the two disagree
the difference is reported as drift rather than silently resolved. No competitor
cross-checks these: a stale schema stays quietly wrong until a run fails.

Nothing here fails: an author's half-typed schema, a manifest with no
declaration and a step that has never run all degrade to fewer fields, never to
an error. This endpoint is read on every node select, and a 500 in a mapping
menu would be worse than the empty tree it replaced.
"""

import contextlib
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict
from tamtree_kernel import FlowDefinition
from tamtree_kernel.contract import (
    PROVENANCE_ORDER,
    ContractField,
    SchemaDrift,
    SchemaProvenance,
    contract_fields,
    detect_drift,
    infer_schema_from_items,
)
from tamtree_kernel.flowdef import NodeInstance
from tamtree_plugin_sdk import NodeManifest
from tamtree_plugin_sdk.contract import validate_schema

#: What a trigger sends *is* what it emits, so its `input_schema` — the param
#: `tamtree_nodes.utility._payload_schema_param` puts on every trigger kind, and
#: the sub-workflow trigger's enforced contract — is this step's authored
#: output. Descriptive, never enforced; T3.4 replaces the raw JSON
#: textarea behind it with typed rows, and the value shape stays the same.
AUTHORED_PARAM = "input_schema"
#: The slot a step carries a worked-out shape in — the "adopt last run's
#: shape" on the Code node writes here. Read now so the pipeline is complete
#: from the day the writer lands, rather than needing this route reopened.
INFERRED_PARAM = "output_schema"

#: Where the sample values came from. `trigger` is a real delivery the trigger
#: recorded (the `last_sample`) — worth naming apart from a run,
#: because a test run hands a trigger an empty item and tells you nothing.
SampleSource = Literal["pinned", "run", "trigger"]


class StepContractOut(BaseModel):
    """What every downstream consumer reads: the pill menu, the form seeder,
    the validator. None of them knows where the schema came from — that is the
    point of resolving it in one place — except to *show* the provenance."""

    model_config = ConfigDict(extra="forbid")

    node_id: str
    port: str
    #: The winning source, or `null` when nothing is known about this step yet.
    provenance: SchemaProvenance | None = None
    #: The winning schema, in the `tamtree_kernel.contract` dialect. `{}` for
    #: "nothing known" — an empty object, never a null, so a consumer can walk
    #: it without a guard.
    json_schema: dict[str, Any] = {}
    #: The flattened, insertable rows — what the editor actually renders.
    fields: list[ContractField] = []
    #: Where the last run disagreed with the declaration (empty when there is
    #: nothing to compare, which is most of the time).
    drift: list[SchemaDrift] = []
    #: Every provenance that had something to say, strongest first. The panel
    #: uses it to say "declared, and confirmed by the last run".
    sources: list[SchemaProvenance] = []
    #: Where the sample values came from, when there are any.
    sample_source: SampleSource | None = None
    #: The run the samples were read from (`null` for pinned data).
    run_id: str | None = None


def port_schema(manifest: NodeManifest | None, port: str) -> dict[str, Any]:
    """The declaration for one output port, or `{}` if there isn't one."""
    if manifest is None:
        return {}
    for spec in manifest.outputs:
        if spec.name == port and spec.output_schema:
            return dict(spec.output_schema)
    return {}


def param_schema(node: NodeInstance | None, name: str) -> dict[str, Any]:
    """A schema the author typed into a param, if it is one.

    Anything unusable — a half-finished object, a string, a construct outside
    the dialect — yields `{}` and the next source takes over. The editor is
    where a bad schema gets reported (validates as you build it); a read
    that 422s while someone is mid-edit would just break the panel they are
    editing it in.
    """
    if node is None:
        return {}
    value = node.params.get(name)
    if not isinstance(value, dict):
        return {}
    with contextlib.suppress(ValueError):
        return validate_schema(value, where=name)
    return {}


def observed_items(
    definition: FlowDefinition | None,
    node_id: str,
    port_payload: dict[str, Any] | None,
    port: str,
    payload_source: SampleSource = "run",
) -> tuple[list[dict[str, Any]], SampleSource | None]:
    """The data behind the observed provenance: pinned first, then the run.

    Pinned data wins for the reason `InsertDataMenu` already prefers it — the
    author pinned it *because* it is the representative payload, whereas the
    last run is whatever happened to go through last.
    """
    pinned = (definition.pinned_data if definition else None) or {}
    items = pinned.get(node_id) or []
    if items:
        return [item.model_dump(mode="json", by_alias=True) for item in items], "pinned"
    rows = (port_payload or {}).get(port)
    if isinstance(rows, list) and rows:
        return [row for row in rows if isinstance(row, dict)], payload_source
    return [], None


def resolve_step_contract(
    *,
    node_id: str,
    port: str,
    node: NodeInstance | None,
    manifest: NodeManifest | None,
    items: list[dict[str, Any]],
    sample_source: SampleSource | None,
    run_id: str | None,
) -> StepContractOut:
    """Merge the four provenances into the one contract everything downstream
    reads. Pure — the route does the IO, this does the deciding, so the rules
    are testable without a database."""
    candidates: dict[SchemaProvenance, dict[str, Any]] = {
        "authored": param_schema(node, AUTHORED_PARAM) if _is_trigger(manifest) else {},
        "declared": port_schema(manifest, port),
        # The param describes what the step *produces*, which is the main port.
        # An error port carries an error, and claiming otherwise would offer the
        # wrong fields on exactly the branch someone is debugging.
        "inferred": param_schema(node, INFERRED_PARAM) if port == "main" else {},
        "observed": infer_schema_from_items(items) if items else {},
    }
    # One precedence, declared once, in the SDK the whole pipeline shares.
    sources = [name for name in PROVENANCE_ORDER if candidates[name]]
    if not sources:
        return StepContractOut(
            node_id=node_id, port=port, sample_source=sample_source, run_id=run_id
        )
    provenance = sources[0]
    schema = candidates[provenance]
    observed = candidates["observed"]
    # Only a *promise* can be broken: comparing observed against itself would
    # report every run as drifting from itself.
    drift = detect_drift(schema, observed) if provenance != "observed" and observed else []
    sample = items[0].get("json") if items and isinstance(items[0].get("json"), dict) else None
    return StepContractOut(
        node_id=node_id,
        port=port,
        provenance=provenance,
        json_schema=schema,
        fields=contract_fields(schema, sample=sample),
        drift=drift,
        sources=sources,
        sample_source=sample_source if items else None,
        run_id=run_id if sample_source == "run" else None,
    )


def _is_trigger(manifest: NodeManifest | None) -> bool:
    return manifest is not None and manifest.kind == "trigger"
