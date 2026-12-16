# `packages/testkit` (`tamtree_testkit`)

A pytest plugin (`[project.entry-points.pytest11] tamtree_testkit =
"tamtree_testkit.plugin"`) that runs a compiled flow against an ephemeral
engine with scripted fake models. Backs
<https://docs.tamtree.io/developer-guide/build-in-code/testing/>. `run_flow()` executes
a pipeline on a DB-less, API-key-free, in-memory Temporal test environment
(`tamtree_engine.local.run_flow_locally` +
`temporalio.testing.WorkflowEnvironment.start_time_skipping`).

## What's here

- `plugin.py` — the `tamtree_instance` fixture (class `TamtreeInstance`,
  `.run_flow(source, model=...)`), auto-available via the `pytest11` entry
  point. No custom markers.
- `runner.py` — `run_flow(source, *, model=None) -> RunResult`. `source`
  accepts a `FlowDefinition` object or a path to compiled YAML/JSON, and
  unwraps the `spec:` resource envelope automatically.
- `models.py` — `fake_model(...)`, which scripts a chat model's turns for
  deterministic agent testing by monkeypatching
  `tamtree_ai.crew.harness.get_chat_model`.
- `RunResult` — a dataclass exposing `.ok`, `.status`,
  `.output(node_id, port="main")`, `.answer`, `.error`, `.failed_node_id`.

## Contracts

The `pytest11` entry point is the only one. No exports beyond `run_flow` and
`fake_model` are considered public.

## Depends on / depended on by

Depends on `tamtree-kernel`, `tamtree-engine`, `tamtree-ai`, `tamtree-nodes`,
`temporalio==1.30.0`, `pytest>=8`. Depended on by
`examples/packages/support-triage-suite/workflow/tests/` and the server's
`scaffold.py` (new plugin/project tests scaffold against it).

## Start here

`runner.py`. Scope is **pipelines only** — the `PipelineWorkflow` path. Crews
need a conversation/thread store and cannot run through `run_flow`; per
`https://docs.tamtree.io/developer-guide/build-in-code/testing/`, crew flows are exercised end to end instead. A
custom node must be `pip install -e`'d before compiling, since node
resolution happens at compile time via the registry. This is distinct from
`packages/evals`: testkit asserts mechanics (did the flow run, what came out);
evals score quality.
