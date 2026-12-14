"""HTTP Request node. Reaches the network only through `ctx.http()`
so the SSRF/egress policy travels with the context — the node never
constructs its own client. Executes once per input item with per-item
parameter resolution.

 The node moves binary both ways over that same seam. `Send file
from attachment` streams an input item's binary out as the request body (for
upload/generation APIs); `Response format = Binary file` stores the response
bytes via `ctx.put_binary` and emits a `BinaryRef` (both already
workspace-scoped), so a downstream `Save Asset` can persist a
generated file without the bytes ever entering Temporal history. The
response size cap is the one `SafeHttpClient` already enforces while streaming
— no second client, no second cap.

`auth` binds a stored API-key credential instead of asking the author
to paste a key into `headers`. It exists *alongside* the headers param rather
than through it because expressions deliberately have no credential namespace —
params are persisted per run step, so a secret reachable from `{{ }}` would land
in run history.

`on_error_status` decides what a 4xx/5xx means. The default, and the reading of
a step saved before the param existed, is to fail: in binary mode an error page
otherwise becomes the "file" and the failure surfaces a step later, as a broken
upload or an unplayable video."""

from collections.abc import Mapping
from typing import Any, ClassVar, override

import httpx
from tamtree_plugin_sdk import (
    ExecutionContext,
    Item,
    NodeManifest,
    SentLog,
    StepExecutionError,
    TargetDescribing,
    dry_run_json,
    send_or_dry_run,
)
from tamtree_plugin_sdk.http_client import credential_auth_headers

from tamtree_nodes._support import node_manifest
from tamtree_nodes.binary import require_binary
from tamtree_nodes.targets import target_host

__all__ = ["HttpRequestNode"]

_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD")


_AUTH_MODES = ("none", "credential")

_ON_ERROR_STATUS = ("fail", "continue")

# How much of an error body the step error quotes: enough for S3's
# `<Code>AccessDenied</Code>` or an API's JSON `message`, short enough to read.
_ERROR_BODY_CHARS = 300

_REQUEST_ID_HEADERS = ("x-amz-request-id", "x-request-id")


def _request_url(url: str, query: Any) -> httpx.URL:
    """The URL with the Query parameters field merged into its own query string.

    httpx **replaces** a URL's query string with `params=` whenever `params` is
    not `None` — even `{}` — so passing the field straight through dropped every
    `?…` an author typed or mapped into the URL. A presigned S3 link then went
    out as a bare path and S3 answered 403, as anonymous. Merging here and never
    passing `params=` keeps both, and the field wins on a key present in both."""
    merged = httpx.URL(url)
    if query:
        merged = merged.copy_merge_params(query)
    return merged


def _error_status_message(response: Any) -> str:
    """The step error for a 4xx/5xx: status, the start of the body, a request id."""
    reason = getattr(response, "reason_phrase", "") or ""
    message = f"the server answered {response.status_code}{f' {reason}' if reason else ''}"
    body = response.text.strip() if response.content else ""
    if body:
        snippet = body[:_ERROR_BODY_CHARS] + ("…" if len(body) > _ERROR_BODY_CHARS else "")
        message += f": {snippet}"
    for name in _REQUEST_ID_HEADERS:
        value = response.headers.get(name)
        if value:
            message += f" ({name}: {value})"
            break
    return message + ". Set 'On error status' to 'Continue' to receive error responses as output."


async def _credential_headers(ctx: ExecutionContext) -> dict[str, str]:
    """The auth header the step's bound API-key credential contributes.

    A missing binding or an empty key is an error for the reason `declarative.py`
    gives for its own refusal: an empty Authorization header produces an
    unauthenticated request the author believes is authenticated, and the 401
    that follows points at the wrong thing."""
    try:
        data = await ctx.credential("api_key")
    except KeyError as exc:
        raise ValueError(
            "'Authentication' is set to 'Use a saved API key', but no API key is "
            "attached to this step — attach one, or set Authentication back to 'None'"
        ) from exc
    headers = credential_auth_headers("api_key", data)
    if not any(value.strip() for value in headers.values()):
        raise ValueError(
            "the attached API key is empty — refusing to send an unauthenticated "
            "request this step declares as authenticated"
        )
    return headers


def _merge_auth(headers: dict[str, str], auth: dict[str, str]) -> None:
    """Add the credential's header, refusing a collision rather than picking a winner.

    Either winner is silent: the author reads their own `Authorization` in the
    editor while a different value goes out, or the key they attached never
    ships. Naming both sources once beats debugging that. Case-insensitive, like
    the `Content-Type` check on the send-binary path below."""
    for name, value in auth.items():
        collision = next((key for key in headers if key.lower() == name.lower()), None)
        if collision is not None:
            raise ValueError(
                f"header {collision!r} is set under 'Headers' and is also the header the "
                "attached API key uses — remove it from 'Headers', or set "
                "'Authentication' back to 'None'"
            )
        headers[name] = value


def _response_mime(response: Any) -> str:
    """The bare MIME type from a response's Content-Type (no parameters)."""
    raw = response.headers.get("content-type", "application/octet-stream")
    return raw.split(";", 1)[0].strip() or "application/octet-stream"


class HttpRequestNode(TargetDescribing):
    name: ClassVar[str] = "tamtree.http_request"

    @override
    @classmethod
    def describe_target(cls, params: Mapping[str, Any]) -> str | None:
        """The method and host a live run calls. A URL that is
        an expression names only the method — its host is known at run time."""
        method = str(params.get("method") or "GET").strip().upper()
        if "{{" in method:
            method = "Request"
        return f"{method} {target_host(params.get('url'))}".strip()

    manifest: ClassVar[NodeManifest] = node_manifest(
        name="tamtree.http_request",
        display_name="HTTP Request",
        description="Calls a URL once per input item and outputs the response.",
        category="Flow",
        # `declared`: what a later step can map from this one before it
        # has ever run. `body` is the endpoint's payload — untyped, because no
        # manifest can know it, and **optional**, because a binary-response run
        # emits the bytes as an attachment and no `body` at all. Declaring it
        # required would badge every binary run as drift.
        outputs=[
            {
                "name": "main",
                "output_schema": {
                    "type": "object",
                    "properties": {
                        "status": {"type": "integer", "examples": [200]},
                        "headers": {"type": "object"},
                        "body": {},
                    },
                    "required": ["status", "headers"],
                },
            }
        ],
        # Optional: a flow that calls a public URL needs no credential, and the
        # editor renders the slot from this declaration alone (ParamPanel).
        credentials=[{"type": "api_key", "required": False}],
        # Step Workbench: a request that can change something is guarded
        # in a test; a GET or HEAD is not. In a dry run the request is built
        # and reported as Sent, and the call is skipped.
        side_effecting=True,
        supports_dry_run=True,
        safe_when={"method": ["GET", "HEAD"]},
        params=[
            {
                "name": "method",
                "label": "Method",
                "type": "options",
                "default": "GET",
                "options": [{"value": method, "label": method} for method in _METHODS],
            },
            {"name": "url", "label": "URL", "type": "string", "required": True},
            {
                "name": "query",
                "label": "Query parameters",
                "type": "json",
                "default": {},
                "description": (
                    "Added to any query string already in the URL. A name in both "
                    "takes the value set here."
                ),
            },
            {"name": "headers", "label": "Headers", "type": "json", "default": {}},
            {
                "name": "auth",
                "label": "Authentication",
                "type": "options",
                "default": "none",
                "options": [
                    {"value": "none", "label": "None"},
                    {"value": "credential", "label": "Use a saved API key"},
                ],
                "description": (
                    "Pick 'Use a saved API key' to attach a key from your saved "
                    "credentials instead of typing it into Headers. The key is never "
                    "stored in the flow and never appears in run history."
                ),
            },
            {"name": "body", "label": "JSON body", "type": "json", "default": None},
            {
                "name": "binary_property",
                "label": "Send file from attachment",
                "type": "string",
                "description": (
                    "Send an input item's binary attachment as the request body "
                    "(for upload/generation APIs). Overrides the JSON body when set."
                ),
            },
            {
                "name": "response_format",
                "label": "Response format",
                "type": "options",
                "default": "auto",
                "options": [
                    {"value": "auto", "label": "Automatic (JSON or text)"},
                    {"value": "binary", "label": "Binary file"},
                ],
            },
            {
                "name": "output_binary_property",
                "label": "Save file as",
                "type": "string",
                "default": "data",
                "description": "Attachment name to store the downloaded file under.",
                "display_options": {"show": {"response_format": ["binary"]}},
            },
            {
                "name": "on_error_status",
                "label": "On error status (4xx/5xx)",
                "type": "options",
                "default": "fail",
                "options": [
                    {"value": "fail", "label": "Fail the step"},
                    {"value": "continue", "label": "Continue"},
                ],
                "description": (
                    "Fail the step stops the run with the status and the start of the "
                    "response. Continue outputs the error response like any other, "
                    "for flows that branch on the status."
                ),
            },
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        items = ctx.input_items() or [Item()]
        outputs: list[Item] = []
        # Every request as it goes out (or, in a dry run,
        # would have), reported once at the end as the step's Sent record.
        sent = SentLog()
        # Fetched at most once per step, not per item: the credential is bound to
        # the step, and each read writes a decrypt-audit row.
        auth_headers: dict[str, str] | None = None
        for item in items:
            url = ctx.param("url", item=item)
            if not isinstance(url, str) or not url:
                raise ValueError("'url' must resolve to a non-empty string")
            method = str(ctx.param("method", item=item) or "GET").upper()
            if method not in _METHODS:
                raise ValueError(f"unsupported HTTP method {method!r}")
            headers = dict(ctx.param("headers", item=item) or {})
            request_url = _request_url(url, ctx.param("query", item=item))
            # A step saved before the param existed has none: that reads as fail
            # too, so every HTTP Request step gets the same default.
            on_error = str(ctx.param("on_error_status", item=item) or "fail").lower()
            if on_error not in _ON_ERROR_STATUS:
                raise ValueError(f"unsupported 'On error status' {on_error!r}")

            auth_mode = str(ctx.param("auth", item=item) or "none").lower()
            if auth_mode not in _AUTH_MODES:
                raise ValueError(f"unsupported authentication mode {auth_mode!r}")
            if auth_mode == "credential":
                if auth_headers is None:
                    auth_headers = await _credential_headers(ctx)
                _merge_auth(headers, auth_headers)

            # Egress: an input attachment becomes the raw request body (D
            # upload path). Its MIME rides Content-Type unless the caller set one.
            send_prop = ctx.param("binary_property", item=item)
            if send_prop:
                ref = require_binary(item, str(send_prop))
                data = await ctx.get_binary(ref)
                if not any(key.lower() == "content-type" for key in headers):
                    headers["Content-Type"] = ref.mime_type
                response = await send_or_dry_run(
                    ctx, sent, method, request_url, headers=headers, content=data
                )
            else:
                body = ctx.param("body", item=item)
                response = await send_or_dry_run(
                    ctx,
                    sent,
                    method,
                    request_url,
                    headers=headers,
                    json=body if body is not None else None,
                )
            if response is None:
                # A dry run: nothing went out, so there is no status,
                # header or body to report — the declared shape with
                # `status: "dry_run"`, and the request is in the Sent record.
                outputs.append(Item.model_validate({"json": dry_run_json(headers={}, body=None)}))
                continue

            # Checked before anything is stored, so a failed binary download
            # leaves no attachment behind.
            if response.status_code >= 400 and on_error == "fail":
                raise StepExecutionError(_error_status_message(response))

            # Ingress: store the response bytes and emit a ref, or parse as
            # before. The bytes are already size-capped by SafeHttpClient.
            if str(ctx.param("response_format", item=item) or "auto") == "binary":
                out_prop = str(ctx.param("output_binary_property", item=item) or "data")
                ref = await ctx.put_binary(response.content, _response_mime(response))
                outputs.append(
                    Item.model_validate(
                        {
                            "json": {
                                "status": response.status_code,
                                "headers": dict(response.headers),
                            },
                            "binary": {out_prop: ref},
                        }
                    )
                )
            else:
                content_type = response.headers.get("content-type", "")
                parsed: Any = response.json() if "json" in content_type else response.text
                outputs.append(
                    Item.model_validate(
                        {
                            "json": {
                                "status": response.status_code,
                                "headers": dict(response.headers),
                                "body": parsed,
                            }
                        }
                    )
                )
        sent.report(ctx)
        return {"main": outputs}
