"""The public API contract behind ODDISH_ENABLE_API_DOCS.

/health must stay registered in both states — it is the readiness probe
target (.github/scripts/preview/wait_for_modal_ready.py) precisely so that
disabling the OpenAPI surface cannot break deploy verification.
"""

from fastapi.testclient import TestClient

from api.app import create_app
from oddish.config import settings

DOC_ROUTES = ("/docs", "/redoc", "/openapi.json")


def _client(monkeypatch, enabled: bool) -> TestClient:
    monkeypatch.setattr(settings, "enable_api_docs", enabled)
    return TestClient(create_app())


def test_docs_enabled_serves_openapi_surface_and_health(monkeypatch):
    client = _client(monkeypatch, enabled=True)
    for route in DOC_ROUTES:
        assert client.get(route).status_code == 200, route
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_docs_disabled_removes_openapi_surface_but_keeps_health(monkeypatch):
    client = _client(monkeypatch, enabled=False)
    for route in DOC_ROUTES:
        assert client.get(route).status_code == 404, route
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
