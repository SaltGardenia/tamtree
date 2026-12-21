"""The api role serves the embeddable widget bundle at
`GET /widget.js` (when `TAMTREE_WIDGET_BUNDLE` points at the built IIFE) plus a
first-party `GET /widget/{id}/embed` page for the iframe variant."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tamtree_server.platform.app import create_app

BUNDLE_JS = "!function(){console.log('tamtree-widget')}();"


@pytest.fixture
def bundle(tmp_path: Path) -> Path:
    path = tmp_path / "tamtree-widget.iife.js"
    path.write_text(BUNDLE_JS)
    return path


def test_widget_bundle_served_when_configured(
    bundle: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TAMTREE_WIDGET_BUNDLE", str(bundle))
    client = TestClient(create_app())

    response = client.get("/widget.js")
    assert response.status_code == 200
    assert response.text == BUNDLE_JS
    assert response.headers["content-type"].startswith("text/javascript")
    assert "max-age" in response.headers.get("cache-control", "")


def test_widget_bundle_404_when_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TAMTREE_WIDGET_BUNDLE", raising=False)
    client = TestClient(create_app())
    assert client.get("/widget.js").status_code == 404


def test_widget_bundle_404_when_file_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TAMTREE_WIDGET_BUNDLE", str(tmp_path / "nope.js"))
    client = TestClient(create_app())
    assert client.get("/widget.js").status_code == 404


def test_widget_embed_page_boots_the_widget(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TAMTREE_PUBLIC_URL", "https://app.example.com")
    client = TestClient(create_app())

    response = client.get("/widget/abc-123/embed")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    body = response.text
    assert 'src="/widget.js"' in body
    assert 'data-widget-id="abc-123"' in body
    assert 'data-api-base="https://app.example.com"' in body


def test_widget_embed_page_escapes_the_id(monkeypatch: pytest.MonkeyPatch) -> None:
    client = TestClient(create_app())
    # A hostile id must never break out of the HTML attribute it lands in
    # (slash-free so it stays a single path segment).
    response = client.get('/widget/x"><b>pwned/embed')
    assert response.status_code == 200
    assert '"><b>' not in response.text
    assert "&lt;b&gt;" in response.text


def test_widget_routes_win_over_spa_catch_all(
    bundle: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<!doctype html><div id=root></div>")
    monkeypatch.setenv("TAMTREE_STATIC_DIR", str(static))
    monkeypatch.setenv("TAMTREE_WIDGET_BUNDLE", str(bundle))
    client = TestClient(create_app())

    # /widget.js and the embed page are real routes registered before the SPA
    # catch-all, so they are not swallowed into index.html.
    assert client.get("/widget.js").text == BUNDLE_JS
    assert "/widget.js" in client.get("/widget/w1/embed").text
