"""`tamtree eval run <suite> --flow <flow>`: run a suite headless
and gate on its weighted score. Hermetic: the gate report and suite resolution
are pure, and the trigger→poll→gate loop is driven over `httpx.MockTransport`
with an injected `sleep` so no test actually waits.
"""

import json
from pathlib import Path

import httpx
import pytest
from tamtree_server.cli import main
from tamtree_server.cli.evals import _eval_gate_report, _eval_run_core, _resolve_suite_id

_SUITE = "0192a000-0000-7000-8000-0000000000a1"
_FLOW = "0192a000-0000-7000-8000-0000000000f1"
_EVAL = "0192a000-0000-7000-8000-0000000000e1"


# -- gate report (pure) ---------------------------------------------------------


def test_gate_pass_when_score_meets_min(capsys: pytest.CaptureFixture[str]) -> None:
    run = {"id": _EVAL, "status": "succeeded", "score": 1.0, "results": []}
    rc = _eval_gate_report(run, suite_id=_SUITE, flow_id=_FLOW, min_score=1.0, as_json=False)
    assert rc == 0
    assert "PASS" in capsys.readouterr().out


def test_gate_fail_when_score_below_min(capsys: pytest.CaptureFixture[str]) -> None:
    run = {"id": _EVAL, "status": "succeeded", "score": 0.6, "results": []}
    rc = _eval_gate_report(run, suite_id=_SUITE, flow_id=_FLOW, min_score=0.8, as_json=False)
    assert rc == 1
    assert "FAIL" in capsys.readouterr().out


def test_gate_fail_when_run_failed() -> None:
    run = {"id": _EVAL, "status": "failed", "score": None, "error": "boom"}
    rc = _eval_gate_report(run, suite_id=_SUITE, flow_id=_FLOW, min_score=1.0, as_json=False)
    assert rc == 1


def test_gate_json_envelope(capsys: pytest.CaptureFixture[str]) -> None:
    run = {"id": _EVAL, "status": "succeeded", "score": 0.75, "results": [{"passed": False}]}
    rc = _eval_gate_report(run, suite_id=_SUITE, flow_id=_FLOW, min_score=0.9, as_json=True)
    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "suite_id": _SUITE,
        "flow_id": _FLOW,
        "eval_run_id": _EVAL,
        "status": "succeeded",
        "score": 0.75,
        "min_score": 0.9,
        "passed": False,
        "error": None,
        "results": [{"passed": False}],
    }


# -- suite resolution -----------------------------------------------------------


def _suites_client(items: list[dict[str, str]]) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/eval-suites"
        return httpx.Response(200, json={"items": items})

    return httpx.Client(base_url="http://t.test", transport=httpx.MockTransport(handler))


def test_resolve_suite_uuid_passthrough() -> None:
    # A UUID never hits the network.
    client = httpx.Client(
        base_url="http://t.test",
        transport=httpx.MockTransport(lambda r: httpx.Response(500)),
    )
    assert _resolve_suite_id(client, _SUITE) == _SUITE


def test_resolve_suite_by_name() -> None:
    client = _suites_client([{"id": _SUITE, "name": "triage"}])
    assert _resolve_suite_id(client, "triage") == _SUITE


def test_resolve_suite_unknown_name_exits() -> None:
    client = _suites_client([{"id": _SUITE, "name": "triage"}])
    with pytest.raises(SystemExit):
        _resolve_suite_id(client, "nope")


# -- trigger -> poll -> gate over a canned instance -----------------------------


def _gate_client(final: dict[str, object]) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            assert request.url.path == f"/v1/eval-suites/{_SUITE}/run"
            return httpx.Response(202, json={"id": _EVAL, "status": "queued", "score": None})
        assert request.url.path == f"/v1/eval-suites/{_SUITE}/runs/{_EVAL}"
        return httpx.Response(200, json=final)

    return httpx.Client(base_url="http://t.test", transport=httpx.MockTransport(handler))


def test_eval_run_core_gate_pass() -> None:
    client = _gate_client({"id": _EVAL, "status": "succeeded", "score": 1.0, "results": []})
    rc = _eval_run_core(
        client, _SUITE, _FLOW, min_score=1.0, as_json=False, timeout_s=30, sleep=lambda _: None
    )
    assert rc == 0


def test_eval_run_core_gate_fail() -> None:
    client = _gate_client({"id": _EVAL, "status": "succeeded", "score": 0.5, "results": []})
    rc = _eval_run_core(
        client, _SUITE, _FLOW, min_score=1.0, as_json=False, timeout_s=30, sleep=lambda _: None
    )
    assert rc == 1


# -- CLI end to end -------------------------------------------------------------


@pytest.fixture
def ctx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TAMTREE_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("TAMTREE_CONTEXT_KEYRING", "off")
    monkeypatch.delenv("TAMTREE_API_KEY", raising=False)
    main(["login", "http://t.test", "--key", "ttk_w", "--context", "dev"])


def test_cli_eval_run_gate(
    ctx: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(202, json={"id": _EVAL, "status": "queued", "score": None})
        return httpx.Response(
            200, json={"id": _EVAL, "status": "succeeded", "score": 1.0, "results": []}
        )

    transport = httpx.MockTransport(handler)
    real = httpx.Client

    def factory(*args: object, **kwargs: object) -> httpx.Client:
        kwargs.pop("transport", None)
        return real(*args, transport=transport, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(httpx, "Client", factory)
    monkeypatch.setattr("time.sleep", lambda _: None)
    rc = main(["eval", "run", _SUITE, "--flow", _FLOW, "--min-score", "1.0", "--context", "dev"])
    assert rc == 0
    assert "PASS" in capsys.readouterr().out
