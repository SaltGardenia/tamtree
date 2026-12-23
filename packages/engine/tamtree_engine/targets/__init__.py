"""Verified targets: domains and URLs a workspace has proved it controls.

`rules` (pure), `verify` (the DNS and HTTP checks), `store` (the `targets`
table) and `models` (the daily re-check's Temporal input and result).
"""

from tamtree_engine.targets.models import TargetRecheckInput, TargetRecheckResult

__all__ = ["TargetRecheckInput", "TargetRecheckResult"]
