"""The daily Target re-check's workflow input and result."""

from pydantic import BaseModel

__all__ = ["TargetRecheckInput", "TargetRecheckResult"]


class TargetRecheckInput(BaseModel):
    """`TargetRecheckWorkflow` argument. `max_per_workspace` bounds one tick;
    the oldest checks go first, so a backlog drains over the following days."""

    max_per_workspace: int = 200


class TargetRecheckResult(BaseModel):
    checked: int = 0  # verified Targets checked again
    lapsed: int = 0  # of those, now lapsed (a second failure in a row)
