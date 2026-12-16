"""v8.61.0: Plan2Photo polish script is loaded only by the Plan2Photo service."""
import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(seeded, monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    from backend.api.main import app
    with TestClient(app) as c:
        yield c


def test_polish_only_on_plan2photo(client, monkeypatch):
    monkeypatch.setenv("APP_MODE", "plan2photo")
    monkeypatch.setenv("PLAN2PHOTO_SIGNUP", "open")
    assert client.post("/v1/p2p/signup", json={"email": "pol@example.com", "password": "Polish-Pass-123"}).status_code == 201
    assert client.post("/v1/auth/login", json={"username": "pol@example.com", "password": "Polish-Pass-123"}).status_code == 200
    page = client.get("/").text
    assert 'src="/p2p_polish.js"' in page
    js = client.get("/p2p_polish.js")
    assert js.status_code == 200
    for marker in ("p2pWelcome", "p2pMeter", "finals used in the last", "My renders", "Download", "Terms (Draft)", "Privacy (Draft)", "MAX_MB"):
        assert marker in js.text, marker
    client.post("/v1/auth/logout")
    assert client.get("/p2p_polish.js").status_code in (401, 404)   # signed out: not served
    monkeypatch.delenv("APP_MODE")
    home = client.get("/").text
    assert "p2p_polish.js" not in home
