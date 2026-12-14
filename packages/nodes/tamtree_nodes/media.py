"""Media node — curated video stitching over ffmpeg.

A first-party node whose implementation is a *curated* ffmpeg invocation
(concat, and slideshow),
executed behind `CuratedCliToolRuntime` — not user code, not an arbitrary
command line. The node itself is thin: it gathers the input attachments, hands
the curated runtime a validated request, and attaches the rendered file to its
output item. All the isolation, gating, and limits live in the runtime; all the
ffmpeg specifics live in `FfmpegBackend`.

Fairness (decision D-c): concurrent renders per workspace are capped in-process
by a `WorkspaceConcurrencyGate`, so one tenant's burst can't starve light
pipelines on this worker. Dedicated heavy-worker isolation (`TQ_HEAVY`) is the
post-v1 upgrade.

Hosted (decision B): the curated runtime refuses on a hosted profile —
the node stays in the palette so the interface is uniform across deployments,
but its local backend is off on multi-tenant SaaS.
"""

from __future__ import annotations

import os
from typing import Any, ClassVar, override

from tamtree_plugin_sdk import ExecutionContext, Item, Node, NodeManifest, ToolLimits, ToolSpec

from tamtree_nodes._support import node_manifest
from tamtree_nodes.curated import CuratedCliToolRuntime, WorkspaceConcurrencyGate
from tamtree_nodes.ffmpeg import FfmpegBackend
from tamtree_nodes.runtime_base import CtxBinaryStore

__all__ = ["MediaNode"]

_BACKEND_ID = "ffmpeg"

#: Per-workspace concurrent-render cap (decision D-c /). Separate media
#: config (decision E); process-wide so it bounds this worker's renders.
_MAX_CONCURRENT_ENV = "TAMTREE_MEDIA_MAX_CONCURRENT"
_DEFAULT_MAX_CONCURRENT = 4


def _max_concurrent() -> int:
    raw = os.environ.get(_MAX_CONCURRENT_ENV)
    if raw:
        try:
            return max(1, int(raw))
        except ValueError:
            pass
    return _DEFAULT_MAX_CONCURRENT


def _default_runtime() -> CuratedCliToolRuntime:
    return CuratedCliToolRuntime({_BACKEND_ID: FfmpegBackend()})


class MediaNode(Node):
    name: ClassVar[str] = "tamtree.media"
    manifest: ClassVar[NodeManifest] = node_manifest(
        name="tamtree.media",
        display_name="Media",
        category="Files & media",
        description=(
            "Stitches video clips together, or turns a run of still images into "
            "a slideshow video. Give it two or more incoming attachments (clips) "
            "or one or more (images) and it combines them in order. Self-hosted "
            "only."
        ),
        params=[
            {
                "name": "preset",
                "label": "Operation",
                "type": "options",
                "default": "concat",
                "options": [
                    {"value": "concat", "label": "Join clips in order"},
                    {"value": "slideshow", "label": "Turn images into a slideshow video"},
                ],
            },
            {
                "name": "attachment",
                "label": "Attachment to use",
                "type": "string",
                "default": "",
                "description": (
                    "Name of the attachment to take from each incoming item. "
                    "Leave blank to use each item's first attachment."
                ),
            },
            {
                "name": "container",
                "label": "Output format",
                "type": "options",
                "default": "mp4",
                "options": [
                    {"value": "mp4", "label": "MP4 (H.264)"},
                    {"value": "webm", "label": "WebM (VP9)"},
                ],
            },
            {"name": "width", "label": "Width", "type": "number", "default": 1080},
            {"name": "height", "label": "Height", "type": "number", "default": 1920},
            {"name": "fps", "label": "Frames per second", "type": "number", "default": 30},
            {
                "name": "include_audio",
                "label": "Keep audio",
                "type": "boolean",
                "default": True,
                "description": "Include each clip's audio in the joined video.",
                "display_options": {"show": {"preset": ["concat"]}},
            },
            {
                "name": "seconds_per_image",
                "label": "Seconds per image",
                "type": "number",
                "default": 3,
                "description": "How long each image is shown for in the slideshow.",
                "display_options": {"show": {"preset": ["slideshow"]}},
            },
        ],
    )

    #: One shared gate per process so the per-workspace cap holds across all
    #: Media nodes running on this worker.
    _gate: ClassVar[WorkspaceConcurrencyGate] = WorkspaceConcurrencyGate(_max_concurrent())

    def __init__(self, runtime: CuratedCliToolRuntime | None = None) -> None:
        self._runtime = runtime or _default_runtime()

    def _collect_input_refs(self, ctx: ExecutionContext, attachment: str) -> list[dict[str, Any]]:
        """Take one attachment from each incoming item, in order. A named
        attachment must be present on an item that has any; blank means the
        item's first attachment. Items with no attachments are skipped."""
        refs: list[dict[str, Any]] = []
        for item in ctx.input_items():
            binaries = item.binary or {}
            if not binaries:
                continue
            if attachment:
                ref = binaries.get(attachment)
                if ref is None:
                    raise RuntimeError(
                        f"Media node: an incoming item has no attachment named {attachment!r}"
                    )
            else:
                ref = next(iter(binaries.values()))
            refs.append(ref.model_dump(mode="json"))
        return refs

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        preset = str(ctx.param("preset") or "concat")
        attachment = str(ctx.param("attachment") or "").strip()
        refs = self._collect_input_refs(ctx, attachment)
        # Concat joins existing clips, so it needs at least two to be
        # meaningful; a slideshow of one image is a legitimate (if pointless)
        # render, so only concat enforces the floor.
        min_required = 1 if preset == "slideshow" else 2
        if len(refs) < min_required:
            word = "one" if min_required == 1 else "two"
            raise RuntimeError(
                f"Media node needs at least {word} incoming attachment"
                f"{'s' if min_required > 1 else ''} for {preset!r} — found {len(refs)}."
            )

        params: dict[str, Any] = {
            "width": int(ctx.param("width") or 1080),
            "height": int(ctx.param("height") or 1920),
            "fps": int(ctx.param("fps") or 30),
            "container": str(ctx.param("container") or "mp4"),
        }
        if preset == "slideshow":
            params["seconds_per_image"] = float(ctx.param("seconds_per_image") or 3.0)
        else:
            params["include_audio"] = bool(ctx.param("include_audio"))
        tool_input = {
            "backend": _BACKEND_ID,
            "preset": preset,
            "params": params,
            "inputs": refs,
        }

        async with self._gate.slot(ctx.workspace_id):
            result = await self._runtime.execute(
                ToolSpec(id=f"media:{ctx.node_id}", kind="curated", entrypoint=_BACKEND_ID),
                tool_input,
                workspace_id=ctx.workspace_id,
                idempotency_key=None,
                limits=ToolLimits(network="off"),
                binary_store=CtxBinaryStore(ctx),
            )
        if not result.ok:
            raise RuntimeError(f"Media node failed: {result.error}")

        rendered = result.binary.get("media")
        if rendered is None:
            raise RuntimeError("Media node: the render produced no output attachment")
        return {"main": [Item(binary={"media": rendered})]}
