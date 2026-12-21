"""Webhook ingress (`POST /webhook/{path}`, the webhook
role): the one public, unauthenticated trigger surface. Routes by the
`webhooks` path registry (RLS: the 0004 `app.webhook_path` policy makes
exactly the requested row readable before any workspace context exists),
persists the inbound request as the run's trigger items — auth headers
stripped — and starts the *published* flow version.

Respond modes (per the trigger node's `respond` param):
- `immediately` — 202 with the run id and a poll URL.
- `when_finished` — wait up to the flow's `sync_timeout_ms` for a terminal
  status and answer with the run's output; fall back to 202 + poll URL on
  timeout.

A `when_finished` flow that ran a **Respond to Webhook** step gets the response
that step authored — its status code, its headers, its body, with no Tamtree
envelope around it. A flow that ran none keeps the historical answer
byte for byte: `{"run_id", "status", "output"}` over the last step with an
output. Live integrations depend on that, so it is not negotiable.
"""

import asyncio
import hmac
import json
import logging
from typing import Any

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from tamtree_engine import TERMINAL_STATUSES, PipelineWorkflow, RunInput, trigger_input_key
from tamtree_engine.filtering import FilterOutcome, evaluate_item_filter
from tamtree_kernel.hooks import WorkspaceContext
from tamtree_kernel.ids import uuid7

from tamtree_server.db.tenant import set_app_setting
from tamtree_server.platform.api_errors import ApiError
from tamtree_server.platform.deps import IngressDepsDep, V1Deps, workspace_tx
from tamtree_server.platform.settings import Settings
from tamtree_server.runs.admission import check_budget, check_concurrency
from tamtree_server.runs.callback_delivery import verify as verify_signature
from tamtree_server.runs.events import TERMINAL_EVENTS
from tamtree_server.runs.run_admission import NewRun, RunAudit, admit_run, start_run
from tamtree_server.runs.store import CREW_TRIGGER_REFUSED, write_trigger_state
from tamtree_server.webhooks.capture import parse_body, record_delivery

__all__ = ["webhook_router"]

logger = logging.getLogger(__name__)

webhook_router = APIRouter()

# Inbound credentials never become run data (build rule): callers
# authenticate the *webhook*, not the flow's downstream steps.
STRIPPED_HEADERS = frozenset({"authorization", "cookie", "proxy-authorization", "x-api-key"})

# Respond to Webhook: the node's type key, and the key it stamps its
# `{status_code, headers, body}` envelope under on its first output item.
#
# Literals rather than an import from `tamtree_nodes`, deliberately, and for the
# same reason the engine spells `APPROVAL_NODE_TYPES` out: the node lives in a
# plugin distribution the kernel does not depend on, and `make kernel-smoke`
# boots this server with zero plugins installed. `test_webhook.py` asserts
# both against the node itself, so the two cannot drift in silence.
RESPOND_NODE_TYPE = "tamtree.respond_to_webhook"
RESPONSE_KEY = "_response"

# Headers an author may not set on the response. The RFC 9110 hop-by-hop set
# belongs to the connection, not to the message, and `content-length` is
# computed from the body we are about to send — letting either through would
# let a flow desynchronise the framing of its own reply.
HOP_BY_HOP_HEADERS = frozenset(
    {
        "connection",
        "content-length",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "trailers",
        "transfer-encoding",
        "upgrade",
    }
)

# Headers an author may not set because the reply is served on the studio's own
# origin (security sweep 2026-11-17). A flow choosing `Set-Cookie` could
# overwrite the studio session (login CSRF / fixation); choosing CSP, CORS,
# `Refresh` or `Service-Worker-Allowed` could loosen what the forced sandbox
# below takes away. Matched case-insensitively; the `*_PREFIXES` cover the
# `-Report-Only` CSP twin and every `Access-Control-*` header.
DENIED_RESPONSE_HEADERS = frozenset(
    {
        "set-cookie",
        "set-cookie2",
        "clear-site-data",
        "refresh",
        "service-worker-allowed",
        "x-content-type-options",
    }
)
DENIED_RESPONSE_HEADER_PREFIXES = ("content-security-policy", "access-control-")

# Forced on every authored reply, overriding anything the flow asked for. The
# sandbox gives an HTML body an opaque origin, so a `<script>` in it can reach
# neither the studio's cookie jar nor its same-origin API — this is what stops
# a Respond step from being stored or reflected XSS against every member who
# opens the link. JSON, XML and text replies are unaffected: API clients do not
# read CSP. Do not relax this without a separate webhook origin.
FORCED_RESPONSE_HEADERS = {
    "Content-Security-Policy": "sandbox; default-src 'none'",
    "X-Content-Type-Options": "nosniff",
}

# Status codes that must not carry a body (RFC 9110).
# A flow that asks for a 204 with content gets the 204 without it.
BODYLESS_STATUSES = frozenset({204, 304})

# What a serialized authored body may weigh. The ingress had no response cap at
# all before this — nothing else here reads a step output back to the caller —
# so this is a new number rather than a borrowed one, and 1 MB is generous for
# an API reply while keeping a runaway Aggregate out of a synchronous response.
MAX_RESPONSE_BYTES = 1024 * 1024


def _redacted_sample(item: dict[str, Any]) -> dict[str, Any]:
    """The stored `last_sample` for a webhook fire.

    `_trigger_item` has already dropped `STRIPPED_HEADERS` from the item the run
    receives, so this re-strip is a guard, not the strip: the sample is read
    back by the health API and the editor, and a future change to the item
    shape must not be able to turn auth material into stored, displayed data.
    """
    payload = dict(item.get("json") or {})
    headers = payload.get("headers")
    if isinstance(headers, dict):
        payload["headers"] = {
            name: value for name, value in headers.items() if name.lower() not in STRIPPED_HEADERS
        }
    return {"item": payload}


async def _record_fire(
    deps: V1Deps,
    workspace_id: str,
    trigger_id: str | None,
    *,
    status: str,
    sample: dict[str, Any] | None = None,
    error: str | None = None,
    filtered_delta: int = 0,
) -> None:
    """Record the fire on the trigger's health row — best-effort,
    its own transaction, swallowing every failure.

    By the time this runs the ingress has already admitted the run and started
    its workflow. Letting a health write 500 the response would tell the caller
    their delivery failed when it did not, and a well-behaved caller would then
    redeliver: observability must never rewrite the outcome it observes.
    """
    if trigger_id is None:
        return
    try:
        async with workspace_tx(deps, workspace_id) as conn:
            await write_trigger_state(
                conn,
                trigger_id,
                status=status,
                sample=sample,
                error=error,
                fired_delta=1 if status == "ok" else 0,
                filtered_delta=filtered_delta,
            )
    except Exception:
        logger.warning("webhook trigger_state health write failed", exc_info=True)


def _accepted(run_id: str, status: str) -> JSONResponse:
    return JSONResponse(
        {"run_id": run_id, "status": status, "poll_url": f"/v1/runs/{run_id}"},
        status_code=202,
    )


def _envelope(doc: Any) -> dict[str, Any] | None:
    """The `_response` a Respond to Webhook step stamped on its first `main`
    item, or None if the persisted document does not carry one. None means
    "nothing was authored" and the caller falls back to the historical
    envelope — a malformed document must never cost a live integration its
    reply."""
    if not isinstance(doc, dict):
        return None
    items = doc.get("main")
    if not isinstance(items, list) or not items:
        return None
    first = items[0]
    payload = first.get("json") if isinstance(first, dict) else None
    envelope = payload.get(RESPONSE_KEY) if isinstance(payload, dict) else None
    return envelope if isinstance(envelope, dict) else None


def _authored_status(raw: Any) -> int:
    """100..599, or 200. Clamped rather than trusted: `status_code` is an
    expression an author wrote, so it can resolve to anything at all, and a
    number outside the HTTP range would fail deep inside the ASGI server where
    the caller learns nothing."""
    if isinstance(raw, bool) or not isinstance(raw, int | float | str):
        return 200
    try:
        code = int(raw)
    except (TypeError, ValueError):
        return 200
    return code if 100 <= code <= 599 else 200


def _authored_headers(raw: Any) -> dict[str, str]:
    """The author's headers, minus the ones that must not cross this boundary.

    Header names and values are flow data reaching an HTTP response, so a CR or
    LF in either is response splitting — refused here the way `render_template`
    refuses a newline in a rendered header. Dropped and logged rather than
    failing the whole reply: the caller still gets the status and body the flow
    decided, and the author gets a line naming the header."""
    headers: dict[str, str] = {}
    if not isinstance(raw, dict):
        return headers
    for key, value in raw.items():
        name, text_value = str(key), str(value)
        if any(char in name or char in text_value for char in "\r\n"):
            logger.warning("webhook response header %r dropped: it contains a newline", name)
            continue
        lowered = name.lower()
        if lowered in HOP_BY_HOP_HEADERS:
            logger.warning("webhook response header %r dropped: the connection owns it", name)
            continue
        if lowered in DENIED_RESPONSE_HEADERS or lowered.startswith(
            DENIED_RESPONSE_HEADER_PREFIXES
        ):
            logger.warning(
                "webhook response header %r dropped: it would act on the studio origin", name
            )
            continue
        try:  # latin-1 is what an ASGI server can put on the wire
            f"{name}{text_value}".encode("latin-1")
        except UnicodeEncodeError:
            logger.warning("webhook response header %r dropped: it is not latin-1", name)
            continue
        headers[name] = text_value
    return headers


def _authored_response(envelope: dict[str, Any], run_id: str) -> Response:
    """The authored reply: the flow's own status, headers and body, with
    no Tamtree envelope around them. That absence is the whole point — a
    webhook that cannot answer `404 {"error": "unknown order"}` is not an
    API.

    It is served on the studio origin, so the flow's headers are filtered
    (`_authored_headers`) and `FORCED_RESPONSE_HEADERS` are laid over them on
    every branch, bodyless ones included."""
    status = _authored_status(envelope.get("status_code"))
    headers = {**_authored_headers(envelope.get("headers")), **FORCED_RESPONSE_HEADERS}
    body = envelope.get("body")
    if body is None or status in BODYLESS_STATUSES or status < 200:
        return Response(status_code=status, headers=headers)
    content = body.encode("utf-8") if isinstance(body, str) else json.dumps(body).encode("utf-8")
    if len(content) > MAX_RESPONSE_BYTES:
        # Loud, not truncated: half a JSON document is not a smaller answer,
        # it is an invalid one, and falling back to the old envelope would
        # hand the caller a different contract without telling anybody.
        raise ApiError(
            500,
            "internal",
            "the flow's authored response is too large to return synchronously",
            detail={"run_id": run_id, "bytes": len(content), "limit": MAX_RESPONSE_BYTES},
        )
    # The node sets a content-type from the body kind, so this only fires for a
    # hand-written definition; an explicit header always wins (Starlette's
    # `init_headers` skips `media_type` when the dict already names one).
    typed = any(name.lower() == "content-type" for name in headers)
    return Response(
        content=content,
        status_code=status,
        headers=headers,
        media_type=None if typed else "application/json",
    )


async def _run_status(deps: V1Deps, workspace_id: str, run_id: str) -> str:
    async with workspace_tx(deps, workspace_id) as conn:
        status = (
            await conn.execute(text("SELECT status FROM runs WHERE id = :id"), {"id": run_id})
        ).scalar_one()
    return str(status)


async def _wait_terminal(deps: V1Deps, workspace_id: str, run_id: str, timeout_ms: int) -> bool:
    """Sync wait, workspace-scoped (the run lives in the webhook's
    workspace, not `deps.workspace_id`). Mirrors `/v1`'s wait: check
    Postgres, then follow the event stream (replay-from-0 closes the
    subscribe race by construction)."""
    if timeout_ms <= 0 or deps.events is None:
        return False
    try:
        async with asyncio.timeout(timeout_ms / 1000):
            if await _run_status(deps, workspace_id, run_id) in TERMINAL_STATUSES:
                return True
            async for _entry_id, event in deps.events.subscribe(run_id):
                if event.event in TERMINAL_EVENTS:
                    return True
    except TimeoutError:
        return False
    return await _run_status(deps, workspace_id, run_id) in TERMINAL_STATUSES


#: How long an ingress filter may take before the delivery is dropped. The
#: evaluator's own budgets make a runaway expression rare; this is the backstop
#: that keeps one from holding a request, since the filter reads caller input.
FILTER_TIMEOUT_S = 2.0


async def _judge(filter_expr: str, payload: Any) -> FilterOutcome:
    """`evaluate_item_filter`, off the event loop and under a deadline.

    A filter that times out **fails closed** — the one exception to the
    documented fail-open behaviour. Fail-open exists so a broken expression
    never loses an event; a slow one is a different case, because the
    payload (not the author) chose to make it slow, and passing it would
    hand a caller a way to both stall the filter and get past it."""
    if not filter_expr.strip():
        return FilterOutcome(passes=True)
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(evaluate_item_filter, filter_expr, payload), FILTER_TIMEOUT_S
        )
    except TimeoutError:
        return FilterOutcome(
            passes=False,
            error="this trigger's filter took too long to check, so the delivery was dropped",
        )


def _max_body_bytes(request: Request) -> int:
    settings: Settings = getattr(request.app.state, "settings", None) or Settings()
    return int(settings.webhook_max_body_bytes)


async def _read_body(request: Request) -> bytes:
    """The delivery's body, never more than `webhook_max_body_bytes`.

    A declared `Content-Length` over the cap is refused before anything is
    read; a chunked (or lying) body is counted as it streams and cut off at
    the cap, so an oversized request never sits in memory whole. The result is
    kept on `request.state` — the signature check and the item both need the
    exact bytes, and the stream can be read only once."""
    cached: bytes | None = getattr(request.state, "webhook_body", None)
    if cached is not None:
        return cached
    cap = _max_body_bytes(request)
    too_large = ApiError(
        413, "payload_too_large", f"the request body is too large (the limit is {cap} bytes)"
    )
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > cap:
        raise too_large
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > cap:
            raise too_large
        chunks.append(chunk)
    body = b"".join(chunks)
    request.state.webhook_body = body
    return body


SENDER_REFUSED = "a delivery failed the sender check (missing or wrong signature)"


async def _sender_verified(
    request: Request, deps: V1Deps, workspace_id: str, config: dict[str, Any]
) -> bool:
    """The trigger's `verify` mode against this request.

    `hmac_sha256` is the outbound callbacks' recipe run in reverse, so
    one sender library signs both directions: `X-Tamtree-Timestamp` plus
    `X-Tamtree-Signature: sha256=HMAC(secret, "<ts>." + body)`, with the same
    five-minute replay window. `shared_secret` compares `X-Tamtree-Secret` in
    constant time, for senders that can set a header but not sign."""
    mode = config.get("verify") or "none"
    if mode == "none":
        return True
    refs = config.get("credentials") or {}
    credential_id = refs.get("webhook_secret") if isinstance(refs, dict) else None
    if not credential_id:
        return False  # verification on, no secret: refuse rather than fall open
    from tamtree_server.credentials.api import _provider

    try:
        data = await _provider(deps).get(workspace_id, str(credential_id))
    except Exception:
        logger.warning("webhook signing secret could not be read", exc_info=True)
        return False
    secret = str((data or {}).get("secret") or "")
    if not secret:
        return False
    if mode == "shared_secret":
        presented = request.headers.get("x-tamtree-secret") or ""
        return hmac.compare_digest(presented.encode(), secret.encode())
    if mode == "hmac_sha256":
        body = await _read_body(request)
        return verify_signature(
            secret,
            timestamp=request.headers.get("x-tamtree-timestamp") or "",
            signature=request.headers.get("x-tamtree-signature") or "",
            body=body,
        )
    return False  # an unknown mode is a misconfiguration, never a pass


async def _trigger_item(request: Request) -> dict[str, Any]:
    raw = await _read_body(request)
    body: Any
    try:
        body = json.loads(raw) if raw else None
    except ValueError:
        body = raw.decode("utf-8", errors="replace")
    headers = {
        name.lower(): value
        for name, value in request.headers.items()
        if name.lower() not in STRIPPED_HEADERS
    }
    return {
        "json": {"headers": headers, "query": dict(request.query_params), "body": body},
        "binary": None,
    }


async def _admit_run(
    deps: V1Deps,
    *,
    workspace_id: str,
    flow_id: str,
    flow: Any,
    path: str,
    run_id: str,
    input_ref: str,
    idempotency_key: str | None,
) -> tuple[str, str] | None:
    """Admit and insert the webhook run in one workspace-scoped transaction:
    budget gate (402), concurrency gate (429), then the run row + audit.
    Returns the original run's (id, status) when a concurrent redelivery won the
    idempotency race, None when this delivery's run was inserted. Raises the
    gates' `ApiError` — the caller records `skipped` health around it."""
    async with workspace_tx(deps, workspace_id) as conn:
        await check_budget(conn, workspace_id)  # 402 before the INSERT
        await check_concurrency(conn, workspace_id)  # 429, same transaction as the INSERT
        try:
            async with conn.begin_nested():  # keep the outer tx usable on conflict
                #  run trigger, atomic with the run row (inside the nested
                # block so a racing duplicate rolls it back too). The caller is
                # anonymous by design — the webhook path itself is the principal.
                await admit_run(
                    conn,
                    NewRun(
                        id=run_id,
                        workspace_id=workspace_id,
                        flow_id=flow_id,
                        flow_version=int(flow.version),
                        trigger_type="webhook",
                        input_ref=input_ref,
                        idempotency_key=idempotency_key,
                    ),
                    audit=RunAudit(
                        ctx=WorkspaceContext(
                            workspace_id=workspace_id,
                            principal=f"webhook:{path}",
                            role=None,
                            scopes=[],
                        ),
                        metadata={"path": path},
                    ),
                )
        except IntegrityError:  # concurrent redelivery raced us: hand back the original
            original = (
                await conn.execute(
                    text(
                        "SELECT id, status FROM runs"
                        " WHERE workspace_id = :ws AND idempotency_key = :key"
                    ),
                    {"ws": workspace_id, "key": idempotency_key},
                )
            ).first()
            if original is None:
                raise
            return (str(original.id), str(original.status))
    return None


@webhook_router.post("/webhook/{path}")
async def receive_webhook(path: str, request: Request, deps: IngressDepsDep) -> Response:  # noqa: C901, PLR0912
    if deps.object_store is None:
        raise ApiError(500, "internal", "object store is unavailable")
    if deps.temporal is None:
        raise ApiError(500, "internal", "temporal is unavailable")

    not_found = ApiError(404, "not_found", "no webhook is registered at this path")
    async with deps.db.begin() as conn:
        await set_app_setting(conn, "webhook_path", path)
        hook = (
            await conn.execute(
                text("SELECT workspace_id, flow_id FROM webhooks WHERE path = :path"),
                {"path": path},
            )
        ).first()
    if hook is None:
        raise not_found
    workspace_id, flow_id = str(hook.workspace_id), str(hook.flow_id)

    async with workspace_tx(deps, workspace_id) as conn:
        flow = (
            await conn.execute(
                text(
                    "SELECT f.task_queue, f.sync_timeout_ms, f.is_active, f.flow_type, v.version"
                    " FROM flows f JOIN flow_versions v ON v.id = f.active_version_id"
                    " WHERE f.id = :id"
                ),
                {"id": flow_id},
            )
        ).first()
        if flow is None or not flow.is_active:
            raise not_found  # registrations are deleted on deactivate; belt and braces
        trigger_rows = (
            await conn.execute(
                text("SELECT id, config FROM triggers WHERE flow_id = :id AND type = 'webhook'"),
                {"id": flow_id},
            )
        ).all()
    respond = "immediately"
    trigger_id: str | None = None
    idempotency_header: str | None = None
    filter_expr = ""
    trigger_config: dict[str, Any] = {}
    for row in trigger_rows:
        config = row.config or {}
        if config.get("path") == path:
            trigger_config = config
            respond = config.get("respond") or "immediately"
            trigger_id = str(row.id)
            header = config.get("idempotency_header")
            idempotency_header = header if isinstance(header, str) and header.strip() else None
            filter_expr = str(config.get("filter") or "")

    # The sender check comes first — before the redelivery lookup, the
    # filter, the stored sample or any run — so an unsigned request learns
    # nothing and costs the workspace nothing but this refusal.
    if not await _sender_verified(request, deps, workspace_id, trigger_config):
        await _record_fire(deps, workspace_id, trigger_id, status="refused", error=SENDER_REFUSED)
        raise ApiError(401, "unauthorized", "the webhook signature is missing or invalid")

    if str(flow.flow_type) == "crew":
        # Belt-and-braces: a published crew cannot register a webhook
        # (validate_flow forbids it), so this only fires for an out-of-band row.
        # Refuse before any run/object write and record it on the health row —
        # never start a PipelineWorkflow the crew has no shape to run.
        await _record_fire(
            deps, workspace_id, trigger_id, status="refused", error=CREW_TRIGGER_REFUSED
        )
        raise not_found

    # Stripe-style redelivery. When the trigger names an idempotency
    # header and the caller sends it, key the run on the (trigger, value) pair —
    # trigger-scoped, so the same value across workspaces stays two runs.
    idempotency_key: str | None = None
    if idempotency_header and trigger_id is not None:
        header_value = request.headers.get(idempotency_header)
        if header_value:
            idempotency_key = f"whk-{trigger_id}-{header_value}"

    if idempotency_key is not None:
        # A duplicate returns the *original* run in the normal envelope — the
        # caller cannot tell it was a redelivery, and no second run starts.
        async with workspace_tx(deps, workspace_id) as conn:
            original = (
                await conn.execute(
                    text(
                        "SELECT id, status FROM runs"
                        " WHERE workspace_id = :ws AND idempotency_key = :key"
                    ),
                    {"ws": workspace_id, "key": idempotency_key},
                )
            ).first()
        if original is not None:
            return _accepted(str(original.id), str(original.status))

    item = await _trigger_item(request)

    # Judge the request before spending anything on it — no run row, no
    # object write, no workflow. The filter reads the item's `json` payload,
    # which is what `$json` means to every other expression, rather than
    # the item envelope around it. A filtered delivery is a success from the
    # caller's side — we received it and decided it was not interesting — so it
    # answers 200, not 202: there is no run to poll for.
    verdict = await _judge(filter_expr, item["json"])
    if not verdict.passes:
        await _record_fire(deps, workspace_id, trigger_id, status="filtered", filtered_delta=1)
        return JSONResponse({"filtered": True}, status_code=200)

    run_id = str(uuid7())
    input_ref = trigger_input_key(workspace_id, run_id)
    await deps.object_store.put_json(input_ref, {"main": [item]})
    duplicate: tuple[str, str] | None = None
    try:
        duplicate = await _admit_run(
            deps,
            workspace_id=workspace_id,
            flow_id=flow_id,
            flow=flow,
            path=path,
            run_id=run_id,
            input_ref=input_ref,
            idempotency_key=idempotency_key,
        )
    except ApiError as gate:
        # A budget/quota rejection has an HTTP surface (the 402/429
        # this re-raises) — but the *caller* sees that, not the flow's author.
        # Mirror the schedule/poll paths' `skipped` so the health panel stops
        # reading "Working" while every delivery is being turned away. Recorded
        # after the rolled-back admission tx, never inside it.
        if gate.status in (402, 429):
            await _record_fire(deps, workspace_id, trigger_id, status="skipped")
        raise
    if duplicate is not None:
        return _accepted(*duplicate)
    await start_run(
        deps.temporal,
        PipelineWorkflow.run,
        RunInput(
            run_id=run_id,
            flow_id=flow_id,
            flow_version=int(flow.version),
            workspace_id=workspace_id,
        ),
        run_id=run_id,
        task_queue=str(flow.task_queue),
    )
    # The fire is committed and started: record it before answering, on both
    # respond modes (`when_finished` blocks for the run below, and health is
    # about the *fire*, not the run's outcome — runs have their own surface).
    # `verdict.error` carries a broken filter's message: the item was let
    # through (fail open), and this is what makes the mistake findable.
    await _record_fire(
        deps,
        workspace_id,
        trigger_id,
        status="ok",
        sample=_redacted_sample(item),
        error=verdict.error,
    )

    if respond != "when_finished":
        return _accepted(run_id, "queued")

    finished = await _wait_terminal(deps, workspace_id, run_id, int(flow.sync_timeout_ms))
    async with workspace_tx(deps, workspace_id) as conn:
        run = (
            await conn.execute(
                text("SELECT status, error FROM runs WHERE id = :id"), {"id": run_id}
            )
        ).first()
        # The EARLIEST respond step wins, not the last. A flow may reach
        # two of them on two branches, and "whichever sorted last" is exactly
        # the coin flip this node exists to remove — ascending step_index is a
        # rule an author can predict from the canvas.
        authored = (
            await conn.execute(
                text(
                    "SELECT output_ref FROM run_steps WHERE run_id = :id"
                    " AND node_type = :node_type AND output_ref IS NOT NULL"
                    " ORDER BY step_index ASC LIMIT 1"
                ),
                {"id": run_id, "node_type": RESPOND_NODE_TYPE},
            )
        ).first()
        last_step = (
            await conn.execute(
                text(
                    "SELECT output_ref FROM run_steps WHERE run_id = :id"
                    " AND output_ref IS NOT NULL ORDER BY step_index DESC LIMIT 1"
                ),
                {"id": run_id},
            )
        ).first()
    if not finished or run is None:
        # Unchanged by the respond node: the run has not reached a terminal
        # status, so there is nothing to serve yet even if the step already ran.
        return _accepted(run_id, str(run.status) if run is not None else "queued")
    if authored is not None and authored.output_ref:
        envelope = _envelope(await deps.object_store.get_json(str(authored.output_ref)))
        if envelope is not None:
            # Ahead of the status check on purpose. The step ran, so the flow
            # decided its answer; a node that failed *after* that does not
            # retract it, and turning the author's 201 into a 500 would make
            # the response depend on work the caller was never waiting for.
            return _authored_response(envelope, run_id)
    if str(run.status) != "succeeded":
        raise ApiError(
            500,
            "internal",
            "the flow run failed",
            detail={"run_id": run_id, "status": str(run.status), "error": run.error},
        )
    output: list[Any] = []
    if last_step is not None and last_step.output_ref:
        doc = await deps.object_store.get_json(str(last_step.output_ref))
        if isinstance(doc, dict):
            output = [item.get("json") for item in doc.get("main", [])]
    return JSONResponse({"run_id": run_id, "status": "succeeded", "output": output})


@webhook_router.post("/webhook/test/{token}")
async def receive_test_capture(token: str, request: Request, deps: IngressDepsDep) -> Response:
    """ "listen for a test event": catch one delivery, start nothing.

    A deliberately separate path from the live ingress above. This one exists
    while a flow is still a **draft** — which is the whole point, since the
    author is describing a payload in order to build the steps that read it —
    and it therefore must never start a run: there is no published version to
    run, and a half-built flow reachable from a public URL is not a feature.

    Answers 200 for a stored delivery, 404 for a token that is unknown,
    expired, or has already caught one. A sender needs to see success to
    consider the delivery made; it must not see success for a payload nobody
    kept. `webhook_capture.py` holds the arming window and the storage rules.
    """
    gone = ApiError(404, "not_found", "this test URL is not listening")
    async with deps.db.begin() as conn:
        # The 0090 escape hatch, mirroring 0004's for the live ingress: this
        # setting makes exactly the one requested row readable before any
        # workspace context exists.
        await set_app_setting(conn, "webhook_capture_token", token)
        row = (
            await conn.execute(
                text("SELECT workspace_id FROM webhook_captures WHERE token = :token"),
                {"token": token},
            )
        ).first()
    if row is None:
        raise gone
    workspace_id = str(row.workspace_id)

    body = await _read_body(request)
    content_type = request.headers.get("content-type")
    payload = parse_body(body, content_type)
    async with workspace_tx(deps, workspace_id) as conn:
        stored = await record_delivery(
            conn,
            workspace_id=workspace_id,
            token=token,
            payload=payload,
            headers=dict(request.headers),
            content_type=content_type,
        )
    if not stored:
        raise gone
    return JSONResponse({"ok": True, "captured": True}, status_code=200)
