"""v8.65.0: tester limits are a rolling window (default 4 finals / 20 drafts in any 5 hours) instead of a monthly cap.
The render service is mocked; no real renders run. No email is sent."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from backend import models as m
from backend.database import SessionLocal
from backend.services import tester_feedback as tf

from tests.test_v830_tester_feedback import J, as_user, draft, fake, login, mk_tester  # noqa: F401


def _uid(email):
    with SessionLocal() as db:
        return db.scalar(select(m.UserAccount).where(m.UserAccount.username == email))


def seed(email, kind, n, ago: timedelta):
    u = _uid(email)
    with SessionLocal() as db:
        for _ in range(n):
            db.add(m.RenderUsage(company_id=u.company_id, user_id=u.id, kind=kind,
                                 created_at=datetime.now(timezone.utc) - ago))
        db.commit()


def setup_tester(login, email="roll@example.com"):
    o = login("owner")
    t = mk_tester(o, email)
    c = as_user(email, "Tester-Pass-1")
    p = c.post("/v1/tester/projects", json={"name": "Rolling"}).json()
    return o, t, c, p


def test_defaults_are_6_finals_30_drafts_5_hours(login, fake):
    o, t, c, p = setup_tester(login)
    me = c.get("/v1/tester/me").json()
    assert (me["window_final_cap"], me["window_draft_cap"], me["window_hours"]) == (6, 30, 5)
    assert me["bonus_available"] is True
    row = o.get("/v1/render-feedback/testers").json()["testers"][0]
    assert (row["window_final_cap"], row["window_draft_cap"], row["window_hours"]) == (6, 30, 5)


def test_draft_window_blocks_with_warm_message_and_counts_separately(login, fake):
    o, t, c, p = setup_tester(login)
    seed("roll@example.com", "draft", 15, timedelta(hours=4))
    seed("roll@example.com", "revision", 8, timedelta(hours=2))
    seed("roll@example.com", "preview", 7, timedelta(hours=1))
    me = c.get("/v1/tester/me").json()
    assert me["drafts_in_window"] == 30 and me["finals_in_window"] == 0
    r = c.post("/v1/renders/draft", json={"job_id": p["id"], "scene_type": "exterior_gulf_coast"})
    assert r.status_code == 409
    d = r.json()["detail"]
    assert d.startswith("Thanks for putting Plan2Photo through its paces! Your next draft frees up at ")
    assert "3 bonus finals and 10 bonus drafts" in d
    assert "limit" not in d.lower() and "used all" not in d.lower()
    assert me["next_final_ct"] is None          # finals counted separately
    draft(c, p["id"]) if False else None


def test_final_window_counts_separately(login, fake):
    o, t, c, p = setup_tester(login)
    seed("roll@example.com", "final", 6, timedelta(hours=3))
    me = c.get("/v1/tester/me").json()
    assert me["finals_in_window"] == 6 and me["drafts_in_window"] == 0 and me["next_final_ct"]
    draft(c, p["id"])          # drafts still allowed
    with SessionLocal() as db:
        u = db.scalar(select(m.UserAccount).where(m.UserAccount.username == "roll@example.com"))

        class P:
            kind = "user"
            role = "tester"
            user_id = u.id
            company_id = u.company_id
        with pytest.raises(tf.CapReached) as e:
            tf.check_cap(db, P(), "final")
        assert "Your next final frees up at" in str(e.value)
        tf.check_cap(db, P(), "draft")


def test_rolling_window_expiry(login, fake):
    o, t, c, p = setup_tester(login)
    seed("roll@example.com", "draft", 30, timedelta(hours=5, minutes=1))   # just outside the 5-hour window
    assert c.get("/v1/tester/me").json()["drafts_in_window"] == 0
    draft(c, p["id"])
    seed("roll@example.com", "draft", 29, timedelta(hours=4, minutes=59))
    r = c.post("/v1/renders/draft", json={"job_id": p["id"], "scene_type": "exterior_gulf_coast"})
    assert r.status_code == 409 and "frees up at" in r.json()["detail"]


def test_next_time_is_oldest_plus_window(login, fake):
    o, t, c, p = setup_tester(login)
    seed("roll@example.com", "draft", 30, timedelta(hours=2))
    me = c.get("/v1/tester/me").json()
    nxt = datetime.fromisoformat(me["next_draft_at"])
    expect = datetime.now(timezone.utc) + timedelta(hours=3)
    assert abs((nxt - expect).total_seconds()) < 120


def test_monthly_cap_no_longer_blocks(login, fake):
    o, t, c, p = setup_tester(login, "monthly@example.com")
    tid = t["id"]
    assert o.patch(f"/v1/render-feedback/testers/{tid}", json={"monthly_cap": 0}).json()["monthly_cap"] == 0
    draft(c, p["id"])
    seed("monthly@example.com", "draft", 5, timedelta(days=3))    # older than the window, would exceed a monthly cap of 0
    draft(c, p["id"])


def test_staff_and_owner_edit_window_per_tester(login, fake):
    o, t, c, p = setup_tester(login)
    tid = t["id"]
    r = o.patch(f"/v1/render-feedback/testers/{tid}", json={"window_final_cap": 8, "window_draft_cap": 40, "window_hours": 8})
    assert r.status_code == 200, r.text
    assert (r.json()["window_final_cap"], r.json()["window_draft_cap"], r.json()["window_hours"]) == (8, 40, 8)
    pm = login("pm")
    r = pm.patch(f"/v1/render-feedback/testers/{tid}", json={"window_draft_cap": 25})
    assert r.status_code == 200 and r.json()["window_draft_cap"] == 25
    assert pm.get("/v1/render-feedback/testers").status_code == 200
    assert pm.patch(f"/v1/render-feedback/testers/{tid}", json={"active": False}).status_code == 403
    assert pm.patch(f"/v1/render-feedback/testers/{tid}", json={"window_hours": 0}).status_code == 422
    assert c.patch(f"/v1/render-feedback/testers/{tid}", json={"window_draft_cap": 99}).status_code == 403
    me = c.get("/v1/tester/me").json()
    assert (me["window_final_cap"], me["window_draft_cap"], me["window_hours"]) == (8, 25, 8)


def test_need_more_grants_bonus_once_per_24h_and_is_recorded(login, fake):
    o, t, c, p = setup_tester(login)
    seed("roll@example.com", "draft", 30, timedelta(hours=1))
    assert c.post("/v1/renders/draft", json={"job_id": p["id"], "scene_type": "exterior_gulf_coast"}).status_code == 409
    r = c.post("/v1/tester/need-more", json={"limit_kind": "draft"})
    assert r.status_code == 200 and r.json()["granted"] is True
    assert (r.json()["bonus_finals"], r.json()["bonus_drafts"]) == (3, 10)
    me = c.get("/v1/tester/me").json()
    assert me["window_draft_cap"] == 40 and me["window_final_cap"] == 9 and me["bonus_available"] is False
    draft(c, p["id"])                                   # bonus drafts usable right away
    again = c.post("/v1/tester/need-more", json={"limit_kind": "draft"}).json()
    assert again["granted"] is False and again["bonus_again_ct"]
    reqs = o.get("/v1/render-feedback/testers").json()["limit_requests"]
    assert len(reqs) == 1 and reqs[0]["email"] == "roll@example.com"
    assert (reqs[0]["bonus_finals"], reqs[0]["bonus_drafts"]) == (3, 10)
    assert reqs[0]["name"] and reqs[0]["at_ct"].endswith("CT")
    txt = o.get("/v1/render-feedback/summary?format=text").text
    assert "'Need more?' bonus grants (1)" in txt and "granted 3 bonus finals and 10 bonus drafts" in txt
    assert login("pm").get("/v1/render-feedback/testers").json()["limit_requests"]
    assert o.post("/v1/tester/need-more", json={}).status_code == 403
    # after 24 hours the bonus can be picked up again, and the old bonus no longer adds to the caps
    with SessionLocal() as db:
        for g in db.scalars(select(m.TesterLimitRequest)):
            g.created_at = datetime.now(timezone.utc) - timedelta(hours=24, minutes=1)
        db.commit()
    me = c.get("/v1/tester/me").json()
    assert me["bonus_available"] is True and me["window_draft_cap"] == 30
    assert c.post("/v1/tester/need-more", json={}).json()["granted"] is True


def test_polish_meter_and_menu_glyph():
    from pathlib import Path
    js = (Path(__file__).resolve().parent.parent / "frontend" / "p2p_polish.js").read_text()
    assert "finals used in the last" in js and "Need more?" in js and "Thanks for putting Plan2Photo" in js
    assert "&#8942;" not in js and "<svg" in js


def test_startup_columns_added_safely():
    from backend.database import STARTUP_COLUMNS
    cols = {(t, c) for t, c, _, _ in STARTUP_COLUMNS}
    assert {("tester_profiles", "window_final_cap"), ("tester_profiles", "window_draft_cap"),
            ("tester_profiles", "window_hours")} <= cols
