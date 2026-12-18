"""Cloud Function node — run heavy or custom code in the user's own cloud.

`tamtree.cloud_function` calls a function the user runs in *their* account (a
Lambda, a Cloud Run service, an Azure Function, any HTTPS endpoint) and turns
its reply into items. The provider owns the isolation boundary and the user
owns the bill, so this is an ordinary activity step: no `ToolRuntime`, no
sandbox. What the node owns is predictability — one envelope every function
sees, one set of ceilings checked before anything is sent, and one sentence per
failure that names the function and what to change.

**Envelope mode** sends the same `items` / `inputs` / `variables` a Code step
and an App receive (`EnvelopeRequest`, v1) and reads an `EnvelopeResponse`
back, leniently: a bare JSON array is the items, and an item without a `json`
key is wrapped in one. **Raw mode** sends the mapped body as-is, so a function
written for something else works unchanged.

**Every refusal is classified** through the two SDK seams. A configuration the
author must edit — no connection, a missing permission, a request too large —
is a `NodeConfigurationError` and is never retried. A call that ran into
trouble — the function failed, the platform throttled, the network dropped —
is a `StepExecutionError`, and the step's own retry setting decides.

**Long jobs suspend the step** (step suspension). With *Wait for: A
callback*, the envelope carries a single-use `callback.url`; the function (or
whatever it hands the job to) POSTs its result there, and the step finishes in
`resume`. With *Wait for: Polling*, the provider's 202 + status URL is parked,
and `poll` checks it on a growing schedule. Either way the step holds no worker
while it waits, up to *Give up after*. One suspension belongs to one step, so a
long job is always one call with all the items.
"""

import asyncio
import hashlib
import json
import mimetypes
import uuid
from collections.abc import Callable, Mapping
from typing import Any, ClassVar, override

import httpx
from pydantic import ValidationError
from tamtree_plugin_sdk import (
    SYNC_CEILING_S,
    Accepted,
    AwsCredentials,
    BinaryRef,
    CallbackWait,
    EnvelopeBinary,
    EnvelopeCallback,
    EnvelopeDescribeRequest,
    EnvelopeDescription,
    EnvelopeError,
    EnvelopeFinding,
    EnvelopeItem,
    EnvelopeRequest,
    EnvelopeResponse,
    EnvelopeRun,
    ExecutionContext,
    FunctionConnection,
    FunctionNotFound,
    FunctionProvider,
    FunctionRef,
    FunctionReply,
    FunctionReplyTooLarge,
    FunctionRequestTooLarge,
    FunctionTrustError,
    IdentityUnavailable,
    Invocation,
    Item,
    Node,
    NodeConfigurationError,
    NodeManifest,
    PollHandle,
    PollOutcome,
    PollWait,
    ResumeEvent,
    S3Source,
    StepExecutionError,
    UrlSource,
    binary_source_key,
    source_signature,
)
from tamtree_plugin_sdk.contract import validate_schema
from tamtree_plugin_sdk.functions import FunctionError, FunctionMisconfigured

from tamtree_nodes._support import node_manifest
from tamtree_nodes.code import build_inputs
from tamtree_nodes.functions.aws_identity import aws_credentials_for
from tamtree_nodes.functions.aws_lambda import LAMBDA_REGIONS

__all__ = ["CloudFunctionNode", "describe_function", "parse_reply"]

#: What a step may wait for. A provider may offer fewer (`limits()`).
_WAIT_MODES = ("result", "callback", "polling", "nothing")
_LONG_JOB = ("callback", "polling")
_CHECK_MODES = ("off", "before", "only")
_DESCRIBE_TIMEOUT_S = 15.0
_MAX_WAIT_DEFAULT_S = 3600.0
_MAX_WAIT_CAP_S = 7 * 24 * 3600
_MAX_CONCURRENCY = 32
_EXCERPT = 300


class CloudFunctionNode(Node):
    """Registered as `tamtree.cloud_function`."""

    name: ClassVar[str] = "tamtree.cloud_function"
    manifest: ClassVar[NodeManifest] = node_manifest(
        name="tamtree.cloud_function",
        display_name="Cloud Function",
        # Step Workbench: the function may do anything, and only it knows
        # what. No dry run: in a test it is mocked or allowed live. (It still
        # sees `run.mode = "test"` when it is allowed.)
        side_effecting=True,
        description=(
            "Calls a function in your own cloud account — AWS Lambda or any HTTPS "
            "endpoint today, Google Cloud Run and Azure Functions next — and turns its "
            "reply into items. The function sees `items`, `inputs` and `variables`, "
            "the same shape a Code step sees."
        ),
        category="Flow",
        # One slot per connection type a provider accepts; the step binds the
        # one its provider needs, and `_StepConnection.bind` picks it up.
        credentials=[
            {"type": "https_function", "required": False},
            {"type": "aws_role", "required": False},
            {"type": "aws_sigv4", "required": False},
        ],
        params=[
            {
                "name": "provider",
                "label": "Where it runs",
                "type": "options",
                "default": "https",
                "options": [
                    {"value": "https", "label": "HTTPS endpoint"},
                    {"value": "aws_lambda", "label": "AWS Lambda"},
                ],
            },
            {
                # A list, not a text box (spec): the regions botocore knows
                # Lambda in are the only ones the provider accepts anyway
                # (`AwsLambdaProvider._region`). The panel keeps its fx toggle
                # for a region that comes from data.
                "name": "region",
                "label": "Region",
                "type": "options",
                "default": "",
                "options": [
                    {"value": "", "label": "Connection's default"},
                    *({"value": region, "label": region} for region in LAMBDA_REGIONS),
                ],
                "display_options": {"show": {"provider": ["aws_lambda"]}},
            },
            {
                "name": "function",
                "label": "Function",
                "type": "string",
                "default": "",
                "description": (
                    "On AWS Lambda, the function's name: pick one the connection can "
                    "see, or type one it can call. On an HTTPS endpoint, leave blank to "
                    "call the connection's URL, or add a path such as /resize. Calls "
                    "only ever go to the connection's own host."
                ),
            },
            {
                "name": "mode",
                "label": "Send",
                "type": "options",
                "default": "envelope",
                "options": [
                    {"value": "envelope", "label": "Items, inputs and variables"},
                    {"value": "raw", "label": "A body I build"},
                ],
                "description": (
                    "Items, inputs and variables is the shape a Code step sees. "
                    "Choose a body you build for a function written for something else."
                ),
            },
            {
                # Labelled and described as the Code and App nodes' are: the
                # same binding, resolved by the same engine at the same moment.
                "name": "input_data",
                "label": "Inputs",
                "type": "collection",
                "default": [],
                "display_options": {"show": {"mode": ["envelope"]}},
                "description": (
                    "Tamtree works these out before the call, then sends them. The "
                    "function just reads the value."
                ),
            },
            {
                "name": "body",
                "label": "Body",
                "type": "json",
                "default": {},
                "display_options": {"show": {"mode": ["raw"]}},
            },
            {
                # The check-only call. Envelope only — a body you build
                # has nowhere to carry the flag.
                "name": "check_first",
                "label": "Check first",
                "type": "options",
                "default": "off",
                "options": [
                    {"value": "off", "label": "No"},
                    {"value": "before", "label": "Check, then run"},
                    {"value": "only", "label": "Only check"},
                ],
                "display_options": {"show": {"mode": ["envelope"]}},
                "description": (
                    "Ask the function to check its input before the real work, "
                    "and stop at the first error it finds. Only check passes the "
                    "items on unchanged. The function must support it."
                ),
            },
            {
                # What the function says it takes, from its `describe`
                # answer (or typed by hand). Descriptive: the panel warns about
                # an expected input that Inputs doesn't send; nothing enforces it.
                "name": "input_schema",
                "label": "Inputs it expects",
                "type": "json",
                "display_options": {"show": {"mode": ["envelope"]}},
                "description": (
                    "Filled in when you ask the function to describe itself, or "
                    "when you run the step and this is empty."
                ),
            },
            {
                # The shape of one returned item. `output_schema` is the
                # slot `step_contract` reads, so later steps offer these fields
                # before a run, and a run that disagrees is reported as drift.
                "name": "output_schema",
                "label": "Returned items — expected shape",
                "type": "json",
                "display_options": {"show": {"mode": ["envelope"]}},
                "description": (
                    "The fields later steps can offer from this one, before it has run."
                ),
            },
            {
                # A reply's `binary` becomes attachments a later step
                # reads as files. With this set, an entry that names an `s3`
                # location is read from there with this connection — a lasting
                # reference — rather than through its link, which expires.
                "name": "files_connection",
                "label": "Files connection",
                "type": "credential",
                "display_options": {"show": {"mode": ["envelope"]}},
                "description": (
                    "An AWS role made for Storage, or AWS S3 keys, that can read the "
                    "files the function returns. Leave empty to download them by link."
                ),
            },
            {
                "name": "files_link_minutes",
                "label": "File links last (minutes)",
                "type": "number",
                "default": 15,
                "max_value": 7 * 24 * 60,
                "display_options": {"show": {"mode": ["envelope"]}},
                "description": (
                    "How long the function can download each attached file. Up to 60 "
                    "minutes for a file read through an AWS role."
                ),
            },
            {
                "name": "fetch_files",
                "label": "Fetch reply files",
                "type": "options",
                "default": "when_read",
                "options": [
                    {"value": "when_read", "label": "When a step reads them"},
                    {"value": "right_away", "label": "Right away"},
                ],
                "display_options": {"show": {"mode": ["envelope"]}},
                "description": (
                    "With 'When a step reads them', a file is copied into Tamtree only "
                    "if a later step uses it. With 'Right away', every file is copied "
                    "before this step finishes, for links that expire quickly."
                ),
            },
            {
                "name": "wait_for",
                "label": "Wait for",
                "type": "options",
                "default": "result",
                "options": [
                    {"value": "result", "label": "The result"},
                    {"value": "callback", "label": "A callback when it finishes"},
                    {"value": "polling", "label": "Polling until it finishes"},
                    {"value": "nothing", "label": "Nothing (start it and move on)"},
                ],
            },
            {
                "name": "timeout_s",
                "label": "Timeout (seconds)",
                "type": "number",
                "default": 60,
                # 300 s, whatever the cloud allows: a sync call is idle for as
                # long as the function runs, and common network paths drop an
                # idle connection at 350 s (`SYNC_CEILING_S`).
                "max_value": SYNC_CEILING_S,
                "display_options": {"show": {"wait_for": ["result"]}},
                "description": (
                    "Up to 300 seconds (5 minutes). For a longer job, wait for a callback "
                    "or poll instead."
                ),
            },
            {
                "name": "max_wait_s",
                "label": "Give up after (seconds)",
                "type": "number",
                "default": _MAX_WAIT_DEFAULT_S,
                "max_value": _MAX_WAIT_CAP_S,
                "display_options": {"show": {"wait_for": list(_LONG_JOB)}},
                "description": (
                    "How long the step waits for the job to finish. Nothing runs on "
                    "Tamtree while it waits."
                ),
            },
            {
                "name": "batch",
                "label": "Calls",
                "type": "options",
                "default": "per_run",
                "options": [
                    {"value": "per_run", "label": "One call with all items"},
                    {"value": "per_item", "label": "One call per item"},
                ],
            },
            {
                "name": "max_concurrency",
                "label": "Calls at once",
                "type": "number",
                "default": 4,
                "max_value": _MAX_CONCURRENCY,
                "display_options": {"show": {"batch": ["per_item"]}},
            },
            {
                "name": "max_invocations",
                "label": "Most calls per run",
                "type": "number",
                "default": 100,
                "description": (
                    "A guard for your bill: the step refuses to start more calls than "
                    "this in one run."
                ),
            },
        ],
        # (review): refused at save, and again when the step runs.
        constraints=[
            {
                "when": {"batch": ["per_item"], "wait_for": list(_LONG_JOB)},
                "message": (
                    "A step that waits for a callback or polls makes one call with all "
                    "its items. Set Calls to 'One call with all items'."
                ),
            },
            {
                "when": {"mode": ["raw"], "wait_for": ["callback"]},
                "message": (
                    "A body you build has no envelope to carry the callback URL. Wait for "
                    "nothing here, and add a Wait step set to 'Until a webhook is called' "
                    "with {{ $execution.resume_url }} in this body."
                ),
            },
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:  # noqa: C901
        provider_name = str(ctx.param("provider") or "https")
        provider = ctx.function_provider(provider_name)
        if provider is None:
            raise NodeConfigurationError(
                f"Cloud Function: the {provider_name!r} provider is not installed on this Tamtree."
            )
        conn = await _StepConnection.bind(ctx, provider)
        limits = provider.limits()

        wait = str(ctx.param("wait_for") or "result")
        if wait not in _WAIT_MODES or wait not in limits.wait_modes:
            raise NodeConfigurationError(
                f"Cloud Function: waiting for {wait!r} is not available here; choose "
                "the result, or nothing."
            )
        timeout_s = _number(ctx, "timeout_s", default=60)
        if not 0 < timeout_s <= limits.sync_max_s:
            raise NodeConfigurationError(
                f"Cloud Function: the timeout is {timeout_s:g} s; this provider waits "
                f"at most {limits.sync_max_s} s for a result."
            )

        items = ctx.input_items() or [Item()]
        per_item = str(ctx.param("batch") or "per_run") == "per_item"
        mode = str(ctx.param("mode") or "envelope")
        if wait in _LONG_JOB:
            if per_item:
                raise NodeConfigurationError(
                    "Cloud Function: a step that waits for a callback or polls makes one "
                    "call with all its items. Set Calls to 'One call with all items'."
                )
            if mode == "raw" and wait == "callback":
                raise NodeConfigurationError(
                    "Cloud Function: a body you build has no envelope to carry the callback "
                    "URL. Wait for nothing, and add a Wait step set to 'Until a webhook is "
                    "called'."
                )
        batches = [[item] for item in items] if per_item else [items]
        cap = int(_number(ctx, "max_invocations", default=100))
        if len(batches) > cap:
            raise NodeConfigurationError(
                f"Cloud Function: this step would make {len(batches)} calls, and its "
                f"limit is {cap}. Raise 'Most calls per run', or send one call with "
                "all items."
            )

        ref = FunctionRef(
            name=str(ctx.param("function") or "").strip(),
            region=str(ctx.param("region") or "").strip() or None,
        )
        check = str(ctx.param("check_first") or "off") if mode == "envelope" else "off"
        if check not in _CHECK_MODES:
            raise NodeConfigurationError(f"Cloud Function: 'Check first' is {check!r}.")
        if wait in _LONG_JOB:
            checked: list[dict[str, Any]] = []
            if check != "off":
                checked = await _check(ctx, provider, conn, ref, items, 0, timeout_s)
            if check == "only":
                return {"main": items}
            return await _start_long_job(
                ctx, provider_name, provider, conn, ref, items, mode, wait, timeout_s, checked
            )
        concurrency = max(1, min(int(_number(ctx, "max_concurrency", default=4)), _MAX_CONCURRENCY))
        gate = asyncio.Semaphore(concurrency if per_item else 1)

        async def one(index: int, batch: list[Item]) -> list[Item]:
            checked: list[dict[str, Any]] = []
            if check != "off":
                async with gate:
                    checked = await _check(ctx, provider, conn, ref, batch, index, timeout_s)
                if check == "only":
                    return batch
            if mode == "raw":
                body = _raw_body(ctx, batch)
                key = _idempotency_key(ctx, index, body)
            else:
                key = _idempotency_key(ctx, index, _items_content(batch))
                body = await _envelope_body(ctx, batch, key)
            call = Invocation(
                body=body,
                idempotency_key=key,
                wait="nothing" if wait == "nothing" else "result",
                timeout_s=timeout_s,
                # Raw mode has no envelope to carry `run.mode`; this is the
                # provider's copy of the same fact.
                test=ctx.run_mode() == "test",
            )
            async with gate:
                result = await _invoke(provider, conn, ref, call)
            if isinstance(result, Accepted | PollHandle):
                return batch  # started, not awaited: the items move on unchanged
            return await _fetch_now(ctx, _items_from(ctx, result, mode, ref, already=checked))

        results = await asyncio.gather(*(one(i, batch) for i, batch in enumerate(batches)))
        return {"main": [item for chunk in results for item in chunk]}

    async def resume(self, ctx: ExecutionContext, event: ResumeEvent) -> dict[str, list[Item]]:
        """The function called back. Its body is read exactly as a
        sync reply is — an `EnvelopeResponse`, leniently — so a function can
        answer the same way whichever mode it was called in."""
        state = ctx.state()
        mode = str(state.get("mode") or "envelope")
        items, logs, error, findings = parse_reply(
            event.body,
            event.content_type,
            mode=mode,
            attach=_reply_files(ctx) if mode == "envelope" else None,
        )
        warnings = [f"Warning: {warning}" for warning in state.get("warnings") or []]
        if warnings or logs:
            ctx.report_logs([*warnings, *logs])
        if findings is not None:
            ctx.report_findings(findings)
        if error is not None:
            raise _reported_error(error, logged=bool(warnings or logs))
        return {"main": await _fetch_now(ctx, items)}

    async def poll(self, ctx: ExecutionContext) -> PollOutcome:
        """One look at the job's status URL."""
        state = ctx.state()
        provider_name = str(state.get("provider") or "")
        provider = ctx.function_provider(provider_name)
        if provider is None:
            raise NodeConfigurationError(
                f"Cloud Function: the {provider_name!r} provider is no longer installed."
            )
        conn = await _StepConnection.bind(ctx, provider)
        handle = PollHandle.model_validate(state.get("handle") or {})
        try:
            status = await provider.poll(conn, handle)
        except FunctionError as error:
            raise StepExecutionError(
                f"Cloud Function: checking on the job failed: {error}"
            ) from error
        if not status.done:
            return PollOutcome(done=False, retry_after_s=status.retry_after_s)
        if status.reply is None:
            raise StepExecutionError("Cloud Function: the job finished without a result.")
        ref = FunctionRef(name=str(state.get("function") or ""), region=state.get("region"))
        items = await _fetch_now(
            ctx, _items_from(ctx, status.reply, str(state.get("mode") or "envelope"), ref)
        )
        return PollOutcome(done=True, output={"main": items})


async def _start_long_job(
    ctx: ExecutionContext,
    provider_name: str,
    provider: FunctionProvider,
    conn: "_StepConnection",
    ref: FunctionRef,
    items: list[Item],
    mode: str,
    wait: str,
    timeout_s: float,
    checked: list[dict[str, Any]],
) -> dict[str, list[Item]]:
    """Start a long job with one call, then suspend the step. A
    function that answers at once anyway (a 200 with a body) simply finishes
    the step; the platform revokes the resume URL nobody will use."""
    max_wait_s = _number(ctx, "max_wait_s", default=_MAX_WAIT_DEFAULT_S)
    if not 0 < max_wait_s <= _MAX_WAIT_CAP_S:
        raise NodeConfigurationError(
            f"Cloud Function: 'Give up after' is {max_wait_s:g} s; it must be between 1 s "
            f"and {_MAX_WAIT_CAP_S} s (7 days)."
        )
    handle = None
    if wait == "callback":
        # Only a connection with a signing secret can vouch for a callback;
        # naming another would make the resume route decrypt it for nothing.
        signing = conn.credential_type if conn.fields.get("signing_secret") else None
        handle = await ctx.prepare_resume(max_wait_s=max_wait_s, signing_connection=signing)
    if mode == "raw":
        body = _raw_body(ctx, items)
        key = _idempotency_key(ctx, 0, body)
    else:
        key = _idempotency_key(ctx, 0, _items_content(items))
        callback = (
            None
            if handle is None
            else EnvelopeCallback(url=handle.url, expires_at=handle.expires_at)
        )
        body = await _envelope_body(ctx, items, key, callback=callback)
    call = Invocation(
        body=body,
        idempotency_key=key,
        wait="callback" if wait == "callback" else "polling",
        timeout_s=timeout_s,
        test=ctx.run_mode() == "test",
    )
    result = await _invoke(provider, conn, ref, call)
    if isinstance(result, FunctionReply):
        items = _items_from(ctx, result, mode, ref, already=checked)
        return {"main": await _fetch_now(ctx, items)}
    state: dict[str, Any] = {
        "provider": provider_name,
        "mode": mode,
        "function": ref.name,
        "region": ref.region,
    }
    if wait == "callback" and isinstance(result, Accepted) and handle is not None:
        # Logs reported now would be dropped with the suspended half, so the
        # provider's advice waits in the state and `resume` reports it.
        if result.warnings:
            state["warnings"] = result.warnings
        ctx.suspend(CallbackWait(handle=handle), state=state)
    if wait == "polling" and isinstance(result, PollHandle):
        ctx.suspend(
            PollWait(first_after_s=max(1.0, result.retry_after_s or 5.0), max_wait_s=max_wait_s),
            state={**state, "handle": result.model_dump(mode="json")},
        )
    raise StepExecutionError(
        f"Cloud Function: {ref.name} did not start a job the step can wait on "
        f"({type(result).__name__}); check Wait for."
    )


# -- the connection a provider is handed ---------------------------------------


class _StepConnection:
    """`FunctionConnection` over one step's context: the bound credential, the
    context's egress-checked client, and nothing a provider could widen."""

    def __init__(
        self, ctx: ExecutionContext, credential_type: str, fields: Mapping[str, str]
    ) -> None:
        self._ctx = ctx
        self.credential_type = credential_type
        self.workspace_id = ctx.workspace_id
        # The step, not the stored credential's id: a node never sees that id,
        # and nothing a provider does may depend on it.
        self.connection_id = f"{ctx.node_id}:{credential_type}"
        self._fields = dict(fields)

    @classmethod
    async def bind(cls, ctx: ExecutionContext, provider: FunctionProvider) -> "_StepConnection":
        for credential_type in provider.credential_types:
            try:
                fields = await ctx.credential(credential_type)
            except KeyError:
                continue
            return cls(ctx, credential_type, fields)
        wanted = " or ".join(provider.credential_types)
        raise NodeConfigurationError(
            f"Cloud Function: choose a connection for this step ({wanted})."
        )

    @property
    def fields(self) -> Mapping[str, str]:
        return self._fields

    def http(self) -> httpx.AsyncClient:
        return self._ctx.http()

    async def validate_egress(self, host: str, port: int = 443) -> None:
        await self._ctx.validate_egress(host, port)

    async def identity_token(self, audience: str) -> str:
        raise IdentityUnavailable("keyless identity is not available yet")

    async def aws_credentials(self, region: str) -> AwsCredentials:
        """Keys for one region: an assumed role (no keys stored) on an
        `aws_role` connection, or the stored keys on an `aws_sigv4` one."""
        return await aws_credentials_for(
            self.credential_type,
            self._fields,
            region=region,
            session_name=f"tamtree-{self._ctx.run_id}",
        )


# -- one call ------------------------------------------------------------------


async def _invoke(
    provider: FunctionProvider, conn: _StepConnection, ref: FunctionRef, call: Invocation
) -> FunctionReply | Accepted | PollHandle:
    """The provider's refusals, each through the seam that says who must act."""
    try:
        return await provider.invoke(conn, ref, call)
    except (
        FunctionTrustError,
        FunctionNotFound,
        FunctionRequestTooLarge,
        FunctionReplyTooLarge,
        FunctionMisconfigured,
    ) as error:
        raise NodeConfigurationError(f"Cloud Function: {error}") from error
    except IdentityUnavailable as error:
        raise NodeConfigurationError(
            f"Cloud Function: the connection cannot be used here: {error}."
        ) from error
    except FunctionError as error:
        # Throttled, unreachable, timed out, or an answer the step could not
        # use: the call may well succeed on another attempt.
        raise StepExecutionError(f"Cloud Function: {error}") from error


def _raw_body(ctx: ExecutionContext, batch: list[Item]) -> bytes:
    body = ctx.param("body", item=batch[0] if len(batch) == 1 else None)
    return json.dumps(body, default=str).encode()


def _items_content(batch: list[Item]) -> bytes:
    content: list[Any] = [item.json_ for item in batch]
    if any(item.binary for item in batch):
        # Which files ride along is part of the call: the same JSON with a
        # different video is a different call. Only when there are files, so
        # an item without any keeps the key it always had.
        content = [
            [item.json_, {name: ref.id for name, ref in (item.binary or {}).items()}]
            for item in batch
        ]
    return json.dumps(content, sort_keys=True, default=str).encode()


async def _envelope_items(ctx: ExecutionContext, batch: list[Item]) -> list[EnvelopeItem]:
    """The items as the envelope carries them: JSON, and each attachment as a
    link the function can download, never its bytes or storage key."""
    if not any(item.binary for item in batch):
        return [EnvelopeItem.model_validate({"json": item.json_}) for item in batch]
    minutes = _number(ctx, "files_link_minutes", default=15)
    if not 1 <= minutes <= 7 * 24 * 60:
        raise NodeConfigurationError(
            f"Cloud Function: 'File links last' is {minutes:g} minutes; it must be between 1 "
            "minute and 7 days."
        )
    expires_s = int(minutes * 60)
    out: list[EnvelopeItem] = []
    for item in batch:
        binary: dict[str, EnvelopeBinary] = {}
        for name, ref in (item.binary or {}).items():
            try:
                binary[name] = await ctx.binary_url(ref, expires_s=expires_s)
            except NodeConfigurationError as error:
                raise NodeConfigurationError(f"Cloud Function: {error}") from error
        out.append(EnvelopeItem.model_validate({"json": item.json_, "binary": binary}))
    return out


async def _envelope_body(
    ctx: ExecutionContext,
    batch: list[Item],
    key: str,
    *,
    callback: EnvelopeCallback | None = None,
    check_only: bool = False,
) -> bytes:
    try:
        inputs = build_inputs(ctx.param("input_data"))
    except ValueError as error:
        raise NodeConfigurationError(f"Cloud Function: {error}") from error
    request = EnvelopeRequest(
        items=await _envelope_items(ctx, batch),
        inputs=inputs,
        variables=ctx.variables(),
        run=EnvelopeRun(
            run_id=ctx.run_id,
            step_id=ctx.node_id,
            attempt=1,
            mode=ctx.run_mode(),
            workspace_id=ctx.workspace_id,
        ),
        idempotency_key=key,
        callback=callback,
        check_only=True if check_only else None,
    )
    return request.model_dump_json(by_alias=True, exclude_none=True).encode()


def _idempotency_key(ctx: ExecutionContext, index: int, content: bytes) -> str:
    """Stable across every retry of the same call, and different whenever its
    content is. Derived from the content rather than from a step path because a
    node cannot see which loop pass it is in — a key of run and step alone would
    hand pass three the result a deduplicating function cached for pass one."""
    digest = hashlib.sha256()
    for part in (ctx.workspace_id, ctx.run_id, ctx.node_id, str(index)):
        digest.update(part.encode() + b"\0")
    digest.update(content)
    return digest.hexdigest()


# -- the reply -----------------------------------------------------------------


def _crashed(ctx: ExecutionContext, reply: FunctionReply) -> StepExecutionError:
    """The function itself failed (a Lambda unhandled error), as opposed to
    answering with an envelope `error`."""
    if reply.logs:
        ctx.report_logs(reply.logs)
    detail = (reply.function_error or "").strip()[:_EXCERPT]
    return StepExecutionError(
        f"Cloud Function: the function failed{': ' + detail if detail else '.'}"
    )


def _items_from(
    ctx: ExecutionContext,
    reply: FunctionReply,
    mode: str,
    ref: FunctionRef,
    *,
    already: list[dict[str, Any]] | None = None,
) -> list[Item]:
    """`already` is what this call's check reported. A function that runs
    the same rules again in the real call would otherwise show each finding
    twice."""
    if reply.status == "function_error":
        raise _crashed(ctx, reply)
    items, logs, error, findings = parse_reply(
        reply.body,
        reply.content_type,
        mode=mode,
        attach=_reply_files(ctx) if mode == "envelope" else None,
    )
    if logs or reply.logs:
        ctx.report_logs([*reply.logs, *logs])
    if findings is not None:
        ctx.report_findings([f for f in findings if f not in (already or [])])
    if reply.billed_ms is not None:
        ctx.logger.info("cloud function %s billed %d ms", ref.name, reply.billed_ms)
    if error is not None:
        raise _reported_error(error, logged=bool(logs or reply.logs))
    return items


async def _check(
    ctx: ExecutionContext,
    provider: FunctionProvider,
    conn: "_StepConnection",
    ref: FunctionRef,
    batch: list[Item],
    index: int,
    timeout_s: float,
) -> list[dict[str, Any]]:
    """Ask the function to check `batch` without doing the work, and stop
    the step at the first error it finds. Returns what it found, so the real
    call doesn't report the same findings again.

    Always waits for the result, whatever *Wait for* says: a check is meant to
    be quick, and its answer decides whether the real call happens. A reply
    without `"checked": true` fails the step. The function ignored the flag,
    so it has just done the full work, and running it again would do it twice.
    """
    key = _idempotency_key(ctx, index, b"check\0" + _items_content(batch))
    call = Invocation(
        body=await _envelope_body(ctx, batch, key, check_only=True),
        idempotency_key=key,
        wait="result",
        timeout_s=timeout_s,
        test=ctx.run_mode() == "test",
    )
    reply = await _invoke(provider, conn, ref, call)
    if not isinstance(reply, FunctionReply):
        raise StepExecutionError(
            f"Cloud Function: the check call to {ref.name or 'the function'} did not "
            f"return a result ({type(reply).__name__})."
        )
    if reply.status == "function_error":
        raise _crashed(ctx, reply)
    _, logs, error, findings = parse_reply(reply.body, reply.content_type, mode="envelope")
    if logs or reply.logs:
        ctx.report_logs([*reply.logs, *logs])
    found = findings or []
    if findings is not None:
        ctx.report_findings(found)
    if error is not None:
        raise _reported_error(error, logged=bool(logs or reply.logs))
    if not _confirms_check(reply.body):
        raise NodeConfigurationError(
            "Cloud Function: the function did not confirm the check (its reply has no "
            '"checked": true), so it may have done the full work. Add check-only '
            "support to the function, or set 'Check first' to No."
        )
    errors = [f for f in found if f.get("level") == "error"]
    if errors:
        more = f" (+{len(errors) - 1} more)" if len(errors) > 1 else ""
        raise StepExecutionError(
            f"Cloud Function: the check found a problem [check-failed]: "
            f"{errors[0].get('message')}{more}",
            retryable=False,
            code="check-failed",
        )
    return found


async def describe_function(
    provider: FunctionProvider,
    conn: FunctionConnection,
    ref: FunctionRef,
    *,
    timeout_s: float = _DESCRIBE_TIMEOUT_S,
) -> EnvelopeDescription:
    """Ask the function what it takes and returns. The editor calls this
    from the studio, never on save: the customer's cloud may be unreachable,
    and saving a flow must not depend on it.

    Raises `FunctionError` with a sentence for anything the editor should
    show: an unreachable function, one that doesn't know the convention, or a
    schema outside the contract dialect.
    """
    body = EnvelopeDescribeRequest().model_dump_json().encode()
    call = Invocation(
        body=body, idempotency_key=uuid.uuid4().hex, wait="result", timeout_s=timeout_s
    )
    reply = await provider.invoke(conn, ref, call)
    if not isinstance(reply, FunctionReply):
        raise FunctionError("the function did not answer the describe call with a result")
    if reply.status == "function_error":
        detail = (reply.function_error or "").strip()[:_EXCERPT]
        raise FunctionError(f"the function failed{': ' + detail if detail else ''}")
    try:
        parsed = json.loads(reply.body)
    except ValueError as error:
        raise FunctionError("the describe answer is not JSON") from error
    if not isinstance(parsed, dict) or not ("input_schema" in parsed or "output_schema" in parsed):
        raise FunctionError(
            "the function does not describe itself: its answer has no input_schema or output_schema"
        )
    try:
        description = EnvelopeDescription.model_validate(parsed)
        for name in ("input_schema", "output_schema"):
            value = getattr(description, name)
            if value is not None:
                validate_schema(value, where=name)
    except (ValidationError, ValueError) as error:
        raise FunctionError(f"the describe answer is not valid: {error}") from error
    return description


def _confirms_check(body: bytes) -> bool:
    try:
        parsed = json.loads(body)
    except ValueError:
        return False
    return isinstance(parsed, dict) and parsed.get("checked") is True


def _reported_error(error: EnvelopeError, *, logged: bool) -> StepExecutionError:
    """The function's own error. A function that also printed logs usually put
    the detail behind its one-line error there, so the message says where to look.

    The function's `code` rides along in the sentence and as data, and its
    `retryable` decides whether the step spends its retry budget — but only
    when the function said so. `EnvelopeError.retryable` defaults to false, and
    reading an unset field as "never retry" would change every function that
    has been relying on the retries without knowing the field existed.
    """
    hint = " (see this step's Logs for details)" if logged else ""
    code = f" [{error.code}]" if error.code else ""
    retryable = error.retryable if "retryable" in error.model_fields_set else True
    return StepExecutionError(
        f"Cloud Function: the function reported an error{code}: {error.message}{hint}",
        retryable=retryable,
        code=error.code,
    )


#: Turns one reply `binary` entry into an attachment: (name, entry) → ref.
Attacher = Callable[[str, EnvelopeBinary], BinaryRef]


def parse_reply(  # noqa: C901
    body: bytes, content_type: str | None, *, mode: str, attach: Attacher | None = None
) -> tuple[list[Item], list[str], EnvelopeError | None, list[dict[str, Any]] | None]:
    """A function's reply as `(items, logs, error, findings)`.

    `findings` is `None` when the reply had no `findings` key and a list when
    it did, `[]` included: "it checked and found nothing" is a fact worth
    keeping. Each one is validated on its own, and one that does not fit
    `EnvelopeFinding` is dropped with a line in `logs` saying so. One malformed
    warning must not fail a render that worked.

    `attach` makes each item's `binary` entries into attachments;
    without it they stay links under `json._files` only.

    Envelope mode reads an `EnvelopeResponse`, leniently: a bare JSON array is
    the items, and an item without a `json` key is wrapped in one. Raw mode
    turns whatever came back into items without asking it to follow a shape.
    A reply is untrusted input, so a malformed one is a sentence quoting its
    start, never a traceback.
    """
    text: str | None
    try:
        text = body.decode()
    except UnicodeDecodeError:
        text = None
    parsed: Any = None
    is_json = False
    if text is not None and text.strip():
        try:
            parsed = json.loads(text)
            is_json = True
        except ValueError:
            is_json = False

    if mode == "raw":
        if not is_json:
            if text is None:
                raise StepExecutionError(
                    "Cloud Function: the function replied with binary data, which a "
                    "raw call cannot turn into items."
                )
            return ([Item.model_validate({"json": {"body": text}})] if text else []), [], None, None
        if isinstance(parsed, list):
            return [_raw_item(value) for value in parsed], [], None, None
        return [_raw_item(parsed)], [], None, None

    if text is not None and not text.strip():
        return [], [], None, None
    if not is_json:
        raise StepExecutionError(
            f"Cloud Function: the reply is not JSON. It starts: {(text or repr(body[:60]))[:120]!r}"
        )
    if isinstance(parsed, list):
        parsed = {"items": parsed}
    if not isinstance(parsed, dict):
        raise StepExecutionError(
            "Cloud Function: the reply must be an object with `items`, or a list of items."
        )
    raw_items = parsed.get("items", [])
    if isinstance(raw_items, list):
        parsed["items"] = [
            value if isinstance(value, dict) and "json" in value else {"json": value}
            for value in raw_items
        ]
    try:
        response = EnvelopeResponse.model_validate(parsed)
    except ValidationError as error:
        first = error.errors()[0]
        where = ".".join(str(part) for part in first.get("loc", ()))
        raise StepExecutionError(
            f"Cloud Function: the reply's {where or 'shape'} is not valid: {first.get('msg')}"
        ) from error
    items = [_envelope_item(item, attach) for item in response.items]
    logs = list(response.logs)
    findings: list[dict[str, Any]] | None = None
    if "findings" in response.model_fields_set:
        findings = []
        for index, raw in enumerate(response.findings):
            try:
                finding = EnvelopeFinding.model_validate(raw)
            except ValidationError as error:
                first = error.errors()[0]
                where = ".".join(str(part) for part in first.get("loc", ()))
                logs.append(
                    f"Warning: the reply's findings[{index}] was dropped: "
                    f"{where or 'shape'} {first.get('msg')}"
                )
                continue
            findings.append(finding.model_dump(exclude_none=True))
    return items, logs, response.error, findings


def _envelope_item(item: EnvelopeItem, attach: Attacher | None = None) -> Item:
    json_ = dict(item.json_)
    if not item.binary:
        return Item.model_validate({"json": json_})
    # The links stay on the item's JSON for one minor version, so a flow
    # built on `$json._files` keeps working while it moves to `$binary`.
    json_.setdefault("_files", {name: ref.url for name, ref in item.binary.items()})
    if attach is None:
        return Item.model_validate({"json": json_})
    binary = {name: attach(name, entry) for name, entry in item.binary.items()}
    return Item.model_validate({"json": json_, "binary": binary})


def _reply_files(ctx: ExecutionContext) -> Attacher | None:
    """How this step makes a reply's files into attachments, or None when it
    cannot sign them (no `TAMTREE_BINARY_SOURCE_KEY`): the links then stay on
    `json._files` as before, and the step says why once."""
    key = binary_source_key()
    if key is None:
        ctx.logger.warning(
            "cloud function reply files stay links: this Tamtree has no "
            "TAMTREE_BINARY_SOURCE_KEY to sign them with"
        )
        return None
    files_connection = str(ctx.param("files_connection") or "").strip()

    def attach(name: str, entry: EnvelopeBinary) -> BinaryRef:
        ref_id = str(uuid.uuid4())
        source: UrlSource | S3Source
        if entry.s3 is not None and files_connection:
            source = S3Source(
                kind="s3",
                bucket=entry.s3.bucket,
                key=entry.s3.key,
                region=entry.s3.region,
                version_id=entry.s3.version_id,
                credential_id=files_connection,
            )
        else:
            source = UrlSource(kind="url", url=entry.url, expires_at=entry.expires_at)
        file_name = entry.file_name or name
        return BinaryRef(
            id=ref_id,
            file_name=file_name,
            mime_type=entry.mime_type
            or mimetypes.guess_type(file_name)[0]
            or "application/octet-stream",
            # The function's own figure, or 0 until a read stores the bytes.
            size_bytes=entry.size_bytes or 0,
            # Where the engine keeps the bytes once read (its run scratch), so
            # a second read in the run is a store hit. The signature does not
            # cover this, and the engine never writes anywhere it points.
            storage_key=f"ws/{ctx.workspace_id}/runs/{ctx.run_id}/binary/{ref_id}",
            source=source,
            source_sig=source_signature(
                key=key, workspace_id=ctx.workspace_id, ref_id=ref_id, source=source
            ),
        )

    return attach


async def _fetch_now(ctx: ExecutionContext, items: list[Item]) -> list[Item]:
    """*Fetch reply files: Right away* — read every attachment before the step
    finishes, so a link that expires in minutes is copied while it works."""
    if str(ctx.param("fetch_files") or "when_read") != "right_away":
        return items
    for item in items:
        for ref in (item.binary or {}).values():
            if ref.source is not None:
                await ctx.get_binary(ref)
    return items


def _raw_item(value: Any) -> Item:
    return Item.model_validate({"json": value if isinstance(value, dict) else {"result": value}})


def _number(ctx: ExecutionContext, name: str, *, default: float) -> float:
    value = ctx.param(name)
    if value in (None, ""):
        return default
    try:
        return float(value)
    except (TypeError, ValueError) as error:
        raise NodeConfigurationError(f"Cloud Function: {name} must be a number") from error
