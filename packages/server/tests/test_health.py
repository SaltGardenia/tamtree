from fastapi.testclient import TestClient
from tamtree_server.platform.app import create_app


def test_health_returns_200_ok() -> None:
    with TestClient(create_app()) as client:
        response = client.get("/api/health")
        assert response.status_code == 200
        assert response.json() == {"status": "ok", "plugins_failed": 0}


def test_boot_discovers_oss_default_plugins() -> None:
    app = create_app()
    with TestClient(app):
        assert "tamtree-kernel" in app.state.registry.plugins()
