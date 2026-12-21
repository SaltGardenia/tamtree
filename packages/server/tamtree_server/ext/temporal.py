"""Temporal for an extension: the system namespace, where scheduled and
background work runs apart from workflow runs, and the task queues its worker
polls.
"""

from tamtree_engine.runtime import NAMESPACE_SYSTEM, TQ_DEFAULT, TQ_HEAVY, TQ_IO
from temporalio.client import Client as TemporalClient

from tamtree_server.platform.deps import V1Deps

__all__ = [
    "NAMESPACE_SYSTEM",
    "TQ_DEFAULT",
    "TQ_HEAVY",
    "TQ_IO",
    "TemporalClient",
    "system_client",
]


def system_client(deps: V1Deps) -> TemporalClient | None:
    """The client for the system namespace, or `None` when this process runs
    without Temporal (a unit test, a read-only tool)."""
    return deps.temporal_system
