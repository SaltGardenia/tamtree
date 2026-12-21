"""The API serves the built studio SPA when TAMTREE_STATIC_DIR is set
(api service = server + frontend static); unset leaves the app unchanged."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tamtree_server.platform.app import create_app

INDEX_HTML = '<!doctype html><div id="root"></div>'
APP_JS = "console.log('tamtree')"


@pytest.fixture
def static_dir(tmp_path: Path) -> Path:
    (tmp_path / "index.html").write_text(INDEX_HTML)
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "app.js").write_text(APP_JS)
    return tmp_path


def test_spa_served_when_static_dir_set(static_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TAMTREE_STATIC_DIR", str(static_dir))
    client = TestClient(create_app())

    # index.html at the root and for client-side routes (react-router paths).
    assert client.get("/").status_code == 200
    assert client.get("/").text == INDEX_HTML
    assert client.get("/app/flows").text == INDEX_HTML

    # hashed bundles under /assets are served as-is.
    response = client.get("/assets/app.js")
    assert response.status_code == 200
    assert response.text == APP_JS

    # unknown API paths still 404 — never swallowed by the SPA catch-all.
    assert client.get("/api/does-not-exist").status_code == 404

    # exclusion is by path segment, not raw string prefix: a client route that
    # merely starts with an excluded word ("api", "v1", …) still gets the SPA.
    assert client.get("/apiary").text == INDEX_HTML
    assert client.get("/v1-beta/report").text == INDEX_HTML

    # real routes keep winning over the catch-all.
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "plugins_failed": 0}


def test_no_catch_all_when_static_dir_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TAMTREE_STATIC_DIR", raising=False)
    client = TestClient(create_app())
    assert client.get("/").status_code == 404
    assert client.get("/api/health").status_code == 200
