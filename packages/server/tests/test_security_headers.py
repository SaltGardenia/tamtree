"""Baseline security headers on every response, whether or not an edge
proxy adds its own — and the widget embed stays frameable."""

import pytest
from fastapi.testclient import TestClient
from tamtree_server.platform.app import create_app, create_webhook_app


def test_every_response_carries_the_baseline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TAMTREE_PUBLIC_URL", "http://localhost:8000")
    client = TestClient(create_app())
    for path in ("/api/health", "/api/does-not-exist"):
        headers = client.get(path).headers
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["referrer-policy"] == "strict-origin-when-cross-origin"
        assert headers["content-security-policy"] == "frame-ancestors 'self'"
        assert headers["x-frame-options"] == "SAMEORIGIN"
        assert "strict-transport-security" not in headers  # plain-HTTP public URL


def test_hsts_only_when_the_public_url_is_https(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TAMTREE_PUBLIC_URL", "https://app.example.com")
    headers = TestClient(create_app()).get("/api/health").headers
    assert headers["strict-transport-security"] == "max-age=31536000"


def test_the_widget_embed_can_still_be_framed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TAMTREE_PUBLIC_URL", "https://app.example.com")
    headers = TestClient(create_app()).get("/widget/abc-123/embed").headers
    assert "content-security-policy" not in headers
    assert "x-frame-options" not in headers
    assert headers["x-content-type-options"] == "nosniff"


def test_the_webhook_role_carries_them_too() -> None:
    headers = TestClient(create_webhook_app()).get("/api/health").headers
    assert headers["x-content-type-options"] == "nosniff"
