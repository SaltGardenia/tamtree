# `packages/engine` (`tamtree_engine`)

The Temporal-based durable execution kernel. It owns the workflow/activity
definitions for running flows (`PipelineWorkflow`), agent crews
(`CrewWorkflow`), and a dozen system workflows (composer turns, KB ingest,
evals, guardrail drift, binary GC, partition maintenance, promotions, skill
scanning), plus graph/expression evaluation and the `RuntimeContext`
dependency-injection seam that lets `packages/server` plug in concrete
Postgres/S3/Redis implementations without the engine importing them. The
largest single-purpose non-server package: 27 source files, 11,073 lines.

## What's here

- `workflows/` — every `@workflow.defn` class, doc-commented as "the
  normative pseudocode, implemented exactly" against the architecture spec:
  `pipeline.py` (`PipelineWorkflow`), `crew.py` (`CrewWorkflow`,
  `CrewMemberWorkflow`), `triggers.py`, `jobs.py`, `sweeps.py`, `evals.py`,
  and `_shared.py` for the policies and helpers several of them use.
- `activities/` — `pipeline.py`, `crew.py`, `composer.py`, `evals.py`,
  `guardrails.py`, `knowledge.py`, `promotions.py`, `skillscan.py`,
  `codepackages.py`: class-based `@activity.defn` implementations, the only
  place actual side effects (DB, object store, LLM calls) happen.
- `models.py` (1,313 lines) — every activity Input/Output pydantic model,
  including `RunInput`, `StepResult`, `RunOutput`.
- `stores.py` (1,166 lines) — the contract boundary: ~21 `Protocol` classes
  (`ObjectStore`, `RunStore`, `FlowProvider`, `ModelResolver`,
  `SegmentRunner`, `GuardrailGateway`, `EvalGateway`, …) that `packages/server`
  implements.
- `graph.py` — execution-order computation and `validate_flow`, the single
  function every compiler (visual editor, `tamtree_authoring`) is checked
  against.
- `expressions/` — the `{{ }}` expression evaluator and its allowlisted
  scope (source of `https://docs.tamtree.io/reference/expression-scope/`).
- `runtime.py` — `RuntimeContext`, task queues `TQ_DEFAULT`/`TQ_CREW`/
  `TQ_HEAVY`/`TQ_IO`.
- `temporal.py` — worker/client bootstrap, the pydantic data converter.
- `lifecycle.py` — `RunLifecycleStatus` transitions.
- `local.py` — `run_flow_locally`, the non-Temporal dev-mode runner
  (`packages/testkit` runs on this).
- `polling.py`, `filtering.py`, `assets.py`.

## Workflow vs. activities, and refs not payloads

Workflows are the deterministic orchestration layer: they branch on
`StepResult`, sleep on durable timers, spawn child workflows — no I/O, no
wall-clock or `random`, only `workflow.now()`; node order comes from a stored
`nodes_in_order`, never dict iteration. Activities do the actual work and
return small result objects.

Item payloads never cross Temporal history (Temporal's gRPC payload limit is
2MB, and history is durable storage, not a data channel). `StepResult`
carries `output_ref: str | None`, not the output itself — an activity persists
a node's output to `run_steps` + the object store and returns a reference;
the next activity loads its input by that ref. Workflow code, per its own
doc comment, "only ever branches on `StepResult`."

## Depends on / depended on by

Depends only on `tamtree-kernel`, `temporalio`, `sqlalchemy`/`jsonschema` — no
other `packages/*`. Depended on by `packages/server` (~40 modules),
`packages/authoring` (the compiler reaches up to it deliberately), and
`packages/testkit`.

## Start here

`stores.py` first — it's the contract boundary a new Core engineer needs
before `workflows/` makes sense.
