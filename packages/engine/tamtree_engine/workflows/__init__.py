"""`PipelineWorkflow` /  `CrewWorkflow` — the normative pseudocode,
implemented exactly.

Workflow code is deterministic: it walks the stored order, branches only on
`StepResult` fields, sleeps durable timers for Wait nodes, and delegates
every side effect to the activities. Nesting composes the two
primitives as child workflows sharing the parent run row: a pipeline step can
be a crew (crew-as-node) and a crew turn can call a pipeline as a tool
(pipeline-as-tool). A nested child skips terminal bookkeeping — the parent
owns the run's lifecycle — and a nested budget trip cancels the whole run at
the boundary.
"""
