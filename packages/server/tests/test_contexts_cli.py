"""Named CLI contexts (`~/.tamtree/config.yaml`).

Two lanes, both hermetic: a `TAMTREE_CONFIG_DIR` tmp dir isolates the store, and
`TAMTREE_CONTEXT_KEYRING=off` forces the file fallback so the real OS keychain is
never touched. The keyring branch is exercised with an in-memory fake injected via
`contexts._keyring`, so no test depends on a machine backend.
"""

import json
from pathlib import Path

import httpx
import pytest
from tamtree_server.cli import contexts, main


@pytest.fixture
def cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    config_dir = tmp_path / "cfg"
    monkeypatch.setenv("TAMTREE_CONFIG_DIR", str(config_dir))
    monkeypatch.setenv("TAMTREE_CONTEXT_KEYRING", "off")  # force the file fallback
    monkeypatch.delenv("TAMTREE_API_KEY", raising=False)
    return config_dir


# -- store: file-fallback mode --------------------------------------------------


def test_login_writes_yaml_context_0600(cfg: Path) -> None:
    used_keyring = contexts.set_login("local", "http://localhost:8080/", "ttk_abc")
    assert used_keyring is False
    config = cfg / "config.yaml"
    assert config.exists()
    assert oct(config.stat().st_mode)[-3:] == "600"  # holds an inline key
    resolved = contexts.resolve(None)
    assert (resolved.name, resolved.url, resolved.api_key) == (
        "local",
        "http://localhost:8080",
        "ttk_abc",
    )


def test_two_contexts_use_switches_current(cfg: Path) -> None:
    contexts.set_login("local", "http://localhost:8080", "ttk_local")
    contexts.set_login("cloud", "https://tamtree.example", "ttk_cloud", workspace="prod")
    # login switched current to the last one written.
    assert contexts.resolve(None).name == "cloud"
    assert contexts.resolve(None).workspace == "prod"
    contexts.use("local")
    assert contexts.resolve(None).name == "local"
    # a named target ignores the current pointer.
    assert contexts.resolve("cloud").url == "https://tamtree.example"


def test_resolve_unknown_context_errors(cfg: Path) -> None:
    contexts.set_login("local", "http://localhost:8080", "ttk_local")
    with pytest.raises(SystemExit, match="unknown context 'nope'"):
        contexts.resolve("nope")
    with pytest.raises(SystemExit, match="unknown context 'nope'"):
        contexts.use("nope")


def test_env_key_overrides_stored_key(cfg: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    contexts.set_login("local", "http://localhost:8080", "ttk_stored")
    monkeypatch.setenv("TAMTREE_API_KEY", "ttk_env")
    assert contexts.resolve("local").api_key == "ttk_env"


def test_legacy_config_json_still_resolves(cfg: Path) -> None:
    # an earlier login (config.json) with no config.yaml → back-compat "default".
    cfg.mkdir(parents=True)
    (cfg / "config.json").write_text(
        json.dumps({"base_url": "http://old.test", "api_key": "ttk_legacy"})
    )
    resolved = contexts.resolve(None)
    assert (resolved.name, resolved.url, resolved.api_key) == (
        "default",
        "http://old.test",
        "ttk_legacy",
    )


def test_not_logged_in_errors(cfg: Path) -> None:
    with pytest.raises(SystemExit, match="not logged in"):
        contexts.resolve(None)


# -- store: keyring branch (in-memory fake) -------------------------------------


class _FakeKeyring:
    """Stands in for the `keyring` module: set/get/delete over an in-memory map."""

    def __init__(self) -> None:
        self.store: dict[tuple[str, str], str] = {}

    def set_password(self, service: str, name: str, key: str) -> None:
        self.store[(service, name)] = key

    def get_password(self, service: str, name: str) -> str | None:
        return self.store.get((service, name))

    def delete_password(self, service: str, name: str) -> None:
        self.store.pop((service, name), None)


def test_key_goes_to_keyring_not_the_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TAMTREE_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.delenv("TAMTREE_API_KEY", raising=False)
    monkeypatch.delenv("TAMTREE_CONTEXT_KEYRING", raising=False)
    fake = _FakeKeyring()
    monkeypatch.setattr(contexts, "_keyring", lambda: fake)

    used_keyring = contexts.set_login("cloud", "https://tamtree.example", "ttk_secret")
    assert used_keyring is True
    # the secret is in the keyring, and NOT anywhere in the on-disk config.
    assert fake.store[("tamtree", "cloud")] == "ttk_secret"
    config_text = (tmp_path / "cfg" / "config.yaml").read_text()
    assert "ttk_secret" not in config_text
    assert "keyring: true" in config_text
    # and it round-trips back out of the keyring.
    assert contexts.resolve("cloud").api_key == "ttk_secret"


def test_keyring_gone_reports_clearly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TAMTREE_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.delenv("TAMTREE_API_KEY", raising=False)
    monkeypatch.delenv("TAMTREE_CONTEXT_KEYRING", raising=False)
    monkeypatch.setattr(contexts, "_keyring", lambda: _FakeKeyring())
    contexts.set_login("cloud", "https://tamtree.example", "ttk_secret")
    # the keyring vanishes (e.g. moved machines) → a plain-language re-login hint.
    monkeypatch.setattr(contexts, "_keyring", lambda: None)
    with pytest.raises(SystemExit, match="OS keyring, which isn't readable here"):
        contexts.resolve("cloud")


# -- CLI surface ----------------------------------------------------------------


def test_cli_login_never_prints_the_key(cfg: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["login", "https://tamtree.example", "--key", "ttk_topsecret"]) == 0
    out = capsys.readouterr().out
    assert "ttk_topsecret" not in out
    assert "logged in" in out


def test_cli_login_leaves_no_key_in_project_dir(
    cfg: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    (project / "existing.txt").write_text("workspace files")
    main(["login", "https://tamtree.example", "--key", "ttk_projsecret", "--context", "local"])
    # nothing under the project directory contains the key.
    for path in project.rglob("*"):
        if path.is_file():
            assert b"ttk_projsecret" not in path.read_bytes()


def test_cli_use_and_context_ls(cfg: Path, capsys: pytest.CaptureFixture[str]) -> None:
    main(["login", "http://localhost:8080", "--key", "ttk_l", "--context", "local"])
    main(["login", "https://tamtree.example", "--key", "ttk_c", "--context", "cloud"])
    assert main(["use", "local"]) == 0
    assert main(["context", "ls"]) == 0
    out = capsys.readouterr().out
    assert "* local" in out  # current marked
    assert "cloud" in out
    assert "ttk_" not in out  # keys never listed


def _inject_transport(monkeypatch: pytest.MonkeyPatch, transport: httpx.MockTransport) -> None:
    real = httpx.Client

    def factory(*args: object, **kwargs: object) -> httpx.Client:
        return real(*args, transport=transport, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(httpx, "Client", factory)


def test_cli_diff_targets_named_context(
    cfg: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tamtree_server.flows.git_sync import snapshot_to_zip

    main(["login", "http://prod.test", "--key", "ttk_prod", "--context", "prod"])
    # current is 'prod'; add a second context to prove --context selects, not current.
    main(["login", "http://staging.test", "--key", "ttk_stg", "--context", "staging"])

    flow = b"apiVersion: tamtree/v1\nkind: Flow\nmetadata:\n  name: h\nspec:\n  a: 1\n"
    ws = tmp_path / "ws"
    (ws / "flows").mkdir(parents=True)
    (ws / "flows" / "h.yaml").write_bytes(flow)

    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["host"] = request.url.host
        seen["auth"] = request.headers["authorization"]
        return httpx.Response(200, content=snapshot_to_zip({"flows/h.yaml": flow}))

    _inject_transport(monkeypatch, httpx.MockTransport(handler))
    assert main(["diff", "--dir", str(ws), "--context", "prod"]) == 0
    assert seen["host"] == "prod.test"  # --context won over the current 'staging'
    assert seen["auth"] == "Bearer ttk_prod"


def test_cli_validate_targets_context(
    cfg: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main(["login", "http://target.test", "--key", "ttk_t", "--context", "target"])
    flow_file = tmp_path / "flow.yaml"
    flow_file.write_text(
        "apiVersion: tamtree/v1\nkind: Flow\nmetadata:\n  name: h\n"
        "spec:\n  nodes:\n    - id: n1\n      type: noop\n      type_version: 1\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/node-types"
        assert request.headers["authorization"] == "Bearer ttk_t"
        return httpx.Response(
            200, json={"api_version": "tamtree/v1", "items": [{"type": "noop", "version": 1}]}
        )

    _inject_transport(monkeypatch, httpx.MockTransport(handler))
    assert main(["validate", str(flow_file), "--context", "target"]) == 0


def test_cli_validate_needs_a_target(cfg: Path, tmp_path: Path) -> None:
    flow_file = tmp_path / "flow.yaml"
    flow_file.write_text("apiVersion: tamtree/v1\nkind: Flow\nmetadata:\n  name: h\nspec: {}\n")
    with pytest.raises(SystemExit, match="--context <name> or --against <url>"):
        main(["validate", str(flow_file)])
