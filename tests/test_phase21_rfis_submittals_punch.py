"""Phase 21 (v8.6.0): RFIs, Submittals & Punch Lists - per-job numbering, CSI validation, RFI overdue detection (Central
time), answer flow, cost / schedule impact, branded RFI Log + Official RFI PDFs; submittal KPIs, filters, review dates,
revise & resubmit revision bump, procurement risk; punch items with photos, assigned subs, retainage release gate,
sign-off, branded Punch List PDF; RBAC (owner / PM / super full, field limited, bookkeeper read-only, subs 403 except
their own punch items in the Sub Portal); frontend wiring (IIFE, unique ids, theme variables), version 8.6.0."""
import collections
import re
from datetime import datetime, timezone
from pathlib import Path

from backend import models as m
from tests.test_phase15_accounting import _db, _job
from tests.test_subportal import app_, clients, login, make_sub, _top_level_lexical_names  # noqa: F401  (pytest fixtures)

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"


def _photo(job_id, when_utc=None):
    with _db() as s:
        p = m.JobPhoto(company_id=1, job_id=job_id, uploaded_by_name="Field", category="progress", photo_bytes=b"\x89PNG\r\n",
                       photo_mime="image/png", created_at=when_utc or datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc))
        s.add(p)
        s.commit()
        return p.id


def _rfi(client, jid, **kw):
    body = {"subject": kw.pop("subject", "Storefront head detail"), "question": kw.pop("question", "Confirm head anchor spacing at grid C."), **kw}
    r = client.post(f"/v1/jobs/{jid}/rfis", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _sub(client, jid, **kw):
    body = {"title": kw.pop("title", "Storefront shop drawings"), **kw}
    r = client.post(f"/v1/jobs/{jid}/submittals", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _punch(client, jid, **kw):
    body = {"description": kw.pop("description", "Touch up paint at door frame"), **kw}
    r = client.post(f"/v1/jobs/{jid}/punch-items", json=body)
    assert r.status_code == 201, r.text
    return r.json()


# ============================================================================= RFIs
def test_rfi_numbering_defaults_validation_and_crud(client):
    jid = _job(client, job_number="RFI-J1")
    other = _job(client, job_number="RFI-J2")
    a = _rfi(client, jid, csi_division="08 41 13", spec_section="08 41 13", assigned_to="Gulf Coast Architects",
             date_submitted="2026-12-01")
    assert a["rfi_number"] == "RFI-001" and a["csi_division"] == "08" and a["csi_title"] and a["status"] == "open"
    assert a["due_date"] == "2026-12-08" and a["submitted_by"] and a["is_overdue"] in (True, False)
    b = _rfi(client, jid, due_date="2099-01-01")
    assert b["rfi_number"] == "RFI-002" and b["due_date"] == "2099-01-01"
    assert _rfi(client, other)["rfi_number"] == "RFI-001"                     # numbering is per job
    for bad in ({"subject": "", "question": "x"}, {"subject": "x"}, {"subject": "x", "question": "y", "csi_division": "77"},
                {"subject": "x", "question": "y", "csi_division": "AB"}, {"subject": "x", "question": "y", "status": "pending"},
                {"subject": "x", "question": "y", "date_submitted": "12/01/2026"}, {"subject": "x", "question": "y", "bogus": 1},
                {"subject": "x", "question": "y", "date_submitted": "2026-12-05", "due_date": "2026-12-01"},
                {"subject": "x", "question": "y", "status": "answered"}):
        assert client.post(f"/v1/jobs/{jid}/rfis", json=bad).status_code == 422, bad
    assert client.post("/v1/jobs/999999/rfis", json={"subject": "x", "question": "y"}).status_code == 404
    # answer: adding the official response marks it answered + responded_date defaults to today
    ans = client.patch(f"/v1/rfis/{a['id']}", json={"official_response": "Use 16in o.c. per detail 5/A-501", "responded_by": "J. Smith, AIA"})
    assert ans.status_code == 200, ans.text
    j = ans.json()
    assert j["status"] == "answered" and j["responded_date"] and j["responded_by"] == "J. Smith, AIA" and j["is_overdue"] is False
    assert client.patch(f"/v1/rfis/{a['id']}", json={"status": "closed"}).json()["status"] == "closed"
    assert client.patch(f"/v1/rfis/{b['id']}", json={"status": "answered"}).status_code == 422          # needs a response
    # cost / schedule impact
    imp = client.patch(f"/v1/rfis/{b['id']}", json={"cost_impact_amount": 4250.5, "schedule_impact_days": 3}).json()
    assert imp["cost_impact"] is True and imp["cost_impact_amount"] == 4250.5 and imp["schedule_impact"] is True and imp["schedule_impact_days"] == 3
    clr = client.patch(f"/v1/rfis/{b['id']}", json={"cost_impact": False}).json()
    assert clr["cost_impact"] is False and clr["cost_impact_amount"] is None and clr["schedule_impact_days"] == 3
    assert client.get(f"/v1/rfis/{b['id']}").json()["rfi_number"] == "RFI-002"
    # delete never reuses a number
    assert client.delete(f"/v1/rfis/{b['id']}").json() == {"deleted": True, "id": b["id"]}
    assert client.delete(f"/v1/rfis/{b['id']}").status_code == 404 and client.get(f"/v1/rfis/{b['id']}").status_code == 404
    assert _rfi(client, jid)["rfi_number"] == "RFI-002"
    assert client.patch("/v1/rfis/999999", json={"notes": "x"}).status_code == 404


def test_rfi_overdue_kpis_and_filters(client):
    jid = _job(client, job_number="RFI-J3")
    late = _rfi(client, jid, subject="Roof drain", csi_division="22", date_submitted="2020-01-01", due_date="2020-01-08",
                cost_impact=True, cost_impact_amount=1200)
    future = _rfi(client, jid, subject="Ceiling height", csi_division="09", due_date="2099-01-01", schedule_impact=True, schedule_impact_days=2)
    answered_late = _rfi(client, jid, subject="Slab edge", csi_division="03", date_submitted="2020-01-01", due_date="2020-01-03")
    client.patch(f"/v1/rfis/{answered_late['id']}", json={"official_response": "See S-201", "responded_date": "2020-01-05"})
    voided = _rfi(client, jid, subject="Dup", date_submitted="2020-01-01", due_date="2020-02-01", status="void")
    d = client.get(f"/v1/jobs/{jid}/rfis").json()
    s = d["summary"]
    assert s["total"] == 4 and s["open"] == 2 and s["answered"] == 1 and s["void"] == 1 and s["overdue"] == 1
    assert s["cost_impact_count"] == 1 and s["cost_impact_total"] == 1200.0 and s["schedule_impact_days"] == 2
    by = {r["id"]: r for r in d["rfis"]}
    assert by[late["id"]]["is_overdue"] and by[late["id"]]["days_overdue"] > 0
    assert not by[future["id"]]["is_overdue"] and not by[answered_late["id"]]["is_overdue"] and not by[voided["id"]]["is_overdue"]
    assert by[answered_late["id"]]["days_open"] == 4
    assert [r["id"] for r in d["rfis"]] == [late["id"], future["id"], answered_late["id"], voided["id"]]   # RFI number order
    assert [r["id"] for r in client.get(f"/v1/jobs/{jid}/rfis", params={"status": "overdue"}).json()["rfis"]] == [late["id"]]
    assert [r["id"] for r in client.get(f"/v1/jobs/{jid}/rfis", params={"status": "answered"}).json()["rfis"]] == [answered_late["id"]]
    f = client.get(f"/v1/jobs/{jid}/rfis", params={"csi_division": "09"}).json()
    assert [r["id"] for r in f["rfis"]] == [future["id"]] and f["summary"]["total"] == 4      # KPIs always cover the whole job
    assert client.get(f"/v1/jobs/{jid}/rfis", params={"status": "bogus"}).status_code == 422
    assert client.get(f"/v1/jobs/{jid}/rfis", params={"csi_division": "99"}).status_code == 422
    # as_of moves "today" (America/Chicago date by default)
    assert client.get(f"/v1/jobs/{jid}/rfis", params={"as_of": "2020-01-05"}).json()["summary"]["overdue"] == 0


def test_rfi_overdue_uses_central_local_date(client, monkeypatch):
    from datetime import date
    from backend.services import closeout, field_ops
    jid = _job(client, job_number="RFI-TZ")
    r = _rfi(client, jid, date_submitted="2026-12-01", due_date="2026-12-10")
    # 2026-12-11 03:00 UTC is still Dec 10 in Gulf Coast local time -> due today, not overdue yet
    real = datetime(2026, 12, 11, 3, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(closeout, "today_local", lambda: real.astimezone(field_ops.LOCAL_TZ).date())
    assert closeout.today_local() == date(2026, 12, 10)
    assert client.get(f"/v1/jobs/{jid}/rfis").json()["rfis"][0]["is_overdue"] is False
    monkeypatch.setattr(closeout, "today_local", lambda: date(2026, 12, 11))
    row = client.get(f"/v1/jobs/{jid}/rfis").json()["rfis"][0]
    assert row["id"] == r["id"] and row["is_overdue"] is True and row["days_overdue"] == 1


def test_rfi_log_and_official_rfi_pdfs(client):
    jid = _job(client, job_number="RFI-PDF", name="Gulfport Medical Office")
    a = _rfi(client, jid, subject="Fire damper access", csi_division="23", assigned_to="MEP Engineer", date_submitted="2026-12-01",
             cost_impact=True, cost_impact_amount=-850)
    client.patch(f"/v1/rfis/{a['id']}", json={"official_response": "Add access panel per M-401", "responded_by": "MEP Engineer"})
    _rfi(client, jid, subject="Overdue question", date_submitted="2020-01-01", due_date="2020-01-02")
    r = client.get(f"/v1/jobs/{jid}/rfis/log.pdf")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/pdf") and r.content.startswith(b"%PDF-")
    assert "Calhoun-Co-RFI-Log-RFI-PDF.pdf" in r.headers["content-disposition"] and len(r.content) > 2500
    one = client.get(f"/v1/rfis/{a['id']}/pdf")
    assert one.status_code == 200 and one.content.startswith(b"%PDF-") and "Calhoun-Co-RFI-001-RFI-PDF.pdf" in one.headers["content-disposition"]
    empty = _job(client, job_number="RFI-PDF-E")
    assert client.get(f"/v1/jobs/{empty}/rfis/log.pdf").content.startswith(b"%PDF-")
    assert client.get("/v1/rfis/999999/pdf").status_code == 404
    src = (ROOT / "backend/services/closeout.py").read_text()
    assert "LETTERHEAD_CONTACT" in src and "REQUEST FOR INFORMATION" in src and "PUNCH LIST" in src and "CALHOUN &amp; CO" in src


# ============================================================================= submittals
def test_submittal_numbering_review_dates_kpis_filters(client):
    jid = _job(client, job_number="SUB-J1")
    a = _sub(client, jid, title="Rebar shop drawings", csi_division="03", spec_section="03 20 00", vendor_or_sub="Coastal Rebar",
             submitted_date="2026-12-01", status="submitted")
    assert a["submittal_number"] == "SUB-001" and a["revision"] == 0 and a["label"] == "SUB-001 Rev 0"
    assert a["due_date"] == "2026-12-15" and a["csi_title"] and a["status"] == "submitted"
    b = _sub(client, jid, title="Door hardware", csi_division="08", due_date="2099-01-01")
    assert b["submittal_number"] == "SUB-002" and b["status"] == "pending" and b["submitted_date"] is None
    c = _sub(client, jid, title="VCT flooring", csi_division="09", submitted_date="2026-11-01", due_date="2026-11-10", status="submitted")
    d = _sub(client, jid, title="RTU cut sheets", csi_division="23", lead_time_days=60, required_on_site_date="2020-03-01")
    assert d["order_by_date"] == "2020-01-01" and d["procurement_at_risk"] is True
    for bad in ({"title": ""}, {"title": "x", "csi_division": "88"}, {"title": "x", "status": "maybe"}, {"title": "x", "revision": -1},
                {"title": "x", "submitted_date": "2026-12-05", "due_date": "2026-12-01"}, {"title": "x", "lead_time_days": -3}):
        assert client.post(f"/v1/jobs/{jid}/submittals", json=bad).status_code == 422, bad
    # review: approved-as-noted sets the reviewed date
    aan = client.patch(f"/v1/submittals/{a['id']}", json={"status": "approved_as_noted", "reviewed_by": "SE of record",
                                                          "reviewer_notes": "Lap splices per S-001"}).json()
    assert aan["status"] == "approved_as_noted" and aan["reviewed_date"] and aan["is_overdue"] is False
    rr = client.patch(f"/v1/submittals/{c['id']}", json={"status": "revise_resubmit", "reviewed_date": "2026-11-12"}).json()
    assert rr["reviewed_date"] == "2026-11-12"
    s = client.get(f"/v1/jobs/{jid}/submittals").json()["summary"]
    assert s["total"] == 4 and s["pending_submitted"] == 2 and s["approved"] == 1 and s["approved_as_noted"] == 1
    assert s["revise_rejected"] == 1 and s["procurement_at_risk"] == 1 and s["overdue"] == 0
    client.patch(f"/v1/submittals/{b['id']}", json={"due_date": "2020-01-01"})
    assert client.get(f"/v1/jobs/{jid}/submittals").json()["summary"]["overdue"] == 1
    f = client.get(f"/v1/jobs/{jid}/submittals", params={"csi_division": "8"}).json()["submittals"]
    assert [x["id"] for x in f] == [b["id"]]
    assert [x["id"] for x in client.get(f"/v1/jobs/{jid}/submittals", params={"status": "revise_resubmit"}).json()["submittals"]] == [c["id"]]
    assert [x["id"] for x in client.get(f"/v1/jobs/{jid}/submittals", params={"status": "overdue"}).json()["submittals"]] == [b["id"]]
    assert client.get(f"/v1/jobs/{jid}/submittals", params={"status": "nope"}).status_code == 422
    assert client.delete(f"/v1/submittals/{d['id']}").json()["deleted"] is True
    assert client.patch(f"/v1/submittals/{d['id']}", json={"notes": "x"}).status_code == 404


def test_submittal_resubmit_bumps_revision(client):
    jid = _job(client, job_number="SUB-J2")
    a = _sub(client, jid, title="Curtain wall", csi_division="08", submitted_date="2026-11-01", status="submitted")
    assert client.post(f"/v1/submittals/{a['id']}/resubmit").status_code == 409            # not returned for revision yet
    client.patch(f"/v1/submittals/{a['id']}", json={"status": "rejected", "reviewed_by": "Architect"})
    r1 = client.post(f"/v1/submittals/{a['id']}/resubmit", json={"submitted_date": "2026-12-01"})
    assert r1.status_code == 200, r1.text
    j = r1.json()
    assert j["revision"] == 1 and j["status"] == "submitted" and j["submitted_date"] == "2026-12-01" and j["due_date"] == "2026-12-15"
    assert j["reviewed_date"] is None and j["reviewed_by"] is None and j["label"] == "SUB-001 Rev 1"
    client.patch(f"/v1/submittals/{a['id']}", json={"status": "revise_resubmit"})
    assert client.post(f"/v1/submittals/{a['id']}/resubmit").json()["revision"] == 2
    assert client.patch(f"/v1/submittals/{a['id']}", json={"revision": 5}).json()["revision"] == 5
    assert client.post("/v1/submittals/999999/resubmit").status_code == 404


# ============================================================================= punch lists
def test_punch_crud_numbering_photos_and_retainage_gate(client):
    jid = _job(client, job_number="PL-J1")
    other = _job(client, job_number="PL-J2")
    empty = client.get(f"/v1/jobs/{jid}/punch-items").json()["summary"]
    assert empty["total"] == 0 and empty["retainage_release_ready"] is True and "No punch items" in empty["retainage_status"]
    ph = _photo(jid)
    foreign_ph = _photo(other)
    a = _punch(client, jid, room_location="Suite 101", trade="Painting", csi_division="09", priority="high", photo_id=ph,
               assigned_sub_name="Bayou Painting", due_date="2020-01-01", notes="Owner pointed this out")
    assert a["item_number"] == "PL-001" and a["status"] == "open" and a["priority"] == "high" and a["photo_id"] == ph
    assert a["photo_url"] == f"/v1/job-photos/{ph}/image" and a["is_overdue"] is True and a["assigned_sub_name"] == "Bayou Painting"
    b = _punch(client, jid, room_location="Restroom 1", trade="Plumbing", priority="critical", description="Toilet flange loose")
    c = _punch(client, jid, room_location="Suite 101", trade="Electrical", description="Missing cover plate")
    assert b["item_number"] == "PL-002" and c["item_number"] == "PL-003"
    assert _punch(client, other)["item_number"] == "PL-001"
    for bad in ({"description": ""}, {"description": "x", "priority": "urgent"}, {"description": "x", "status": "done"},
                {"description": "x", "photo_id": foreign_ph}, {"description": "x", "photo_id": 999999}, {"description": "x", "csi_division": "Z"},
                {"description": "x", "assigned_sub_id": 999999}):
        assert client.post(f"/v1/jobs/{jid}/punch-items", json=bad).status_code == 422, bad
    d = client.get(f"/v1/jobs/{jid}/punch-items").json()
    s = d["summary"]
    assert s["total"] == 3 and s["open_count"] == 3 and s["signed_off_count"] == 0 and s["critical_open"] == 1 and s["overdue"] == 1
    assert s["retainage_release_ready"] is False and "HOLD" in s["retainage_status"]
    assert d["rooms"] == ["Restroom 1", "Suite 101"] and d["trades"] == ["Electrical", "Painting", "Plumbing"]
    # filters
    assert [x["id"] for x in client.get(f"/v1/jobs/{jid}/punch-items", params={"room_location": "suite 101"}).json()["items"]] == [a["id"], c["id"]]
    assert [x["id"] for x in client.get(f"/v1/jobs/{jid}/punch-items", params={"trade": "Plumbing"}).json()["items"]] == [b["id"]]
    assert [x["id"] for x in client.get(f"/v1/jobs/{jid}/punch-items", params={"priority": "critical"}).json()["items"]] == [b["id"]]
    assert client.get(f"/v1/jobs/{jid}/punch-items", params={"priority": "nope"}).status_code == 422
    # workflow: in progress -> ready for review -> sign off (with a sign-off photo)
    assert client.patch(f"/v1/punch-items/{a['id']}", json={"status": "in_progress"}).json()["status"] == "in_progress"
    assert client.patch(f"/v1/punch-items/{a['id']}", json={"status": "ready_for_review"}).json()["status"] == "ready_for_review"
    after = _photo(jid)
    so = client.post(f"/v1/punch-items/{a['id']}/sign-off", json={"signoff_photo_id": after})
    assert so.status_code == 200, so.text
    j = so.json()
    assert j["status"] == "signed_off" and j["signed_off_by"] and j["signed_off_at"] and j["signoff_photo_id"] == after and not j["is_overdue"]
    assert client.post(f"/v1/punch-items/{a['id']}/sign-off").status_code == 409
    assert client.post(f"/v1/punch-items/{b['id']}/sign-off", json={"signoff_photo_id": foreign_ph}).status_code == 422
    client.patch(f"/v1/punch-items/{b['id']}", json={"status": "signed_off"})
    s = client.get(f"/v1/jobs/{jid}/punch-items").json()["summary"]
    assert s["open_count"] == 1 and s["signed_off_count"] == 2 and s["retainage_release_ready"] is False
    client.post(f"/v1/punch-items/{c['id']}/sign-off", json={"signed_off_by": "Hobbs Mize"})
    s = client.get(f"/v1/jobs/{jid}/punch-items").json()
    assert s["summary"]["open_count"] == 0 and s["summary"]["retainage_release_ready"] is True and s["summary"]["percent_complete"] == 100.0
    assert "Final retainage can be released" in s["summary"]["retainage_status"]
    assert next(x for x in s["items"] if x["id"] == c["id"])["signed_off_by"] == "Hobbs Mize"
    # reopen clears the sign-off and closes the gate again
    re_ = client.patch(f"/v1/punch-items/{c['id']}", json={"status": "open"}).json()
    assert re_["signed_off_by"] is None and re_["signed_off_at"] is None
    assert client.get(f"/v1/jobs/{jid}/punch-items").json()["summary"]["retainage_release_ready"] is False
    assert client.delete(f"/v1/punch-items/{c['id']}").json()["deleted"] is True
    assert client.delete(f"/v1/punch-items/{c['id']}").status_code == 404
    assert client.get(f"/v1/jobs/{jid}/punch-items").json()["summary"]["retainage_release_ready"] is True


def test_punch_list_pdf(client):
    jid = _job(client, job_number="PL-PDF", name="Ocean Springs Bank")
    _punch(client, jid, room_location="Lobby", trade="Flooring", priority="high", description="Chipped tile at entry")
    x = _punch(client, jid, room_location="Teller Line", trade="Millwork", description="Adjust drawer slide")
    _punch(client, jid, description="Clean windows")
    client.post(f"/v1/punch-items/{x['id']}/sign-off")
    r = client.get(f"/v1/jobs/{jid}/punch-list.pdf")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/pdf") and r.content.startswith(b"%PDF-")
    assert "Calhoun-Co-Punch-List-PL-PDF.pdf" in r.headers["content-disposition"] and len(r.content) > 2500
    assert client.get(f"/v1/jobs/{jid}/punch-list.pdf", params={"include_signed_off": "false"}).content.startswith(b"%PDF-")
    empty = _job(client, job_number="PL-PDF-E")
    assert client.get(f"/v1/jobs/{empty}/punch-list.pdf").content.startswith(b"%PDF-")


# ============================================================================= RBAC + Sub Portal
def test_rbac_rfis_submittals_punch(login, clients):
    o = login("owner")
    jid = o.get("/v1/jobs").json()[0]["id"]
    rfi = o.post(f"/v1/jobs/{jid}/rfis", json={"subject": "Owner RFI", "question": "Q?"}).json()
    sm = o.post(f"/v1/jobs/{jid}/submittals", json={"title": "Owner submittal"}).json()
    f = login("field")
    # field: read RFIs & submittals, no writes
    assert f.get(f"/v1/jobs/{jid}/rfis").status_code == 200 and f.get(f"/v1/jobs/{jid}/submittals").status_code == 200
    assert f.get(f"/v1/rfis/{rfi['id']}/pdf").status_code == 200
    assert f.post(f"/v1/jobs/{jid}/rfis", json={"subject": "x", "question": "y"}).status_code == 403
    assert f.patch(f"/v1/rfis/{rfi['id']}", json={"notes": "x"}).status_code == 403
    assert f.delete(f"/v1/rfis/{rfi['id']}").status_code == 403
    assert f.post(f"/v1/jobs/{jid}/submittals", json={"title": "x"}).status_code == 403
    assert f.patch(f"/v1/submittals/{sm['id']}", json={"status": "approved"}).status_code == 403
    assert f.post(f"/v1/submittals/{sm['id']}/resubmit").status_code == 403
    # field: create / edit punch up to ready_for_review, never sign off / delete / reopen
    pi = f.post(f"/v1/jobs/{jid}/punch-items", json={"description": "Caulk window 3", "room_location": "Office 2"})
    assert pi.status_code == 201, pi.text
    pid = pi.json()["id"]
    assert f.patch(f"/v1/punch-items/{pid}", json={"status": "ready_for_review", "trade": "Glazing"}).status_code == 200
    assert f.patch(f"/v1/punch-items/{pid}", json={"status": "signed_off"}).status_code == 403
    assert f.post(f"/v1/jobs/{jid}/punch-items", json={"description": "x", "status": "signed_off"}).status_code == 403
    assert f.post(f"/v1/punch-items/{pid}/sign-off").status_code == 403
    assert f.delete(f"/v1/punch-items/{pid}").status_code == 403
    assert f.get(f"/v1/jobs/{jid}/punch-list.pdf").status_code == 200
    # bookkeeper: read-only
    bk = login("bookkeeper")
    assert all(bk.get(u).status_code == 200 for u in (f"/v1/jobs/{jid}/rfis", f"/v1/jobs/{jid}/submittals", f"/v1/jobs/{jid}/punch-items",
                                                     f"/v1/jobs/{jid}/rfis/log.pdf", f"/v1/jobs/{jid}/punch-list.pdf"))
    assert bk.post(f"/v1/jobs/{jid}/rfis", json={"subject": "x", "question": "y"}).status_code == 403
    assert bk.post(f"/v1/jobs/{jid}/submittals", json={"title": "x"}).status_code == 403
    assert bk.post(f"/v1/jobs/{jid}/punch-items", json={"description": "x"}).status_code == 403
    assert bk.patch(f"/v1/punch-items/{pid}", json={"trade": "x"}).status_code == 403
    # superintendent + PM: full control incl. final sign-off
    su = login("superintendent")
    assert su.post(f"/v1/punch-items/{pid}/sign-off").status_code == 200
    assert f.patch(f"/v1/punch-items/{pid}", json={"notes": "reopen?"}).status_code == 403          # signed off: field can't touch
    assert su.patch(f"/v1/rfis/{rfi['id']}", json={"official_response": "Yes"}).json()["status"] == "answered"
    assert su.patch(f"/v1/submittals/{sm['id']}", json={"status": "approved"}).status_code == 200
    pm = login("pm")
    assert pm.post(f"/v1/jobs/{jid}/rfis", json={"subject": "PM RFI", "question": "Q"}).status_code == 201
    assert pm.delete(f"/v1/punch-items/{pid}").status_code == 200
    assert pm.delete(f"/v1/submittals/{sm['id']}").status_code == 200


def test_sub_portal_punch_items(login, clients):
    o = login("owner")
    js = o.get("/v1/jobs").json()
    jid, other = js[0]["id"], js[1]["id"]
    sub, uid = make_sub(o, clients, "punch.sub@example.com", [jid], vendor="Bayou Painting LLC")
    sub2, uid2 = make_sub(o, clients, "other.sub@example.com", [jid], vendor="Other Trade LLC")
    lst = o.get(f"/v1/jobs/{jid}/punch-items").json()
    assert {s["user_id"] for s in lst["assignable_subs"]} >= {uid, uid2}
    mine = o.post(f"/v1/jobs/{jid}/punch-items", json={"description": "Paint touch-up corridor", "assigned_sub_id": uid,
                                                      "notes": "INTERNAL: backcharge if not fixed", "priority": "high"}).json()
    assert mine["assigned_sub_id"] == uid and mine["assigned_sub_name"] == "Bayou Painting LLC"
    theirs = o.post(f"/v1/jobs/{jid}/punch-items", json={"description": "Other trade item", "assigned_sub_id": uid2}).json()
    # a sub not assigned to the job can't be picked
    assert o.post(f"/v1/jobs/{other}/punch-items", json={"description": "x", "assigned_sub_id": uid}).status_code == 422
    # main routes are 403 for subs
    for url in (f"/v1/jobs/{jid}/punch-items", f"/v1/jobs/{jid}/rfis", f"/v1/jobs/{jid}/submittals", f"/v1/jobs/{jid}/punch-list.pdf",
                f"/v1/jobs/{jid}/rfis/log.pdf"):
        assert sub.get(url).status_code == 403, url
    assert sub.patch(f"/v1/punch-items/{mine['id']}", json={"status": "signed_off"}).status_code == 403
    assert sub.delete(f"/v1/punch-items/{mine['id']}").status_code == 403
    assert sub.post(f"/v1/punch-items/{mine['id']}/sign-off").status_code == 403
    # portal: only my items, internal notes hidden
    r = sub.get("/v1/subportal/punch-items")
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert [x["id"] for x in items] == [mine["id"]] and "notes" not in items[0] and "created_by" not in items[0]
    assert items[0]["job_number"] and r.json()["summary"]["open_count"] == 1
    assert sub.get("/v1/subportal/punch-items", params={"job_id": other}).status_code == 403
    # mark ready for review; never sign off; never someone else's item
    up = sub.patch(f"/v1/subportal/punch-items/{mine['id']}", json={"status": "ready_for_review"})
    assert up.status_code == 200 and up.json()["status"] == "ready_for_review" and "notes" not in up.json()
    assert sub.patch(f"/v1/subportal/punch-items/{mine['id']}", json={"status": "signed_off"}).status_code == 422
    assert sub.patch(f"/v1/subportal/punch-items/{mine['id']}", json={"status": "open"}).status_code == 422
    assert sub.patch(f"/v1/subportal/punch-items/{theirs['id']}", json={"status": "ready_for_review"}).status_code == 404
    assert o.get(f"/v1/jobs/{jid}/punch-items").json()["summary"]["ready_for_review"] >= 1
    o.post(f"/v1/punch-items/{mine['id']}/sign-off")
    assert sub.patch(f"/v1/subportal/punch-items/{mine['id']}", json={"status": "in_progress"}).status_code == 409
    # office roles can't use the portal routes
    assert o.get("/v1/subportal/punch-items").status_code == 403
    assert login("field").patch(f"/v1/subportal/punch-items/{mine['id']}", json={"status": "ready_for_review"}).status_code == 403
    # unassigning the sub from the job hides its items
    assert o.delete(f"/v1/subcontractors/{uid}/jobs/{jid}").status_code in (200, 204)
    assert sub.get("/v1/subportal/punch-items").json()["items"] == []
    assert sub.patch(f"/v1/subportal/punch-items/{mine['id']}", json={"status": "ready_for_review"}).status_code == 404


def test_role_permissions_table():
    from backend import auth
    P = auth.ROLE_PERMISSIONS
    full = {"rfis.view", "rfis.manage", "submittals.view", "submittals.manage", "punch.view", "punch.write", "punch.manage"}
    for r in ("owner", "pm", "superintendent"):
        assert full <= P[r], r
    assert {"rfis.view", "submittals.view", "punch.view", "punch.write"} <= P["field"]
    assert not {"rfis.manage", "submittals.manage", "punch.manage"} & P["field"]
    assert {"rfis.view", "submittals.view", "punch.view"} <= P["bookkeeper"]
    assert not {"rfis.manage", "submittals.manage", "punch.write", "punch.manage"} & P["bookkeeper"]
    assert not {p for p in P["subcontractor"] if p.startswith(("rfis.", "submittals.", "punch."))}
    assert all(p in auth.PERMISSIONS for p in full)


# ============================================================================= frontend
def test_frontend_closeout_tab_wiring():
    html = (FRONTEND / "index.html").read_text()
    assert 'data-tab="closeout" data-perm="rfis.view|submittals.view|punch.view"' in html and 'id="tab-closeout"' in html
    assert "RFIs &amp; Punch" in html
    for sub in ("rfis", "submittals", "punch"):
        assert f'data-cl-sub="{sub}"' in html, sub
    for needle in ('id="clRfiKpis"', 'id="clRfiForm"', 'id="clRfiList"', 'id="clRfiLogPdf"', 'id="clSubKpis"', 'id="clSubForm"',
                   'id="clSubList"', 'id="clPunchKpis"', 'id="clPunchForm"', 'id="clPunchList"', 'id="clPunchPdf"',
                   'id="clRetainage"', 'id="clSignoffWrap"', 'id="subPunchList"'):
        assert needle in html, needle
    assert html.index("/field_ops.js") < html.index("/closeout.js")
    js = (FRONTEND / "closeout.js").read_text()
    assert _top_level_lexical_names(js) == set()
    assert js.lstrip().startswith("/*") and "(function () {" in js and js.rstrip().endswith("})();")
    for ep in ("/rfis", "/rfis/log.pdf", "/v1/rfis/", "/submittals", "/v1/submittals/", "/resubmit", "/punch-items",
               "/punch-list.pdf", "/v1/punch-items/", "/sign-off", "/v1/job-photos"):
        assert ep in js, ep
    sp = (FRONTEND / "subportal.js").read_text()
    assert "/v1/subportal/punch-items" in sp and "ready_for_review" in sp
    sw = (FRONTEND / "sw.js").read_text()
    assert 'const VERSION = "co-shell-v8.71.1"' in sw and '"/closeout.js"' in sw


def test_closeout_styles_use_theme_variables_defined_in_every_theme():
    css = (FRONTEND / "styles.css").read_text()
    block = css[css.index("/* Phase 21 (v8.6.0)"):]
    assert ".cl-" in block and "var(--" in block and not re.search(r"#[0-9a-fA-F]{3,8}\b", block)
    used = set(re.findall(r"var\((--[a-z0-9-]+)\)", block))
    assert "--r" not in used
    themes = (FRONTEND / "themes.css").read_text()
    parts = [p for p in re.split(r'(?=html\[data-theme=)', themes) if p.startswith("html[data-theme=") and "--bg:" in p]
    assert len(parts) >= 6
    for part in parts:
        for v in used:
            assert v + ":" in part, (part[:30], v)


def test_index_html_ids_unique_after_phase21():
    html = (FRONTEND / "index.html").read_text()
    dupes = [k for k, v in collections.Counter(re.findall(r'\sid="([^"]+)"', html)).items() if v > 1]
    assert dupes == []


def test_version_860(client):
    from backend import __version__
    assert __version__ == "8.71.1" and client.get("/health").json()["version"] == "8.71.1"
    assert 'version = "8.71.1"' in (ROOT / "pyproject.toml").read_text()
