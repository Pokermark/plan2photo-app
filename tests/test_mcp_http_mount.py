"""MCP Streamable HTTP mounted at /mcp on the FastAPI app, protected by CONTRACTOR_OPS_API_KEY."""
import json

import pytest

KEY = "test-mcp-key-123"
RAILWAY_HOST = "example.up.railway.app"
MCP_HEADERS = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                   "clientInfo": {"name": "pytest", "version": "1"}}}


def _body(resp) -> dict:
    ct = resp.headers.get("content-type", "")
    if ct.startswith("text/event-stream"):
        for line in resp.text.splitlines():
            if line.startswith("data:"):
                return json.loads(line[5:].strip())
        raise AssertionError(resp.text)
    return resp.json()


def _handshake(client, path, auth_headers, host=RAILWAY_HOST):
    h = {**MCP_HEADERS, **auth_headers, "Host": host}
    r = client.post(path, json=INIT, headers=h, follow_redirects=False)
    assert r.status_code == 200, (r.status_code, r.headers.get("location"), r.text)
    init = _body(r)
    assert init["result"]["serverInfo"]["name"] == "contractor-ops"
    sid = r.headers.get("mcp-session-id")
    if sid:
        h["mcp-session-id"] = sid
    h["MCP-Protocol-Version"] = init["result"]["protocolVersion"]
    n = client.post(path, json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=h,
                    follow_redirects=False)
    assert n.status_code in (200, 202), (n.status_code, n.text)
    t = client.post(path, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, headers=h, follow_redirects=False)
    assert t.status_code == 200, (t.status_code, t.text)
    names = {x["name"] for x in _body(t)["result"]["tools"]}
    assert {"list_jobs", "get_job_costing", "log_receipt"} <= names
    c = client.post(path, json={"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                "params": {"name": "list_jobs", "arguments": {}}}, headers=h, follow_redirects=False)
    assert c.status_code == 200 and not _body(c)["result"].get("isError"), c.text
    return names


@pytest.fixture()
def fresh_client(seeded):
    from fastapi.testclient import TestClient
    from backend.api.main import app
    return TestClient(app)


def test_mcp_401_when_key_unset_and_auth_required(fresh_client, monkeypatch):
    monkeypatch.delenv("CONTRACTOR_OPS_API_KEY", raising=False)
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    with fresh_client as c:
        for path in ("/mcp", "/mcp/"):
            r = c.post(path, json=INIT, headers={**MCP_HEADERS, "Host": RAILWAY_HOST}, follow_redirects=False)
            assert r.status_code == 401, (path, r.status_code, r.text)
            assert r.json() == {"detail": "Set CONTRACTOR_OPS_API_KEY to enable remote MCP access"}
        # default (unset) AUTH_REQUIRED means required
        monkeypatch.delenv("CONTRACTOR_OPS_AUTH_REQUIRED", raising=False)
        assert c.post("/mcp", json=INIT, headers=MCP_HEADERS).status_code == 401


def test_mcp_401_with_wrong_key(fresh_client, monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_API_KEY", KEY)
    with fresh_client as c:
        for hdr in ({}, {"Authorization": "Bearer nope"}, {"X-API-Key": "nope"},
                    {"Authorization": f"Bearer {KEY}x"}, {"X-API-Key": KEY[:-1]}):
            r = c.post("/mcp", json=INIT, headers={**MCP_HEADERS, **hdr, "Host": RAILWAY_HOST},
                       follow_redirects=False)
            assert r.status_code == 401, (hdr, r.status_code, r.text)
            assert r.json()["detail"] == "Missing or invalid API key"


@pytest.mark.parametrize("path", ["/mcp", "/mcp/"])
@pytest.mark.parametrize("auth_headers", [{"Authorization": f"Bearer {KEY}"}, {"X-API-Key": KEY}])
def test_mcp_initialize_and_tools_list_with_valid_key_and_railway_host(fresh_client, monkeypatch, path, auth_headers):
    monkeypatch.setenv("CONTRACTOR_OPS_API_KEY", KEY)
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    with fresh_client as c:
        names = _handshake(c, path, auth_headers)
    assert len(names) >= 19


def test_mcp_dev_mode_allows_unauthenticated(fresh_client, monkeypatch):
    monkeypatch.delenv("CONTRACTOR_OPS_API_KEY", raising=False)
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "false")
    with fresh_client as c:
        _handshake(c, "/mcp", {}, host="localhost")


def test_mcp_survives_repeated_app_startups(fresh_client, monkeypatch):
    """Session manager is rebuilt per startup (mcp allows .run() only once per instance)."""
    monkeypatch.setenv("CONTRACTOR_OPS_API_KEY", KEY)
    from fastapi.testclient import TestClient
    from backend.api.main import app
    for _ in range(2):
        with TestClient(app) as c:
            _handshake(c, "/mcp", {"X-API-Key": KEY})


def test_other_routes_still_work_with_mcp_mounted(fresh_client, monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_API_KEY", KEY)
    with fresh_client as c:
        assert c.get("/health").status_code == 200
        assert c.get("/").status_code == 200
        spec = c.get("/openapi.json", headers={"X-API-Key": KEY})   # v8.55.0: docs need staff sign-in or the API key
        assert spec.status_code == 200
        s = spec.json()
        schemes = s["components"]["securitySchemes"]
        assert schemes["ApiKeyAuth"]["name"] == "X-API-Key"
        assert schemes["BearerAuth"]["scheme"] == "bearer"
        assert {"ApiKeyAuth": []} in s["paths"]["/v1/jobs"]["get"]["security"]
        assert "/mcp" in s["paths"]
        assert c.get("/v1/jobs", headers={"X-API-Key": KEY}).status_code == 200
