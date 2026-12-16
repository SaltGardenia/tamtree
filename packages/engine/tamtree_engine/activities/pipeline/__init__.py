"""Pipeline activities. All I/O lives here — the workflow only ever
sees `WorkflowPlan` and `StepResult` (refs-not-payloads). Node
implementations resolve exclusively through `RuntimeContext.registry`
(rule 4); node outputs persist to the object store under
deterministic per-(run, node) keys so retries stay idempotent.
"""

from tamtree_engine.activities.pipeline.approval import ApprovalActivities
from tamtree_engine.activities.pipeline.base import (
    APPROVAL_NODE_TYPES,
    CREW_NODE_TYPES,
    LOOP_NODE_TYPES,
    SUBFLOW_NODE_TYPES,
    SUBWORKFLOW_TRIGGER_TYPES,
    WAIT_NODE_TYPES,
)
from tamtree_engine.activities.pipeline.finalize import FinalizeActivities
from tamtree_engine.activities.pipeline.loops import LoopActivities
from tamtree_engine.activities.pipeline.maintenance import MaintenanceActivities
from tamtree_engine.activities.pipeline.plan import PlanActivities
from tamtree_engine.activities.pipeline.polling import PollingActivities
from tamtree_engine.activities.pipeline.step import StepActivities
from tamtree_engine.activities.pipeline.subflow_crew import SubflowCrewActivities

__all__ = [
    "APPROVAL_NODE_TYPES",
    "CREW_NODE_TYPES",
    "LOOP_NODE_TYPES",
    "SUBFLOW_NODE_TYPES",
    "SUBWORKFLOW_TRIGGER_TYPES",
    "WAIT_NODE_TYPES",
    "PipelineActivities",
]


class PipelineActivities(
    MaintenanceActivities,
    PlanActivities,
    StepActivities,
    PollingActivities,
    SubflowCrewActivities,
    LoopActivities,
    ApprovalActivities,
    FinalizeActivities,
):
    """Class-based activities receiving the boot-time RuntimeContext."""
