"""`tamtree run --watch`: render the SSE event feed as
think/act/observe lines with per-step token/cost. Hermetic: the renderer and SSE
parser are pure, and the streaming path is driven over `httpx.MockTransport`
returning a canned event-stream body (a FakeModel run's frames).
"""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from tamtree_server.cli import main
from tamtree_server.cli.runs import _iter_sse_events, _render_event, _watch_run

_RUN_ID = "0192a000-0000-7000-8000-000000000001"


# -- renderer -------------------------------------------------------------------


def test_render_think_act_observe() -> None:
    assert _render_event("think", {"summary": "plan it"}) == "  think: plan it"
    assert _render_event("think", {"summary": "Done.", "said": True}) == "  said: Done."
    assert _render_event("act", {"act_type": "tool", "target": "slack"}) == "  act: tool → slack"
    assert (
        _render_event("act", {"act_type": "delegate", "target": "researcher"})
        == "  act: delegate → researcher"
    )
    assert _render_event("observe", {"summary": "got 3 rows"}) == "  observe: got 3 rows"


def test_render_step_complete_has_token_and_cost() -> None:
    line = _render_event(
        "step_complete",
        {
            "step_id": "abcdef1234",
            "status": "succeeded",
            "tokens_in": 120,
            "tokens_out": 34,
            "cost_usd": 0.00123,
            "duration_ms": 815,
        },
    )
    assert line == "  done abcdef12 succeeded — 120+34 tok, $0.0012, 815ms"


def test_render_terminal_events() -> None:
    assert (
        _render_event(
            "run_complete", {"status": "succeeded", "total_cost_usd": 0.02, "duration_ms": 1200}
        )
        == "● run succeeded — $0.0200, 1200ms"
    )
    assert (
        _render_event("run_failed", {"error_code": "node_error", "message": "boom"})
        == "● run failed [node_error]: boom"
    )


def test_render_hidden_events_return_none() -> None:
    assert _render_event("token", {"delta": "hi"}) is None
    assert _render_event("usage", {"cost_usd": 1.0}) is None


# -- SSE parser -----------------------------------------------------------------


def test_iter_sse_events_parses_event_and_data() -> None:
    raw = [
        "event: think",
        'data: {"summary": "hi"}',
        "",
        ": heartbeat",
        "event: run_complete",
        'data: {"status": "succeeded"}',
        "",
    ]
    assert list(_iter_sse_events(raw)) == [
        ("think", '{"summary": "hi"}'),
        ("run_complete", '{"status": "succeeded"}'),
    ]


# -- _watch_run over a canned stream --------------------------------------------


def _sse(events: list[tuple[str, dict[str, Any]]]) -> bytes:
    return b"".join(
        f"event: {name}\ndata: {json.dumps(data)}\n\n".encode() for name, data in events
    )


_FAKE_RUN: list[tuple[str, dict[str, Any]]] = [
    ("step_start", {"step_id": "s1", "node_id": "intake", "node_type": "agent"}),
    ("think", {"summary": "read the ticket"}),
    ("act", {"act_type": "tool", "target": "lookup_order"}),
    ("observe", {"summary": "order #42 found"}),
    (
        "step_complete",
        {
            "step_id": "s1aaaaaa",
            "status": "succeeded",
            "tokens_in": 200,
            "tokens_out": 50,
            "cost_usd": 0.004,
            "duration_ms": 900,
        },
    ),
    ("run_complete", {"status": "succeeded", "total_cost_usd": 0.004, "duration_ms": 950}),
]


def _stream_client(body: bytes, record: dict[str, str] | None = None) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if record is not None:
            record["path"] = request.url.path
        return httpx.Response(200, content=body)

    return httpx.Client(base_url="http://t.test", transport=httpx.MockTransport(handler))


def test_watch_run_renders_and_succeeds(capsys: pytest.CaptureFixture[str]) -> None:
    record: dict[str, str] = {}
    rc = _watch_run(_stream_client(_sse(_FAKE_RUN), record), _RUN_ID)
    assert rc == 0
    assert record["path"] == f"/v1/runs/{_RUN_ID}/stream"
    out = capsys.readouterr().out.splitlines()
    assert out == [
        "→ step intake [agent]",
        "  think: read the ticket",
        "  act: tool → lookup_order",
        "  observe: order #42 found",
        "  done s1aaaaaa succeeded — 200+50 tok, $0.0040, 900ms",
        "● run succeeded — $0.0040, 950ms",
    ]


def test_watch_run_failed_returns_nonzero(capsys: pytest.CaptureFixture[str]) -> None:
    body = _sse([("run_failed", {"error_code": "node_error", "message": "kaboom"})])
    assert _watch_run(_stream_client(body), _RUN_ID) == 1
    assert "run failed [node_error]: kaboom" in capsys.readouterr().out


def test_watch_run_complete_nonsucceeded_returns_nonzero() -> None:
    body = _sse([("run_complete", {"status": "cancelled"})])
    assert _watch_run(_stream_client(body), _RUN_ID) == 1


# -- CLI `run --watch` end to end -----------------------------------------------


@pytest.fixture
def ctx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TAMTREE_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("TAMTREE_CONTEXT_KEYRING", "off")
    monkeypatch.delenv("TAMTREE_API_KEY", raising=False)
    main(["login", "http://t.test", "--key", "ttk_w", "--context", "dev"])


def test_cli_run_watch_streams(
    ctx: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    body = _sse(_FAKE_RUN)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            assert request.url.path == f"/v1/flows/{_RUN_ID}/run"
            return httpx.Response(202, json={"run": {"id": _RUN_ID, "status": "running"}})
        assert request.url.path == f"/v1/runs/{_RUN_ID}/stream"
        return httpx.Response(200, content=body)

    transport = httpx.MockTransport(handler)
    real = httpx.Client

    def factory(*args: object, **kwargs: object) -> httpx.Client:
        kwargs.pop("transport", None)
        return real(*args, transport=transport, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(httpx, "Client", factory)
    # a UUID flow ref skips the flow-list resolve and goes straight to /run.
    assert main(["run", _RUN_ID, "--watch", "--context", "dev"]) == 0
    out = capsys.readouterr().out
    assert "think: read the ticket" in out
    assert "run succeeded" in out
