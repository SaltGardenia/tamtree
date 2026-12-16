"""Unit lane — `tamtree validate --against <url>`: the pure diagnostic
helpers and the full CLI path. HTTP is driven through `httpx.MockTransport` and
the login key comes from a `TAMTREE_CONFIG_DIR` fixture, so nothing touches a
network or a real instance.
"""

import json
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
import yaml
from tamtree_server.cli import main
from tamtree_server.cli.develop import _collect_flow_files, _diagnose_flow, _resolve_target_key

_API = "tamtree.dev/v1"


def _flow_doc(*, api_version: str = _API, nodes: list[dict[str, object]]) -> dict[str, object]:
    return {
        "apiVersion": api_version,
        "kind": "Flow",
        "metadata": {"name": "triage"},
        "spec": {"api_version": api_version, "flow_type": "pipeline", "nodes": nodes},
    }


# -- _diagnose_flow -------------------------------------------------------------


def test_diagnose_clean_pass_when_target_matches() -> None:
    doc = _flow_doc(nodes=[{"id": "a", "type": "custom.sentiment", "type_version": 2}])
    assert _diagnose_flow("triage.yaml", doc, _API, {"custom.sentiment": 2}) == []


def test_diagnose_newer_target_still_runs_an_older_pin() -> None:
    # manifests are append-only within a major: target v3 runs a v2 pin.
    doc = _flow_doc(nodes=[{"id": "a", "type": "custom.sentiment", "type_version": 2}])
    assert _diagnose_flow("triage.yaml", doc, _API, {"custom.sentiment": 3}) == []


def test_diagnose_pin_above_target_version_is_a_per_node_error() -> None:
    doc = _flow_doc(nodes=[{"id": "classify", "type": "custom.sentiment", "type_version": 2}])
    issues = _diagnose_flow("triage.yaml", doc, _API, {"custom.sentiment": 1})
    assert len(issues) == 1
    assert "'classify'" in issues[0]
    assert "custom.sentiment" in issues[0]
    assert "v2" in issues[0] and "v1" in issues[0]


def test_diagnose_uninstalled_node_type_is_a_per_node_error() -> None:
    doc = _flow_doc(nodes=[{"id": "classify", "type": "custom.sentiment", "type_version": 1}])
    issues = _diagnose_flow("triage.yaml", doc, _API, {"tamtree.set": 1})
    assert issues == [
        "triage.yaml: node 'classify' type 'custom.sentiment' is not installed on the target"
    ]


def test_diagnose_api_version_mismatch() -> None:
    doc = _flow_doc(api_version="tamtree.dev/v2", nodes=[])
    issues = _diagnose_flow("triage.yaml", doc, _API, {})
    assert len(issues) == 1
    assert "apiVersion" in issues[0]


# -- _collect_flow_files --------------------------------------------------------


def test_collect_single_file(tmp_path: Path) -> None:
    f = tmp_path / "one.yaml"
    f.write_text("apiVersion: tamtree.dev/v1\n")
    assert _collect_flow_files(f) == [f]


def test_collect_project_dist(tmp_path: Path) -> None:
    (tmp_path / "dist" / "flows").mkdir(parents=True)
    a = tmp_path / "dist" / "flows" / "a.yaml"
    b = tmp_path / "dist" / "flows" / "b.yaml"
    a.write_text("x")
    b.write_text("y")
    assert _collect_flow_files(tmp_path) == [a, b]


def test_collect_empty_returns_nothing(tmp_path: Path) -> None:
    assert _collect_flow_files(tmp_path) == []


# -- _resolve_target_key --------------------------------------------------------


def test_resolve_key_prefers_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TAMTREE_API_KEY", "ttk_env")
    assert _resolve_target_key("http://any") == "ttk_env"


def test_resolve_key_uses_login_only_for_the_matching_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("TAMTREE_API_KEY", raising=False)
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "config.json").write_text(
        json.dumps({"base_url": "http://tamtree.test", "api_key": "ttk_stored"})
    )
    monkeypatch.setenv("TAMTREE_CONFIG_DIR", str(config_dir))
    assert _resolve_target_key("http://tamtree.test") == "ttk_stored"
    with pytest.raises(SystemExit, match="no API key for http://other"):
        _resolve_target_key("http://other")


# -- full CLI path (httpx.MockTransport) ----------------------------------------


def _inject_transport(monkeypatch: pytest.MonkeyPatch, transport: httpx.MockTransport) -> None:
    real = httpx.Client

    def factory(*args: object, **kwargs: object) -> httpx.Client:
        return real(*args, transport=transport, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(httpx, "Client", factory)


def _write_project(root: Path, nodes: list[dict[str, object]]) -> None:
    flows = root / "dist" / "flows"
    flows.mkdir(parents=True)
    (flows / "triage.yaml").write_text(yaml.safe_dump(_flow_doc(nodes=nodes)))


def _catalog_handler(
    items: list[dict[str, object]],
) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/node-types"
        assert request.headers["Authorization"] == "Bearer ttk_env"
        return httpx.Response(200, json={"api_version": _API, "items": items})

    return handler


def test_cli_validate_clean_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("TAMTREE_API_KEY", "ttk_env")
    _write_project(tmp_path, [{"id": "s", "type": "custom.sentiment", "type_version": 2}])
    _inject_transport(
        monkeypatch,
        httpx.MockTransport(_catalog_handler([{"type": "custom.sentiment", "version": 2}])),
    )
    assert main(["validate", str(tmp_path), "--against", "http://tamtree.test"]) == 0
    assert "every node pin resolves" in capsys.readouterr().out


def test_cli_validate_reports_pin_above_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("TAMTREE_API_KEY", "ttk_env")
    _write_project(tmp_path, [{"id": "s", "type": "custom.sentiment", "type_version": 2}])
    # target exposes only v1 of the node ⇒ per-node error, nonzero exit.
    _inject_transport(
        monkeypatch,
        httpx.MockTransport(_catalog_handler([{"type": "custom.sentiment", "version": 1}])),
    )
    assert main(["validate", str(tmp_path), "--against", "http://tamtree.test"]) == 1
    err = capsys.readouterr().err
    assert "'s'" in err and "custom.sentiment" in err
    assert "1 problem(s)" in err


def test_cli_validate_nothing_to_validate_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TAMTREE_API_KEY", "ttk_env")
    with pytest.raises(SystemExit, match="nothing to validate"):
        main(["validate", str(tmp_path), "--against", "http://tamtree.test"])
