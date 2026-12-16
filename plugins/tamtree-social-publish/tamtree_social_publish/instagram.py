"""Instagram — Upload reel / Publish reel: two nodes, so a person can sit between them.

The Instagram API has **no draft**: `media_publish` puts a Reel live. So the
work is split where a human gate belongs —

* `instagram.upload_reel` creates a Reels container (`upload_type=resumable`),
  sends the bytes to `rupload.facebook.com/ig-api-upload/{version}/{container}`,
  and waits (suspended, polling `status_code`) until Instagram has processed
  it. Nothing is visible yet, so every failure here is safe to retry.
* `instagram.publish_reel` publishes a processed container. That call is the
  post, so it **never repeats**: any failure after sending it — a lost reply
  included — is final, with a message saying to check the account first.

Put an approval step between the two to review the caption before it goes out.
A container expires about 24 hours after it is created.

**Why resumable rather than `video_url`.** The `video_url` form needs the video
on a public server; Tamtree may run privately. The resumable form takes the
bytes directly and is only offered by the Facebook Login variant of the API —
which is why these nodes use the Meta (Page) credential.
"""

from __future__ import annotations

from typing import Any, ClassVar, override

import httpx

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
    flag,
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

__all__ = ["InstagramPublishReelNode", "InstagramUploadReelNode"]

_CAPTION_MAX = 2200
_HASHTAGS_MAX = 30

_POLL = PollWait(first_after_s=10.0, max_wait_s=1800.0)


def _caption(value: object) -> str:
    caption = text(value)
    if len(caption) > _CAPTION_MAX:
        raise NodeConfigurationError(
            f"'caption' is {len(caption)} characters; Instagram allows {_CAPTION_MAX}."
        )
    if caption.count("#") > _HASHTAGS_MAX:
        raise NodeConfigurationError(f"'caption' has more than {_HASHTAGS_MAX} hashtags.")
    return caption


class InstagramUploadReelNode(ProgrammaticNode):
    """Upload each input item's video as a Reels container and wait until it is ready."""

    name: ClassVar[str] = "instagram.upload_reel"
    manifest: ClassVar[NodeManifest] = NodeManifest.model_validate(
        {
            "name": "instagram.upload_reel",
            # Step Workbench: publishes; in a test it is mocked or allowed live.
            "side_effecting": True,
            "display_name": "Instagram — Upload reel",
            "description": (
                "Upload a vertical video to Instagram as a Reel, ready to publish — "
                "nothing goes live yet. Follow it with 'Instagram — Publish reel', "
                "ideally after an approval step, within about 24 hours."
            ),
            "category": "Connectors",
            "icon": "icons/instagram.svg",
            "kind": "action",
            "inputs": [{"name": "main"}],
            "outputs": [{"name": "main", "output_schema": OUTPUT_SCHEMA}],
            "credentials": [{"type": CREDENTIAL_TYPE, "required": True}],
            "params": [
                {
                    "name": "caption",
                    "label": "Caption",
                    "type": "string",
                    "default": "",
                    "description": "Up to 2,200 characters and 30 hashtags.",
                },
                {
                    "name": "share_to_feed",
                    "label": "Also show in the main feed",
                    "type": "boolean",
                    "default": True,
                },
                {
                    "name": "thumb_offset",
                    "label": "Cover frame (ms)",
                    "type": "number",
                    "description": "Optional. Milliseconds into the video to use as the cover.",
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
        access = await resolve_access(ctx, http, need_instagram=True)
        uploaded: list[dict[str, Any]] = []

        for item in ctx.input_items() or [Item()]:
            caption = _caption(ctx.param("caption", item=item))
            container: dict[str, str] = {
                "media_type": "REELS",
                "upload_type": "resumable",
                "share_to_feed": "true"
                if flag(ctx.param("share_to_feed", item=item), default=True)
                else "false",
            }
            if caption:
                container["caption"] = caption
            offset = text(ctx.param("thumb_offset", item=item))
            if offset:
                container["thumb_offset"] = offset
            _, data = await read_video(ctx, item, text(ctx.param("binary_property", item=item)))

            created = await graph_post(
                http,
                f"{access.ig_user_id}/media",
                access.token,
                stage="creating the Instagram container",
                data=container,
            )
            container_id = str(created.get("id") or "")
            if not container_id:
                raise StepExecutionError("Instagram created no container (no id).")
            await upload_bytes(
                http,
                f"{RUPLOAD}/ig-api-upload/{GRAPH_VERSION}/{container_id}",
                access.token,
                data,
            )
            uploaded.append(
                {"container_id": container_id, "caption": caption, "size_bytes": len(data)}
            )

        ctx.suspend(_POLL, state={"containers": uploaded})

    async def poll(self, ctx: ExecutionContext) -> PollOutcome:
        """One look at every container; done when all have finished processing."""
        http = ctx.http()
        access = await resolve_access(ctx, http, need_instagram=True)
        containers: list[dict[str, Any]] = list(ctx.state().get("containers") or [])

        for entry in containers:
            reply = await graph_get(
                http,
                str(entry["container_id"]),
                access.token,
                stage="checking the Instagram container",
                fields="status_code,status",
            )
            code = str(reply.get("status_code") or "")
            if code in ("ERROR", "EXPIRED"):
                raise NodeConfigurationError(
                    f"Instagram could not process container {entry['container_id']} "
                    f"({code}): {reply.get('status') or 'no reason given'}."
                )
            if code not in ("FINISHED", "PUBLISHED"):
                return PollOutcome(done=False)

        items = [
            output_item(
                platform="instagram",
                remote_id=str(entry["container_id"]),
                status="ready",
                url="",
                finish_url="",
                finish_hint=(
                    "Processed and ready. Publish it with 'Instagram — Publish reel' "
                    "within about 24 hours."
                ),
                caption=entry["caption"],
                size_bytes=entry["size_bytes"],
            )
            for entry in containers
        ]
        return PollOutcome(done=True, output={"main": items})


class InstagramPublishReelNode(ProgrammaticNode):
    """Publish processed Reels containers. The publish call is never repeated."""

    name: ClassVar[str] = "instagram.publish_reel"
    manifest: ClassVar[NodeManifest] = NodeManifest.model_validate(
        {
            "name": "instagram.publish_reel",
            # Step Workbench: publishes; in a test it is mocked or allowed live.
            "side_effecting": True,
            "display_name": "Instagram — Publish reel",
            "description": (
                "Publish a Reel prepared by 'Instagram — Upload reel'. This makes it "
                "live, and it is never retried automatically."
            ),
            "category": "Connectors",
            "icon": "icons/instagram.svg",
            "kind": "action",
            "inputs": [{"name": "main"}],
            "outputs": [{"name": "main", "output_schema": OUTPUT_SCHEMA}],
            "credentials": [{"type": CREDENTIAL_TYPE, "required": True}],
            "params": [
                {
                    "name": "container_id",
                    "label": "Container",
                    "type": "string",
                    "required": True,
                    "default": "{{ $json['remote_id'] }}",
                    "description": "The container 'Instagram — Upload reel' returned.",
                },
            ],
        }
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        http = ctx.http()
        access = await resolve_access(ctx, http, need_instagram=True)
        items = ctx.input_items() or [Item()]
        container_ids = [text(ctx.param("container_id", item=item)) for item in items]
        if not all(container_ids):
            raise NodeConfigurationError("'container_id' must resolve to a container id.")

        # Checked for the whole step up front, so a step that would run out of
        # quota part-way publishes nothing rather than some.
        await _check_quota(http, access.ig_user_id, access.token, needed=len(container_ids))

        outputs: list[Item] = []
        for container_id in container_ids:
            published = await graph_post(
                http,
                f"{access.ig_user_id}/media_publish",
                access.token,
                stage="publishing the reel",
                data={"creation_id": container_id},
                retryable=False,
            )
            media_id = str(published.get("id") or "")
            permalink = await _permalink(http, media_id, access.token) if media_id else ""
            outputs.append(
                output_item(
                    platform="instagram",
                    remote_id=media_id,
                    status="published",
                    url=permalink,
                    finish_url=permalink,
                    finish_hint="Live on Instagram.",
                    container_id=container_id,
                )
            )
        return {"main": outputs}


async def _check_quota(
    http: httpx.AsyncClient, ig_user_id: str, token: str, *, needed: int
) -> None:
    """Refuse before publishing anything if the 24-hour posting quota cannot cover the step.

    Best effort: a quota lookup that fails is not a reason to stop a post, so
    only a definite "not enough left" refuses.
    """
    try:
        reply = await graph_get(
            http,
            f"{ig_user_id}/content_publishing_limit",
            token,
            stage="checking the posting limit",
            fields="quota_usage,config",
        )
    except (StepExecutionError, NodeConfigurationError):
        return
    rows = reply.get("data") or [{}]
    usage = int(rows[0].get("quota_usage") or 0)
    total = int((rows[0].get("config") or {}).get("quota_total") or 0)
    if total and usage + needed > total:
        raise NodeConfigurationError(
            f"Instagram's 24-hour posting limit is nearly used ({usage} of {total}); this "
            f"step needs {needed}. Try again later."
        )


async def _permalink(http: httpx.AsyncClient, media_id: str, token: str) -> str:
    """The post's public link — nice to have, so a failed lookup yields `""`."""
    try:
        reply = await graph_get(
            http, media_id, token, stage="reading the post link", fields="permalink"
        )
    except (StepExecutionError, NodeConfigurationError):
        return ""
    return str(reply.get("permalink") or "")
