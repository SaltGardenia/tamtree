"""`tamtree eval run` and `tamtree replay`."""

import argparse
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from tamtree_server.cli.remote import _report_http_error
from tamtree_server.cli.runs import (
    _TERMINAL_STATUSES,
    _UUID_RE,
    _report_terminal_run,
    _resolve_flow_id,
    _watch_run,
)

if TYPE_CHECKING:
    import httpx


# -- eval run --------------------------------------------------------

_EVAL_TERMINAL = frozenset({"succeeded", "failed"})


def _resolve_suite_id(client: "httpx.Client", suite_ref: str) -> str:
    """A UUID passes through; a name is resolved by listing `/v1/eval-suites`.
    A key without `read:runs` gets a 403 — tell the user to pass the id."""
    if _UUID_RE.match(suite_ref):
        return suite_ref
    response = client.get("/v1/eval-suites")
    if response.status_code == 403:
        raise SystemExit(
            f"this key can't list eval suites by name — pass the suite id instead of {suite_ref!r}"
        )
    response.raise_for_status()
    items = response.json().get("items", [])
    matches = [item["id"] for item in items if item["name"] == suite_ref]
    if not matches:
        known = ", ".join(sorted(item["name"] for item in items)[:20]) or "none"
        raise SystemExit(f"no eval suite named {suite_ref!r} — known suites: {known}")
    if len(matches) > 1:
        raise SystemExit(f"{suite_ref!r} matches several suites: {', '.join(matches)} — pass an id")
    return str(matches[0])


def _eval_gate_report(
    eval_run: "dict[str, Any]",
    *,
    suite_id: str,
    flow_id: str,
    min_score: float,
    as_json: bool,
) -> int:
    """Render an eval run's verdict and return the process exit code: 0 iff the
    run succeeded and its weighted score met `min_score` (the CI gate). With
    `--json`, emit a stable machine-readable envelope instead of prose."""
    import json
    import sys

    status = eval_run.get("status")
    score = eval_run.get("score")
    passed = status == "succeeded" and score is not None and float(score) >= min_score
    if as_json:
        print(
            json.dumps(
                {
                    "suite_id": suite_id,
                    "flow_id": flow_id,
                    "eval_run_id": eval_run.get("id"),
                    "status": status,
                    "score": score,
                    "min_score": min_score,
                    "passed": passed,
                    "error": eval_run.get("error"),
                    "results": eval_run.get("results", []),
                },
                indent=2,
            )
        )
        return 0 if passed else 1
    if status == "succeeded":
        verdict = "PASS" if passed else "FAIL"
        shown = float(score) if score is not None else 0.0
        print(f"eval {eval_run.get('id')} {verdict} — score {shown:.3f} (gate {min_score:.3f})")
        results = eval_run.get("results") or []
        failed = [r for r in results if isinstance(r, dict) and not r.get("passed", True)]
        for r in failed:
            print(f"  ✗ case {r.get('case_id', r.get('name', '?'))}", file=sys.stderr)
    else:
        print(f"eval {eval_run.get('id')} {status}", file=sys.stderr)
        if eval_run.get("error"):
            print(f"  {eval_run['error']}", file=sys.stderr)
    return 0 if passed else 1


def _eval_run_core(
    client: "httpx.Client",
    suite_ref: str,
    flow_ref: str,
    *,
    min_score: float,
    as_json: bool,
    timeout_s: float,
    sleep: "Callable[[float], None]" = time.sleep,
) -> int:
    """Trigger a suite against a flow, poll to a terminal verdict, apply the
    `min_score` gate. Factored from `_eval_run` so tests drive it over a
    MockTransport with an injected `sleep`."""
    suite_id = _resolve_suite_id(client, suite_ref)
    flow_id = _resolve_flow_id(client, flow_ref)
    response = client.post(f"/v1/eval-suites/{suite_id}/run", json={"flow_id": flow_id})
    response.raise_for_status()
    eval_run = response.json()
    eval_run_id = eval_run["id"]
    if not as_json:
        print(f"eval run {eval_run_id} started")
    deadline = time.monotonic() + timeout_s
    while eval_run.get("status") not in _EVAL_TERMINAL:
        if time.monotonic() >= deadline:
            print(
                f"eval run {eval_run_id} {eval_run.get('status')} — still running after"
                f" {timeout_s:.0f}s",
                file=__import__("sys").stderr,
            )
            return 1
        sleep(2)
        poll = client.get(f"/v1/eval-suites/{suite_id}/runs/{eval_run_id}")
        poll.raise_for_status()
        eval_run = poll.json()
    return _eval_gate_report(
        eval_run, suite_id=suite_id, flow_id=flow_id, min_score=min_score, as_json=as_json
    )


def _eval_run(args: "argparse.Namespace") -> int:
    """`tamtree eval run <suite> --flow <flow>`: run an eval suite
    headless against a context and gate on the weighted score (`--min-score`,
    default 1.0). `--json` prints a machine-readable verdict; the exit code is
    the CI primitive — nonzero when the gate fails."""
    import sys

    import httpx

    from tamtree_server.cli import contexts

    ctx = contexts.resolve(args.context)
    headers = {"Authorization": f"Bearer {ctx.api_key}"}
    timeout = httpx.Timeout(10.0, read=120.0)
    try:
        with httpx.Client(base_url=ctx.url, headers=headers, timeout=timeout) as client:
            return _eval_run_core(
                client,
                args.suite,
                args.flow,
                min_score=args.min_score,
                as_json=args.json,
                timeout_s=args.timeout,
            )
    except httpx.HTTPStatusError as error:
        return _report_http_error(error)
    except httpx.HTTPError as error:
        print(f"error: could not reach {ctx.url}: {error}", file=sys.stderr)
        return 1


# -- replay ----------------------------------------------------------


def _replay(args: "argparse.Namespace") -> int:
    """`tamtree replay <run> --from <step>`: re-run an existing run
    from one node, feeding the original run's recorded upstream outputs as pinned
    inputs so the downstream re-executes without redoing the work before it — the
    fast fix-and-rerun loop for a failed node. `--watch` streams the feed."""
    import sys

    import httpx

    from tamtree_server.cli import contexts

    ctx = contexts.resolve(args.context)
    headers = {"Authorization": f"Bearer {ctx.api_key}"}
    timeout = httpx.Timeout(10.0, read=120.0)
    try:
        with httpx.Client(base_url=ctx.url, headers=headers, timeout=timeout) as client:
            wall_start = time.monotonic()
            response = client.post(
                f"/v1/runs/{args.run}/replay", json={"from_step": args.from_step}
            )
            response.raise_for_status()
            run = response.json()["run"]
            run_id = run["id"]
            print(f"replay run {run_id} started from step {args.from_step!r}")
            if args.watch:
                return _watch_run(client, run_id)
            deadline = time.monotonic() + args.timeout
            while run["status"] not in _TERMINAL_STATUSES:
                if time.monotonic() >= deadline:
                    print(f"replay run {run_id} {run['status']} — still running", file=sys.stderr)
                    return 1
                time.sleep(2)
                poll = client.get(f"/v1/runs/{run_id}")
                poll.raise_for_status()
                run = poll.json()
            return _report_terminal_run(run, wall_start)
    except httpx.HTTPStatusError as error:
        return _report_http_error(error)
    except httpx.HTTPError as error:
        print(f"error: could not reach {ctx.url}: {error}", file=sys.stderr)
        return 1


def add_parsers(subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """`tamtree eval` and `tamtree replay`."""
    eval_p = subparsers.add_parser("eval", help="run eval suites headless")
    eval_sub = eval_p.add_subparsers(dest="eval_command", required=True)
    eval_run = eval_sub.add_parser("run", help="run a suite against a flow and gate on its score")
    eval_run.add_argument("suite", help="eval suite id or name in the context workspace")
    eval_run.add_argument("--flow", required=True, help="flow id or name to evaluate (published)")
    eval_run.add_argument(
        "--min-score",
        type=float,
        default=1.0,
        help="gate: fail (nonzero exit) below this weighted score (default 1.0)",
    )
    eval_run.add_argument("--json", action="store_true", help="machine-readable verdict on stdout")
    eval_run.add_argument("--context", default=None, help="CLI context to target (else current)")
    eval_run.add_argument(
        "--timeout", type=float, default=300.0, help="max seconds to poll (default 300)"
    )

    replay = subparsers.add_parser("replay", help="re-run a run from one node")
    replay.add_argument("run", help="the run id to replay")
    replay.add_argument(
        "--from", dest="from_step", required=True, help="node id to re-execute from"
    )
    replay.add_argument("--watch", action="store_true", help="stream the run's event feed")
    replay.add_argument("--context", default=None, help="CLI context to target (else current)")
    replay.add_argument(
        "--timeout", type=float, default=120.0, help="max seconds to poll (default 120)"
    )
