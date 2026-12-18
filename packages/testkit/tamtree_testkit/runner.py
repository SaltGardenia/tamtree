"""`run_flow` — execute a compiled pipeline on an ephemeral, in-memory engine.

The DB-less runner (`tamtree_engine.local.run_flow_locally`) over a time-skipping
Temporal test environment: a full engine — same validation, same activities — with
no Postgres, Redis, or API keys. `model` (see `fake_model`) is injected as the chat
model for agent nodes, so an agent/crew-lead run is deterministic and free.

Scope: pipeline flows (the `PipelineWorkflow` path). Cost/event aggregation lives
in the DB-backed run store, so this path reports node outputs + terminal status;
use an instance-backed context for cost/event assertions.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from tamtree_kernel import FlowDefinition

__all__ = ["RunResult", "run_flow"]

FlowSource = FlowDefinition | str | Path


@dataclass
class RunResult:
    """A finished run's observable surface, for assertions."""

    status: str
    run_id: str
    outputs: dict[str, dict[str, list[dict[str, Any]]]]
    answer: str | None = None
    error: str | None = None
    failed_node_id: str | None = None

    @property
    def ok(self) -> bool:
        """True iff the run reached `succeeded`."""
        return self.status == "succeeded"

    def output(self, node_id: str, port: str = "main") -> list[dict[str, Any]]:
        """The item dicts a node emitted on a port (empty if it produced none)."""
        return self.outputs.get(node_id, {}).get(port, [])


def _load_definition(source: FlowSource) -> FlowDefinition:
    """Resolve a `run_flow` source to a `FlowDefinition`: a definition passes
    through; a path loads YAML/JSON and unwraps the envelope (`spec:`)."""
    if isinstance(source, FlowDefinition):
        return source
    path = Path(source)
    text = path.read_text()
    data = yaml.safe_load(text) if path.suffix in (".yaml", ".yml") else json.loads(text)
    if isinstance(data, dict) and "spec" in data and "apiVersion" in data:
        data = data["spec"]  # unwrap the resource envelope to the flow spec
    return FlowDefinition.model_validate(data)


@contextlib.contextmanager
def _inject_model(model: Any | None) -> Iterator[None]:
    """Point the agent harness's model factory at `model` for the run — the
    default factory calls `tamtree_ai.crew.harness.get_chat_model`, so patching that
    name substitutes the scripted model without touching the engine."""
    if model is None:
        yield
        return
    from unittest.mock import patch

    import tamtree_ai.crew.harness as harness

    with patch.object(harness, "get_chat_model", lambda *args, **kwargs: model):
        yield


async def _run_async(definition: FlowDefinition, model: Any | None) -> RunResult:
    from tamtree_engine.local import run_flow_locally
    from temporalio.contrib.pydantic import pydantic_data_converter
    from temporalio.testing import WorkflowEnvironment

    environment = await WorkflowEnvironment.start_time_skipping(
        data_converter=pydantic_data_converter
    )
    try:
        with _inject_model(model):
            result = await run_flow_locally(environment.client, definition)
    finally:
        await environment.shutdown()
    out = result.output
    return RunResult(
        status=str(out.status),
        run_id=out.run_id,
        outputs=result.node_outputs,
        answer=out.answer,
        error=out.error,
        failed_node_id=out.failed_node_id,
    )


def run_flow(source: FlowSource, *, model: Any | None = None) -> RunResult:
    """Run a compiled pipeline flow end-to-end and return a typed `RunResult`.

    `source` is a compiled YAML/JSON path (e.g. `dist/flows/x.yaml`) or a
    `FlowDefinition`; `model` (from `fake_model`) is used as the chat model for any
    agent nodes, so no API keys are needed. Runs on a fresh ephemeral engine each
    call — call it from a plain synchronous test."""
    return asyncio.run(_run_async(_load_definition(source), model))
