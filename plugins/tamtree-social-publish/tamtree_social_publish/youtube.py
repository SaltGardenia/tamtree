"""YouTube — Upload video: a workflow's rendered video straight to a channel.

**The protocol** is YouTube's resumable upload, the only one Google recommends
for anything but tiny files. Two requests on the happy path:

1. `POST …/upload/youtube/v3/videos?uploadType=resumable` with the metadata as
   JSON. The `Location` header of the reply is a session URI.
2. `PUT` the whole file to that URI. `200`/`201` returns the video resource.

When the `PUT` fails part-way — a 5xx, a dropped connection — the session is
not lost: `PUT` an empty body with `Content-Range: bytes */{size}` and Google
answers `308 Resume Incomplete` with a `Range` header naming what it already
has, so only the rest is sent again. A video resource exists only once the
last byte has arrived, so an upload that never completes publishes nothing.

**Every request is `follow_redirects=False`.** `SafeHttpClient` treats `308` as
a redirect, and Google's `308 Resume Incomplete` carries no `Location` — left
to the default, the resume protocol would fail as an egress-policy error.

**Retries.** Resumption happens *inside* the step, bounded by
`_RESUME_DELAYS_S`. Once bytes have been sent, a failure the node cannot
resolve is raised as non-retryable (`NodeConfigurationError`): if the author has
turned on the step's own retry, a second attempt would start a *new* session,
and the one ambiguous case — the last byte arrived but the reply was lost —
would then become two videos. Before any bytes are sent (the session request),
a transient failure stays retryable, because nothing can exist yet.

**Private by default.** Uploads from an unverified Google Cloud project are
forced private whatever is asked, so the node defaults to `private` and its
output says to finish in YouTube Studio. A video ≤ 3 min that is vertical or
square becomes a Short on its own; the API has no flag for it.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any, ClassVar, Final, override

import httpx
from tamtree_plugin_sdk import (
    ExecutionContext,
    Item,
    NodeConfigurationError,
    NodeManifest,
    ProgrammaticNode,
    StepExecutionError,
)

from tamtree_social_publish._common import (
    OUTPUT_SCHEMA,
    UPLOAD_TIMEOUT,
    Bearer,
    TokenRejected,
    UploadStatus,
    flag,
    output_item,
    read_video,
    text,
)

__all__ = ["YouTubeUploadVideoNode"]

CREDENTIAL_TYPE: Final = "youtube_oauth"

UPLOAD_URL: Final = "https://www.googleapis.com/upload/youtube/v3/videos"

#: Waits before each resume attempt. Five attempts over ~30 s rides out a
#: transient Google or network fault without holding the step for minutes.
_RESUME_DELAYS_S: tuple[float, ...] = (1.0, 2.0, 4.0, 8.0, 16.0)

_TITLE_MAX = 100
_DESCRIPTION_MAX_BYTES = 5000
_TAGS_MAX = 500

#: Refusals that another attempt today will not change: the project's upload
#: bucket (100 `videos.insert` a day) or the channel's own upload cap.
_QUOTA_REASONS: Final = frozenset({"quotaExceeded", "uploadLimitExceeded", "dailyLimitExceeded"})

#: YouTube's `privacyStatus` onto the output's status vocabulary.
_VISIBILITY: Final[dict[str, UploadStatus]] = {
    "private": "private",
    "unlisted": "unlisted",
    "public": "public",
}

#: YouTube's standard (US) video categories — the ids are stable and the list
#: changes rarely enough that a static dropdown beats a live lookup.
_CATEGORIES: Final = [
    ("1", "Film & Animation"),
    ("2", "Autos & Vehicles"),
    ("10", "Music"),
    ("15", "Pets & Animals"),
    ("17", "Sports"),
    ("19", "Travel & Events"),
    ("20", "Gaming"),
    ("22", "People & Blogs"),
    ("23", "Comedy"),
    ("24", "Entertainment"),
    ("25", "News & Politics"),
    ("26", "Howto & Style"),
    ("27", "Education"),
    ("28", "Science & Technology"),
    ("29", "Nonprofits & Activism"),
]


def _title(value: object) -> str:
    title = text(value)
    if not title:
        raise NodeConfigurationError("'title' must resolve to a non-empty string.")
    if len(title) > _TITLE_MAX:
        raise NodeConfigurationError(
            f"'title' is {len(title)} characters; YouTube allows at most {_TITLE_MAX}."
        )
    if "<" in title or ">" in title:
        raise NodeConfigurationError("'title' may not contain '<' or '>' (YouTube refuses them).")
    return title


def _description(value: object) -> str:
    description = text(value)
    if len(description.encode()) > _DESCRIPTION_MAX_BYTES:
        raise NodeConfigurationError(
            f"'description' is over YouTube's {_DESCRIPTION_MAX_BYTES}-byte limit."
        )
    if "<" in description or ">" in description:
        raise NodeConfigurationError(
            "'description' may not contain '<' or '>' (YouTube refuses them)."
        )
    return description


def _tags(value: object) -> list[str]:
    """Comma-separated text or a list, each tag stripped of a leading `#`.

    YouTube's 500-character budget counts the commas between tags and the
    quotes it adds around a tag containing a space, so that is what is summed.
    """
    raw = value if isinstance(value, list) else text(value).split(",")
    tags = [text(tag).lstrip("#").strip() for tag in raw]
    tags = [tag for tag in tags if tag]
    used = sum(len(tag) + (2 if " " in tag else 0) for tag in tags) + max(len(tags) - 1, 0)
    if used > _TAGS_MAX:
        raise NodeConfigurationError(
            f"'tags' use {used} of YouTube's {_TAGS_MAX}-character budget; drop some."
        )
    return tags


def _publish_at(value: object, privacy: str) -> str | None:
    """A schedule time as YouTube wants it (UTC, `Z`), or None when unset.

    A time without a zone is refused rather than read as UTC: "09:00" meant
    in the author's own zone and published hours early is the failure a
    guess here would produce.
    """
    raw = text(value)
    if not raw:
        return None
    if privacy != "private":
        raise NodeConfigurationError(
            "'publish_at' only works with privacy 'private' — YouTube makes the "
            "video public at that time."
        )
    try:
        when = datetime.fromisoformat(raw)
    except ValueError:
        raise NodeConfigurationError(
            f"'publish_at' {raw!r} is not an ISO 8601 time, e.g. 2026-10-10T09:00:00+05:30."
        ) from None
    if when.tzinfo is None:
        raise NodeConfigurationError(
            f"'publish_at' {raw!r} has no time zone; add one, e.g. 'Z' or '+05:30'."
        )
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _google_error(response: httpx.Response) -> tuple[str, str]:
    """`(reason, message)` from a Google API error body, tolerant of any shape.

    Data API errors nest as `{"error": {"errors": [{"reason": …}], "message": …}}`;
    an OAuth refusal is flat (`{"error": "invalid_grant", …}`); a proxy in the
    way may send HTML. Each yields something readable.
    """
    try:
        body: Any = response.json()
    except ValueError:
        return "", response.text[:300]
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        details = error.get("errors") or []
        reasons = [str(d.get("reason", "")) for d in details if isinstance(d, dict)]
        reason = next((r for r in reasons if r), str(error.get("status", "")))
        return reason, str(error.get("message", ""))
    if isinstance(error, str):
        return error, str(body.get("error_description", ""))
    return "", response.text[:300]


def _refusal(response: httpx.Response, *, stage: str) -> Exception:
    """The exception for a non-success reply: whose problem it is decides retryability."""
    reason, message = _google_error(response)
    status = response.status_code
    detail = f" ({reason})" if reason else ""
    if status == 401:
        return TokenRejected(
            "YouTube rejected the credential's token. Reconnect the YouTube credential "
            "— and if it keeps expiring after about a week, publish the Google app to "
            "'In production' (see the setup guide)."
        )
    if reason in _QUOTA_REASONS:
        return NodeConfigurationError(
            f"YouTube's daily upload limit is used up{detail}. It resets at midnight Pacific time."
        )
    if reason == "youtubeSignupRequired":
        return NodeConfigurationError(
            "The connected Google account has no YouTube channel. Create one, or "
            "reconnect with the account that owns the channel."
        )
    if 400 <= status < 500 and status not in (408, 429):
        return NodeConfigurationError(f"YouTube refused the upload{detail}: {message}")
    return StepExecutionError(f"YouTube returned {status} while {stage}{detail}: {message}")


async def _start_session(
    http: httpx.AsyncClient,
    headers: dict[str, str],
    metadata: dict[str, Any],
    *,
    size: int,
    mime: str,
    notify_subscribers: bool,
) -> str:
    """Open a resumable session and return its URI. Nothing exists on YouTube yet."""
    try:
        response = await http.post(
            UPLOAD_URL,
            params={
                "uploadType": "resumable",
                "part": "snippet,status",
                "notifySubscribers": "true" if notify_subscribers else "false",
            },
            json=metadata,
            headers={
                **headers,
                "X-Upload-Content-Length": str(size),
                "X-Upload-Content-Type": mime,
            },
            follow_redirects=False,
            extensions={"timeout": UPLOAD_TIMEOUT},
        )
    except httpx.TransportError as error:
        raise StepExecutionError(f"Could not reach YouTube to start the upload: {error}") from error
    if response.status_code != 200:
        raise _refusal(response, stage="starting the upload")
    session_url = str(response.headers.get("location", ""))
    if not session_url:
        raise StepExecutionError("YouTube opened no upload session (no Location header).")
    return session_url


async def _query_progress(
    http: httpx.AsyncClient, session_url: str, size: int
) -> int | dict[str, Any]:
    """How many bytes Google holds — or the finished video, if it already has them all."""
    response = await http.put(
        session_url,
        content=b"",
        headers={"Content-Range": f"bytes */{size}"},
        follow_redirects=False,
        extensions={"timeout": UPLOAD_TIMEOUT},
    )
    if response.status_code in (200, 201):
        finished: dict[str, Any] = response.json()
        return finished
    if response.status_code == 308:
        # `Range: bytes=0-1048575` — the last byte held. Absent means none yet.
        held = response.headers.get("range", "")
        return int(held.rsplit("-", 1)[1]) + 1 if "-" in held else 0
    if response.status_code in (404, 410):
        raise StepExecutionError(
            "YouTube's upload session expired before the video finished uploading. "
            "Nothing was published; run the step again."
        )
    raise _refusal(response, stage="checking upload progress")


async def _send_bytes(
    http: httpx.AsyncClient, session_url: str, data: bytes, mime: str
) -> dict[str, Any]:
    """Send the file, resuming from Google's own offset after any failure."""
    size = len(data)
    offset = 0
    last_error = ""
    for attempt, delay in enumerate((0.0, *_RESUME_DELAYS_S)):
        if attempt:
            await asyncio.sleep(delay)
            try:
                progress = await _query_progress(http, session_url, size)
            except httpx.TransportError as error:
                last_error = str(error)
                continue
            if isinstance(progress, dict):
                return progress
            offset = progress
        headers = {"Content-Type": mime}
        if offset:
            headers["Content-Range"] = f"bytes {offset}-{size - 1}/{size}"
        try:
            response = await http.put(
                session_url,
                content=data[offset:],
                headers=headers,
                follow_redirects=False,
                extensions={"timeout": UPLOAD_TIMEOUT},
            )
        except httpx.TransportError as error:
            last_error = str(error)
            continue
        if response.status_code in (200, 201):
            video: dict[str, Any] = response.json()
            return video
        if response.status_code == 308 or response.status_code >= 500:
            last_error = f"HTTP {response.status_code}"
            continue
        raise _refusal(response, stage="uploading")
    # Non-retryable on purpose — see the module docstring. The last byte may
    # have arrived with its reply lost, and a step retry would upload again.
    raise NodeConfigurationError(
        f"The upload to YouTube did not complete after {len(_RESUME_DELAYS_S) + 1} "
        f"attempts (last error: {last_error}). Check YouTube Studio → Content before "
        "running again, so the video is not uploaded twice."
    )


def _finish_hint(status: str, publish_at: str | None) -> str:
    if publish_at:
        return f"Scheduled: YouTube makes it public at {publish_at}. Manage it in YouTube Studio."
    if status == "private":
        return (
            "Uploaded as private. Open YouTube Studio and set visibility to Public; "
            "a video up to 3 minutes long and vertical or square becomes a Short."
        )
    return (
        f"Uploaded as {status}. If your Google Cloud project is unverified, YouTube "
        "locks it to private; change visibility in YouTube Studio."
    )


class YouTubeUploadVideoNode(ProgrammaticNode):
    """Upload each input item's video to the connected channel, one video per item."""

    name: ClassVar[str] = "youtube.upload_video"
    manifest: ClassVar[NodeManifest] = NodeManifest.model_validate(
        {
            "name": "youtube.upload_video",
            # Step Workbench: publishes; in a test it is mocked or allowed live.
            "side_effecting": True,
            "display_name": "YouTube — Upload video",
            "description": (
                "Upload a video to your YouTube channel (as a Short when it is up to "
                "3 minutes and vertical). Lands private unless your Google project is "
                "verified; finish in YouTube Studio. For large files raise the step "
                "timeout in Settings."
            ),
            "category": "Connectors",
            "icon": "icons/youtube.svg",
            "kind": "action",
            "inputs": [{"name": "main"}],
            "outputs": [{"name": "main", "output_schema": OUTPUT_SCHEMA}],
            "credentials": [{"type": CREDENTIAL_TYPE, "required": True}],
            "params": [
                {
                    "name": "title",
                    "label": "Title",
                    "type": "string",
                    "required": True,
                    "description": "Up to 100 characters. '#Shorts' is optional.",
                },
                {
                    "name": "description",
                    "label": "Description",
                    "type": "string",
                    "default": "",
                },
                {
                    "name": "tags",
                    "label": "Tags",
                    "type": "string",
                    "default": "",
                    "description": "Comma-separated, e.g. cooking, quick recipes.",
                },
                {
                    "name": "category_id",
                    "label": "Category",
                    "type": "options",
                    "default": "22",
                    "options": [{"value": v, "label": label} for v, label in _CATEGORIES],
                },
                {
                    "name": "privacy_status",
                    "label": "Visibility",
                    "type": "options",
                    "default": "private",
                    "options": [
                        {"value": "private", "label": "Private"},
                        {"value": "unlisted", "label": "Unlisted"},
                        {"value": "public", "label": "Public"},
                    ],
                    "description": (
                        "An unverified Google project's uploads are private whatever "
                        "is chosen here."
                    ),
                },
                {
                    "name": "publish_at",
                    "label": "Publish at",
                    "type": "string",
                    "default": "",
                    "description": (
                        "Optional. ISO 8601 with a time zone, e.g. 2026-10-10T09:00:00Z. "
                        "Needs Visibility 'Private'; YouTube makes it public then."
                    ),
                },
                {
                    "name": "made_for_kids",
                    "label": "Made for kids",
                    "type": "boolean",
                    "default": False,
                    "required": True,
                    "description": (
                        "Required by YouTube (COPPA): is this video made for children?"
                    ),
                },
                {
                    "name": "contains_synthetic_media",
                    "label": "Contains realistic AI-generated content",
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "Discloses altered or synthetic content that looks real, as "
                        "YouTube's policy asks."
                    ),
                },
                {
                    "name": "notify_subscribers",
                    "label": "Notify subscribers",
                    "type": "boolean",
                    "default": False,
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
        bearer = await Bearer(ctx, CREDENTIAL_TYPE, platform="YouTube").load()
        http = ctx.http()
        outputs: list[Item] = []

        for item in ctx.input_items() or [Item()]:
            title = _title(ctx.param("title", item=item))
            description = _description(ctx.param("description", item=item))
            tags = _tags(ctx.param("tags", item=item))
            category_id = text(ctx.param("category_id", item=item)) or "22"
            privacy = text(ctx.param("privacy_status", item=item)) or "private"
            if privacy not in ("private", "unlisted", "public"):
                raise NodeConfigurationError(
                    f"'privacy_status' must be private, unlisted or public, not {privacy!r}."
                )
            publish_at = _publish_at(ctx.param("publish_at", item=item), privacy)
            ref, data = await read_video(ctx, item, text(ctx.param("binary_property", item=item)))
            mime = (ref.mime_type or "video/mp4").lower()

            snippet: dict[str, Any] = {"title": title, "categoryId": category_id}
            if description:
                snippet["description"] = description
            if tags:
                snippet["tags"] = tags
            status: dict[str, Any] = {
                "privacyStatus": privacy,
                "selfDeclaredMadeForKids": flag(ctx.param("made_for_kids", item=item)),
                "containsSyntheticMedia": flag(ctx.param("contains_synthetic_media", item=item)),
            }
            if publish_at:
                status["publishAt"] = publish_at

            metadata = {"snippet": snippet, "status": status}
            notify = flag(ctx.param("notify_subscribers", item=item))
            # Only the session start carries the token: the bytes go to the
            # session URI, which is its own authorization.
            session_url = await bearer.call(
                lambda headers: _start_session(
                    http,
                    headers,
                    metadata,
                    size=len(data),
                    mime=mime,
                    notify_subscribers=notify,
                )
            )
            video = await _send_bytes(http, session_url, data, mime)

            video_id = str(video.get("id", ""))
            if not video_id:
                raise NodeConfigurationError(
                    "YouTube accepted the upload but returned no video id. Check YouTube "
                    "Studio → Content before running again."
                )
            remote_status = text((video.get("status") or {}).get("privacyStatus")) or privacy
            result_status: UploadStatus = (
                "scheduled" if publish_at else _VISIBILITY.get(remote_status, "private")
            )
            outputs.append(
                output_item(
                    platform="youtube",
                    remote_id=video_id,
                    status=result_status,
                    url=f"https://youtu.be/{video_id}",
                    finish_url=f"https://studio.youtube.com/video/{video_id}/edit",
                    finish_hint=_finish_hint(remote_status, publish_at),
                    title=title,
                    size_bytes=len(data),
                )
            )
        return {"main": outputs}
