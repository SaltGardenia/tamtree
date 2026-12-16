"""`tamtree worker --debug`: a debugpy listener that is dev-only.
Prod boot must refuse (discipline, like TAMTREE_DEV_PLUGINS_DIR); dev
attaches. The listener is faked so no real socket is opened.
"""

import sys
import types

import pytest
from tamtree_server.cli.worker import _start_debugpy


def test_debug_refuses_in_prod() -> None:
    with pytest.raises(SystemExit, match="dev-only and must not be used under TAMTREE_ENV=prod"):
        _start_debugpy("prod")


def test_debug_attaches_in_dev(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    listened: list[tuple[str, int]] = []
    fake = types.ModuleType("debugpy")
    fake.listen = lambda addr: listened.append(addr)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "debugpy", fake)

    _start_debugpy("dev", port=5999)
    assert listened == [("127.0.0.1", 5999)]
    assert "debugpy listening on 127.0.0.1:5999" in capsys.readouterr().out


def test_debug_missing_debugpy_errors_clearly(monkeypatch: pytest.MonkeyPatch) -> None:
    # simulate debugpy not installed: importing it raises ImportError.
    monkeypatch.setitem(sys.modules, "debugpy", None)
    with pytest.raises(SystemExit, match="needs debugpy"):
        _start_debugpy("dev")
