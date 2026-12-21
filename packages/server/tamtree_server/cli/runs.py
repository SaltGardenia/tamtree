"""`tamtree run` and `tamtree chat`: running flows, locally or on an instance."""

import argparse
import re
import time
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tamtree_server.cli.remote import _report_http_error

if TYPE_CHECKING:
    import httpx


def _run_flow_file(path: str, *, trigger_input: "dict[str, Any] | None" = None) -> int:
    """`tamtree run <flow.json>`: execute one flow definition on an
    ephemeral in-process worker against the configured Temporal server."""
    import asyncio
    import json

    from tamtree_engine.local import run_flow_locally
    from tamtree_engine.temporal import connect
    from tamtree_kernel import FlowDefinition

    from tamtree_server.platform.settings import Settings

    definition = FlowDefinition.model_validate(json.loads(Path(path).read_text()))
    settings = Settings()

    async def _execute() -> int:
        client = await connect(settings.temporal_address, settings.temporal_namespace_runs)
        result = await run_flow_locally(client, definition, trigger_input=trigger_input)
        print(
            json.dumps(
                {
                    "run_id": result.output.run_id,
                    "status": result.output.status,
                    "outputs": result.node_outputs,
                },
                indent=2,
            )
        )
        return 0 if result.output.status == "succeeded" else 1

    return asyncio.run(_execute())


def _parse_trigger_input(raw: str | None) -> dict[str, Any] | None:
    """`--input` as inline JSON or `@path/to/file.json`.

    Must be a JSON *object*: it becomes one item's `json`, and a list or a bare
    scalar has no meaning there. Saying so beats letting the run start and fail
    three nodes in on a trigger item that is not the shape the flow expects.
    """
    import json

    if raw is None:
        return None
    text = raw
    if raw.startswith("@"):
        path = Path(raw[1:])
        if not path.is_file():
            raise SystemExit(f"--input: no such file {str(path)!r}")
        text = path.read_text()
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as error:
        source = f"{raw[1:]!r}" if raw.startswith("@") else "--input"
        raise SystemExit(f"--input: {source} is not valid JSON: {error}") from error
    if not isinstance(payload, dict):
        raise SystemExit(
            f"--input must be a JSON object, got {type(payload).__name__} —"
            ' it becomes the trigger item\'s fields, e.g. \'{"topic": "otters"}\''
        )
    return payload


_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE
)
# Terminal run statuses: everything else is still in flight.
_TERMINAL_STATUSES = frozenset({"succeeded", "failed", "cancelled"})


def _resolve_flow_id(client: "httpx.Client", flow_ref: str) -> str:
    """A UUID ref passes through; a name is resolved by paging `/v1/flows`. A key
    without `write:flows` scope gets a 403 on the listing — a `run:flow` key can
    still trigger by id, so tell the user to pass the id instead."""
    if _UUID_RE.match(flow_ref):
        return flow_ref
    names: list[str] = []
    matches: list[str] = []
    cursor: str | None = None
    while True:
        params: dict[str, str | int] = {"limit": 100}
        if cursor:
            params["cursor"] = cursor
        response = client.get("/v1/flows", params=params)
        if response.status_code == 403:
            raise SystemExit(
                f"this key can't list flows by name — pass the flow id instead of {flow_ref!r}"
            )
        response.raise_for_status()
        body = response.json()
        for item in body.get("items", []):
            names.append(item["name"])
            if item["name"] == flow_ref:
                matches.append(item["id"])
        cursor = body.get("next_cursor")
        if not cursor:
            break
    if not matches:
        known = ", ".join(sorted(names)[:20]) or "none"
        raise SystemExit(f"no flow named {flow_ref!r} on the instance — known flows: {known}")
    if len(matches) > 1:
        raise SystemExit(
            f"{flow_ref!r} matches several flows: {', '.join(matches)} — pass one flow id"
        )
    return matches[0]


def _error_message(error: object) -> str | None:
    """A run's `error` field is a dict or null — surface its message, falling
    back to the whole dict rather than dumping raw JSON blindly."""
    if not error:
        return None
    if isinstance(error, dict):
        message = error.get("message")
        return str(message) if message else str(error)
    return str(error)


def _run_duration(run: dict[str, Any], wall_start: float) -> float:
    from datetime import datetime

    created, completed = run.get("created_at"), run.get("completed_at")
    if created and completed:
        try:
            return (
                datetime.fromisoformat(completed) - datetime.fromisoformat(created)
            ).total_seconds()
        except ValueError:
            pass
    return time.monotonic() - wall_start


def _report_terminal_run(run: dict[str, Any], wall_start: float) -> int:
    import sys

    status = run["status"]
    print(f"run {run['id']} {status} in {_run_duration(run, wall_start):.1f}s")
    if status != "succeeded":
        message = _error_message(run.get("error"))
        if message:
            print(f"  {message}", file=sys.stderr)
    return 0 if status == "succeeded" else 1


def _render_event(name: str, data: "dict[str, Any]") -> str | None:
    """Render one SSE run event as a terminal line for `run --watch`
    (think/act/observe + per-step token/cost). Returns None for events not shown
    on the CLI (live token deltas, cumulative usage rollups)."""
    if name == "step_start":
        node = data.get("node_id") or data.get("node_type") or "?"
        return f"→ step {node} [{data.get('node_type', '?')}]"
    if name == "think":
        # The lead's own text (its reply included), which the CLI otherwise
        # never shows: it drops the token deltas that carry it live.
        verb = "said" if data.get("said") else "think"
        return f"  {verb}: {data.get('summary', '')}"
    if name == "act":
        verb = "delegate" if data.get("act_type") == "delegate" else "tool"
        return f"  act: {verb} → {data.get('target', '')}"
    if name == "observe":
        return f"  observe: {data.get('summary', '')}"
    if name == "step_complete":
        step = str(data.get("step_id", "?"))[:8]
        return (
            f"  done {step} {data.get('status', '')} — "
            f"{data.get('tokens_in', 0)}+{data.get('tokens_out', 0)} tok, "
            f"${float(data.get('cost_usd', 0)):.4f}, {data.get('duration_ms', 0)}ms"
        )
    if name == "awaiting_human":
        return f"⏸ awaiting {data.get('kind', '')}: {data.get('prompt', '')}"
    if name == "guardrail":
        return f"! guardrail {data.get('rule', '')}: {data.get('action', '')}"
    if name == "run_complete":
        return (
            f"● run {data.get('status', '')} — "
            f"${float(data.get('total_cost_usd', 0)):.4f}, {data.get('duration_ms', 0)}ms"
        )
    if name == "run_failed":
        return f"● run failed [{data.get('error_code', '')}]: {data.get('message', '')}"
    return None


def _iter_sse_events(lines: "Iterable[str]") -> "Iterator[tuple[str, str]]":
    """Parse an SSE byte/line stream into (event-name, data) pairs. `event:`
    defaults to `message`; a blank line dispatches; `data:` lines join on `\\n`."""
    event = "message"
    data_parts: list[str] = []
    for raw in lines:
        line = raw.rstrip("\n").rstrip("\r")
        if line == "":
            if data_parts:
                yield event, "\n".join(data_parts)
            event, data_parts = "message", []
            continue
        if line.startswith(":"):
            continue  # SSE comment / heartbeat
        field, _, value = line.partition(":")
        value = value[1:] if value.startswith(" ") else value
        if field == "event":
            event = value.strip()
        elif field == "data":
            data_parts.append(value)
    if data_parts:
        yield event, "\n".join(data_parts)


def _watch_run(client: "httpx.Client", run_id: str) -> int:
    """Stream a run's lifecycle events (`/v1/runs/{id}/stream`, token deltas
    off) and render them until the terminal frame. Exit 0 iff the run succeeded."""
    import json

    with client.stream("GET", f"/v1/runs/{run_id}/stream", params={"tokens": "false"}) as response:
        response.raise_for_status()
        for name, payload in _iter_sse_events(response.iter_lines()):
            if name in ("message", "token"):
                continue
            try:
                data = json.loads(payload)
            except json.JSONDecodeError:
                continue
            line = _render_event(name, data)
            if line:
                print(line)
            if name == "run_complete":
                return 0 if data.get("status") == "succeeded" else 1
            if name == "run_failed":
                return 1
    return 0


def _run_remote_flow(
    client: "httpx.Client",
    flow_ref: str,
    *,
    timeout_s: float,
    no_wait: bool,
    watch: bool = False,
    trigger_input: "dict[str, Any] | None" = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Trigger a flow on the logged-in instance and (unless `no_wait`) poll it to
    a terminal status. HTTP 200 = the server already waited its sync window and
    the run is terminal; HTTP 202 = still running, so we poll `/v1/runs/{id}`."""
    wall_start = time.monotonic()
    flow_id = _resolve_flow_id(client, flow_ref)
    # No body at all when there is no payload: the endpoint's body is optional,
    # and posting `{"input": null}` would differ from the historical call shape
    # for no gain.
    body = {"input": trigger_input} if trigger_input is not None else None
    response = client.post(f"/v1/flows/{flow_id}/run", json=body)
    response.raise_for_status()
    run = response.json()["run"]
    run_id = run["id"]
    print(f"run {run_id} started")
    if watch:
        # stream the event feed instead of polling; the stream replays from
        # the start, so a run already terminal (HTTP 200) still renders in full.
        return _watch_run(client, run_id)
    if no_wait:
        print(f"run {run_id} {run['status']} — triggered, not waiting")
        return 0
    if response.status_code == 200:
        return _report_terminal_run(run, wall_start)
    deadline = time.monotonic() + timeout_s
    while run["status"] not in _TERMINAL_STATUSES:
        if time.monotonic() >= deadline:
            print(
                f"run {run_id} {run['status']} — still running on the instance"
                f" after {timeout_s:.0f}s (check it later with the run id)"
            )
            return 1
        sleep(2)
        poll = client.get(f"/v1/runs/{run_id}")
        poll.raise_for_status()
        run = poll.json()
    return _report_terminal_run(run, wall_start)


def _run(args: "argparse.Namespace") -> int:
    """`tamtree run <flow>`: a local flow-definition JSON file runs on an
    ephemeral in-process worker; anything else is treated as a flow
    id/name on the logged-in instance and triggered over `/v1`."""
    import sys

    import httpx

    from tamtree_server.cli import contexts

    trigger_input = _parse_trigger_input(getattr(args, "input", None))
    if Path(args.flow).is_file():
        return _run_flow_file(args.flow, trigger_input=trigger_input)

    ctx = contexts.resolve(getattr(args, "context", None))
    base_url, api_key = ctx.url, ctx.api_key
    headers = {"Authorization": f"Bearer {api_key}"}
    # The POST can legitimately block while the server waits its sync window.
    timeout = httpx.Timeout(10.0, read=120.0)
    try:
        with httpx.Client(base_url=base_url, headers=headers, timeout=timeout) as client:
            return _run_remote_flow(
                client,
                args.flow,
                timeout_s=args.timeout,
                no_wait=args.no_wait,
                watch=args.watch,
                trigger_input=trigger_input,
            )
    except httpx.HTTPStatusError as error:
        return _report_http_error(error)
    except httpx.HTTPError as error:
        print(f"error: could not reach {base_url}: {error}", file=sys.stderr)
        return 1


def _chat_default_ask(prompt: str) -> str:
    try:
        return input(prompt)
    except EOFError:
        return ""


def _chat_hil_reply(event: "dict[str, Any]", ask: "Callable[[str], str]") -> "dict[str, Any]":
    """Turn an `awaiting_human` event into the `POST …/message` body: an approval
    gate maps `approve` / `reject <reason>` / `respond <text>` to a decision;
    an input request just carries the user's text."""
    prompt = event.get("prompt", "")
    if event.get("kind") == "approval":
        reply = ask(f"[approval] {prompt}\n  approve / reject <reason> / respond <text>: ").strip()
        verb, _, rest = reply.partition(" ")
        verb = verb.lower()
        if verb in ("approve", "reject", "respond"):
            return {"decision": verb, "content": rest.strip()}
        return {"decision": "respond", "content": reply}  # anything else → a plain reply
    return {"content": ask(f"{prompt}: ")}


def _chat_stream_turn(
    client: "httpx.Client", conversation_id: str, run_id: str, ask: "Callable[[str], str]"
) -> int:
    """Stream one assistant turn: accumulate token deltas into the reply, and when
    the run parks on `awaiting_human`, prompt inline and POST the decision to the
    same conversation (the parked run resumes on this same stream). Returns the
    turn's exit code once the run reaches a terminal frame."""
    import json
    import sys

    buffer: list[str] = []

    def _flush() -> None:
        if buffer:
            print(f"assistant: {''.join(buffer)}")
            buffer.clear()

    with client.stream("GET", f"/v1/runs/{run_id}/stream") as response:
        response.raise_for_status()
        for name, payload in _iter_sse_events(response.iter_lines()):
            if name == "message":
                continue
            try:
                data = json.loads(payload)
            except json.JSONDecodeError:
                continue
            if name == "token":
                buffer.append(str(data.get("delta", "")))
            elif name == "awaiting_human":
                _flush()
                reply = _chat_hil_reply(data, ask)
                resp = client.post(f"/v1/conversations/{conversation_id}/message", json=reply)
                resp.raise_for_status()
            elif name == "run_complete":
                _flush()
                return 0 if data.get("status") == "succeeded" else 1
            elif name == "run_failed":
                _flush()
                print(f"run failed: {data.get('message', '')}", file=sys.stderr)
                return 1
    _flush()
    return 0


def _chat_loop(client: "httpx.Client", flow_ref: str, ask: "Callable[[str], str]") -> int:
    """The `tamtree chat` REPL core (client + input injected for tests): open a
    conversation on a crew flow, then for each user line post a message and stream
    the assistant's turn until a blank line / EOF ends the session."""
    import httpx

    flow_id = _resolve_flow_id(client, flow_ref)
    try:
        created = client.post("/v1/conversations", json={"flow_id": flow_id})
        created.raise_for_status()
    except httpx.HTTPStatusError as error:
        return _report_http_error(error)
    conversation_id = created.json()["id"]
    print(
        f"chatting with {flow_ref} (conversation {conversation_id}); blank line or Ctrl-D to exit"
    )
    while True:
        try:
            user = ask("you: ")
        except KeyboardInterrupt:
            break
        if not user.strip():
            break
        try:
            accepted = client.post(
                f"/v1/conversations/{conversation_id}/message", json={"content": user}
            )
            accepted.raise_for_status()
        except httpx.HTTPStatusError as error:
            _report_http_error(error)
            continue
        _chat_stream_turn(client, conversation_id, accepted.json()["run_id"], ask)
    print("chat ended")
    return 0


def _chat(args: "argparse.Namespace") -> int:
    """`tamtree chat <flow>`: a terminal conversational harness for a
    crew flow in a context workspace — SSE in, messages out, with approval
    gates answered inline. The cheap precursor to the Playground."""
    import sys

    import httpx

    from tamtree_server.cli import contexts

    ctx = contexts.resolve(args.context)
    headers = {"Authorization": f"Bearer {ctx.api_key}"}
    timeout = httpx.Timeout(10.0, read=300.0)
    try:
        with httpx.Client(base_url=ctx.url, headers=headers, timeout=timeout) as client:
            return _chat_loop(client, args.flow, _chat_default_ask)
    except httpx.HTTPStatusError as error:
        return _report_http_error(error)
    except httpx.HTTPError as error:
        print(f"error: could not reach {ctx.url}: {error}", file=sys.stderr)
        return 1


def add_run_parser(subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """`tamtree run`."""
    run = subparsers.add_parser(
        "run", help="run a flow — a local definition file or on the instance"
    )
    run.add_argument(
        "flow",
        help="path to a flow definition JSON file, or a flow id/name on the logged-in instance",
    )
    run.add_argument(
        "--input",
        default=None,
        metavar="JSON",
        help=(
            "trigger payload as a JSON object, or @file.json — the fields the"
            ' flow\'s trigger node receives, e.g. \'{"topic": "sea otters"}\''
        ),
    )
    run.add_argument(
        "--timeout", type=float, default=600, help="seconds to wait for a remote run (default 600)"
    )
    run.add_argument("--no-wait", action="store_true", help="trigger and return without waiting")
    run.add_argument(
        "--watch",
        action="store_true",
        help="stream the run's think/act/observe events with per-step token/cost",
    )
    run.add_argument("--context", default=None, help="CLI context to target (else current)")


def add_chat_parser(subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """`tamtree chat`."""
    chat = subparsers.add_parser("chat", help="terminal chat harness for a crew flow in a context")
    chat.add_argument("flow", help="crew flow id or name on the instance")
    chat.add_argument("--context", default=None, help="CLI context to chat against (else current)")
