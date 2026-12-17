"""Phase 20 (v8.5.0): Daily Field Logs & Job Schedules - daily log CRUD, date-range filter, photos auto-linked by day,
branded Weekly Owner Update PDF, schedule CRUD with milestones, predecessors, slip alerts and overall %, RBAC (field logs
daily, reads the schedule, can't change it; subs blocked from logs, read-only schedule on assigned jobs), frontend wiring."""
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from backend import models as m
from tests.test_phase15_accounting import _db, _job
from tests.test_subportal import app_, clients, login, make_sub, _top_level_lexical_names  # noqa: F401  (pytest fixtures)

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"


def _photo(job_id, when_utc):
    with _db() as s:
        p = m.JobPhoto(company_id=1, job_id=job_id, uploaded_by_name="Field", category="progress", photo_bytes=b"\x89PNG\r\n",
                       photo_mime="image/png", created_at=when_utc)
        s.add(p)
        s.commit()
        return p.id


def _log(client, jid, d, **kw):
    body = {"log_date": d, "weather": kw.pop("weather", "Clear"), "crew_count": kw.pop("crew", 4), "sub_count": kw.pop("subs", 2),
            "work_completed": kw.pop("work", "Framed second floor walls"), **kw}
    r = client.post(f"/v1/jobs/{jid}/daily-logs", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _task(client, jid, **kw):
    body = {"title": kw.pop("title", "Task"), "start_date": kw.pop("start", "2099-01-05"), **kw}
    if "end" in body:
        body["end_date"] = body.pop("end")
    r = client.post(f"/v1/jobs/{jid}/schedule", json=body)
    assert r.status_code == 201, r.text
    return r.json()


# ============================================================================= daily logs
def test_daily_log_crud_validation_and_one_per_day(client):
    jid = _job(client, job_number="DL-1")
    lg = _log(client, jid, "2026-12-01", weather="Rain", temp_high_f=61, weather_delay=True, crew=5, subs=3,
              materials_delivered="  2x6 studs (Gulf Lumber)  ", delays_issues="Rain stopped roofing at 11am",
              safety_notes="Toolbox talk: ladders", visitors="Owner walk-through")
    assert lg["weather"] == "Rain" and lg["weather_delay"] is True and lg["temp_high_f"] == 61
    assert lg["crew_count"] == 5 and lg["sub_count"] == 3 and lg["man_days"] == 8
    assert lg["materials_delivered"] == "2x6 studs (Gulf Lumber)" and lg["photo_count"] == 0 and lg["photo_ids"] == []
    assert lg["created_by"]
    # one log per job per day
    dup = client.post(f"/v1/jobs/{jid}/daily-logs", json={"log_date": "2026-12-01", "work_completed": "again"})
    assert dup.status_code == 409
    # validation
    for bad in ({"log_date": "12/01/2026", "work_completed": "x"}, {"log_date": "2026-12-02"},
                {"log_date": "2026-12-02", "work_completed": "x", "crew_count": -1},
                {"log_date": "2026-12-02", "work_completed": "x", "bogus": 1}):
        assert client.post(f"/v1/jobs/{jid}/daily-logs", json=bad).status_code == 422, bad
    assert client.post("/v1/jobs/999999/daily-logs", json={"work_completed": "x"}).status_code == 404
    # default date = today
    today = _log(client, jid, None, work="Poured footings")
    assert re.match(r"^\d{4}-\d{2}-\d{2}$", today["log_date"])
    # update
    p = client.patch(f"/v1/daily-logs/{lg['id']}", json={"crew_count": 7, "weather_delay": False, "delays_issues": None})
    assert p.status_code == 200, p.text
    assert p.json()["crew_count"] == 7 and p.json()["weather_delay"] is False and p.json()["delays_issues"] is None
    assert p.json()["sub_count"] == 3 and p.json()["weather"] == "Rain"
    other = _log(client, jid, "2026-12-03")
    assert client.patch(f"/v1/daily-logs/{other['id']}", json={"log_date": "2026-12-01"}).status_code == 409
    assert client.patch(f"/v1/daily-logs/{other['id']}", json={"work_completed": ""}).status_code == 422
    assert client.patch("/v1/daily-logs/999999", json={"crew_count": 1}).status_code == 404
    # delete
    assert client.delete(f"/v1/daily-logs/{other['id']}").json() == {"deleted": True, "id": other["id"]}
    assert client.delete(f"/v1/daily-logs/{other['id']}").status_code == 404
    ids = [x["id"] for x in client.get(f"/v1/jobs/{jid}/daily-logs").json()]
    assert lg["id"] in ids and other["id"] not in ids


def test_daily_logs_newest_first_and_date_range_filter(client):
    jid = _job(client, job_number="DL-2")
    for d in ("2026-11-28", "2026-12-01", "2026-12-04", "2026-12-08"):
        _log(client, jid, d)
    allr = client.get(f"/v1/jobs/{jid}/daily-logs").json()
    assert [x["log_date"] for x in allr] == ["2026-12-08", "2026-12-04", "2026-12-01", "2026-11-28"]
    rng = client.get(f"/v1/jobs/{jid}/daily-logs", params={"start_date": "2026-12-01", "end_date": "2026-12-04"}).json()
    assert [x["log_date"] for x in rng] == ["2026-12-04", "2026-12-01"]
    assert [x["log_date"] for x in client.get(f"/v1/jobs/{jid}/daily-logs", params={"start_date": "2026-12-05"}).json()] == ["2026-12-08"]
    assert [x["log_date"] for x in client.get(f"/v1/jobs/{jid}/daily-logs", params={"end_date": "2026-11-30"}).json()] == ["2026-11-28"]
    assert client.get(f"/v1/jobs/{jid}/daily-logs", params={"start_date": "bad"}).status_code == 422
    assert client.get(f"/v1/jobs/{jid}/daily-logs", params={"start_date": "2026-12-09", "end_date": "2026-12-01"}).status_code == 422


def test_photos_auto_linked_by_local_log_date(client):
    jid = _job(client, job_number="DL-3")
    other_job = _job(client, job_number="DL-3B")
    a = _photo(jid, datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc))         # 9:00 CST Dec 1
    b = _photo(jid, datetime(2026, 12, 2, 3, 30, tzinfo=timezone.utc))         # 9:30 PM CST Dec 1 (UTC already Dec 2)
    c = _photo(jid, datetime(2026, 12, 2, 18, 0, tzinfo=timezone.utc))         # noon CST Dec 2
    _photo(other_job, datetime(2026, 12, 1, 16, 0, tzinfo=timezone.utc))       # different job: never linked
    l1 = _log(client, jid, "2026-12-01")
    assert l1["photo_count"] == 2 and l1["photo_ids"] == [a, b]
    _log(client, jid, "2026-12-02")
    _log(client, jid, "2026-12-05")
    by = {x["log_date"]: x for x in client.get(f"/v1/jobs/{jid}/daily-logs").json()}
    assert by["2026-12-01"]["photo_ids"] == [a, b] and by["2026-12-02"]["photo_ids"] == [c]
    assert by["2026-12-05"]["photo_count"] == 0
    one = client.get(f"/v1/jobs/{jid}/daily-logs", params={"start_date": "2026-12-02", "end_date": "2026-12-02"}).json()
    assert len(one) == 1 and one[0]["photo_count"] == 1
    wk = client.get(f"/v1/jobs/{jid}/daily-logs/weekly-summary", params={"start_date": "2026-11-29", "end_date": "2026-12-05"}).json()
    assert wk["photo_count"] == 3 and wk["days_logged"] == 3 and wk["crew_man_days"] == 12 and wk["sub_man_days"] == 6
    assert wk["total_man_days"] == 18


def test_weekly_owner_update_pdf(client):
    jid = _job(client, job_number="DL-4", name="Biloxi Retail Shell")
    _log(client, jid, "2026-12-07", weather="Storm / Wind", weather_delay=True, crew=3, subs=0, delays_issues="High wind - no crane picks")
    _log(client, jid, "2026-12-08", weather="Clear", temp_high_f=72, crew=6, subs=4, materials_delivered="Rebar")
    _photo(jid, datetime(2026, 12, 8, 17, 0, tzinfo=timezone.utc))
    _task(client, jid, title="Slab on grade", csi_division="03", start="2026-12-01", end="2026-12-05", percent_complete=50)
    _task(client, jid, title="Dry-in", start="2026-12-20", is_milestone=True)
    wk = client.get(f"/v1/jobs/{jid}/daily-logs/weekly-summary", params={"start_date": "2026-12-03", "end_date": "2026-12-09"}).json()
    assert wk["weather_delay_days"] == 1 and wk["total_man_days"] == 13 and wk["photo_count"] == 1
    r = client.get(f"/v1/jobs/{jid}/daily-logs/weekly-report.pdf", params={"start_date": "2026-12-03", "end_date": "2026-12-09"})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/pdf") and r.content.startswith(b"%PDF-")
    assert "Weekly-Update-DL-4-2026-12-09.pdf" in r.headers["content-disposition"] and len(r.content) > 2500
    d = client.get(f"/v1/jobs/{jid}/daily-logs/weekly-report.pdf")                   # default = last 7 days
    assert d.status_code == 200 and d.content.startswith(b"%PDF-")
    empty = _job(client, job_number="DL-4E")
    e = client.get(f"/v1/jobs/{empty}/daily-logs/weekly-report.pdf")
    assert e.status_code == 200 and e.content.startswith(b"%PDF-")
    assert client.get(f"/v1/jobs/{jid}/daily-logs/weekly-report.pdf", params={"start_date": "2026-12-09", "end_date": "2026-12-01"}).status_code == 422
    src = (ROOT / "backend/services/field_ops.py").read_text()
    assert "LETTERHEAD_CONTACT" in src and "NAVY" in src and "IVORY" in src and "TAUPE" in src and "WEEKLY OWNER UPDATE" in src


# ============================================================================= schedule
def test_schedule_task_crud_milestone_and_status_sync(client):
    jid = _job(client, job_number="SC-1")
    t = _task(client, jid, title="Site work", csi_division="31 23 00", assigned_trade="Coastal Dirt Works", start="2099-01-05", end="2099-01-09")
    assert t["csi_division"] == "31" and t["csi_title"] and t["duration_days"] == 5 and t["status"] == "not_started"
    assert t["percent_complete"] == 0 and t["is_milestone"] is False and t["assigned_trade"] == "Coastal Dirt Works"
    ms = _task(client, jid, title="Foundation inspection", start="2099-01-12", is_milestone=True)
    assert ms["is_milestone"] is True and ms["end_date"] == "2099-01-12" and ms["duration_days"] == 1
    for bad in ({"title": "", "start_date": "2099-01-01"}, {"title": "x"}, {"title": "x", "start_date": "2099-01-05", "end_date": "2099-01-01"},
                {"title": "x", "start_date": "2099-01-05", "status": "done"}, {"title": "x", "start_date": "2099-01-05", "percent_complete": 101},
                {"title": "x", "start_date": "2099-01-05", "csi_division": "A"}):
        assert client.post(f"/v1/jobs/{jid}/schedule", json=bad).status_code == 422, bad
    p = client.patch(f"/v1/schedule/{t['id']}", json={"percent_complete": 40})
    assert p.status_code == 200 and p.json()["status"] == "in_progress" and p.json()["percent_complete"] == 40
    done = client.patch(f"/v1/schedule/{t['id']}", json={"status": "completed"}).json()
    assert done["percent_complete"] == 100 and done["status"] == "completed"
    back = client.patch(f"/v1/schedule/{t['id']}", json={"percent_complete": 80}).json()
    assert back["status"] == "in_progress"
    assert client.patch(f"/v1/schedule/{t['id']}", json={"percent_complete": 100}).json()["status"] == "completed"
    assert client.patch(f"/v1/schedule/{t['id']}", json={"status": "delayed", "percent_complete": 60}).json()["status"] == "delayed"
    assert client.patch(f"/v1/schedule/{t['id']}", json={"end_date": "2099-01-01"}).status_code == 422
    assert client.patch(f"/v1/schedule/{t['id']}", json={"title": "Site work & grading", "notes": "Watch drainage"}).json()["notes"] == "Watch drainage"
    sch = client.get(f"/v1/jobs/{jid}/schedule").json()
    assert [x["id"] for x in sch["tasks"]] == [t["id"], ms["id"]] and sch["summary"]["milestones"] == 1
    assert client.delete(f"/v1/schedule/{ms['id']}").json()["deleted"] is True
    assert client.delete(f"/v1/schedule/{ms['id']}").status_code == 404
    assert client.patch("/v1/schedule/999999", json={"notes": "x"}).status_code == 404
    assert client.get("/v1/jobs/999999/schedule").status_code == 404


def test_schedule_predecessor_overdue_slip_alerts_and_overall_pct(client):
    jid = _job(client, job_number="SC-2")
    other = _job(client, job_number="SC-2B")
    frame = _task(client, jid, title="Framing", csi_division="06", start="2099-02-01", end="2099-02-10", status="delayed", percent_complete=30)
    roof = _task(client, jid, title="Roofing", csi_division="07", start="2099-02-05", end="2099-02-14", predecessor_id=frame["id"])
    late = _task(client, jid, title="Underground plumbing", csi_division="22", start="2020-01-01", end="2020-01-03", percent_complete=50)
    ok_past = _task(client, jid, title="Clearing", start="2020-01-01", end="2020-01-02", status="completed")
    ms = _task(client, jid, title="Dry-in", start="2099-02-15", is_milestone=True, predecessor_id=roof["id"])
    assert roof["predecessor_id"] == frame["id"] and roof["predecessor_title"] == "Framing" and roof["is_blocked"] is True
    sch = client.get(f"/v1/jobs/{jid}/schedule").json()
    s = sch["summary"]
    assert s["total"] == 5 and s["completed"] == 1 and s["delayed"] == 1 and s["in_progress"] == 1 and s["milestones"] == 1
    # duration-weighted (milestones excluded): framing 10d@30, roofing 10d@0, plumbing 3d@50, clearing 2d@100 -> 650/25 = 26.0
    assert s["overall_pct"] == 26.0
    kinds = {(a["task_id"], a["type"]) for a in sch["slip_alerts"]}
    assert (roof["id"], "predecessor") in kinds and (late["id"], "overdue") in kinds
    assert (ok_past["id"], "overdue") not in kinds and (ms["id"], "predecessor") not in kinds   # dry-in starts after roofing ends
    assert all(a["message"] for a in sch["slip_alerts"]) and s["alert_count"] == len(sch["slip_alerts"])
    od = next(a for a in sch["slip_alerts"] if a["type"] == "overdue")
    assert od["days_late"] > 0
    by = {t["id"]: t for t in sch["tasks"]}
    assert by[late["id"]]["is_overdue"] and by[roof["id"]]["is_blocked"] and not by[frame["id"]]["is_blocked"]
    # as_of moves "today"
    assert not any(a["type"] == "overdue" for a in client.get(f"/v1/jobs/{jid}/schedule", params={"as_of": "2019-12-31"}).json()["slip_alerts"])
    # finishing the predecessor clears the block
    client.patch(f"/v1/schedule/{frame['id']}", json={"status": "completed"})
    sch2 = client.get(f"/v1/jobs/{jid}/schedule").json()
    assert (roof["id"], "predecessor") not in {(a["task_id"], a["type"]) for a in sch2["slip_alerts"]}
    # predecessor validation: other job, self, cycle
    foreign = _task(client, other, title="Other job task")
    assert client.patch(f"/v1/schedule/{roof['id']}", json={"predecessor_id": foreign["id"]}).status_code == 422
    assert client.patch(f"/v1/schedule/{roof['id']}", json={"predecessor_id": roof["id"]}).status_code == 422
    assert client.patch(f"/v1/schedule/{frame['id']}", json={"predecessor_id": ms["id"]}).status_code == 422     # frame<-roof<-ms
    assert client.patch(f"/v1/schedule/{roof['id']}", json={"predecessor_id": None}).json()["predecessor_id"] is None
    # deleting a predecessor un-links its successors (ON DELETE SET NULL)
    client.patch(f"/v1/schedule/{roof['id']}", json={"predecessor_id": frame["id"]})
    client.delete(f"/v1/schedule/{frame['id']}")
    assert next(t for t in client.get(f"/v1/jobs/{jid}/schedule").json()["tasks"] if t["id"] == roof["id"])["predecessor_id"] is None


def test_empty_schedule_summary(client):
    jid = _job(client, job_number="SC-3")
    s = client.get(f"/v1/jobs/{jid}/schedule").json()
    assert s["tasks"] == [] and s["slip_alerts"] == [] and s["summary"]["total"] == 0 and s["summary"]["overall_pct"] == 0.0


# ============================================================================= RBAC
def test_rbac_field_logs_reads_schedule_sub_blocked(login, clients):
    o = login("owner")
    jid = o.get("/v1/jobs").json()[0]["id"]
    task = o.post(f"/v1/jobs/{jid}/schedule", json={"title": "Drywall hang", "start_date": "2099-03-01", "end_date": "2099-03-05"}).json()
    f = login("field")
    lg = f.post(f"/v1/jobs/{jid}/daily-logs", json={"log_date": "2026-12-01", "crew_count": 3, "work_completed": "Hung board level 1"})
    assert lg.status_code == 201, lg.text
    lid = lg.json()["id"]
    assert f.patch(f"/v1/daily-logs/{lid}", json={"crew_count": 4}).status_code == 200
    assert f.get(f"/v1/jobs/{jid}/daily-logs").status_code == 200
    assert f.delete(f"/v1/daily-logs/{lid}").status_code == 403
    assert f.get(f"/v1/jobs/{jid}/schedule").status_code == 200
    assert f.post(f"/v1/jobs/{jid}/schedule", json={"title": "x", "start_date": "2099-03-01"}).status_code == 403
    assert f.patch(f"/v1/schedule/{task['id']}", json={"percent_complete": 50}).status_code == 403
    assert f.delete(f"/v1/schedule/{task['id']}").status_code == 403
    bk = login("bookkeeper")
    assert bk.get(f"/v1/jobs/{jid}/daily-logs").status_code == 200 and bk.get(f"/v1/jobs/{jid}/schedule").status_code == 200
    assert bk.post(f"/v1/jobs/{jid}/daily-logs", json={"log_date": "2026-12-02", "work_completed": "x"}).status_code == 403
    assert bk.patch(f"/v1/schedule/{task['id']}", json={"percent_complete": 50}).status_code == 403
    su = login("superintendent")
    assert su.patch(f"/v1/schedule/{task['id']}", json={"percent_complete": 50}).status_code == 200
    t2 = su.post(f"/v1/jobs/{jid}/schedule", json={"title": "Paint", "start_date": "2099-03-06"})
    assert t2.status_code == 201 and su.delete(f"/v1/schedule/{t2.json()['id']}").status_code == 200
    assert su.delete(f"/v1/daily-logs/{lid}").status_code == 200
    pm = login("pm")
    assert pm.post(f"/v1/jobs/{jid}/daily-logs", json={"log_date": "2026-12-03", "work_completed": "PM walk"}).status_code == 201
    # subcontractor: no daily logs at all; read-only schedule only on assigned jobs (through the portal)
    other = [j["id"] for j in o.get("/v1/jobs").json() if j["id"] != jid][0]
    sub, _uid = make_sub(o, clients, "drywall.sub@example.com", [jid])
    assert sub.get(f"/v1/jobs/{jid}/daily-logs").status_code == 403
    assert sub.post(f"/v1/jobs/{jid}/daily-logs", json={"work_completed": "x"}).status_code == 403
    assert sub.get(f"/v1/jobs/{jid}/daily-logs/weekly-report.pdf").status_code == 403
    assert sub.get(f"/v1/jobs/{jid}/schedule").status_code == 403
    assert sub.patch(f"/v1/schedule/{task['id']}", json={"percent_complete": 90}).status_code == 403
    ps = sub.get(f"/v1/subportal/jobs/{jid}/schedule")
    assert ps.status_code == 200 and [t["title"] for t in ps.json()["tasks"]] == ["Drywall hang"] and "notes" not in ps.json()["tasks"][0]
    assert sub.get(f"/v1/subportal/jobs/{other}/schedule").status_code == 403
    assert f.get(f"/v1/subportal/jobs/{jid}/schedule").status_code == 403


def test_role_permissions_table():
    from backend import auth
    P = auth.ROLE_PERMISSIONS
    for r in ("owner", "pm", "superintendent", "field"):
        assert {"dailylogs.view", "dailylogs.write"} <= P[r], r
    for r in ("owner", "pm", "superintendent"):
        assert {"dailylogs.delete", "schedule.manage", "schedule.view"} <= P[r], r
    assert "dailylogs.delete" not in P["field"] and "schedule.manage" not in P["field"] and "schedule.view" in P["field"]
    assert {"dailylogs.view", "schedule.view"} <= P["bookkeeper"] and not {"dailylogs.write", "schedule.manage"} & P["bookkeeper"]
    assert not {p for p in P["subcontractor"] if p.startswith(("dailylogs.", "schedule."))}


# ============================================================================= frontend
def test_frontend_schedule_logs_tab_wiring():
    html = (FRONTEND / "index.html").read_text()
    assert 'data-tab="fieldops" data-perm="dailylogs.view|schedule.view"' in html and 'id="tab-fieldops"' in html
    assert "Schedule &amp; Logs" in html and 'data-fo-sub="logs"' in html and 'data-fo-sub="schedule"' in html
    for needle in ('id="foLogForm"', 'id="foLogList"', 'id="foWeeklyPdf"', 'id="foKpis"', 'id="foAlerts"', 'id="foTaskTable"',
                   'id="foTaskForm"', 'name="predecessor_id"', 'name="weather_delay"', 'name="is_milestone"'):
        assert needle in html, needle
    assert html.index("/aging_aia.js") < html.index("/field_ops.js")
    js = (FRONTEND / "field_ops.js").read_text()
    assert _top_level_lexical_names(js) == set()
    assert js.lstrip().startswith("/*") and "(function () {" in js and js.rstrip().endswith("})();")
    for ep in ("/daily-logs", "/daily-logs/weekly-report.pdf", "/schedule", "/v1/schedule/", "/v1/daily-logs/"):
        assert ep in js, ep
    sw = (FRONTEND / "sw.js").read_text()
    assert 'const VERSION = "co-shell-v8.71.0"' in sw and '"/field_ops.js"' in sw
    css = (FRONTEND / "styles.css").read_text()
    block = css[css.index("/* Phase 20 (v8.5.0)"):]
    assert ".fo-" in block and not re.search(r"#[0-9a-fA-F]{3,8}\b", block)


def test_version_850(client):
    from backend import __version__
    assert __version__ == "8.71.0" and client.get("/health").json()["version"] == "8.71.0"
    assert 'version = "8.71.0"' in (ROOT / "pyproject.toml").read_text()


def test_index_html_has_no_duplicate_ids():
    """Regression: two <form id="estForm"> (Setup import + Phase 17 estimate header) made estimating.js's wire() throw
    on load (form.ms_tax_enabled undefined), leaving later Estimate buttons unwired. Every id must be unique."""
    import collections
    html = (FRONTEND / "index.html").read_text()
    dupes = [k for k, v in collections.Counter(re.findall(r'\sid="([^"]+)"', html)).items() if v > 1]
    assert dupes == []
    assert 'id="estHdrForm"' in html and '"#estHdrForm"' in (FRONTEND / "estimating.js").read_text()
    assert '"#estForm"' not in (FRONTEND / "estimating.js").read_text()
