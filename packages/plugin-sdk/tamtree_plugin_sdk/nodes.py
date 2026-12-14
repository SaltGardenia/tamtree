"""Programmatic connector base.

The launch connectors subclass ``ProgrammaticNode`` and implement ``execute``.
This is the **code** tier of the node family. A node may equally arrive
as a ``Node`` resource — a workspace's YAML row, interpreted by the generic
 runtime (``tamtree_kernel.declarative_node_spec``) — and the two are
indistinguishable downstream of the palette: both materialize a ``NodeManifest``
and both execute as an ordinary step. Subclass this when the operation is not a
REST call, or needs a library, or transforms data on the way through.
"""

from collections.abc import Mapping
from typing import Any, ClassVar, override

from tamtree_plugin_sdk.context import ExecutionContext, TargetDescribing
from tamtree_plugin_sdk.items import Item
from tamtree_plugin_sdk.manifest import NodeManifest

__all__ = ["ProgrammaticNode"]


class ProgrammaticNode(TargetDescribing):
    """Base class for programmatic connector nodes.

    Subclasses set ``manifest`` and implement ``execute``. Abstract manifests
    (``manifest.abstract is True``) are not registered in the palette.
    """

    manifest: ClassVar[NodeManifest]

    @override
    @classmethod
    def describe_target(cls, params: Mapping[str, Any]) -> str | None:
        """2.11.0: what a live run of a side-effecting step with
        these stored params reaches (see `TargetDescribing`). Optional: the
        default `None` makes the editor show the step's name only."""
        return None

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        raise NotImplementedError(f"{type(self).__name__}.execute")
