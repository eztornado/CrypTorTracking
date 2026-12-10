"""Optional HTTP Basic Auth used by the production Docker image."""
from __future__ import annotations

import base64

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.security import BasicAuthMiddleware


def _client() -> TestClient:
    app = FastAPI()
    app.add_middleware(
        BasicAuthMiddleware,
        username="user",
        password="secret",
        exempt_paths={"/api/health"},
    )

    @app.get("/api/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/api/private")
    def private() -> dict:
        return {"ok": True}

    return TestClient(app)


def _auth(user: str, password: str) -> dict[str, str]:
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def test_health_is_exempt() -> None:
    assert _client().get("/api/health").status_code == 200


def test_protected_route_requires_credentials() -> None:
    res = _client().get("/api/private")
    assert res.status_code == 401
    assert res.headers["www-authenticate"].startswith("Basic ")


def test_valid_credentials_pass() -> None:
    assert _client().get("/api/private", headers=_auth("user", "secret")).status_code == 200


def test_wrong_credentials_are_rejected() -> None:
    assert _client().get("/api/private", headers=_auth("user", "nope")).status_code == 401


def test_malformed_header_is_rejected() -> None:
    res = _client().get("/api/private", headers={"Authorization": "Basic not-base64!"})
    assert res.status_code == 401
