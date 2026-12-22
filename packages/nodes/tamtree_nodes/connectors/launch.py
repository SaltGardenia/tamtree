"""Launch connectors — programmatic nodes with cassette-tested HTTP/DB paths."""

from __future__ import annotations

import asyncio
import base64
import datetime
import os
from collections.abc import Mapping
from email.message import EmailMessage
from typing import TYPE_CHECKING, Any, ClassVar, override
from urllib.parse import urlparse

from tamtree_plugin_sdk import (
    AwsCredentials,
    ExecutionContext,
    FunctionTrustError,
    IdentityUnavailable,
    Item,
    NodeConfigurationError,
    ProgrammaticNode,
    RecordSourceError,
    S3Source,
    SentLog,
    StepExecutionError,
    dry_run_json,
    send_or_dry_run,
)

from tamtree_nodes.aws_regions import available_regions
from tamtree_nodes.binary import require_binary
from tamtree_nodes.connectors._helpers import (
    bearer_token,
    connector_manifest,
    response_item,
    response_port,
)
from tamtree_nodes.functions.aws_identity import aws_credentials_for
from tamtree_nodes.google.sheets import GOOGLE_CONNECTIONS, sheets_token
from tamtree_nodes.targets import s3_target

if TYPE_CHECKING:
    from botocore.exceptions import ClientError  # type: ignore[import-untyped]

__all__ = [
    "GitHubCreateIssueNode",
    "GmailSendNode",
    "GoogleSheetsAppendNode",
    "NotionCreatePageNode",
    "PostgresQueryNode",
    "S3CreateSignedUrlNode",
    "S3GetObjectNode",
    "S3ListObjectsNode",
    "S3PutObjectNode",
    "SlackPostMessageNode",
    "TelegramSendMessageNode",
    "read_s3_source",
    "sign_s3_source",
]


def _dry_run_item() -> Item:
    """Step Workbench: a connector's response shape after a dry run — no
    status, headers or body came back, because nothing went out. What would
    have gone out is the step's Sent record."""
    return Item.model_validate({"json": dry_run_json(headers={}, body=None)})


class SlackPostMessageNode(ProgrammaticNode):
    name: ClassVar[str] = "tamtree.slack_post_message"
    manifest: ClassVar = connector_manifest(
        name="tamtree.slack_post_message",
        outputs=[response_port()],
        side_effecting=True,
        supports_dry_run=True,
        display_name="Slack — Post message",
        description="Post a message to a Slack channel.",
        credentials=[{"type": "slack_api", "required": True}],
        params=[
            {"name": "channel", "label": "Channel", "type": "string", "required": True},
            {"name": "text", "label": "Message", "type": "string", "required": True},
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        token = await bearer_token(ctx, "slack_api")
        outputs: list[Item] = []
        sent = SentLog()
        for item in ctx.input_items() or [Item()]:
            response = await send_or_dry_run(
                ctx,
                sent,
                "POST",
                "https://slack.com/api/chat.postMessage",
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "channel": ctx.param("channel", item=item),
                    "text": ctx.param("text", item=item),
                },
            )
            if response is None:
                outputs.append(_dry_run_item())
                continue
            content_type = response.headers.get("content-type", "")
            body = response.json() if "json" in content_type else response.text
            outputs.append(response_item(status=response.status_code, body=body))
        sent.report(ctx)
        return {"main": outputs}


class GitHubCreateIssueNode(ProgrammaticNode):
    name: ClassVar[str] = "tamtree.github_create_issue"
    manifest: ClassVar = connector_manifest(
        name="tamtree.github_create_issue",
        outputs=[response_port()],
        side_effecting=True,
        supports_dry_run=True,
        display_name="GitHub — Create issue",
        description="Open an issue in a GitHub repository.",
        credentials=[{"type": "github_api", "required": True}],
        params=[
            {"name": "owner", "label": "Owner", "type": "string", "required": True},
            {"name": "repo", "label": "Repository", "type": "string", "required": True},
            {"name": "title", "label": "Title", "type": "string", "required": True},
            {"name": "body", "label": "Body", "type": "string", "default": ""},
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        token = await bearer_token(ctx, "github_api")
        outputs: list[Item] = []
        sent = SentLog()
        for item in ctx.input_items() or [Item()]:
            owner = ctx.param("owner", item=item)
            repo = ctx.param("repo", item=item)
            response = await send_or_dry_run(
                ctx,
                sent,
                "POST",
                f"https://api.github.com/repos/{owner}/{repo}/issues",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                },
                json={
                    "title": ctx.param("title", item=item),
                    "body": ctx.param("body", item=item) or "",
                },
            )
            if response is None:
                outputs.append(_dry_run_item())
                continue
            body = response.json() if response.content else response.text
            outputs.append(response_item(status=response.status_code, body=body))
        sent.report(ctx)
        return {"main": outputs}


class TelegramSendMessageNode(ProgrammaticNode):
    name: ClassVar[str] = "tamtree.telegram_send_message"
    manifest: ClassVar = connector_manifest(
        name="tamtree.telegram_send_message",
        outputs=[response_port()],
        side_effecting=True,
        supports_dry_run=True,
        display_name="Telegram — Send message",
        description="Send a text message with a Telegram bot.",
        credentials=[{"type": "telegram_bot", "required": True}],
        params=[
            {"name": "chat_id", "label": "Chat ID", "type": "string", "required": True},
            {"name": "text", "label": "Message", "type": "string", "required": True},
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        token = await bearer_token(ctx, "telegram_bot")
        outputs: list[Item] = []
        sent = SentLog()
        for item in ctx.input_items() or [Item()]:
            response = await send_or_dry_run(
                ctx,
                sent,
                "POST",
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={
                    "chat_id": ctx.param("chat_id", item=item),
                    "text": ctx.param("text", item=item),
                },
            )
            if response is None:
                outputs.append(_dry_run_item())
                continue
            body = response.json() if response.content else response.text
            outputs.append(response_item(status=response.status_code, body=body))
        sent.report(ctx)
        return {"main": outputs}


class NotionCreatePageNode(ProgrammaticNode):
    name: ClassVar[str] = "tamtree.notion_create_page"
    manifest: ClassVar = connector_manifest(
        name="tamtree.notion_create_page",
        outputs=[response_port()],
        side_effecting=True,
        supports_dry_run=True,
        display_name="Notion — Create page",
        description="Create a page in a Notion database.",
        credentials=[{"type": "notion_api", "required": True}],
        params=[
            {"name": "database_id", "label": "Database ID", "type": "string", "required": True},
            {"name": "title", "label": "Title", "type": "string", "required": True},
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        token = await bearer_token(ctx, "notion_api")
        outputs: list[Item] = []
        sent = SentLog()
        for item in ctx.input_items() or [Item()]:
            title = str(ctx.param("title", item=item))
            response = await send_or_dry_run(
                ctx,
                sent,
                "POST",
                "https://api.notion.com/v1/pages",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Notion-Version": "2022-06-28",
                },
                json={
                    "parent": {"database_id": ctx.param("database_id", item=item)},
                    "properties": {
                        "Name": {"title": [{"text": {"content": title}}]},
                    },
                },
            )
            if response is None:
                outputs.append(_dry_run_item())
                continue
            body = response.json() if response.content else response.text
            outputs.append(response_item(status=response.status_code, body=body))
        sent.report(ctx)
        return {"main": outputs}


class GoogleSheetsAppendNode(ProgrammaticNode):
    name: ClassVar[str] = "tamtree.google_sheets_append"
    manifest: ClassVar = connector_manifest(
        name="tamtree.google_sheets_append",
        outputs=[response_port()],
        side_effecting=True,
        supports_dry_run=True,
        display_name="Google Sheets — Append row",
        description="Append a row of values to a spreadsheet.",
        # Any Google connection the Records nodes take: a service account the
        # sheet is shared with, the workspace's bot, or a Google account.
        credentials=[{"type": kind, "required": False} for kind in GOOGLE_CONNECTIONS],
        params=[
            {
                "name": "spreadsheet_id",
                "label": "Spreadsheet ID",
                "type": "string",
                "required": True,
            },
            {"name": "range", "label": "Range", "type": "string", "default": "Sheet1!A1"},
            {
                "name": "values",
                "label": "Row values",
                "type": "json",
                "default": [],
                "description": (
                    "One cell per column, in the order they appear in the sheet."
                    " A cell can be an expression, so a row can carry data from"
                    " an earlier step."
                ),
            },
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        try:
            token = await sheets_token(ctx)
        except RecordSourceError as error:
            # The step's connection is the author's to fix, so retrying cannot help.
            raise StepExecutionError(f"Google Sheets: {error}", retryable=False) from error
        outputs: list[Item] = []
        sent = SentLog()
        for item in ctx.input_items() or [Item()]:
            spreadsheet_id = ctx.param("spreadsheet_id", item=item)
            range_a1 = ctx.param("range", item=item) or "Sheet1!A1"
            values = ctx.param("values", item=item) or []
            if not isinstance(values, list):
                raise ValueError("'values' must resolve to a JSON array")
            response = await send_or_dry_run(
                ctx,
                sent,
                "POST",
                f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}/values/"
                f"{range_a1}:append",
                params={"valueInputOption": "USER_ENTERED"},
                headers={"Authorization": f"Bearer {token}"},
                json={"values": [values]},
            )
            if response is None:
                outputs.append(_dry_run_item())
                continue
            body = response.json() if response.content else response.text
            outputs.append(response_item(status=response.status_code, body=body))
        sent.report(ctx)
        return {"main": outputs}


class GmailSendNode(ProgrammaticNode):
    name: ClassVar[str] = "tamtree.gmail_send"
    manifest: ClassVar = connector_manifest(
        name="tamtree.gmail_send",
        outputs=[response_port()],
        side_effecting=True,
        supports_dry_run=True,
        display_name="Gmail — Send email",
        description="Send an email through the Gmail API (OAuth2).",
        credentials=[{"type": "google_api", "required": True}],
        params=[
            {"name": "to", "label": "To", "type": "string", "required": True},
            {"name": "subject", "label": "Subject", "type": "string", "required": True},
            {"name": "body", "label": "Body", "type": "string", "required": True},
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        token = await bearer_token(ctx, "google_api")
        client = ctx.http()
        outputs: list[Item] = []
        sent = SentLog()
        for item in ctx.input_items() or [Item()]:
            message = EmailMessage()
            message["To"] = ctx.param("to", item=item)
            message["Subject"] = ctx.param("subject", item=item)
            message.set_content(ctx.param("body", item=item))
            # The email as written, not the base64 the API takes: the Sent tab
            # is read by someone checking the message, not the transport.
            sent.add(
                {
                    "kind": "email",
                    "to": str(message["To"]),
                    "subject": str(message["Subject"]),
                    "body": message.get_content(),
                }
            )
            if ctx.dry_run():
                outputs.append(_dry_run_item())
                continue
            raw = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")
            response = await client.post(
                "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
                headers={"Authorization": f"Bearer {token}"},
                json={"raw": raw},
            )
            body = response.json() if response.content else response.text
            outputs.append(response_item(status=response.status_code, body=body))
        sent.report(ctx)
        return {"main": outputs}


async def _s3_endpoint(ctx: ExecutionContext, cred: Any) -> str | None:
    """A custom endpoint (MinIO, a proxy, an SSRF pivot) bypasses `ctx.http()`,
    so validate it under the same egress policy before connecting. AWS's own
    regional endpoints (no `endpoint_url`) are trusted and skipped. Returns the
    endpoint to pass to `boto3.client` (`None` for AWS-native)."""
    endpoint_url = cred.get("endpoint_url") or None
    if endpoint_url:
        parsed = urlparse(endpoint_url)
        await ctx.validate_egress(parsed.hostname or "", parsed.port or 443)
    return endpoint_url


#: The connections an S3 step takes. Exactly one is bound: stored keys
#: (`aws_s3`, which also reaches S3-compatible stores), or a role Tamtree
#: assumes (`aws_role`, made with the Storage purpose), which stores none.
_S3_CREDENTIALS = ("aws_s3", "aws_role")

#: The regions botocore knows S3 in. Without a custom endpoint the region
#: becomes the endpoint's hostname, and the `region` param is an expression,
#: so an unchecked `attacker.example/` would send a signed request there.
#: Read without importing boto3: boto3, botocore and psycopg load inside
#: the functions that call them, so plugin discovery does not pay for them.
S3_REGIONS: frozenset[str] = frozenset(available_regions("s3"))

#: The largest object one S3 Get step downloads. The whole object is held in
#: worker memory on its way into the store, so this is a memory bound as much
#: as a size limit; streaming into the store is a separate piece of work.
_S3_GET_MAX_BYTES_ENV = "TAMTREE_S3_GET_MAX_BYTES"
_S3_GET_MAX_BYTES_DEFAULT = 512 * 1024 * 1024


def s3_get_max_bytes() -> int:
    """`TAMTREE_S3_GET_MAX_BYTES`, read per call; a value that is not a positive
    whole number falls back to the default rather than lifting the cap."""
    raw = os.environ.get(_S3_GET_MAX_BYTES_ENV, "").strip()
    try:
        value = int(raw)
    except ValueError:
        return _S3_GET_MAX_BYTES_DEFAULT
    return value if value > 0 else _S3_GET_MAX_BYTES_DEFAULT


#: The engine's cap on a file fetched from outside Tamtree. Named, not
#: imported: the engine is a sibling layer (rule 1).
_EXTERNAL_MAX_BYTES_ENV = "TAMTREE_EXTERNAL_BINARY_MAX_BYTES"


def _over_cap(
    where: str, size: int | None, cap: int, setting: str = _S3_GET_MAX_BYTES_ENV
) -> NodeConfigurationError:
    stated = f" is {size:,} bytes, which" if size is not None else ""
    limit = "S3 Get limit" if setting == _S3_GET_MAX_BYTES_ENV else "limit for fetched files"
    return NodeConfigurationError(
        f"{where}{stated} is over the {limit} of {cap:,} bytes ({setting}). Ask whoever "
        "runs Tamtree to raise it, or pass the object on by its bucket and key instead of "
        "downloading it"
    )


_S3_REGION_PARAM = {
    "name": "region",
    "label": "Region",
    "type": "string",
    "description": "The bucket's AWS region. Leave empty to use the connection's region.",
}


class _S3Binding:
    """The step's one S3 connection, read once per step (each read writes a
    decrypt-audit row), and the keys it gives for a region."""

    def __init__(
        self, credential_type: str, fields: dict[str, str], endpoint_url: str | None
    ) -> None:
        self.credential_type = credential_type
        self._fields = fields
        self.endpoint_url = endpoint_url

    @classmethod
    async def bind(cls, ctx: ExecutionContext) -> _S3Binding:
        bound: list[tuple[str, dict[str, str]]] = []
        for credential_type in _S3_CREDENTIALS:
            try:
                bound.append((credential_type, dict(await ctx.credential(credential_type))))
            except KeyError:
                continue
        if not bound:
            raise NodeConfigurationError(
                "choose a connection for this step: AWS S3 keys, or an AWS role made for "
                "Storage (S3 buckets)"
            )
        if len(bound) > 1:
            raise NodeConfigurationError(
                "this step has both an AWS S3 connection and an AWS role connection; "
                "keep one of them"
            )
        credential_type, fields = bound[0]
        if credential_type == "aws_role":
            # A role means AWS itself: there is no S3-compatible store to
            # point it at, and its keys must not be sent anywhere else.
            if fields.get("endpoint_url"):
                raise NodeConfigurationError(
                    "an AWS role connection cannot use a custom S3 endpoint; use an AWS S3 "
                    "connection with access keys for an S3-compatible store"
                )
            return cls(credential_type, fields, None)
        return cls(credential_type, fields, await _s3_endpoint(ctx, fields))

    @property
    def fields(self) -> dict[str, str]:
        return self._fields

    def region(self, asked: Any) -> str:
        """The step's `region` param, else the connection's, else us-east-1."""
        region = str(asked or "").strip() or self._fields.get("region", "").strip() or "us-east-1"
        if self.endpoint_url is None and region not in S3_REGIONS:
            raise ValueError(f"{region!r} is not an AWS region")
        return region

    async def keys(self, ctx: ExecutionContext, region: str) -> AwsCredentials:
        return await _s3_keys(
            self.credential_type, self._fields, region=region, session_name=f"tamtree-{ctx.run_id}"
        )


async def _s3_keys(
    credential_type: str,
    fields: dict[str, str],
    *,
    region: str,
    session_name: str,
    duration_s: int | None = None,
) -> AwsCredentials:
    """Keys from an S3 connection: the stored ones on `aws_s3`, an assumed
    storage-purpose session on `aws_role`."""
    if credential_type == "aws_s3":
        key_id = fields.get("access_key_id", "").strip()
        secret = fields.get("secret_access_key", "").strip()
        if not key_id or not secret:
            # Never fall through to boto3's own lookup, which would sign
            # with whatever identity the worker itself runs as.
            raise NodeConfigurationError("this AWS S3 connection has no access keys")
        return AwsCredentials(access_key_id=key_id, secret_access_key=secret)
    try:
        return await aws_credentials_for(
            credential_type,
            fields,
            region=region,
            session_name=session_name,
            purpose="storage",
            duration_s=duration_s,
        )
    except FunctionTrustError as error:
        raise NodeConfigurationError(f"{error} Add {error.missing}.") from error
    except IdentityUnavailable as error:
        raise NodeConfigurationError(str(error)) from error


def _s3_client(keys: AwsCredentials, region: str, endpoint_url: str | None) -> Any:
    """Build a boto3 S3 client from keys, stored or assumed. Constructed inside
    the worker thread by every S3 node (boto3 is sync) so the three nodes share
    one credential-handling path (Gap D)."""
    import boto3  # type: ignore[import-untyped]

    return boto3.client(
        "s3",
        aws_access_key_id=keys.access_key_id,
        aws_secret_access_key=keys.secret_access_key,
        aws_session_token=keys.session_token,
        region_name=region,
        endpoint_url=endpoint_url,
    )


def _s3_refusal(error: ClientError, operation: str, bucket: str, key: str = "") -> Exception:
    """S3's own refusal as a step error the author can act on: what was refused,
    where, and S3's code. Retryable, like any failed call."""
    detail = error.response.get("Error", {})
    code = detail.get("Code") or "unknown error"
    message = detail.get("Message") or ""
    where = f"s3://{bucket}/{key}" if key else f"s3://{bucket}"
    hint = f" ({message})" if message and message != code else ""
    return StepExecutionError(f"S3 refused {operation} on {where}: {code}{hint}")


def _s3_credential_kind(fields: dict[str, str]) -> str:
    """Which kind of connection `fields` are, for a source that names only the
    connection's id: a role ARN is an `aws_role`, access keys an `aws_s3`."""
    if fields.get("role_arn"):
        return "aws_role"
    if fields.get("access_key_id"):
        return "aws_s3"
    raise NodeConfigurationError(
        "the Files connection is neither an AWS role nor AWS S3 keys; choose one of those"
    )


async def read_s3_source(
    source: S3Source, fields: dict[str, str], *, max_bytes: int, session_name: str
) -> bytes:
    """The engine's S3 source reader, registered at worker boot:
    one object, with the connection the source names, refused over
    `max_bytes` before its body is read.

    AWS only. A custom endpoint is refused rather than dialled: this runs
    outside any step context, so the egress check `_s3_endpoint` applies to an
    S3 step's endpoint has nothing to check it against."""
    if fields.get("endpoint_url"):
        raise NodeConfigurationError(
            f"s3://{source.bucket}/{source.key} was named through a connection with a custom "
            "S3 endpoint, which Tamtree does not read files from"
        )
    credential_type = source.credential_type or _s3_credential_kind(fields)
    region = source.region or fields.get("region", "").strip() or "us-east-1"
    if region not in S3_REGIONS:
        raise NodeConfigurationError(f"{region!r} is not an AWS region")
    keys = await _s3_keys(credential_type, fields, region=region, session_name=session_name)

    def _read() -> bytes:
        from botocore.exceptions import ClientError

        client = _s3_client(keys, region, None)
        extra = {"VersionId": source.version_id} if source.version_id else {}
        try:
            response = client.get_object(Bucket=source.bucket, Key=source.key, **extra)
        except ClientError as error:
            raise _s3_refusal(error, "GetObject", source.bucket, source.key) from error
        where = f"s3://{source.bucket}/{source.key}"
        stated = response.get("ContentLength")
        if isinstance(stated, int) and stated > max_bytes:
            response["Body"].close()
            raise _over_cap(where, stated, max_bytes, _EXTERNAL_MAX_BYTES_ENV)
        data: bytes = response["Body"].read(max_bytes + 1)
        if len(data) > max_bytes:
            response["Body"].close()
            raise _over_cap(where, None, max_bytes, _EXTERNAL_MAX_BYTES_ENV)
        return data

    return await asyncio.to_thread(_read)


#: How long a link signed with a role can last: the role's session, which the
#: storage template caps at an hour (`MaxSessionDuration`).
ROLE_LINK_MAX_S = 3600
#: SigV4's own ceiling for a link signed with stored keys: seven days.
KEYS_LINK_MAX_S = 7 * 24 * 3600


async def sign_s3_source(
    source: S3Source, fields: dict[str, str], *, expires_s: int, session_name: str
) -> str:
    """A download link for one S3 source, valid for `expires_s`.

    With a role, the link is signed from a fresh session of at least that
    length, never the cached one: a link stops working when the session that
    signed it ends. Refuses a lifetime the connection cannot give rather than
    handing out a link that dies early."""
    if fields.get("endpoint_url"):
        raise NodeConfigurationError(
            f"s3://{source.bucket}/{source.key} was named through a connection with a custom "
            "S3 endpoint, which Tamtree does not sign links for"
        )
    credential_type = source.credential_type or _s3_credential_kind(fields)
    region = source.region or fields.get("region", "").strip() or "us-east-1"
    if region not in S3_REGIONS:
        raise NodeConfigurationError(f"{region!r} is not an AWS region")
    ceiling = ROLE_LINK_MAX_S if credential_type == "aws_role" else KEYS_LINK_MAX_S
    if not 0 < expires_s <= ceiling:
        raise NodeConfigurationError(
            f"a link from this connection can last at most {ceiling // 60} minutes"
            + (" (an AWS role's session is an hour at most)" if ceiling == ROLE_LINK_MAX_S else "")
        )
    keys = await _s3_keys(
        credential_type,
        fields,
        region=region,
        session_name=session_name,
        duration_s=expires_s if credential_type == "aws_role" else None,
    )

    def _sign() -> str:
        client = _s3_client(keys, region, None)
        params: dict[str, Any] = {"Bucket": source.bucket, "Key": source.key}
        if source.version_id:
            params["VersionId"] = source.version_id
        url: str = client.generate_presigned_url("get_object", Params=params, ExpiresIn=expires_s)
        return url

    return await asyncio.to_thread(_sign)


#: A `list_objects_v2` page is 1000 keys; the paginator walks pages, so this is
#: only the per-request size.
_S3_PAGE_SIZE = 1000

#: Total objects one List-objects step may emit. High enough that no ordinary
#: bucket meets it, low enough that a mistyped prefix cannot produce a
#: million-item step output.
MAX_LIST_OBJECTS = 10_000


class S3PutObjectNode(ProgrammaticNode):
    name: ClassVar[str] = "tamtree.s3_put_object"

    @override
    @classmethod
    def describe_target(cls, params: Mapping[str, Any]) -> str | None:
        """The bucket a live run writes to."""
        return s3_target(params.get("bucket"))

    manifest: ClassVar = connector_manifest(
        name="tamtree.s3_put_object",
        outputs=[
            {
                "name": "main",
                # `ok` is the upload's acknowledgement; the object's bytes are
                # already gone by then, so there is nothing else to say.
                "output_schema": {
                    "type": "object",
                    "properties": {
                        "bucket": {"type": "string"},
                        "key": {"type": "string"},
                        "ok": {"type": "boolean"},
                    },
                    "required": ["bucket", "key", "ok"],
                },
            }
        ],
        side_effecting=True,
        supports_dry_run=True,
        display_name="S3 — Put object",
        description=(
            "Upload an object to an AWS S3 bucket. Connect with AWS S3 keys, or with an "
            "AWS role made for Storage (read-write)."
        ),
        credentials=[{"type": t, "required": False} for t in _S3_CREDENTIALS],
        params=[
            {"name": "bucket", "label": "Bucket", "type": "string", "required": True},
            {"name": "key", "label": "Object key", "type": "string", "required": True},
            _S3_REGION_PARAM,
            {"name": "body", "label": "Body", "type": "string"},
            {
                "name": "binary_property",
                "label": "Upload file from attachment",
                "type": "string",
                "description": (
                    "Upload an input item's binary attachment as the object body "
                    "(for generated media / BYO-bucket). Overrides the text body when set."
                ),
            },
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        conn = await _S3Binding.bind(ctx)
        outputs: list[Item] = []
        sent = SentLog()
        for item in ctx.input_items() or [Item()]:
            bucket = ctx.param("bucket", item=item)
            key = ctx.param("key", item=item)
            region = conn.region(ctx.param("region", item=item))
            # Egress: a binary attachment becomes the object body (Gap D upload
            # path); its MIME rides ContentType. Otherwise the text `body` param.
            binary_prop = ctx.param("binary_property", item=item)
            content_type: str | None = None
            if binary_prop:
                ref = require_binary(item, str(binary_prop))
                payload = await ctx.get_binary(ref)
                content_type = ref.mime_type
            else:
                body = ctx.param("body", item=item)
                if body is None:
                    raise ValueError("provide 'body' or 'binary_property'")
                payload = str(body).encode()
            sent.add(
                {
                    "kind": "s3_put",
                    "bucket": bucket,
                    "key": key,
                    "region": region,
                    "content_type": content_type,
                    "size_bytes": len(payload),
                }
            )
            if ctx.dry_run():
                # No keys are fetched and nothing is uploaded.
                outputs.append(
                    Item.model_validate({"json": dry_run_json(bucket=bucket, key=key, ok=None)})
                )
                continue
            keys = await conn.keys(ctx, region)

            def _upload(
                bucket_name: str = bucket,
                object_key: str = key,
                data: bytes = payload,
                ctype: str | None = content_type,
                signing: AwsCredentials = keys,
                region_name: str = region,
            ) -> dict[str, Any]:
                from botocore.exceptions import ClientError

                client = _s3_client(signing, region_name, conn.endpoint_url)
                extra = {"ContentType": ctype} if ctype else {}
                try:
                    client.put_object(Bucket=bucket_name, Key=object_key, Body=data, **extra)
                except ClientError as error:
                    raise _s3_refusal(error, "PutObject", bucket_name, object_key) from error
                return {"bucket": bucket_name, "key": object_key, "ok": True}

            result = await asyncio.to_thread(_upload)
            outputs.append(Item.model_validate({"json": result}))
        sent.report(ctx)
        return {"main": outputs}


class S3GetObjectNode(ProgrammaticNode):
    name: ClassVar[str] = "tamtree.s3_get_object"
    manifest: ClassVar = connector_manifest(
        name="tamtree.s3_get_object",
        outputs=[
            {
                "name": "main",
                # The bytes ride the item's `binary`, which is not part of the
                # json contract — what a later step maps from is this.
                "output_schema": {
                    "type": "object",
                    "properties": {
                        "bucket": {"type": "string"},
                        "key": {"type": "string"},
                        "size_bytes": {"type": "integer"},
                    },
                    "required": ["bucket", "key", "size_bytes"],
                },
            }
        ],
        display_name="S3 — Get object",
        description=(
            "Download an object from an AWS S3 bucket as a binary attachment. Connect "
            "with AWS S3 keys, or with an AWS role made for Storage."
        ),
        credentials=[{"type": t, "required": False} for t in _S3_CREDENTIALS],
        params=[
            {"name": "bucket", "label": "Bucket", "type": "string", "required": True},
            {"name": "key", "label": "Object key", "type": "string", "required": True},
            _S3_REGION_PARAM,
            {
                "name": "output_binary_property",
                "label": "Save file as",
                "type": "string",
                "default": "data",
                "description": "Attachment name to store the downloaded object under.",
            },
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        conn = await _S3Binding.bind(ctx)
        outputs: list[Item] = []
        for item in ctx.input_items() or [Item()]:
            bucket = ctx.param("bucket", item=item)
            key = ctx.param("key", item=item)
            out_prop = str(ctx.param("output_binary_property", item=item) or "data")
            region = conn.region(ctx.param("region", item=item))
            keys = await conn.keys(ctx, region)
            cap = s3_get_max_bytes()

            def _download(
                bucket_name: str = bucket,
                object_key: str = key,
                signing: AwsCredentials = keys,
                region_name: str = region,
                limit: int = cap,
            ) -> tuple[bytes, str]:
                from botocore.exceptions import ClientError

                client = _s3_client(signing, region_name, conn.endpoint_url)
                try:
                    response = client.get_object(Bucket=bucket_name, Key=object_key)
                except ClientError as error:
                    raise _s3_refusal(error, "GetObject", bucket_name, object_key) from error
                # Refused on the size S3 states, before a byte of the body is
                # read; and bounded while reading, for a store that states none.
                where = f"s3://{bucket_name}/{object_key}"
                stated = response.get("ContentLength")
                if isinstance(stated, int) and stated > limit:
                    response["Body"].close()
                    raise _over_cap(where, stated, limit)
                data: bytes = response["Body"].read(limit + 1)
                if len(data) > limit:
                    response["Body"].close()
                    raise _over_cap(where, None, limit)
                ctype = response.get("ContentType") or "application/octet-stream"
                return data, ctype

            data, ctype = await asyncio.to_thread(_download)
            # Bytes graduate into the workspace binary store as a ref so a
            # downstream Save Asset persists them; no bytes ride in the item JSON.
            ref = await ctx.put_binary(data, ctype)
            outputs.append(
                Item.model_validate(
                    {
                        "json": {"bucket": bucket, "key": key, "size_bytes": len(data)},
                        "binary": {out_prop: ref},
                    }
                )
            )
        return {"main": outputs}


class S3ListObjectsNode(ProgrammaticNode):
    name: ClassVar[str] = "tamtree.s3_list_objects"
    manifest: ClassVar = connector_manifest(
        name="tamtree.s3_list_objects",
        outputs=[
            {
                "name": "main",
                "output_schema": {
                    "type": "object",
                    "properties": {
                        "bucket": {"type": "string"},
                        "key": {"type": "string"},
                        "size_bytes": {"type": "integer"},
                        "etag": {"type": "string"},
                        # ISO-8601, and `null` when S3 omits it — so it is
                        # declared without a type rather than as a string that
                        # sometimes is not one.
                        "last_modified": {},
                    },
                    "required": ["bucket", "key"],
                },
            }
        ],
        display_name="S3 — List objects",
        description=(
            "List objects in an AWS S3 bucket, optionally under a key prefix. Connect "
            "with AWS S3 keys, or with an AWS role made for Storage."
        ),
        credentials=[{"type": t, "required": False} for t in _S3_CREDENTIALS],
        params=[
            {"name": "bucket", "label": "Bucket", "type": "string", "required": True},
            {"name": "prefix", "label": "Key prefix", "type": "string", "default": ""},
            _S3_REGION_PARAM,
            {
                "name": "max_keys",
                "label": "Max objects",
                "type": "number",
                "default": 1000,
                "description": (
                    f"Stop after this many objects (hard cap {MAX_LIST_OBJECTS:,}). "
                    "Pages are followed automatically, so this is a total, not a page size."
                ),
            },
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        conn = await _S3Binding.bind(ctx)
        outputs: list[Item] = []
        for item in ctx.input_items() or [Item()]:
            bucket = ctx.param("bucket", item=item)
            prefix = str(ctx.param("prefix", item=item) or "")
            region = conn.region(ctx.param("region", item=item))
            keys = await conn.keys(ctx, region)
            # A total across pages, not a page size. `list_objects_v2` returns at
            # most 1000 keys per call, and this node used to clamp to that and
            # stop — so a bucket of 1001 documents listed 1000 of them and
            # reported success. The paginator below follows continuation tokens;
            # the cap is what stops a mistyped prefix walking a data lake.
            max_keys = max(1, min(int(ctx.param("max_keys", item=item) or 1000), MAX_LIST_OBJECTS))

            def _list(
                bucket_name: str = bucket,
                key_prefix: str = prefix,
                limit: int = max_keys,
                signing: AwsCredentials = keys,
                region_name: str = region,
            ) -> list[dict[str, Any]]:
                from botocore.exceptions import ClientError

                client = _s3_client(signing, region_name, conn.endpoint_url)
                paginator = client.get_paginator("list_objects_v2")
                found: list[dict[str, Any]] = []
                try:
                    for page in paginator.paginate(
                        Bucket=bucket_name,
                        Prefix=key_prefix,
                        PaginationConfig={"PageSize": _S3_PAGE_SIZE},
                    ):
                        for obj in page.get("Contents", []):
                            found.append(obj)
                            if len(found) >= limit:
                                return found
                except ClientError as error:
                    raise _s3_refusal(error, "ListObjectsV2", bucket_name) from error
                return found

            for obj in await asyncio.to_thread(_list):
                last_modified = obj.get("LastModified")
                outputs.append(
                    Item.model_validate(
                        {
                            "json": {
                                "bucket": bucket,
                                "key": obj.get("Key"),
                                "size_bytes": obj.get("Size"),
                                "etag": obj.get("ETag"),
                                "last_modified": (
                                    last_modified.isoformat() if last_modified is not None else None
                                ),
                            }
                        }
                    )
                )
        return {"main": outputs}


class S3CreateSignedUrlNode(ProgrammaticNode):
    """A link that downloads, or uploads, one object without a connection.

    **A link is a capability.** Whoever holds it can use it until it
    expires, so this node never logs it. It is in the step's output, where
    workspace members can already reach the bucket through the node itself.
    With an AWS role the link dies with the session that signed it, so
    the session is fresh and exactly as long as the link, never the cached one;
    that caps a role's link at an hour, the storage role's MaxSessionDuration."""

    name: ClassVar[str] = "tamtree.s3_create_signed_url"
    manifest: ClassVar = connector_manifest(
        name="tamtree.s3_create_signed_url",
        outputs=[
            {
                "name": "main",
                "output_schema": {
                    "type": "object",
                    "properties": {
                        "url": {"type": "string"},
                        "method": {"type": "string", "examples": ["GET", "PUT"]},
                        "expires_at": {"type": "string"},
                        "bucket": {"type": "string"},
                        "key": {"type": "string"},
                    },
                    "required": ["url", "method", "expires_at", "bucket", "key"],
                },
            }
        ],
        display_name="S3 — Create signed URL",
        description=(
            "Make a time-limited link that downloads or uploads one S3 object, for a "
            "service that cannot use your connection. Connect with AWS S3 keys, or with "
            "an AWS role made for Storage."
        ),
        credentials=[{"type": t, "required": False} for t in _S3_CREDENTIALS],
        params=[
            {
                "name": "binary_property",
                "label": "Sign file from attachment",
                "type": "string",
                "description": (
                    "Sign an attachment that is in S3 (such as a Cloud Function's reply "
                    "file) instead of typing its bucket and key. Download only."
                ),
            },
            {"name": "bucket", "label": "Bucket", "type": "string"},
            {"name": "key", "label": "Object key", "type": "string"},
            _S3_REGION_PARAM,
            {
                "name": "allow",
                "label": "Allow",
                "type": "options",
                "default": "download",
                "options": [
                    {"value": "download", "label": "Download"},
                    {"value": "upload", "label": "Upload"},
                ],
            },
            {
                "name": "valid_for",
                "label": "Valid for (minutes)",
                "type": "number",
                "default": 15,
                "description": (
                    "At least 1. Up to 60 minutes with a role connection, 7 days with access keys."
                ),
            },
            {
                "name": "content_type",
                "label": "Content type",
                "type": "string",
                "description": "Optional. The upload must then send this Content-Type.",
                "display_options": {"show": {"allow": ["upload"]}},
            },
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        outputs: list[Item] = []
        conn: _S3Binding | None = None
        for item in ctx.input_items() or [Item()]:
            valid_for = ctx.param("valid_for", item=item)
            try:
                minutes = float(15 if valid_for in (None, "") else valid_for)
            except (TypeError, ValueError) as error:
                raise ValueError("'Valid for' must be a number of minutes") from error
            if minutes < 1:
                raise ValueError("'Valid for' must be at least 1 minute")
            expires_s = int(minutes * 60)
            allow = str(ctx.param("allow", item=item) or "download")
            if allow not in ("download", "upload"):
                raise ValueError(f"unsupported 'Allow' {allow!r}")
            prop = str(ctx.param("binary_property", item=item) or "").strip()
            if prop:
                outputs.append(await _sign_attachment(ctx, item, prop, allow, expires_s))
                continue
            bucket = str(ctx.param("bucket", item=item) or "").strip()
            key = str(ctx.param("key", item=item) or "").strip()
            if not bucket or not key:
                raise ValueError("set 'Bucket' and 'Object key', or 'Sign file from attachment'")
            if conn is None:
                conn = await _S3Binding.bind(ctx)
            region = conn.region(ctx.param("region", item=item))
            ceiling = ROLE_LINK_MAX_S if conn.credential_type == "aws_role" else KEYS_LINK_MAX_S
            if expires_s > ceiling:
                raise NodeConfigurationError(
                    f"'Valid for' is {minutes:g} minutes; a link from this connection can "
                    f"last at most {ceiling // 60} minutes"
                    + (
                        " (an AWS role's session is an hour at most)"
                        if ceiling == ROLE_LINK_MAX_S
                        else ""
                    )
                )
            keys = await _s3_keys(
                conn.credential_type,
                conn.fields,
                region=region,
                session_name=f"tamtree-{ctx.run_id}",
                duration_s=expires_s if conn.credential_type == "aws_role" else None,
            )
            content_type = str(ctx.param("content_type", item=item) or "").strip()

            def _sign(
                bucket_name: str = bucket,
                object_key: str = key,
                signing: AwsCredentials = keys,
                region_name: str = region,
                operation: str = "put_object" if allow == "upload" else "get_object",
                ctype: str = content_type,
                lifetime: int = expires_s,
                endpoint_url: str | None = conn.endpoint_url,
            ) -> str:
                client = _s3_client(signing, region_name, endpoint_url)
                params: dict[str, Any] = {"Bucket": bucket_name, "Key": object_key}
                if operation == "put_object" and ctype:
                    params["ContentType"] = ctype
                url: str = client.generate_presigned_url(
                    operation, Params=params, ExpiresIn=lifetime
                )
                return url

            url = await asyncio.to_thread(_sign)
            outputs.append(
                _signed_item(url, "PUT" if allow == "upload" else "GET", expires_s, bucket, key)
            )
        return {"main": outputs}


def _signed_item(url: str, method: str, expires_s: int, bucket: str, key: str) -> Item:
    expires_at = datetime.datetime.now(datetime.UTC) + datetime.timedelta(seconds=expires_s)
    return Item.model_validate(
        {
            "json": {
                "url": url,
                "method": method,
                "expires_at": expires_at.isoformat(),
                "bucket": bucket,
                "key": key,
            }
        }
    )


async def _sign_attachment(
    ctx: ExecutionContext, item: Item, prop: str, allow: str, expires_s: int
) -> Item:
    """An attachment already in S3, signed from the connection it was read
    with (`ctx.binary_url` checks it is one Tamtree made)."""
    if allow != "download":
        raise ValueError("'Sign file from attachment' makes download links only")
    ref = require_binary(item, prop)
    if not isinstance(ref.source, S3Source):
        raise ValueError(f"attachment {prop!r} is not in S3; set 'Bucket' and 'Object key' instead")
    link = await ctx.binary_url(ref, expires_s=expires_s)
    return _signed_item(link.url, "GET", expires_s, ref.source.bucket, ref.source.key)


class PostgresQueryNode(ProgrammaticNode):
    name: ClassVar[str] = "tamtree.postgres_query"
    manifest: ClassVar = connector_manifest(
        name="tamtree.postgres_query",
        outputs=[
            {
                "name": "main",
                # One item carrying every row: the row shape is the caller's
                # SQL, which no manifest can know, so `rows` is declared as an
                # array of unknowns rather than guessed at.
                "output_schema": {
                    "type": "object",
                    "properties": {"rows": {"type": "array"}},
                    "required": ["rows"],
                },
            }
        ],
        display_name="Postgres — Run query",
        description="Execute a read-only SQL query against Postgres.",
        credentials=[{"type": "postgres", "required": True}],
        params=[
            {"name": "query", "label": "SQL", "type": "string", "required": True},
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        cred = await ctx.credential("postgres")
        # psycopg connects directly (never ctx.http()), so the host would
        # otherwise skip the SSRF layer — validate it under the same policy
        # before connecting so an internal/metadata host is refused.
        port = cred.get("port") or 5432
        await ctx.validate_egress(str(cred.get("host") or ""), int(port))
        outputs: list[Item] = []
        for item in ctx.input_items() or [Item()]:
            query = str(ctx.param("query", item=item))
            # Friendly early error only — a leading verb we can't run read-only
            # is almost always a mistake. The real guard is the READ ONLY
            # transaction below: Postgres itself rejects any write the query
            # (or a CTE / trailing statement inside it) attempts, so a clever
            # `WITH x AS (DELETE …)` never gets past the server.
            lowered = query.lstrip().lower()
            if not (lowered.startswith("select") or lowered.startswith("with")):
                raise ValueError("only read-only SELECT queries are allowed")

            def _run(sql: str = query) -> list[dict[str, Any]]:
                import psycopg

                conninfo = (
                    f"host={cred.get('host')} port={cred.get('port', '5432')} "
                    f"dbname={cred.get('database')} user={cred.get('username')} "
                    f"password={cred.get('password')}"
                )
                # `read_only=True` makes Postgres open the transaction with
                # SET TRANSACTION READ ONLY, so any write is rejected by the
                # server. psycopg's extended-protocol `execute` also sends a
                # single command, so a `SELECT …; DROP …` is rejected too.
                with psycopg.connect(conninfo) as conn:
                    conn.read_only = True
                    with conn.cursor() as cur:
                        cur.execute(sql)
                        columns = [desc.name for desc in cur.description or []]
                        rows = cur.fetchall()
                return [dict(zip(columns, row, strict=False)) for row in rows]

            rows = await asyncio.to_thread(_run)
            outputs.append(Item.model_validate({"json": {"rows": rows}}))
        return {"main": outputs}
