"""TikTok — Upload to inbox: a workflow's rendered video to the creator's TikTok inbox.

**Inbox, not Direct Post.** `POST /v2/post/publish/inbox/video/init/` (scope
`video.upload`) needs no audit: the video arrives as a notification in the
creator's TikTok app, where they edit and post it themselves. Direct Post would
need TikTok's audit and is out of scope.

**Chunked upload.** Init declares the size and a chunk plan; the bytes then go
as `PUT`s to the returned `upload_url` with `Content-Range`. TikTok's rules:
chunks of 5–64 MB, the last up to 128 MB, at most 1,000, and a file under 5 MB
as one chunk. A file of up to 64 MB goes as one chunk here; anything larger as
10 MB chunks with the remainder folded into the last (`chunk_plan`).

**Then a wait.** TikTok processes the file before it reaches the inbox, so the
step suspends and polls `POST /v2/post/publish/status/fetch/` until
`SEND_TO_USER_INBOX`.

**Retries.** A failed chunk is re-sent (same range, same URL). Each init is a
*pending share* — TikTok allows 5 per creator per 24 hours — so once any video
in the step has fully uploaded, a later failure is non-retryable rather than
spending more of that allowance on a step retry.
"""

from __future__ import annotations

import asyncio
from typing import Any, ClassVar, Final, override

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
    UPLOAD_TIMEOUT,
    Bearer,
    TokenRejected,
    output_item,
    read_video,
    text,
)

__all__ = ["TikTokUploadToInboxNode", "chunk_plan"]

CREDENTIAL_TYPE: Final = "tiktok_oauth"
API: Final = "https://open.tiktokapis.com/v2"

_MB = 1024 * 1024
#: At or under this, one chunk (TikTok's per-chunk ceiling).
_SINGLE_CHUNK_MAX: Final = 64 * _MB
#: Above it, chunks of this size, the remainder folded into the last.
_CHUNK: Final = 10 * _MB
#: TikTok's ceiling on a video file.
_FILE_MAX: Final = 4 * 1024 * _MB

_ACCEPTED_MIME: Final = frozenset({"video/mp4", "video/quicktime", "video/webm"})

#: Waits before each re-send of a failed chunk.
_CHUNK_RETRY_DELAYS_S: tuple[float, ...] = (1.0, 3.0, 6.0)

_POLL = PollWait(first_after_s=10.0, max_wait_s=1800.0)

#: Error codes another attempt soon may clear.
_TRANSIENT_CODES: Final = frozenset({"rate_limit_exceeded", "internal_error"})


def chunk_plan(size: int) -> tuple[int, int]:
    """`(chunk_size, total_chunk_count)` for a file of `size` bytes, per TikTok's rules."""
    if size <= 0:
        raise NodeConfigurationError("The video is empty.")
    if size > _FILE_MAX:
        raise NodeConfigurationError("TikTok accepts videos up to 4 GB.")
    if size <= _SINGLE_CHUNK_MAX:
        return size, 1
    return _CHUNK, size // _CHUNK


def _ranges(size: int, chunk_size: int, count: int) -> list[tuple[int, int]]:
    """Inclusive byte ranges for each chunk; the last runs to the end of the file."""
    ranges = [(i * chunk_size, (i + 1) * chunk_size - 1) for i in range(count)]
    first, _ = ranges[-1]
    ranges[-1] = (first, size - 1)
    return ranges


def _error_code(response: httpx.Response) -> tuple[str, str]:
    """`(code, message)` from TikTok's `{"error": {"code", "message"}}` envelope."""
    try:
        body: Any = response.json()
    except ValueError:
        return "", response.text[:300]
    error = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error, dict):
        return "", ""
    return str(error.get("code") or ""), str(error.get("message") or "")


def _refusal(response: httpx.Response, *, stage: str) -> Exception:
    code, message = _error_code(response)
    if code in ("access_token_invalid", "scope_not_authorized") or response.status_code == 401:
        # A missing scope stays missing however fresh the token; only the
        # token's own refusal is worth a refresh.
        refused = NodeConfigurationError if code == "scope_not_authorized" else TokenRejected
        return refused(
            f"TikTok refused the credential ({code or 'HTTP 401'}). Reconnect the TikTok "
            "credential, granting the video.upload permission."
        )
    if code == "spam_risk_too_many_pending_share":
        return NodeConfigurationError(
            "This TikTok account already has 5 videos waiting in its inbox from the last "
            "24 hours. Post or discard them in the TikTok app, then run again."
        )
    if code == "spam_risk_user_banned_from_posting":
        return NodeConfigurationError("TikTok has restricted this account from posting.")
    if code in _TRANSIENT_CODES or response.status_code >= 500 or response.status_code == 429:
        return StepExecutionError(
            f"TikTok returned {response.status_code} while {stage}: {message}"
        )
    return NodeConfigurationError(
        f"TikTok refused {stage} ({code or response.status_code}): {message}"
    )


async def _api_post(
    http: httpx.AsyncClient, path: str, headers: dict[str, str], body: dict[str, Any], *, stage: str
) -> dict[str, Any]:
    try:
        response = await http.post(
            f"{API}/{path}",
            json=body,
            headers={**headers, "Content-Type": "application/json; charset=UTF-8"},
            follow_redirects=False,
            extensions={"timeout": UPLOAD_TIMEOUT},
        )
    except httpx.TransportError as error:
        raise StepExecutionError(f"Could not reach TikTok while {stage}: {error}") from error
    code, _ = _error_code(response)
    if response.status_code != 200 or code not in ("", "ok"):
        raise _refusal(response, stage=stage)
    reply: Any = response.json()
    data = reply.get("data") if isinstance(reply, dict) else None
    return data if isinstance(data, dict) else {}


async def _put_chunks(http: httpx.AsyncClient, upload_url: str, data: bytes, mime: str) -> None:
    size = len(data)
    chunk_size, count = chunk_plan(size)
    for first, last in _ranges(size, chunk_size, count):
        headers = {
            "Content-Type": mime,
            "Content-Range": f"bytes {first}-{last}/{size}",
        }
        last_error = ""
        for attempt, delay in enumerate((0.0, *_CHUNK_RETRY_DELAYS_S)):
            if attempt:
                await asyncio.sleep(delay)
            try:
                response = await http.put(
                    upload_url,
                    content=data[first : last + 1],
                    headers=headers,
                    follow_redirects=False,
                    extensions={"timeout": UPLOAD_TIMEOUT},
                )
            except httpx.TransportError as error:
                last_error = str(error)
                continue
            if response.status_code in (200, 201, 206):
                break
            if response.status_code >= 500 or response.status_code == 429:
                last_error = f"HTTP {response.status_code}"
                continue
            raise _refusal(response, stage="uploading the video")
        else:
            raise StepExecutionError(
                f"TikTok did not accept bytes {first}-{last} after "
                f"{len(_CHUNK_RETRY_DELAYS_S) + 1} attempts ({last_error})."
            )


class TikTokUploadToInboxNode(ProgrammaticNode):
    """Upload each input item's video to the creator's TikTok inbox, then wait for delivery."""

    name: ClassVar[str] = "tiktok.upload_to_inbox"
    manifest: ClassVar[NodeManifest] = NodeManifest.model_validate(
        {
            "name": "tiktok.upload_to_inbox",
            # Step Workbench: publishes; in a test it is mocked or allowed live.
            "side_effecting": True,
            "display_name": "TikTok — Upload to inbox",
            "description": (
                "Send a video to your TikTok inbox. Open the notification in the TikTok "
                "app to add a caption and post it. At most 5 videos can wait in the inbox "
                "per day."
            ),
            "category": "Connectors",
            "icon": "icons/tiktok.svg",
            "kind": "action",
            "inputs": [{"name": "main"}],
            "outputs": [{"name": "main", "output_schema": OUTPUT_SCHEMA}],
            "credentials": [{"type": CREDENTIAL_TYPE, "required": True}],
            "params": [
                {
                    "name": "binary_property",
                    "label": "Video attachment",
                    "type": "string",
                    "default": "",
                    "description": (
                        "Which attachment to upload. Leave empty to use the item's only video. "
                        "The caption is written in the TikTok app."
                    ),
                },
            ],
        }
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        bearer = await Bearer(ctx, CREDENTIAL_TYPE, platform="TikTok").load()
        http = ctx.http()
        sent: list[dict[str, Any]] = []

        for item in ctx.input_items() or [Item()]:
            ref, data = await read_video(ctx, item, text(ctx.param("binary_property", item=item)))
            mime = (ref.mime_type or "").lower()
            if mime not in _ACCEPTED_MIME:
                raise NodeConfigurationError(
                    f"TikTok accepts MP4, MOV or WebM video, not {ref.mime_type}."
                )
            chunk_size, count = chunk_plan(len(data))
            try:
                source_info = {
                    "source": "FILE_UPLOAD",
                    "video_size": len(data),
                    "chunk_size": chunk_size,
                    "total_chunk_count": count,
                }
                started = await bearer.call(
                    lambda headers: _api_post(
                        http,
                        "post/publish/inbox/video/init/",
                        headers,
                        {"source_info": source_info},
                        stage="starting the upload",
                    )
                )
                publish_id = str(started.get("publish_id") or "")
                upload_url = str(started.get("upload_url") or "")
                if not (publish_id and upload_url):
                    raise StepExecutionError("TikTok returned no publish_id or upload_url.")
                await _put_chunks(http, upload_url, data, mime)
            except StepExecutionError as error:
                if not sent:
                    raise
                raise NodeConfigurationError(
                    f"{error} {len(sent)} earlier video(s) in this step already reached "
                    "TikTok; check the inbox before running again."
                ) from error
            sent.append({"publish_id": publish_id, "size_bytes": len(data)})

        ctx.suspend(_POLL, state={"uploads": sent})

    async def poll(self, ctx: ExecutionContext) -> PollOutcome:
        """One status check per upload; done when every one has reached the inbox."""
        bearer = await Bearer(ctx, CREDENTIAL_TYPE, platform="TikTok").load()
        http = ctx.http()
        uploads: list[dict[str, Any]] = list(ctx.state().get("uploads") or [])

        for upload in uploads:
            publish_id = upload["publish_id"]
            status = await bearer.call(
                lambda headers: _api_post(
                    http,
                    "post/publish/status/fetch/",
                    headers,
                    {"publish_id": publish_id},
                    stage="checking the upload",
                )
            )
            state = str(status.get("status") or "")
            if state == "FAILED":
                reason = status.get("fail_reason") or "no reason given"
                raise NodeConfigurationError(
                    f"TikTok could not process the video ({reason}). Check it is "
                    "MP4/MOV/WebM, 23–60 fps, at most 10 minutes."
                )
            if state not in ("SEND_TO_USER_INBOX", "PUBLISH_COMPLETE"):
                return PollOutcome(done=False)

        items = [
            output_item(
                platform="tiktok",
                remote_id=str(upload["publish_id"]),
                status="inbox",
                url="",
                finish_url="https://www.tiktok.com/",
                finish_hint=(
                    "In your TikTok inbox. Open the notification in the TikTok app, add a "
                    "caption, and post it."
                ),
                size_bytes=upload["size_bytes"],
            )
            for upload in uploads
        ]
        return PollOutcome(done=True, output={"main": items})
