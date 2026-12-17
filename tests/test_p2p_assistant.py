"""Plan2Photo(TM) AI Design Assistant tests (APP_MODE=plan2photo)."""
import json
from pathlib import Path

import pytest

from backend.services import p2p_assistant as svc
from tests.test_v869_try_free import FakeRender


@pytest.fixture()
def p2p(client, monkeypatch):
    monkeypatch.setenv("APP_MODE", "plan2photo")
    monkeypatch.setenv("ARCH_RENDER_API_KEY", "test-key")
    for k in (
        "XAI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY",
        "P2P_AI_MOCK", "P2P_AI_MODEL", "P2P_AI_XAI_MODEL",
        "P2P_AI_TRY_VISITOR_DAY", "P2P_AI_TRY_GLOBAL_DAY", "P2P_AI_USER_DAILY_CAP",
    ):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(__import__("backend.services.try_free", fromlist=["x"]), "RATE_SECONDS", 0)
    FakeRender(monkeypatch)
    return client


def _guest(c):
    r = c.get("/try", follow_redirects=False)
    assert r.status_code == 303
    return c


def _signup_customer(c, monkeypatch, email="tester@example.com"):
    monkeypatch.setenv("PLAN2PHOTO_SIGNUP", "open")
    r = c.post("/v1/p2p/signup", json={"email": email, "password": "StrongPassword123!", "name": "Test Designer"})
    assert r.status_code == 201, r.text
    r2 = c.post("/v1/auth/login", json={"username": email, "password": "StrongPassword123!"})
    assert r2.status_code == 200, r2.text
    return c


def test_disabled_outside_plan2photo_mode(client, monkeypatch):
    monkeypatch.delenv("APP_MODE", raising=False)
    r = client.get("/v1/p2p/assistant/status")
    assert r.status_code == 403


def test_unauthenticated_refused(p2p):
    assert p2p.get("/v1/p2p/assistant/status").status_code == 401
    assert p2p.post("/v1/p2p/assistant/chat", json={"message": "hi"}).status_code == 401


def test_xai_only_never_falls_back_to_anthropic_or_openai(p2p, monkeypatch):
    # Even if Anthropic and OpenAI keys exist, missing XAI_API_KEY must return 503 (never fall back)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-should-not-be-used")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-should-not-be-used")
    _guest(p2p)
    st = p2p.get("/v1/p2p/assistant/status").json()
    assert st["provider"] == "xai"
    assert st["enabled"] is False
    r = p2p.post("/v1/p2p/assistant/chat", json={"message": "How do drafts work?"})
    assert r.status_code == 503
    assert "XAI_API_KEY" in r.json()["detail"]


def test_xai_provider_call_and_action_validation(p2p, monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", "xai-test-key")
    monkeypatch.setenv("P2P_AI_XAI_MODEL", "grok-3-mini")
    _signup_customer(p2p, monkeypatch, "designer1@example.com")

    calls = []

    def fake_post(url, headers, payload, timeout=45):
        calls.append((url, headers, payload))
        return {
            "choices": [{
                "message": {
                    "content": json.dumps({
                        "reply": "Updated your kitchen to sage green cabinets with brushed brass pulls and white oak floors.",
                        "actions": [{
                            "type": "apply_settings",
                            "scene_type": "interior_kitchen",
                            "options": {
                                "cabinet_color": "sage",
                                "hardware_finish": "brushed_brass",
                                "flooring": "white_oak",
                                "hallucinated_field": "nope",
                                "countertop": "invalid_choice_xyz",
                            },
                        }],
                    })
                }
            }]
        }

    monkeypatch.setattr(svc, "_http_post", fake_post)
    r = p2p.post("/v1/p2p/assistant/chat", json={
        "message": "Make the cabinets sage green with brass pulls and warmer oak floors",
        "context": {"scene_type": "interior_kitchen", "options": {}},
    })
    assert r.status_code == 200, r.text
    data = r.json()
    assert len(calls) == 1
    assert calls[0][0] == "https://api.x.ai/v1/chat/completions"
    assert calls[0][2]["model"] == "grok-3-mini"
    assert data["provider"] == "xai"
    assert len(data["actions"]) == 1
    act = data["actions"][0]
    assert act["type"] == "apply_settings"
    assert act["options"] == {
        "cabinet_color": "sage",
        "hardware_finish": "brushed_brass",
        "flooring": "white_oak",
    }
    assert "hallucinated_field" not in act["options"]
    assert "countertop" not in act["options"]


def test_final_credit_hard_guardrail_never_spends_automatically(p2p, monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", "xai-test-key")
    _signup_customer(p2p, monkeypatch, "designer2@example.com")

    # Even if LLM attempts to emit approve_final, backend converts it to confirm_final
    def fake_post(url, headers, payload, timeout=45):
        return {
            "choices": [{
                "message": {
                    "content": json.dumps({
                        "reply": "Ready to render the Full HD final once you confirm.",
                        "actions": [{"type": "approve_final", "render_id": 42, "summary": "Full HD 1920x1080 Final"}],
                    })
                }
            }]
        }

    monkeypatch.setattr(svc, "_http_post", fake_post)
    r = p2p.post("/v1/p2p/assistant/chat", json={
        "message": "Go ahead and make the final",
        "context": {"scene_type": "interior_kitchen", "active_render_id": 42, "active_render_status": "succeeded"},
    })
    assert r.status_code == 200, r.text
    act = r.json()["actions"][0]
    assert act["type"] == "confirm_final"
    assert act["requires_confirmation"] is True
    assert act["render_id"] == 42


def test_guest_final_request_returns_transparent_notice(p2p, monkeypatch):
    monkeypatch.setenv("P2P_AI_MOCK", "1")
    _guest(p2p)
    r = p2p.post("/v1/p2p/assistant/chat", json={
        "message": "Make this a Full HD final render",
        "context": {"scene_type": "interior_kitchen", "active_render_id": 7},
    })
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["actions"][0]["type"] == "free_try_final_notice"
    assert "waitlist" in data["actions"][0]["waitlist_url"]
    assert "960x540" in data["reply"] or "watermarked" in data["reply"].lower()


def test_free_try_visitor_and_global_rate_limits(p2p, monkeypatch):
    monkeypatch.setenv("P2P_AI_MOCK", "1")
    monkeypatch.setenv("P2P_AI_TRY_VISITOR_DAY", "3")
    monkeypatch.setenv("P2P_AI_TRY_GLOBAL_DAY", "10")
    _guest(p2p)

    for i in range(3):
        r = p2p.post("/v1/p2p/assistant/chat", json={"message": f"How do drafts work? ({i})"})
        assert r.status_code == 200, r.text
        assert r.json()["usage"]["remaining"] == 2 - i

    r4 = p2p.post("/v1/p2p/assistant/chat", json={"message": "One more question"})
    assert r4.status_code == 429
    body = r4.json()
    assert body["reason"] == "visitor_daily_cap"
    assert body["free_try"] is True
    assert "waitlist" in body["waitlist_url"]


def test_account_daily_safety_cap(p2p, monkeypatch):
    monkeypatch.setenv("P2P_AI_MOCK", "1")
    monkeypatch.setenv("P2P_AI_USER_DAILY_CAP", "2")
    _signup_customer(p2p, monkeypatch, "designer3@example.com")

    assert p2p.post("/v1/p2p/assistant/chat", json={"message": "Try sage cabinets"}).status_code == 200
    assert p2p.post("/v1/p2p/assistant/chat", json={"message": "Try brass pulls"}).status_code == 200
    r3 = p2p.post("/v1/p2p/assistant/chat", json={"message": "One more"})
    assert r3.status_code == 429
    assert r3.json()["reason"] == "account_daily_cap"


def test_branding_and_page_injection_hygiene(p2p, monkeypatch):
    monkeypatch.setenv("P2P_AI_MOCK", "1")
    _guest(p2p)
    html = p2p.get("/").text
    assert "/p2p_assistant.css" in html
    assert "/p2p_assistant.js" in html

    root = Path(__file__).resolve().parents[1]
    for rel in (
        "backend/services/p2p_assistant.py",
        "backend/api/p2p_assistant.py",
        "frontend/p2p_assistant.js",
        "frontend/p2p_assistant.css",
    ):
        txt = (root / rel).read_text(encoding="utf-8").lower()
        for bad in ("calhoun", "sean parker", "hobbs"):
            assert bad not in txt, f"Found {bad!r} in {rel}"
