"""CLI unit lane — `compute_sync_diff`, `tamtree diff`, and instance-mode
`tamtree run`. Pure: no database, no testcontainers. HTTP is driven through
`httpx.MockTransport`, and the poll sleep is injected so the tests never wait.
"""

import json
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from tamtree_server.cli import main
from tamtree_server.cli.runs import _run_remote_flow
from tamtree_server.flows.git_sync import compute_sync_diff, snapshot_to_zip

# -- compute_sync_diff ----------------------------------------------------------

_FLOW = b"apiVersion: tamtree/v1\nkind: Flow\nmetadata:\n  name: hello\nspec:\n  a: 1\n  b: two\n"


def test_diff_identical_all_unchanged() -> None:
    snapshot = {"flows/hello.yaml": _FLOW, "skills/greet.md": b"# Greet\n"}
    diff = compute_sync_diff(snapshot, dict(snapshot))
    assert diff.unchanged == ["flows/hello.yaml", "skills/greet.md"]
    assert diff.added == diff.changed == diff.remote_only == []


def test_diff_yaml_reserialization_noise_is_unchanged() -> None:
    # different key order + quoting, structurally equal → not a change.
    local = (
        b"metadata:\n  name: hello\nspec:\n  b: 'two'\n  a: 1\napiVersion: tamtree/v1\nkind: Flow\n"
    )
    diff = compute_sync_diff({"flows/hello.yaml": _FLOW}, {"flows/hello.yaml": local})
    assert diff.unchanged == ["flows/hello.yaml"]
    assert diff.changed == []


def test_diff_genuinely_changed_yaml() -> None:
    local = _FLOW.replace(b"a: 1", b"a: 2")
    diff = compute_sync_diff({"flows/hello.yaml": _FLOW}, {"flows/hello.yaml": local})
    assert diff.changed == ["flows/hello.yaml"]
    assert diff.unchanged == []


def test_diff_added_and_remote_only() -> None:
    remote = {"flows/hello.yaml": _FLOW}
    local = {"flows/hello.yaml": _FLOW, "flows/new.yaml": _FLOW}
    diff = compute_sync_diff(remote, local)
    assert diff.added == ["flows/new.yaml"]
    assert diff.remote_only == []
    # the reverse: a file only on the instance is remote_only, never pruned.
    assert compute_sync_diff(local, remote).remote_only == ["flows/new.yaml"]


def test_diff_skill_bytes_compare() -> None:
    diff = compute_sync_diff({"skills/g.md": b"# A\n"}, {"skills/g.md": b"# B\n"})
    assert diff.changed == ["skills/g.md"]


def test_diff_unparseable_yaml_falls_back_to_bytes() -> None:
    # invalid YAML on both sides → byte compare, not a structural parse.
    bad = b"kind: Flow\n:::not: valid: yaml\n"
    assert compute_sync_diff({"flows/x.yaml": bad}, {"flows/x.yaml": bad}).unchanged == [
        "flows/x.yaml"
    ]
    assert compute_sync_diff({"flows/x.yaml": bad}, {"flows/x.yaml": bad + b" "}).changed == [
        "flows/x.yaml"
    ]


# -- CLI `diff` (httpx.MockTransport) -------------------------------------------


def _login(config_dir: Path, base_url: str = "http://tamtree.test") -> None:
    (config_dir / "config.json").write_text(
        json.dumps({"base_url": base_url, "api_key": "ttk_test"})
    )


def _inject_transport(monkeypatch: pytest.MonkeyPatch, transport: httpx.MockTransport) -> None:
    real = httpx.Client  # capture first to avoid recursing into the wrapper

    def factory(*args: object, **kwargs: object) -> httpx.Client:
        return real(*args, transport=transport, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(httpx, "Client", factory)


def _write_tree(root: Path, files: dict[str, bytes]) -> None:
    for rel, data in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def test_cli_diff_up_to_date(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    _login(config_dir)
    monkeypatch.setenv("TAMTREE_CONFIG_DIR", str(config_dir))

    remote = {"flows/hello.yaml": _FLOW, "skills/greet.md": b"# Greet\n"}
    workspace = tmp_path / "ws"
    _write_tree(workspace, remote)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/sync/export"
        return httpx.Response(200, content=snapshot_to_zip(remote))

    _inject_transport(monkeypatch, httpx.MockTransport(handler))
    assert main(["diff", "--dir", str(workspace)]) == 0
    assert "up to date" in capsys.readouterr().out


def test_cli_diff_reports_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    _login(config_dir)
    monkeypatch.setenv("TAMTREE_CONFIG_DIR", str(config_dir))

    remote = {"flows/hello.yaml": _FLOW}
    workspace = tmp_path / "ws"
    _write_tree(
        workspace,
        {"flows/hello.yaml": _FLOW.replace(b"a: 1", b"a: 2"), "flows/new.yaml": _FLOW},
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=snapshot_to_zip(remote))

    _inject_transport(monkeypatch, httpx.MockTransport(handler))
    assert main(["diff", "--dir", str(workspace)]) == 1
    out = capsys.readouterr().out
    assert "+ flows/new.yaml" in out
    assert "~ flows/hello.yaml" in out
    assert "create 1 and update 1" in out


def test_cli_diff_empty_tree_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    _login(config_dir)
    monkeypatch.setenv("TAMTREE_CONFIG_DIR", str(config_dir))
    with pytest.raises(SystemExit, match="no resource files found"):
        main(["diff", "--dir", str(tmp_path / "empty")])


# -- instance-mode `run` --------------------------------------------------------

_NO_SLEEP: Callable[[float], None] = lambda _s: None  # noqa: E731

_RUN_ID = "0192a000-0000-7000-8000-000000000001"


def _client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.Client:
    return httpx.Client(base_url="http://t", transport=httpx.MockTransport(handler))


def test_run_202_then_poll_to_succeeded() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        if request.method == "POST":
            return httpx.Response(202, json={"run": {"id": _RUN_ID, "status": "running"}})
        return httpx.Response(
            200,
            json={
                "id": _RUN_ID,
                "status": "succeeded",
                "error": None,
                "created_at": "2026-07-12T10:00:00+00:00",
                "completed_at": "2026-07-12T10:00:02+00:00",
            },
        )

    rc = _run_remote_flow(_client(handler), _RUN_ID, timeout_s=600, no_wait=False, sleep=_NO_SLEEP)
    assert rc == 0
    assert calls == [f"POST /v1/flows/{_RUN_ID}/run", f"GET /v1/runs/{_RUN_ID}"]


def test_run_terminal_failed_prints_message(capsys: pytest.CaptureFixture[str]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "run": {
                    "id": _RUN_ID,
                    "status": "failed",
                    "error": {"message": "step blew up"},
                }
            },
        )

    rc = _run_remote_flow(_client(handler), _RUN_ID, timeout_s=600, no_wait=False)
    assert rc == 1
    assert "step blew up" in capsys.readouterr().err


def test_run_resolves_name_over_paged_list() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/flows":
            if request.url.params.get("cursor") is None:
                return httpx.Response(
                    200,
                    json={"items": [{"id": "id-other", "name": "other"}], "next_cursor": "c2"},
                )
            return httpx.Response(
                200, json={"items": [{"id": _RUN_ID, "name": "wanted"}], "next_cursor": None}
            )
        assert request.url.path == f"/v1/flows/{_RUN_ID}/run"
        return httpx.Response(200, json={"run": {"id": _RUN_ID, "status": "succeeded"}})

    rc = _run_remote_flow(_client(handler), "wanted", timeout_s=600, no_wait=False)
    assert rc == 0


def test_run_unknown_name_lists_known() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"items": [{"id": "id-a", "name": "alpha"}], "next_cursor": None}
        )

    with pytest.raises(SystemExit, match="alpha"):
        _run_remote_flow(_client(handler), "missing", timeout_s=600, no_wait=False)


def test_run_no_wait_skips_polling() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(202, json={"run": {"id": _RUN_ID, "status": "running"}})

    rc = _run_remote_flow(_client(handler), _RUN_ID, timeout_s=600, no_wait=True)
    assert rc == 0
    assert calls == [f"/v1/flows/{_RUN_ID}/run"]  # no /v1/runs poll


def test_run_uuid_skips_list_call() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(200, json={"run": {"id": _RUN_ID, "status": "succeeded"}})

    rc = _run_remote_flow(_client(handler), _RUN_ID, timeout_s=600, no_wait=False)
    assert rc == 0
    # a UUID ref goes straight to /run — the flow list is never queried.
    assert calls == [f"/v1/flows/{_RUN_ID}/run"]


def test_run_403_on_list_tells_user_to_pass_id() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"code": "forbidden", "message": "nope"})

    with pytest.raises(SystemExit, match="pass the flow id"):
        _run_remote_flow(_client(handler), "byname", timeout_s=600, no_wait=False)


def test_run_local_file_dispatches_to_flow_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: dict[str, object] = {}

    def fake_run_flow_file(path: str, *, trigger_input: dict[str, object] | None = None) -> int:
        captured["path"] = path
        captured["trigger_input"] = trigger_input
        return 0

    monkeypatch.setattr("tamtree_server.cli.runs._run_flow_file", fake_run_flow_file)
    flow_file = tmp_path / "flow.json"
    flow_file.write_text("{}")
    assert main(["run", str(flow_file)]) == 0
    assert captured["path"] == str(flow_file)
    assert captured["trigger_input"] is None


# -- `--input`: a trigger payload from the command line -------------------------


def _capture_run_body(payloads: list[object]) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        payloads.append(json.loads(request.content) if request.content else None)
        return httpx.Response(200, json={"run": {"id": _RUN_ID, "status": "succeeded"}})

    return handler


def test_run_input_reaches_the_instance_as_the_trigger_payload() -> None:
    payloads: list[object] = []
    rc = _run_remote_flow(
        _client(_capture_run_body(payloads)),
        _RUN_ID,
        timeout_s=600,
        no_wait=False,
        trigger_input={"topic": "sea otters"},
    )
    assert rc == 0
    assert payloads == [{"input": {"topic": "sea otters"}}]


def test_run_without_input_still_posts_no_body() -> None:
    """The historical call shape. A flow with no trigger input must not start
    sending `{"input": null}` just because the flag exists."""
    payloads: list[object] = []
    _run_remote_flow(_client(_capture_run_body(payloads)), _RUN_ID, timeout_s=600, no_wait=False)
    assert payloads == [None]


def test_run_input_accepts_a_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake_run_flow_file(path: str, *, trigger_input: dict[str, object] | None = None) -> int:
        captured["trigger_input"] = trigger_input
        return 0

    monkeypatch.setattr("tamtree_server.cli.runs._run_flow_file", fake_run_flow_file)
    flow_file = tmp_path / "flow.json"
    flow_file.write_text("{}")
    payload_file = tmp_path / "payload.json"
    payload_file.write_text('{"topic": "kelp forests"}')

    assert main(["run", str(flow_file), "--input", f"@{payload_file}"]) == 0
    assert captured["trigger_input"] == {"topic": "kelp forests"}


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("not json", "not valid JSON"),
        ("[1, 2]", "must be a JSON object"),
        ('"otters"', "must be a JSON object"),
        ("@/nonexistent/payload.json", "no such file"),
    ],
)
def test_run_input_refuses_what_cannot_be_a_trigger_item(raw: str, message: str) -> None:
    """Refused before the run starts. The alternative is a run that begins, does
    real work, and fails several nodes in on a trigger item of the wrong shape."""
    from tamtree_server.cli.runs import _parse_trigger_input

    with pytest.raises(SystemExit, match=message):
        _parse_trigger_input(raw)
