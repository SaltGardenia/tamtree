"""`tamtree dev`: watch a workspace tree, validate flows against the
context, live-push drafts. Hermetic: the sync core (`_dev_sync_once`) is driven
directly over `httpx.MockTransport`, and the CLI `--once` pass is exercised the
same way — no real filesystem watch, no running instance.
"""

import time
from pathlib import Path

import httpx
import pytest
from tamtree_server.cli import main
from tamtree_server.cli.develop import _dev_fingerprint, _dev_sync_once, _dev_watch_root

_GOOD_FLOW = (
    b"apiVersion: tamtree/v1\nkind: Flow\nmetadata:\n  name: h\n"
    b"spec:\n  nodes:\n    - id: n1\n      type: noop\n      type_version: 1\n"
)
_CATALOG = {"api_version": "tamtree/v1", "items": [{"type": "noop", "version": 1}]}


def _write_flow(root: Path, body: bytes = _GOOD_FLOW, name: str = "h.yaml") -> None:
    (root / "flows").mkdir(parents=True, exist_ok=True)
    (root / "flows" / name).write_bytes(body)


def _transport(record: dict[str, object]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        record.setdefault("paths", []).append(request.url.path)  # type: ignore[attr-defined]
        if request.url.path == "/v1/node-types":
            return httpx.Response(200, json=_CATALOG)
        if request.url.path == "/v1/sync/import":
            record["imported"] = True
            return httpx.Response(200, json={"created": {"flows": ["h"]}, "updated": {}})
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def _client(record: dict[str, object]) -> httpx.Client:
    return httpx.Client(base_url="http://t.test", transport=_transport(record))


# -- sync core ------------------------------------------------------------------


def test_sync_once_valid_flow_pushes(tmp_path: Path) -> None:
    _write_flow(tmp_path)
    record: dict[str, object] = {}
    pushed, errors = _dev_sync_once(_client(record), tmp_path)
    assert (pushed, errors) == (1, [])
    assert record.get("imported") is True


def test_sync_once_invalid_pin_reports_and_skips_push(tmp_path: Path) -> None:
    # pin a node at v2 while the target only has v1 → diagnostic, no push.
    _write_flow(tmp_path, _GOOD_FLOW.replace(b"type_version: 1", b"type_version: 2"))
    record: dict[str, object] = {}
    pushed, errors = _dev_sync_once(_client(record), tmp_path)
    assert pushed == 0
    assert any("pinned at v2" in e for e in errors)
    assert record.get("imported") is None  # never pushed


def test_sync_once_malformed_yaml_reports_and_skips_push(tmp_path: Path) -> None:
    _write_flow(tmp_path, b"apiVersion: tamtree/v1\nkind: Flow\n:::not valid: :\n")
    record: dict[str, object] = {}
    pushed, errors = _dev_sync_once(_client(record), tmp_path)
    assert pushed == 0
    assert any("invalid YAML" in e for e in errors)
    assert record.get("imported") is None


def test_sync_once_empty_tree_errors(tmp_path: Path) -> None:
    record: dict[str, object] = {}
    pushed, errors = _dev_sync_once(_client(record), tmp_path)
    assert pushed == 0
    assert any("no resource files" in e for e in errors)


# -- watch-root + fingerprint ---------------------------------------------------


def test_watch_root_prefers_dist(tmp_path: Path) -> None:
    (tmp_path / "dist" / "flows").mkdir(parents=True)
    assert _dev_watch_root(tmp_path) == tmp_path / "dist"


def test_watch_root_falls_back_to_source(tmp_path: Path) -> None:
    (tmp_path / "flows").mkdir()
    assert _dev_watch_root(tmp_path) == tmp_path


def test_fingerprint_changes_on_edit(tmp_path: Path) -> None:
    _write_flow(tmp_path)
    before = _dev_fingerprint(tmp_path)
    time.sleep(0.01)
    (tmp_path / "flows" / "h.yaml").write_bytes(_GOOD_FLOW + b"\n# touched\n")
    assert _dev_fingerprint(tmp_path) != before


# -- CLI `dev --once` -----------------------------------------------------------


@pytest.fixture
def ctx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TAMTREE_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("TAMTREE_CONTEXT_KEYRING", "off")
    monkeypatch.delenv("TAMTREE_API_KEY", raising=False)
    main(["login", "http://t.test", "--key", "ttk_dev", "--context", "dev"])


def _inject(monkeypatch: pytest.MonkeyPatch, record: dict[str, object]) -> None:
    real = httpx.Client

    def factory(*args: object, **kwargs: object) -> httpx.Client:
        kwargs.pop("transport", None)
        return real(*args, transport=_transport(record), **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(httpx, "Client", factory)


def test_cli_dev_once_valid_pushes(
    ctx: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = tmp_path / "ws"
    _write_flow(ws)
    record: dict[str, object] = {}
    _inject(monkeypatch, record)
    assert main(["dev", str(ws), "--once", "--context", "dev"]) == 0
    assert record.get("imported") is True
    assert "pushed 1 file(s)" in capsys.readouterr().out


def test_cli_dev_once_invalid_returns_nonzero(
    ctx: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = tmp_path / "ws"
    _write_flow(ws, _GOOD_FLOW.replace(b"type_version: 1", b"type_version: 2"))
    record: dict[str, object] = {}
    _inject(monkeypatch, record)
    assert main(["dev", str(ws), "--once", "--context", "dev"]) == 1
    assert record.get("imported") is None
    assert "not pushed" in capsys.readouterr().err
