"""Facebook — Upload reel: a workflow's rendered video to a Page as a Reel.

**Three calls, then a wait.** `POST /{page}/video_reels` with
`upload_phase=start` opens a session and names the video; the bytes go to
`rupload.facebook.com/video-upload/{version}/{video_id}`; `upload_phase=finish`
with a `video_state` hands it over. Meta then processes it for anything from
seconds to minutes, so the step suspends and polls `GET /{video_id}?fields=status`
rather than holding a worker.

**`DRAFT` by default.** A draft is visible only in Meta Business Suite, where
the user publishes it — the bring-your-own-token scope's "finish on the
platform". `PUBLISHED` and `SCHEDULED` are there for flows that want them.

**The finish call never repeats.** With `PUBLISHED` it *is* the post. Once any
video in the step has been finished, every later failure is raised
non-retryable, so a step retry cannot post the earlier ones twice.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, ClassVar, Final, override

from tamtree_plugin_sdk import (
    ExecutionContext,
    Item,
    NodeConfigurationError,
    NodeManifest,
    PollOutcome,
    PollWait,
    ProgrammaticNode,
    StepExecutionError,
)

from tamtree_social_publish._common import (
    OUTPUT_SCHEMA,
    UploadStatus,
    output_item,
    read_video,
    text,
)
from tamtree_social_publish._meta import (
    CREDENTIAL_TYPE,
    RUPLOAD,
    graph_get,
    graph_post,
    resolve_access,
    upload_bytes,
)
from tamtree_social_publish.credentials import GRAPH_VERSION

__all__ = ["FacebookUploadReelNode"]

_STATES: Final[dict[str, UploadStatus]] = {
    "DRAFT": "draft",
    "PUBLISHED": "published",
    "SCHEDULED": "scheduled",
}

#: Processing usually takes under a minute; half an hour is a stuck video.
_POLL = PollWait(first_after_s=10.0, max_wait_s=1800.0)

_FAILED_STATUSES: Final = frozenset({"error", "upload_failed", "expired"})


def _scheduled_time(value: object, video_state: str) -> str | None:
    """`scheduled_publish_time` as Unix seconds, required for — and only for — SCHEDULED."""
    raw = text(value)
    if video_state != "SCHEDULED":
        if raw:
            raise NodeConfigurationError(
                "'scheduled_publish_time' only applies when Video state is Scheduled."
            )
        return None
    if not raw:
        raise NodeConfigurationError("Video state Scheduled needs 'scheduled_publish_time'.")
    if raw.isdigit():
        return raw
    try:
        when = datetime.fromisoformat(raw)
    except ValueError:
        raise NodeConfigurationError(
            f"'scheduled_publish_time' {raw!r} is not an ISO 8601 time or Unix seconds."
        ) from None
    if when.tzinfo is None:
        raise NodeConfigurationError(
            f"'scheduled_publish_time' {raw!r} has no time zone; add one, e.g. 'Z'."
        )
    return str(int(when.timestamp()))


def _finish_hint(state: UploadStatus) -> str:
    if state == "draft":
        return "Saved as a draft. Publish it in Meta Business Suite → Content → Drafts."
    if state == "scheduled":
        return "Scheduled. Manage it in Meta Business Suite → Content → Scheduled."
    return "Published on the Page."


class FacebookUploadReelNode(ProgrammaticNode):
    """Upload each input item's video to the Page as a Reel, then wait for processing."""

    name: ClassVar[str] = "facebook.upload_reel"
    manifest: ClassVar[NodeManifest] = NodeManifest.model_validate(
        {
            "name": "facebook.upload_reel",
            # Step Workbench: publishes; in a test it is mocked or allowed live.
            "side_effecting": True,
            "display_name": "Facebook — Upload reel",
            "description": (
                "Upload a vertical video to your Facebook Page as a Reel — a draft by "
                "default, which you publish in Meta Business Suite. Waits while Meta "
                "processes it. Reels must be 3–90 seconds."
            ),
            "category": "Connectors",
            "icon": "icons/facebook.svg",
            "kind": "action",
            "inputs": [{"name": "main"}],
            "outputs": [{"name": "main", "output_schema": OUTPUT_SCHEMA}],
            "credentials": [{"type": CREDENTIAL_TYPE, "required": True}],
            "params": [
                {
                    "name": "description",
                    "label": "Description",
                    "type": "string",
                    "default": "",
                    "description": "The Reel's caption. Hashtags welcome.",
                },
                {
                    "name": "title",
                    "label": "Title",
                    "type": "string",
                    "default": "",
                },
                {
                    "name": "video_state",
                    "label": "Video state",
                    "type": "options",
                    "default": "DRAFT",
                    "options": [
                        {"value": "DRAFT", "label": "Draft (publish in Business Suite)"},
                        {"value": "PUBLISHED", "label": "Published"},
                        {"value": "SCHEDULED", "label": "Scheduled"},
                    ],
                },
                {
                    "name": "scheduled_publish_time",
                    "label": "Publish at",
                    "type": "string",
                    "default": "",
                    "description": (
                        "For Scheduled only. ISO 8601 with a time zone "
                        "(2026-10-10T09:00:00Z) or Unix seconds."
                    ),
                },
                {
                    "name": "binary_property",
                    "label": "Video attachment",
                    "type": "string",
                    "default": "",
                    "description": (
                        "Which attachment to upload. Leave empty to use the item's only video."
                    ),
                },
            ],
        }
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        http = ctx.http()
        access = await resolve_access(ctx, http, need_instagram=False)
        sent: list[dict[str, Any]] = []

        for item in ctx.input_items() or [Item()]:
            video_state = text(ctx.param("video_state", item=item)).upper() or "DRAFT"
            if video_state not in _STATES:
                raise NodeConfigurationError(
                    f"'video_state' must be DRAFT, PUBLISHED or SCHEDULED, not {video_state!r}."
                )
            scheduled = _scheduled_time(ctx.param("scheduled_publish_time", item=item), video_state)
            description = text(ctx.param("description", item=item))
            title = text(ctx.param("title", item=item))
            _, data = await read_video(ctx, item, text(ctx.param("binary_property", item=item)))

            try:
                started = await graph_post(
                    http,
                    f"{access.page_id}/video_reels",
                    access.token,
                    stage="starting the reel upload",
                    data={"upload_phase": "start"},
                )
                video_id = str(started.get("video_id") or "")
                if not video_id:
                    raise StepExecutionError("Meta opened no reel upload (no video_id).")
                await upload_bytes(
                    http, f"{RUPLOAD}/video-upload/{GRAPH_VERSION}/{video_id}", access.token, data
                )
            except StepExecutionError as error:
                if not sent:
                    raise
                raise NodeConfigurationError(
                    f"{error} {len(sent)} earlier video(s) in this step were already sent to "
                    "Meta; check the Page before running again."
                ) from error

            finish = {"upload_phase": "finish", "video_id": video_id, "video_state": video_state}
            if description:
                finish["description"] = description
            if title:
                finish["title"] = title
            if scheduled:
                finish["scheduled_publish_time"] = scheduled
            await graph_post(
                http,
                f"{access.page_id}/video_reels",
                access.token,
                stage="finishing the reel",
                data=finish,
                retryable=False,
            )
            sent.append(
                {
                    "video_id": video_id,
                    "state": _STATES[video_state],
                    "title": title,
                    "caption": description,
                    "size_bytes": len(data),
                }
            )

        ctx.suspend(_POLL, state={"page_id": access.page_id, "videos": sent})

    async def poll(self, ctx: ExecutionContext) -> PollOutcome:
        """One look at every video still processing; done when all are."""
        http = ctx.http()
        access = await resolve_access(ctx, http, need_instagram=False)
        videos: list[dict[str, Any]] = list(ctx.state().get("videos") or [])

        for video in videos:
            reply = await graph_get(
                http,
                str(video["video_id"]),
                access.token,
                stage="checking the reel's processing",
                fields="status",
            )
            status = reply.get("status") or {}
            video_status = str(status.get("video_status") or "")
            processing = status.get("processing_phase") or {}
            if video_status in _FAILED_STATUSES or processing.get("status") == "error":
                reason = (processing.get("error") or {}).get("message") or video_status
                # Already finished on Meta's side, so never retryable.
                raise NodeConfigurationError(
                    f"Meta could not process reel {video['video_id']}: {reason}. Check the "
                    "video is 3–90 s, vertical, at least 540×960."
                )
            if not (video_status == "ready" or processing.get("status") == "completed"):
                return PollOutcome(done=False)

        items = [
            output_item(
                platform="facebook",
                remote_id=str(video["video_id"]),
                status=video["state"],
                url=f"https://www.facebook.com/reel/{video['video_id']}",
                finish_url=f"https://business.facebook.com/latest/home?asset_id={access.page_id}",
                finish_hint=_finish_hint(video["state"]),
                title=video["title"],
                caption=video["caption"],
                size_bytes=video["size_bytes"],
            )
            for video in videos
        ]
        return PollOutcome(done=True, output={"main": items})
