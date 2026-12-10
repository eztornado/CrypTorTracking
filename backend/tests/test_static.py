"""SPA static serving used by the production Docker image."""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.static import SPAStaticFiles


def _client(tmp_path: Path) -> TestClient:
    (tmp_path / "index.html").write_text("<h1>CrypTorTracking</h1>")
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "app.js").write_text("console.log('ok')")

    app = FastAPI()
    app.mount("/", SPAStaticFiles(directory=tmp_path, html=True), name="spa")
    return TestClient(app)


def test_serves_index_and_assets(tmp_path: Path) -> None:
    client = _client(tmp_path)
    assert "CrypTorTracking" in client.get("/").text
    assert client.get("/assets/app.js").text == "console.log('ok')"


def test_history_fallback_serves_index(tmp_path: Path) -> None:
    client = _client(tmp_path)
    res = client.get("/reports/2024")
    assert res.status_code == 200
    assert "CrypTorTracking" in res.text


def test_unknown_api_path_still_404(tmp_path: Path) -> None:
    client = _client(tmp_path)
    assert client.get("/api/does-not-exist").status_code == 404


def test_missing_asset_does_not_fall_back(tmp_path: Path) -> None:
    client = _client(tmp_path)
    assert client.get("/assets/missing.js").status_code == 404
