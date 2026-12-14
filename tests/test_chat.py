"""Phase 6: Team Chat - channels, messages + polling, unread counts, private DMs, photos stored in the database,
EN/ES translation (mocked AI), every-role access, frontend wiring."""
import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend import models as m
from backend.services import ai_assistant as ai
from backend.services import chat as chat_svc

PW = {"owner": ("owner@demo.local", "Demo-Owner-2026"), "pm": ("pm@demo.local", "Demo-PM-2026"),
      "bookkeeper": ("bookkeeper@demo.local", "Demo-Books-2026"),
      "superintendent": ("super@demo.local", "Demo-Super-2026"), "field": ("field@demo.local", "Demo-Field-2026")}
FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
# tiny but valid images (magic bytes are checked)
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
GIF = b"GIF89a" + b"\x00" * 32
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 32


@pytest.fixture()
def login(seeded, monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    from backend.api.main import app
    clients = []

    def _login(role):
        c = TestClient(app)
        c.__enter__()
        clients.append(c)
        u, pw = PW[role]
        assert c.post("/v1/auth/login", json={"username": u, "password": pw}).status_code == 200
        return c
    yield _login
    for c in clients:
        c.__exit__(None, None, None)


def channels(c):
    r = c.get("/v1/chat/channels")
    assert r.status_code == 200, r.text
    return r.json()


def company_ch(c):
    return next(x for x in channels(c)["channels"] if x["kind"] == "company")


def uid_of(c, role):
    return next(u["id"] for u in channels(c)["users"] if u["email"] == PW[role][0])


def me_id(c):
    return c.get("/v1/auth/me").json()["user_id"]


def send(c, ch_id, body="hello", **kw):
    return c.post(f"/v1/chat/channels/{ch_id}/messages", json={"body": body}, **kw)


def photo(c, ch_id, data=PNG, ctype="image/png", name="site.png", body=""):
    return c.post(f"/v1/chat/channels/{ch_id}/messages", data={"body": body}, files={"file": (name, io.BytesIO(data), ctype)})


# ============================================================================= channels + roles
def test_company_and_job_channels_auto_created_for_every_role(login):
    seen = {}
    for role in PW:
        c = login(role)
        d = channels(c)
        kinds = [x["kind"] for x in d["channels"]]
        assert kinds.count("company") == 1 and "job" in kinds
        comp = next(x for x in d["channels"] if x["kind"] == "company")
        assert comp["name"] == "Company \u2014 All Hands" and comp["unread_count"] == 0 and comp["job_id"] is None
        jobs = [x for x in d["channels"] if x["kind"] == "job"]
        assert all(j["job_id"] for j in jobs)
        seen[role] = (comp["id"], sorted(j["id"] for j in jobs))
        # can read and post in company + job channels (field included)
        assert c.get(f"/v1/chat/channels/{comp['id']}/messages").status_code == 200
        assert send(c, jobs[0]["id"], f"hi from {role}").status_code == 201
    assert len({(a, tuple(b)) for a, b in seen.values()}) == 1          # everyone sees the very same channels (no duplicates)
    owner = login("owner")
    active_jobs = [j for j in owner.get("/v1/jobs").json() if j["status"] == "active"]
    assert len(seen["owner"][1]) == len(active_jobs) >= 1


def test_job_channels_only_for_active_jobs_and_users_list(login):
    field = login("field")
    d = channels(field)
    assert all(u["id"] != me_id(field) for u in d["users"])                  # not myself
    assert {u["email"] for u in d["users"]} == {v[0] for r, v in PW.items() if r != "field"}
    assert all(set(u) == {"id", "name", "role", "email"} for u in d["users"])
    # a completed job disappears from the channel list; an active one gets a channel
    owner = login("owner")
    jid = next(j["id"] for j in owner.get("/v1/jobs").json() if j["status"] == "active")
    before = {x["job_id"] for x in channels(owner)["channels"] if x["kind"] == "job"}
    assert jid in before
    assert owner.patch(f"/v1/jobs/{jid}", json={"status": "completed"}).status_code == 200
    after = {x["job_id"] for x in channels(owner)["channels"] if x["kind"] == "job"}
    assert jid not in after


def test_chat_needs_a_signed_in_login(seeded, monkeypatch):
    from backend.api.main import app
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    with TestClient(app) as anon:
        assert anon.get("/v1/chat/channels").status_code == 401
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "false")        # dev mode has no person to post as
    with TestClient(app) as dev:
        assert dev.get("/v1/chat/channels").status_code == 403


def test_every_role_has_chat_permission(login):
    for role in PW:
        assert "chat.use" in login(role).get("/v1/auth/me").json()["permissions"]


# ============================================================================= messages + polling
def test_post_list_and_after_id_polling(login):
    field, sup = login("field"), login("superintendent")
    ch = company_ch(field)["id"]
    ids = []
    for i in range(3):
        r = send(field, ch, f"  msg {i}  ")
        assert r.status_code == 201
        j = r.json()
        assert j["body"] == f"msg {i}" and j["sender_name"] and j["sender_role"] == "field"
        assert j["sender_user_id"] == me_id(field) and j["channel_id"] == ch
        assert j["has_attachment"] is False and j["attachment_url"] is None and j["translated_en"] is None
        ids.append(j["id"])
    got = sup.get(f"/v1/chat/channels/{ch}/messages").json()["messages"]
    assert [x["id"] for x in got] == ids                                   # oldest -> newest
    assert set(got[0]) >= {"id", "channel_id", "sender_user_id", "sender_name", "sender_role", "body", "translated_en",
                           "translated_es", "has_attachment", "attachment_name", "attachment_mime", "attachment_url", "created_at"}
    newer = sup.get(f"/v1/chat/channels/{ch}/messages?after_id={ids[0]}").json()["messages"]
    assert [x["id"] for x in newer] == ids[1:]
    assert sup.get(f"/v1/chat/channels/{ch}/messages?after_id={ids[-1]}").json()["messages"] == []
    assert [x["id"] for x in sup.get(f"/v1/chat/channels/{ch}/messages?limit=2").json()["messages"]] == ids[1:]


def test_message_validation(login):
    c = login("field")
    ch = company_ch(c)["id"]
    assert send(c, ch, "   ").status_code == 422
    assert c.post(f"/v1/chat/channels/{ch}/messages", json={}).status_code == 422
    assert c.post(f"/v1/chat/channels/{ch}/messages", data={"body": ""}).status_code == 422       # multipart, nothing in it
    assert c.post(f"/v1/chat/channels/{ch}/messages", content=b"nope", headers={"Content-Type": "application/json"}).status_code == 422
    assert send(c, ch, "x" * 4001).status_code == 422
    assert send(c, ch, "x" * 4000).status_code == 201
    assert c.get("/v1/chat/channels/99999/messages").status_code == 404
    assert send(c, 99999).status_code == 404


# ============================================================================= unread
def test_unread_counts_increment_for_others_and_clear_on_read(login):
    field, sup, owner = login("field"), login("superintendent"), login("owner")
    ch = company_ch(field)["id"]
    send(field, ch, "one")
    send(field, ch, "two")
    assert company_ch(field)["unread_count"] == 0                    # my own messages are never unread for me
    c_sup = company_ch(sup)
    assert c_sup["unread_count"] == 2 and c_sup["last_message_preview"] == "two" and c_sup["last_message_at"]
    assert sup.get("/v1/chat/unread").json()["unread_total"] == 2 == channels(sup)["unread_total"]
    assert company_ch(owner)["unread_count"] == 2
    sup.get(f"/v1/chat/channels/{ch}/messages")                       # opening the thread marks it read
    assert company_ch(sup)["unread_count"] == 0 and sup.get("/v1/chat/unread").json()["unread_total"] == 0
    assert company_ch(owner)["unread_count"] == 2                    # per person
    send(sup, ch, "three")
    assert company_ch(sup)["unread_count"] == 0
    assert company_ch(field)["unread_count"] == 1 and company_ch(owner)["unread_count"] == 3
    # read state is one row per (channel, user)
    from backend.database import SessionLocal
    with SessionLocal() as s:
        rows = s.scalars(select(m.ChatReadState).where(m.ChatReadState.channel_id == ch)).all()
        assert len({r.user_id for r in rows}) == len(rows)


def test_photo_only_message_preview(login):
    a, b = login("field"), login("pm")
    ch = company_ch(a)["id"]
    assert photo(a, ch).status_code == 201
    assert "Photo" in company_ch(b)["last_message_preview"] and company_ch(b)["unread_count"] == 1


# ============================================================================= direct messages
def test_dm_create_message_and_strict_privacy(login):
    field, sup, owner = login("field"), login("superintendent"), login("owner")
    target = uid_of(field, "superintendent")
    r = field.post("/v1/chat/dm", json={"target_user_id": target})
    assert r.status_code == 200
    dm = r.json()
    assert dm["kind"] == "dm" and dm["other_user"]["id"] == target and dm["other_user"]["role"] == "superintendent"
    # the same canonical channel from either side, no duplicates
    assert field.post("/v1/chat/dm", json={"target_user_id": target}).json()["id"] == dm["id"]
    back = sup.post("/v1/chat/dm", json={"target_user_id": me_id(field)}).json()
    assert back["id"] == dm["id"] and back["other_user"]["id"] == me_id(field)
    from backend.database import SessionLocal
    with SessionLocal() as s:
        ch = s.get(m.ChatChannel, dm["id"])
        assert ch.dm_key == f"dm:{min(target, me_id(field))}:{max(target, me_id(field))}" and ch.created_by_user_id == me_id(field)
    assert send(field, dm["id"], "boss, need drywall").status_code == 201
    assert send(sup, dm["id"], "on it").status_code == 201
    mine = [c for c in channels(sup)["channels"] if c["kind"] == "dm"]
    assert len(mine) == 1 and mine[0]["name"] == mine[0]["other_user"]["name"] and mine[0]["last_message_preview"] == "on it"
    assert [x["body"] for x in field.get(f"/v1/chat/channels/{dm['id']}/messages").json()["messages"]] == ["boss, need drywall", "on it"]
    mid = field.get(f"/v1/chat/channels/{dm['id']}/messages").json()["messages"][0]["id"]
    # a third person - even the owner - gets 403 everywhere and never sees it listed
    for third in (owner, login("pm"), login("bookkeeper")):
        assert [c for c in channels(third)["channels"] if c["kind"] == "dm"] == []
        assert third.get(f"/v1/chat/channels/{dm['id']}/messages").status_code == 403
        assert send(third, dm["id"], "snoop").status_code == 403
        assert third.post(f"/v1/chat/messages/{mid}/translate", json={"target_lang": "es"}).status_code == 403
        assert third.get(f"/v1/chat/messages/{mid}/attachment").status_code in (403,)
    assert len(field.get(f"/v1/chat/channels/{dm['id']}/messages").json()["messages"]) == 2     # nothing leaked in


def test_dm_unread_and_rejections(login):
    field, sup = login("field"), login("superintendent")
    t = uid_of(field, "superintendent")
    dm = field.post("/v1/chat/dm", json={"target_user_id": t}).json()["id"]
    send(field, dm, "ping")
    assert next(c for c in channels(sup)["channels"] if c["kind"] == "dm")["unread_count"] == 1
    assert field.post("/v1/chat/dm", json={"target_user_id": me_id(field)}).status_code == 400
    assert field.post("/v1/chat/dm", json={"target_user_id": 987654}).status_code == 404
    assert field.post("/v1/chat/dm", json={}).status_code == 422
    owner = login("owner")                                             # turned-off logins can't be DM'd
    other = uid_of(owner, "bookkeeper")
    assert owner.patch(f"/v1/auth/users/{other}", json={"active": False}).status_code == 200
    assert owner.post("/v1/chat/dm", json={"target_user_id": other}).status_code == 400
    assert other not in {u["id"] for u in channels(owner)["users"]}


def test_other_company_is_isolated(login):
    from backend import auth
    from backend.database import SessionLocal
    owner = login("owner")
    comp = company_ch(owner)["id"]
    send(owner, comp, "private to company 1")
    with SessionLocal() as s:
        c2 = m.Company(name="Other Co")
        s.add(c2)
        s.flush()
        auth.create_user(s, c2.id, username="boss@other.co", password="Other-Boss-2026", role="owner", display_name="Other Boss")
        s.commit()
    other = TestClient(owner.app)
    other.__enter__()
    try:
        assert other.post("/v1/auth/login", json={"username": "boss@other.co", "password": "Other-Boss-2026"}).status_code == 200
        d = channels(other)
        assert [c["kind"] for c in d["channels"]] == ["company"] and d["users"] == []
        assert company_ch(other)["id"] != comp
        assert other.get(f"/v1/chat/channels/{comp}/messages").status_code == 404
        assert send(other, comp).status_code == 404
        assert other.post("/v1/chat/dm", json={"target_user_id": me_id(owner)}).status_code == 404
    finally:
        other.__exit__(None, None, None)


# ============================================================================= photos
def test_photo_upload_served_from_database(login):
    field, sup = login("field"), login("superintendent")
    ch = company_ch(field)["id"]
    for data, ctype, name in ((PNG, "image/png", "a.png"), (JPG, "image/jpeg", "b.jpg"), (GIF, "image/gif", "c.gif"),
                              (WEBP, "image/webp", "d.webp")):
        r = photo(field, ch, data, ctype, name, body="framing done")
        assert r.status_code == 201, r.text
        j = r.json()
        assert j["has_attachment"] and j["attachment_name"] == name and j["attachment_mime"] == ctype
        assert j["attachment_url"] == f"/v1/chat/messages/{j['id']}/attachment" and j["body"] == "framing done"
        got = sup.get(j["attachment_url"])
        assert got.status_code == 200 and got.content == data and got.headers["content-type"] == ctype
        assert got.headers["cache-control"] == "private, max-age=3600"
    # the bytes live in the database row itself (not on the container disk)
    from backend.database import SessionLocal
    with SessionLocal() as s:
        row = s.get(m.ChatMessage, j["id"])
        assert bytes(row.attachment_bytes) == WEBP and row.attachment_mime == "image/webp"
    listed = sup.get(f"/v1/chat/channels/{ch}/messages").json()["messages"]
    assert all("attachment_bytes" not in x for x in listed) and listed[-1]["has_attachment"]
    # photo-only message is fine; text message has no attachment to serve
    assert photo(field, ch, body="").status_code == 201
    txt = send(field, ch, "plain").json()
    assert sup.get(f"/v1/chat/messages/{txt['id']}/attachment").status_code == 404
    assert sup.get("/v1/chat/messages/99999/attachment").status_code == 404


def test_photo_rejections(login, monkeypatch):
    c = login("field")
    ch = company_ch(c)["id"]
    assert photo(c, ch, b"%PDF-1.4 hi", "application/pdf", "x.pdf").status_code == 422          # not an image type
    assert photo(c, ch, b"<svg onload=alert(1)>", "image/svg+xml", "x.svg").status_code == 422
    assert photo(c, ch, b"not really a png at all", "image/png", "fake.png").status_code == 422   # content isn't an image
    assert photo(c, ch, JPG, "image/png", "mismatch.png").status_code == 422                       # declared != real
    assert photo(c, ch, b"", "image/png", "empty.png").status_code == 422
    big = PNG + b"\x00" * (5 * 1024 * 1024)
    assert photo(c, ch, big).status_code == 413
    assert photo(c, ch, PNG + b"\x00" * (5 * 1024 * 1024 - len(PNG) - 8)).status_code == 201         # just under 5 MB
    assert c.get(f"/v1/chat/channels/{ch}/messages").json()["messages"].__len__() == 1


def test_dm_photo_is_private(login):
    field, sup, owner = login("field"), login("superintendent"), login("owner")
    dm = field.post("/v1/chat/dm", json={"target_user_id": uid_of(field, "superintendent")}).json()["id"]
    j = photo(field, dm, PNG, "image/png", "crack.png", body="see crack").json()
    assert sup.get(j["attachment_url"]).content == PNG and field.get(j["attachment_url"]).status_code == 200
    assert owner.get(j["attachment_url"]).status_code == 403
    assert login("pm").get(j["attachment_url"]).status_code == 403
    assert photo(owner, dm).status_code == 403


# ============================================================================= translation
@pytest.fixture()
def fake_ai(monkeypatch):
    calls = []

    def fake_post(url, headers, payload, timeout=60):
        calls.append({"url": url, "headers": headers, "payload": payload})
        if "anthropic" in url:
            return {"content": [{"type": "text", "text": " [claude] traducido "}]}
        return {"choices": [{"message": {"content": " [grok] Necesitamos más tablaroca "}}]}
    monkeypatch.setattr(ai, "_http_post", fake_post)
    return calls


def test_translate_uses_grok_caches_and_saves(login, fake_ai, monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", "xai-test")
    field, sup = login("field"), login("superintendent")
    ch = company_ch(field)["id"]
    mid = send(field, ch, "We need more drywall on level 2").json()["id"]
    r = sup.post(f"/v1/chat/messages/{mid}/translate", json={"target_lang": "es"})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["translation"] == "[grok] Necesitamos m\u00e1s tablaroca" and j["cached"] is False and j["target_lang"] == "es"
    assert j["message"]["translated_es"] == j["translation"] and j["message"]["translated_en"] is None
    call = fake_ai[0]
    assert call["url"].startswith("https://api.x.ai/") and call["headers"]["Authorization"] == "Bearer xai-test"
    assert call["payload"]["model"] == "grok-4.3" and call["payload"]["messages"][1]["content"] == "We need more drywall on level 2"
    assert "Spanish" in call["payload"]["messages"][0]["content"] and "construction" in call["payload"]["messages"][0]["content"]
    # second ask (by anyone) is served from the saved translation - no new AI call
    again = field.post(f"/v1/chat/messages/{mid}/translate", json={"target_lang": "es"}).json()
    assert again["cached"] is True and again["translation"] == j["translation"] and len(fake_ai) == 1
    seen = field.get(f"/v1/chat/channels/{ch}/messages").json()["messages"][-1]
    assert seen["translated_es"] == j["translation"]
    # the other language is separate
    en = sup.post(f"/v1/chat/messages/{mid}/translate", json={"target_lang": "en"}).json()
    assert en["cached"] is False and len(fake_ai) == 2 and "English" in fake_ai[1]["payload"]["messages"][0]["content"]


def test_translate_claude_and_openai_fallbacks(login, fake_ai, monkeypatch):
    c = login("owner")
    mid = send(c, company_ch(c)["id"], "Ocupamos el concreto ma\u00f1ana").json()["id"]
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    r = c.post(f"/v1/chat/messages/{mid}/translate", json={"target_lang": "en"}).json()
    assert r["translation"] == "[claude] traducido" and r["provider"] == "claude"
    assert fake_ai[0]["headers"]["x-api-key"] == "sk-ant-test" and fake_ai[0]["payload"]["system"]
    assert fake_ai[0]["payload"]["messages"] == [{"role": "user", "content": "Ocupamos el concreto ma\u00f1ana"}]
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-oa")
    mid2 = send(c, company_ch(c)["id"], "second").json()["id"]
    assert c.post(f"/v1/chat/messages/{mid2}/translate", json={"target_lang": "es"}).json()["provider"] == "chatgpt"


def test_translate_without_ai_key_is_a_clean_503(login):
    c = login("field")
    mid = send(c, company_ch(c)["id"], "hello").json()["id"]
    r = c.post(f"/v1/chat/messages/{mid}/translate", json={"target_lang": "es"})
    assert r.status_code == 503 and "XAI_API_KEY" in r.json()["detail"] and "Railway" in r.json()["detail"]


def test_translate_validation_and_errors(login, fake_ai, monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", "xai-test")
    c = login("field")
    ch = company_ch(c)["id"]
    mid = send(c, ch, "hi").json()["id"]
    assert c.post(f"/v1/chat/messages/{mid}/translate", json={"target_lang": "fr"}).status_code == 422
    assert c.post(f"/v1/chat/messages/{mid}/translate", json={}).status_code == 422
    assert c.post("/v1/chat/messages/99999/translate", json={"target_lang": "es"}).status_code == 404
    pid = photo(c, ch, body="").json()["id"]
    assert c.post(f"/v1/chat/messages/{pid}/translate", json={"target_lang": "es"}).status_code == 422   # nothing to translate
    assert fake_ai == []

    def boom(*a, **k):
        raise ai.AIError("The AI provider rejected the request (500): down")
    monkeypatch.setattr(ai, "_http_post", boom)
    r = c.post(f"/v1/chat/messages/{mid}/translate", json={"target_lang": "es"})
    assert r.status_code == 502 and "rejected" in r.json()["detail"]
    row_ok = c.get(f"/v1/chat/channels/{ch}/messages").json()["messages"][0]
    assert row_ok["translated_es"] is None                              # failures are never cached


def test_translate_rate_limit(login, fake_ai, monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", "xai-test")
    monkeypatch.setenv("CONTRACTOR_OPS_CHAT_TRANSLATE_MAX_PER_HOUR", "2")
    chat_svc._TR_RATE.clear()
    c = login("field")
    ch = company_ch(c)["id"]
    ids = [send(c, ch, f"m{i}").json()["id"] for i in range(3)]
    codes = [c.post(f"/v1/chat/messages/{i}/translate", json={"target_lang": "es"}).status_code for i in ids]
    assert codes == [200, 200, 429]
    chat_svc._TR_RATE.clear()


# ============================================================================= app wiring
def test_version_tables_and_frontend_wiring(login):
    c = login("field")
    assert c.get("/health").json()["version"] == "8.23.0"
    from backend.database import get_engine
    from sqlalchemy import inspect
    tables = set(inspect(get_engine()).get_table_names())
    assert {"chat_channels", "chat_messages", "chat_read_states"} <= tables
    paths = c.get("/openapi.json").json()["paths"]
    for p in ("/v1/chat/channels", "/v1/chat/dm", "/v1/chat/channels/{channel_id}/messages", "/v1/chat/messages/{message_id}/attachment",
              "/v1/chat/messages/{message_id}/translate"):
        assert p in paths, p
    html = (FRONTEND / "index.html").read_text()
    assert 'data-tab="chat"' in html and 'data-perm="chat.use"' in html and 'id="tab-chat"' in html and "/chat.js" in html
    assert 'accept="image/*"' in html and 'id="chatBadge"' in html
    js = (FRONTEND / "chat.js").read_text()
    for needle in ("/v1/chat/channels", "/v1/chat/dm", "/translate", "after_id", "document.hidden", "5000", "setInterval",
                   "attachment_url", "New DM", "Direct Messages"):
        assert needle in js, needle
    sw = (FRONTEND / "sw.js").read_text()
    assert "co-shell-v8.23.0" in sw and "/chat.js" in sw
