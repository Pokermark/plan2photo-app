"""Phase 5: plain-English auto-CSI (English / Spanish / Spanglish), CSI override on approval, field time clock
with optional GPS, offline-friendly punch timestamps, Ask AI time-clock tool, frontend wiring."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.services import ai_assistant as ai
from backend.services import csi

PW = {"owner": ("owner@demo.local", "Demo-Owner-2026"), "pm": ("pm@demo.local", "Demo-PM-2026"),
      "bookkeeper": ("bookkeeper@demo.local", "Demo-Books-2026"),
      "superintendent": ("super@demo.local", "Demo-Super-2026"), "field": ("field@demo.local", "Demo-Field-2026")}
FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
RATE_KEYS = ("hourly_rate_snapshot", "overtime_multiplier_snapshot", "labor_cost")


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


def job_id(c):
    return c.get("/v1/jobs").json()[0]["id"]


def emp_id(seeded, name):
    return seeded["employee_ids"][name]


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat()


def ago(**kw):
    return datetime.now(timezone.utc) - timedelta(**kw)


def audit(c, action):
    return [a for a in c.get("/v1/audit-log?limit=500").json() if a["action"] == action]


# ============================================================================= classifier (English)
ENGLISH = [
    ("framing interior walls", "06"), ("setting trusses and sheathing", "06"), ("install baseboard and trim", "06"),
    ("hanging sheetrock", "09"), ("mud and tape", "09"), ("install LVP", "09"), ("ceiling tile", "09"), ("painting", "09"),
    ("pouring porch slab", "03"), ("rebar and formwork for footings", "03"), ("laying brick", "04"), ("cmu block wall", "04"),
    ("stucco", "04"), ("welding red iron", "05"), ("structural steel", "05"), ("installing shingles and flashing", "07"),
    ("spray foam insulation", "07"), ("install housewrap", "07"), ("hang doors and install hardware", "08"),
    ("storefront glass", "08"), ("plumbing rough-in", "22"), ("install water heater", "22"), ("running ductwork", "23"),
    ("mini split install", "23"), ("pulling wire for outlets", "26"), ("set electrical panel", "26"),
    ("demo old kitchen", "02"), ("tear out old deck", "02"), ("abatement", "02"), ("site cleanup", "01"),
    ("layout and supervision", "01"), ("temp power", "01"), ("permits", "01"), ("grading the pad", "31"),
    ("trenching", "31"), ("driving pilings", "31"), ("asphalt paving", "32"), ("install fence", "32"),
    ("sod and landscaping", "32"), ("water main tie in", "33"), ("storm drain", "33"), ("septic tank", "33"),
    ("install fire sprinkler heads", "21"), ("pulling cat6 data drops", "27"), ("install security cameras", "28"),
    ("setting kitchen cabinets", "12"), ("countertops", "12"), ("set appliances", "11"), ("install toilet partitions", "10"),
    ("signage install", "10"), ("install elevator", "14"), ("building automation", "25"), ("metal building erection", "13"),
]


@pytest.mark.parametrize("text,code", ENGLISH)
def test_rules_english(text, code):
    r = csi.classify_text(text, use_ai=False)
    assert r["csi_division"] == code and r["source"] == "rules" and r["confidence"] in ("high", "medium"), r
    assert r["division_name"] == csi.CSI_TITLES[code] and r["reason"]


def test_rules_cover_all_24_divisions():
    assert set(csi.CSI_RULES) == set(csi.CSI_TITLES) and len(csi.CSI_TITLES) == 24
    for code, rows in csi.CSI_RULES.items():
        assert len(rows) >= 8, code


def test_unknown_text_is_low_confidence_div_01():
    r = csi.classify_text("asdf qwer lunch", use_ai=False)
    assert r["confidence"] == "low" and r["csi_division"] == "01" and r["source"] == "rules"


def test_longer_phrase_wins_over_its_parts():
    assert csi.classify_text("metal studs", use_ai=False)["csi_division"] == "05"       # not 06 'studs'
    assert csi.classify_text("door frames", use_ai=False)["csi_division"] == "08"       # not 06 'frames'
    assert csi.classify_text("paint trim", use_ai=False)["csi_division"] == "09"
    assert csi.classify_text("temporary fencing", use_ai=False)["csi_division"] == "01"  # not 32 'fence'


# ============================================================================= classifier (Spanish / Spanglish)
SPANISH = [
    ("enmarcando paredes", "06"), ("freimin del segundo piso", "06"), ("poniendo madera y moldura", "06"),
    ("poniendo tablaroca", "09"), ("pegando chirrok y pasta", "09"), ("lijando y pintando", "09"), ("pintura", "09"),
    ("instalando loseta", "09"), ("colocando azulejo", "09"), ("instalando alfombra", "09"),
    ("colando la losa", "03"), ("armando varilla y cimbra", "03"), ("zapatas y cimentación", "03"), ("concreto", "03"),
    ("pegando bloque", "04"), ("ladrillo", "04"), ("albañilería", "04"), ("estuco", "04"),
    ("soldando vigas metálicas", "05"), ("herrería", "05"), ("barandal de acero", "05"),
    ("colocando tejas", "07"), ("impermeabilización", "07"), ("aislamiento", "07"), ("calafateo", "07"),
    ("instalando puertas", "08"), ("ventanas", "08"), ("cerradura de la puerta", "08"), ("marco de puerta", "08"),
    ("plomería", "22"), ("plomero", "22"), ("cambiando calentador de agua", "22"), ("instalando inodoro y lavabo", "22"),
    ("aire acondicionado", "23"), ("instalando ductos", "23"), ("minisplit", "23"), ("condensador", "23"),
    ("cableado eléctrico", "26"), ("jalando cable", "26"), ("instalando apagadores y contactos", "26"), ("tablero", "26"),
    ("poniendo luces", "26"), ("demolición", "02"), ("tumbando pared", "02"), ("quitando escombro", "02"),
    ("excavación", "31"), ("zanjas", "31"), ("relleno y nivelación", "31"), ("pilotes", "31"),
    ("asfalto", "32"), ("jardinería", "32"), ("poniendo barda", "32"), ("pasto", "32"),
    ("alcantarillado", "33"), ("fosa séptica", "33"), ("agua potable", "33"), ("drenaje pluvial", "33"),
    ("limpieza", "01"), ("permisos", "01"), ("trazado", "01"), ("rociadores", "21"), ("extintor", "21"),
    ("cámaras", "28"), ("alarma", "28"), ("internet y datos", "27"), ("muebles", "12"), ("encimera de granito", "12"),
    ("estufa y refrigerador", "11"), ("accesorios de baño", "10"), ("letreros", "10"),
    ("techo de madera", "06"),
    # Spanglish
    ("hanging el sheetrock", "09"), ("mud y tape", "09"), ("pouring la losa", "03"), ("framing de las paredes", "06"),
    ("instalando el roofing", "07"), ("pulling cable para outlets", "26"), ("cleanup y limpieza", "01"),
]


def _strip_accents(s):
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


@pytest.mark.parametrize("text,code", SPANISH)
def test_rules_spanish_and_spanglish_accented_and_not(text, code):
    for variant in (text, _strip_accents(text), text.upper()):
        r = csi.classify_text(variant, use_ai=False)
        assert r["csi_division"] == code and r["confidence"] != "low" and r["source"] == "rules", (variant, r)


def test_accents_are_normalised():
    pairs = [("plomería", "plomeria"), ("demolición", "demolicion"), ("albañilería", "albanileria"), ("excavación", "excavacion")]
    for a, b in pairs:
        assert csi.rules_classify(a) == csi.rules_classify(b)
    assert csi._normalize_text("Baño — ¡Plomería!") == "bano plomeria"


# ============================================================================= optional AI fallback
class FakeAI:
    def __init__(self, monkeypatch, reply="23", fail=False):
        self.calls, self.reply, self.fail = [], reply, fail
        monkeypatch.setattr(csi, "_ai_post", self)

    def __call__(self, url, headers, payload, timeout=8):
        self.calls.append({"url": url, "headers": headers, "payload": payload, "timeout": timeout})
        if self.fail:
            raise TimeoutError("boom")
        if "anthropic" in url:
            return {"content": [{"type": "text", "text": self.reply}]}
        return {"choices": [{"message": {"content": self.reply}}]}


AMBIGUOUS = "caulk windows"          # 07 vs 08 tie -> low confidence by the rules


def test_ambiguous_text_is_low_without_ai():
    assert csi.classify_text(AMBIGUOUS, use_ai=True)["confidence"] == "low"


@pytest.mark.parametrize("var,host", [("XAI_API_KEY", "api.x.ai")])   # v8.26.1: Grok only
def test_ai_fallback_used_when_low_and_key_set(monkeypatch, var, host):
    monkeypatch.setenv(var, "k-test")
    fake = FakeAI(monkeypatch, reply="Division 08 - Openings")
    r = csi.classify_text(AMBIGUOUS)
    assert r["csi_division"] == "08" and r["source"] == "ai" and r["confidence"] == "medium"
    assert len(fake.calls) == 1 and host in fake.calls[0]["url"] and fake.calls[0]["timeout"] == 8
    body = json.dumps(fake.calls[0]["payload"])
    assert "English, Spanish, or Spanglish" in body and "CSI MasterFormat" in body


def test_ai_not_called_when_rules_are_confident_or_disabled(monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", "k")
    fake = FakeAI(monkeypatch)
    assert csi.classify_text("framing interior walls")["source"] == "rules"
    assert csi.classify_text(AMBIGUOUS, use_ai=False)["source"] == "rules"
    assert not fake.calls


@pytest.mark.parametrize("fake_kw", [{"fail": True}, {"reply": "no idea"}, {"reply": "99"}])
def test_ai_errors_and_garbage_fall_back_to_rules(monkeypatch, fake_kw):
    monkeypatch.setenv("XAI_API_KEY", "k")
    FakeAI(monkeypatch, **fake_kw)
    r = csi.classify_text(AMBIGUOUS)
    assert r["source"] == "rules" and r["confidence"] == "low"


def test_ai_provider_order_and_budget(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "o")
    monkeypatch.setenv("XAI_API_KEY", "x")
    fake = FakeAI(monkeypatch, reply="08")
    csi.classify_text(AMBIGUOUS)
    assert "api.x.ai" in fake.calls[0]["url"]                      # Grok first
    monkeypatch.setenv("CONTRACTOR_OPS_CSI_AI_MAX_PER_HOUR", "1")
    csi._AI_CALLS.clear()
    csi.classify_text(AMBIGUOUS, budget_key="t")
    r = csi.classify_text(AMBIGUOUS, budget_key="t")
    assert r["source"] == "rules"                                  # hourly AI budget used up -> rules only


# ============================================================================= POST /v1/csi/classify
def test_classify_endpoint_every_role_and_anon(login, seeded):
    for role in PW:
        c = login(role)
        r = c.post("/v1/csi/classify", json={"text": "framing interior walls"})
        assert r.status_code == 200, role
        j = r.json()
        assert j["csi_division"] == "06" and j["confidence"] == "high" and j["source"] == "rules"
        assert {"csi_division", "division_name", "confidence", "source", "reason"} <= set(j)
    from backend.api.main import app
    with TestClient(app) as anon:
        assert anon.post("/v1/csi/classify", json={"text": "x"}).status_code == 401


def test_classify_endpoint_spanish_validation_and_ai(login, monkeypatch):
    c = login("field")
    assert c.post("/v1/csi/classify", json={"text": "colando la losa"}).json()["csi_division"] == "03"
    assert c.post("/v1/csi/classify", json={"text": ""}).status_code == 422
    assert c.post("/v1/csi/classify", json={"text": "x" * 1001}).status_code == 422
    assert c.post("/v1/csi/classify", json={"text": "x", "bogus": 1}).status_code == 422
    monkeypatch.setenv("XAI_API_KEY", "k")
    FakeAI(monkeypatch, reply="08")
    assert c.post("/v1/csi/classify", json={"text": AMBIGUOUS}).json()["source"] == "ai"
    assert c.post("/v1/csi/classify", json={"text": AMBIGUOUS, "use_ai": False}).json()["source"] == "rules"


# ============================================================================= receipts / timesheets without a division
def test_receipt_csi_optional_auto_classified(login):
    c = login("field")
    j = job_id(c)
    form = {"job_id": j, "vendor": "Lumber Yard", "amount": "42.50", "receipt_date": "2026-12-11",
            "description": "framing lumber and studs"}
    r = c.post("/v1/receipts", data=form)
    assert r.status_code == 201, r.text
    assert r.json()["csi_code"] == "06" and r.json()["csi_auto_confidence"] in ("high", "medium")
    # Spanish description
    r = c.post("/v1/receipts", data={**form, "description": "pintura y primer"})
    assert r.json()["csi_code"] == "09"
    # vendor hint when the description says nothing
    r = c.post("/v1/receipts", data={**form, "vendor": "Gulf Coast Electric Supply", "description": ""})
    assert r.json()["csi_code"] == "26"
    # explicit code (or the csi_division alias) is respected and not marked auto
    r = c.post("/v1/receipts", data={**form, "csi_code": "03"})
    assert r.json()["csi_code"] == "03" and r.json()["csi_auto_confidence"] is None
    r = c.post("/v1/receipts", data={**form, "csi_division": "04"})
    assert r.json()["csi_code"] == "04"
    assert c.post("/v1/receipts", data={**form, "csi_code": "99"}).status_code == 422


def test_timesheet_csi_optional_auto_classified(login, seeded):
    c = login("field")
    j, me = job_id(c), emp_id(seeded, "Luis Ortega")
    body = {"job_id": j, "employee_id": me, "work_date": "2026-12-11", "regular_hours": "8", "notes": "enmarcando paredes"}
    r = c.post("/v1/timesheets", json=body)
    assert r.status_code == 201, r.text
    assert r.json()["csi_code"] == "06" and r.json()["csi_auto_confidence"] and not any(k in r.json() for k in RATE_KEYS)
    assert c.post("/v1/timesheets", json={**body, "notes": "", }).status_code == 422             # nothing to classify
    assert c.post("/v1/timesheets", json={**body, "csi_division": "09"}).json()["csi_code"] == "09"
    assert c.post("/v1/timesheets", json={**body, "csi_code": "03"}).json()["csi_code"] == "03"


# ============================================================================= CSI override on approval
def _pending_receipt(c, **kw):
    r = c.post("/v1/receipts", data={"job_id": job_id(c), "vendor": "Mystery Store", "amount": "10.00",
                                     "receipt_date": "2026-12-11", "csi_code": "01", **kw})
    return r.json()["id"]


@pytest.mark.parametrize("role", ["owner", "pm", "bookkeeper"])
def test_office_can_override_receipt_csi_on_approve(login, role):
    rid = _pending_receipt(login("field"))
    c = login(role)
    r = c.post(f"/v1/receipts/{rid}/status", json={"status": "approved", "csi_code": "09"})
    assert r.status_code == 200 and r.json()["csi_code"] == "09" and r.json()["status"] == "approved"
    o = login("owner")                                    # (bookkeepers cannot read the audit log)
    ov = audit(o, "receipt.csi_override")
    assert ov and ov[0]["detail"] == {"from": "01", "to": "09"} and ov[0]["entity_id"] == rid
    ap = [a for a in audit(o, "receipt.approved") if a["entity_id"] == rid][0]
    assert ap["detail"]["csi_override"] == {"from": "01", "to": "09"}


def test_override_alias_same_code_and_bad_code(login):
    rid = _pending_receipt(login("field"))
    c = login("owner")
    assert c.post(f"/v1/receipts/{rid}/status", json={"status": "flagged", "csi_code": "77"}).status_code == 422
    assert c.get(f"/v1/receipts/{rid}").json()["status"] == "pending"                    # rejected change did nothing
    assert c.post(f"/v1/receipts/{rid}/status", json={"status": "approved", "csi_division": "01"}).status_code == 200
    assert not audit(c, "receipt.csi_override")                                           # same code = no change logged
    assert c.patch(f"/v1/receipts/{rid}/status", json={"status": "pending", "csi_division": "12"}).json()["csi_code"] == "12"


def test_timesheet_override_and_rbac(login, seeded):
    f = login("field")
    t = f.post("/v1/timesheets", json={"job_id": job_id(f), "employee_id": emp_id(seeded, "Luis Ortega"),
                                       "work_date": "2026-12-11", "regular_hours": "4", "notes": "hanging sheetrock"}).json()
    assert t["csi_code"] == "09" and t["csi_auto_confidence"]
    for role in ("field", "superintendent", "bookkeeper"):            # no timesheet approval rights today
        assert login(role).post(f"/v1/timesheets/{t['id']}/status", json={"status": "approved", "csi_code": "06"}).status_code == 403
    o = login("pm")
    r = o.post(f"/v1/timesheets/{t['id']}/status", json={"status": "approved", "csi_code": "06"})
    assert r.status_code == 200 and r.json()["csi_code"] == "06"
    row = [x for x in o.get("/v1/timesheets?limit=500").json() if x["id"] == t["id"]][0]
    assert row["csi_auto_confidence"] is None                                   # a person chose it now
    assert audit(o, "timesheet.csi_override")[0]["detail"] == {"from": "09", "to": "06"}
    for role in ("field", "superintendent"):                                    # nobody below the office can override receipts either
        assert login(role).post(f"/v1/receipts/1/status", json={"status": "approved", "csi_code": "06"}).status_code == 403


# ============================================================================= time clock
def clock_in(c, seeded, **kw):
    body = {"job_id": job_id(c), "work_description": "framing interior walls", **kw}
    return c.post("/v1/timeclock/clock-in", json=body)


def test_timepunch_table_and_one_active_index(seeded):
    from sqlalchemy import inspect
    from backend.database import get_engine
    insp = inspect(get_engine())
    cols = {c["name"] for c in insp.get_columns("time_punches")}
    assert {"id", "company_id", "job_id", "crew_member_id", "user_id", "work_description", "csi_division", "csi_confidence",
            "clock_in_at", "clock_out_at", "break_minutes", "clock_in_lat", "clock_in_lng", "clock_in_accuracy_m",
            "clock_out_lat", "clock_out_lng", "clock_out_accuracy_m", "status", "timesheet_id", "created_at"} <= cols
    assert any(i["name"] == "uq_time_punches_one_active" and i["unique"] for i in insp.get_indexes("time_punches"))


def test_field_clock_in_active_and_duplicate_409(login, seeded):
    c = login("field")
    r = clock_in(c, seeded, lat=30.396, lng=-88.885, accuracy_m=12.4)
    assert r.status_code == 201, r.text
    p = r.json()["punch"]
    assert p["status"] == "active" and p["csi_division"] == "06" and p["csi_confidence"] in ("high", "medium")
    assert p["crew_member_name"] == "Luis Ortega" and p["clock_in_lat"] == 30.396 and p["clock_in_accuracy_m"] == 12.4
    assert p["gps_in"]["map_url"] == "https://maps.google.com/?q=30.396000,-88.885000"
    assert not any(k in json.dumps(p).lower() for k in ("rate", "labor_cost", "pay"))
    a = c.get("/v1/timeclock/active").json()
    assert a["active_punch"]["id"] == p["id"] and len(a["recent_punches"]) == 1 and a["crew_member"]["name"] == "Luis Ortega"
    assert "company_active_count" not in a
    d = clock_in(c, seeded)
    assert d.status_code == 409 and "already clocked in" in d.json()["detail"]


def test_clock_in_validation(login, seeded):
    c = login("field")
    j = job_id(c)
    assert c.post("/v1/timeclock/clock-in", json={"job_id": j}).status_code == 422                      # nothing described
    assert c.post("/v1/timeclock/clock-in", json={"job_id": 99999, "work_description": "x"}).status_code == 404
    assert clock_in(c, seeded, lat=95, lng=0).status_code == 422
    assert clock_in(c, seeded, lng=10).status_code == 422                                                # lat/lng together
    assert clock_in(c, seeded, accuracy_m=-1, lat=1, lng=1).status_code == 422
    assert clock_in(c, seeded, csi_division="99").status_code == 422
    assert clock_in(c, seeded, clock_in_at=iso(datetime.now(timezone.utc) + timedelta(hours=2))).status_code == 422
    assert clock_in(c, seeded, clock_in_at=iso(ago(days=30))).status_code == 422
    assert c.post("/v1/timeclock/clock-in", json={"job_id": j, "work_description": "x", "evil": 1}).status_code == 422
    assert clock_in(c, seeded, csi_division="9", work_description="").status_code == 201                # manual code only is fine


def test_field_locked_to_self_but_office_can_clock_anyone(login, seeded):
    f = login("field")
    other = emp_id(seeded, "Mike Broussard")
    assert clock_in(f, seeded, crew_member_id=other).status_code == 403
    assert clock_in(f, seeded, crew_member_id=emp_id(seeded, "Luis Ortega")).status_code == 201         # themselves is fine
    o = login("owner")
    r = clock_in(o, seeded, crew_member_id=emp_id(seeded, "Ray Thibodeaux"))
    assert r.status_code == 201 and r.json()["punch"]["crew_member_name"] == "Ray Thibodeaux"
    assert o.get(f"/v1/timeclock/active?crew_member_id={emp_id(seeded, 'Ray Thibodeaux')}").json()["active_punch"]["id"] == r.json()["punch"]["id"]
    assert f.get(f"/v1/timeclock/active?crew_member_id={other}").status_code == 403
    assert clock_in(o, seeded, crew_member_id=999999).status_code == 404


def test_bookkeeper_views_but_cannot_clock(login, seeded):
    assert clock_in(login("field"), seeded).status_code == 201
    b = login("bookkeeper")
    assert clock_in(b, seeded).status_code == 403
    assert b.post("/v1/timeclock/clock-out", json={}).status_code == 403
    a = b.get("/v1/timeclock/active").json()
    assert a["active_punch"] is None and a["company_active_count"] == 1
    assert len(b.get("/v1/timeclock/punches").json()) == 1


def test_clock_out_creates_pending_timesheet_with_rate_snapshot(login, seeded):
    f = login("field")
    cin = ago(hours=8, minutes=30)
    assert clock_in(f, seeded, clock_in_at=iso(cin), lat=30.4, lng=-88.9, accuracy_m=10).status_code == 201
    r = f.post("/v1/timeclock/clock-out", json={"break_minutes": 30, "lat": 30.41, "lng": -88.91, "accuracy_m": 8})
    assert r.status_code == 200, r.text
    j = r.json()
    ts, p = j["timesheet"], j["punch"]
    assert p["status"] == "completed" and p["timesheet_id"] == ts["id"] and p["break_minutes"] == 30
    assert p["clock_out_lat"] == 30.41 and p["clock_out_accuracy_m"] == 8 and p["gps_out"]["map_url"].endswith("30.410000,-88.910000")
    assert ts["status"] == "pending" and ts["regular_hours"] == 8.0 and ts["overtime_hours"] == 0
    assert ts["csi_code"] == "06" and ts["employee_name"] == "Luis Ortega" and "Time clock" in ts["notes"] and "GPS captured" in ts["notes"]
    assert not any(k in ts for k in RATE_KEYS), "field must never see pay"
    assert ts["punch"]["gps_in"]["lat"] == 30.4
    assert f.get("/v1/timeclock/active").json()["active_punch"] is None
    # the office sees the burdened rate snapshot taken at clock-out
    o = login("owner")
    row = [x for x in o.get("/v1/timesheets?status=pending").json() if x["id"] == ts["id"]][0]
    assert row["hourly_rate_snapshot"] and row["labor_cost"] == pytest.approx(row["hourly_rate_snapshot"] * 8, abs=0.01)
    assert row["punch"]["gps_in"]["map_url"].startswith("https://maps.google.com/?q=30.400000")
    pend = o.get("/v1/approvals/pending").json()["timesheets"]
    assert any(x["id"] == ts["id"] and x["punch"]["gps_out"] for x in pend)
    ev = audit(o, "timeclock.clock_out")
    assert ev and float(ev[0]["detail"]["hours"]) == 8.0 and ev[0]["detail"]["timesheet_id"] == ts["id"]
    assert audit(o, "timeclock.clock_in")


def test_hours_formula_minimum_and_cap(login, seeded):
    f = login("field")
    clock_in(f, seeded, clock_in_at=iso(ago(minutes=10)))
    t = f.post("/v1/timeclock/clock-out", json={"break_minutes": 60}).json()["timesheet"]       # break longer than shift
    assert t["regular_hours"] == 0.01
    clock_in(f, seeded, clock_in_at=iso(ago(hours=2, minutes=20)))
    assert f.post("/v1/timeclock/clock-out", json={}).json()["timesheet"]["regular_hours"] == 2.33
    clock_in(f, seeded, clock_in_at=iso(ago(days=3)))
    t = f.post("/v1/timeclock/clock-out", json={}).json()["timesheet"]
    assert t["regular_hours"] == 24 and "capped at 24 h" in t["notes"]


def test_clock_out_errors(login, seeded):
    f = login("field")
    assert f.post("/v1/timeclock/clock-out", json={}).status_code == 409                     # not clocked in
    p = clock_in(f, seeded, clock_in_at=iso(ago(hours=1))).json()["punch"]
    assert f.post("/v1/timeclock/clock-out", json={"clock_out_at": iso(ago(hours=2))}).status_code == 422
    assert f.post("/v1/timeclock/clock-out", json={"clock_out_at": iso(datetime.now(timezone.utc) + timedelta(hours=1))}).status_code == 422
    assert f.post("/v1/timeclock/clock-out", json={"break_minutes": -5}).status_code == 422
    assert f.post("/v1/timeclock/clock-out", json={"punch_id": 99999}).status_code == 404
    ok = f.post("/v1/timeclock/clock-out", json={"punch_id": p["id"]})
    assert ok.status_code == 200
    assert f.post("/v1/timeclock/clock-out", json={"punch_id": p["id"]}).status_code == 409   # already completed


def test_punch_ids_of_other_crew_are_hidden_from_field(login, seeded):
    o = login("owner")
    pid = clock_in(o, seeded, crew_member_id=emp_id(seeded, "Mike Broussard")).json()["punch"]["id"]
    f = login("field")
    assert f.post("/v1/timeclock/clock-out", json={"punch_id": pid}).status_code == 404
    assert o.post("/v1/timeclock/clock-out", json={"punch_id": pid}).status_code == 200          # office may close it
    assert f.post("/v1/timeclock/clock-out", json={"crew_member_id": emp_id(seeded, "Mike Broussard")}).status_code == 403


def test_offline_sync_uses_device_timestamps(login, seeded):
    f = login("field")
    cin, cout = ago(hours=5, minutes=2), ago(minutes=2)
    p = clock_in(f, seeded, clock_in_at=iso(cin), lat=30.1, lng=-88.1).json()["punch"]
    assert p["clock_in_at"][:19] == iso(cin)[:19]
    r = f.post("/v1/timeclock/clock-out", json={"clock_out_at": cout.strftime("%Y-%m-%dT%H:%M:%SZ"), "lat": 30.2, "lng": -88.2})
    assert r.status_code == 200 and r.json()["timesheet"]["regular_hours"] == 5.0
    assert r.json()["punch"]["clock_out_at"][:19] == cout.astimezone(timezone.utc).isoformat()[:19]


def test_reclassify_on_clock_out_unless_manual(login, seeded):
    f = login("field")
    clock_in(f, seeded, work_description="cleanup", clock_in_at=iso(ago(hours=1)))
    r = f.post("/v1/timeclock/clock-out", json={"work_description": "colando losa"}).json()
    assert r["punch"]["csi_division"] == "03" and r["timesheet"]["csi_code"] == "03" and r["punch"]["work_description"] == "colando losa"
    clock_in(f, seeded, work_description="cleanup", csi_division="12", clock_in_at=iso(ago(hours=1)))
    r = f.post("/v1/timeclock/clock-out", json={"work_description": "colando losa"}).json()
    assert r["punch"]["csi_division"] == "12" and r["timesheet"]["csi_code"] == "12"            # manual pick is kept


def test_csi_override_on_punch_timesheet_updates_punch(login, seeded):
    f = login("field")
    clock_in(f, seeded, clock_in_at=iso(ago(hours=2)))
    ts = f.post("/v1/timeclock/clock-out", json={}).json()["timesheet"]
    o = login("owner")
    assert o.post(f"/v1/timesheets/{ts['id']}/status", json={"status": "approved", "csi_code": "05"}).status_code == 200
    p = o.get("/v1/timeclock/punches?status=completed").json()[0]
    assert p["csi_division"] == "05" and p["csi_confidence"] == "manual"


def test_punch_listing_rbac_and_filters(login, seeded):
    o = login("owner")
    j = job_id(o)
    pa = clock_in(o, seeded, crew_member_id=emp_id(seeded, "Mike Broussard"), lat=30.0, lng=-88.0, accuracy_m=5).json()["punch"]
    f = login("field")
    clock_in(f, seeded, clock_in_at=iso(ago(hours=3)), lat=30.5, lng=-88.5)
    f.post("/v1/timeclock/clock-out", json={})
    clock_in(f, seeded)
    allp = o.get("/v1/timeclock/punches").json()
    assert len(allp) == 3 and all("clock_in_lat" in x for x in allp)
    assert {x["status"] for x in o.get("/v1/timeclock/punches?status=active").json()} == {"active"}
    assert len(o.get("/v1/timeclock/punches?status=active").json()) == 2
    assert len(o.get("/v1/timeclock/punches?status=completed").json()) == 1
    assert len(o.get(f"/v1/timeclock/punches?job_id={j}").json()) == 3
    assert o.get("/v1/timeclock/punches?job_id=99999").json() == []
    assert o.get("/v1/timeclock/punches?status=bogus").status_code == 422
    assert o.get("/v1/timeclock/active").json()["company_active_count"] == 2
    for role in ("pm", "superintendent", "bookkeeper"):
        rows = login(role).get("/v1/timeclock/punches").json()
        assert len(rows) == 3 and any(x["clock_in_lat"] == 30.0 for x in rows)
    mine = f.get("/v1/timeclock/punches").json()
    assert len(mine) == 2 and {x["crew_member_name"] for x in mine} == {"Luis Ortega"} and pa["id"] not in {x["id"] for x in mine}
    blob = json.dumps(mine).lower()
    assert "rate" not in blob and "labor_cost" not in blob and "cost" not in blob and "pay" not in blob


def test_field_unlinked_user_and_anon(login, seeded):
    from backend.api.main import app
    with TestClient(app) as anon:
        for method, url in (("get", "/v1/timeclock/active"), ("get", "/v1/timeclock/punches"),
                            ("post", "/v1/timeclock/clock-in"), ("post", "/v1/timeclock/clock-out")):
            assert getattr(anon, method)(url).status_code == 401
    # an office login with no crew link is matched by display name, otherwise asked to pick a crew member
    from backend import auth
    from backend.database import SessionLocal
    with SessionLocal() as s:
        for u in (auth.create_user(s, 1, username="stranger@demo.local", password="Stranger-Pass-2026", role="superintendent", display_name="Nobody Known"),
                  auth.create_user(s, 1, username="dana2@demo.local", password="Dana2-Pass-2026", role="pm", display_name="dana whitfield")):
            u.clock_pin_hash = auth.hash_pin("2468")          # v7.2.0: clocking yourself needs your PIN (test-only value)
        s.commit()
    for user, pw, code in (("stranger@demo.local", "Stranger-Pass-2026", 422), ("dana2@demo.local", "Dana2-Pass-2026", 201)):
        c = TestClient(app)
        c.__enter__()
        assert c.post("/v1/auth/login", json={"username": user, "password": pw}).status_code == 200
        r = clock_in(c, seeded)
        assert r.status_code == code, (user, r.text)
        if code == 201:
            assert r.json()["punch"]["crew_member_name"] == "Dana Whitfield"
        c.__exit__(None, None, None)


def test_database_allows_only_one_active_punch_per_crew_member(seeded):
    from sqlalchemy.exc import IntegrityError
    from backend import models as m
    from backend.database import SessionLocal
    with SessionLocal() as s:
        base = dict(company_id=1, job_id=1, crew_member_id=1, csi_division="06", clock_in_at=datetime.now(timezone.utc))
        s.add(m.TimePunch(status="active", **base))
        s.add(m.TimePunch(status="completed", **base))        # completed rows do not count
        s.commit()
        s.add(m.TimePunch(status="active", **base))
        with pytest.raises(IntegrityError):
            s.commit()


def test_company_isolation(login, seeded):
    from backend import models as m
    from backend.database import SessionLocal
    from backend.services import operations as ops
    with SessionLocal() as s:
        other = ops.create_company(s, "Other Co", "MS")
        s.commit()
        other_id = other.id
    o = login("owner")
    pid = clock_in(o, seeded).json()["punch"]["id"]
    with SessionLocal() as s:
        assert s.get(m.TimePunch, pid).company_id != other_id
    assert o.get("/v1/timeclock/punches", headers={"X-Company-Id": str(other_id)}).status_code == 403   # login belongs to one company


# ============================================================================= Ask AI: who is clocked in?
def _chat_with_tool(c, monkeypatch, tool, args=None):
    monkeypatch.setenv("XAI_API_KEY", "k")
    seen = []
    script = [{"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": tool, "arguments": json.dumps(args or {})}}]}}]},
        {"choices": [{"message": {"role": "assistant", "content": "done"}}]}]

    def fake(url, headers, payload, timeout=60):
        seen.append(payload)
        return script.pop(0)
    monkeypatch.setattr(ai, "_http_post", fake)
    ai._RATE.clear()
    r = c.post("/v1/ai/chat", json={"provider": "grok", "messages": [{"role": "user", "content": "Who is clocked in right now?"}]})
    assert r.status_code == 200, r.text
    return r.json(), seen


@pytest.mark.parametrize("role", ["owner", "pm", "superintendent", "bookkeeper"])
def test_ai_lists_active_time_punches_for_office_roles(login, seeded, monkeypatch, role):
    f = login("field")
    clock_in(f, seeded, lat=30.123456, lng=-88.654321, accuracy_m=9)
    c = login(role)
    assert "list_active_time_punches" in c.get("/v1/ai/providers").json()["allowed_tools"]
    out, seen = _chat_with_tool(c, monkeypatch, "list_active_time_punches")
    assert out["tools_used"] == ["list_active_time_punches"] and not out["blocked_tools"]
    tool_content = [m_ for m_ in seen[1]["messages"] if m_["role"] == "tool"][0]["content"]
    rows = json.loads(tool_content)
    assert len(rows) == 1 and rows[0]["crew_member"] == "Luis Ortega" and rows[0]["gps_captured"] is True
    assert "30.12" not in tool_content and "88.65" not in tool_content          # coordinates never go to the AI provider
    assert "rate" not in tool_content.lower() and "cost" not in tool_content.lower()


def test_ai_time_punch_tool_blocked_for_field(login, seeded, monkeypatch):
    f = login("field")
    assert "list_active_time_punches" not in f.get("/v1/ai/providers").json()["allowed_tools"]
    out, seen = _chat_with_tool(f, monkeypatch, "list_active_time_punches")
    assert out["blocked_tools"] == ["list_active_time_punches"]
    assert "Permission denied" in [m_ for m_ in seen[1]["messages"] if m_["role"] == "tool"][0]["content"]


def test_ai_log_timesheet_without_csi_is_auto_classified(login, seeded, monkeypatch):
    f = login("field")
    out, seen = _chat_with_tool(f, monkeypatch, "log_timesheet", {"job_id": job_id(f), "regular_hours": 3, "notes": "colando losa"})
    pend = out["pending_actions"]                              # v8.28.0: the change waits for Confirm
    assert len(pend) == 1 and pend[0]["tool"] == "log_timesheet"
    res = f.post("/v1/ai/confirm", json={"action_id": pend[0]["action_id"], "approve": True}).json()["result"]
    assert res["csi_code"] == "03" and "labor_cost" not in res


def test_ai_pending_approvals_hide_gps(login, seeded, monkeypatch):
    f = login("field")
    clock_in(f, seeded, clock_in_at=iso(ago(hours=2)), lat=30.123456, lng=-88.654321)
    f.post("/v1/timeclock/clock-out", json={})
    o = login("owner")
    out, seen = _chat_with_tool(o, monkeypatch, "list_pending_approvals")
    txt = [m_ for m_ in seen[1]["messages"] if m_["role"] == "tool"][0]["content"]
    assert "time_clock" in txt and "30.12" not in txt


# ============================================================================= frontend wiring
def test_frontend_wired_for_phase5():
    html = (FRONTEND / "index.html").read_text()
    for needle in ('id="clockPanel"', 'id="clockWhat"', 'id="clockGps"', 'id="clockInBtn"', 'id="clockOutBtn"', 'id="clockTimer"',
                   'id="clockBreak"', "Clock Out &amp; Submit Hours", "What are you working on?", "Include GPS location",
                   "framing interior walls / enmarcando paredes", 'class="csiPickAuto"'):
        assert needle in html, needle
    assert 'id="clockGps" checked' in html
    js = (FRONTEND / "app.js").read_text()
    for needle in ("/v1/timeclock/clock-in", "/v1/timeclock/clock-out", "/v1/timeclock/active", "/v1/csi/classify",
                   "getCurrentPosition", "timeout: 6000", "map_url", "csiOverride", "csi_code", "Auto-CSI:",
                   "punch_in", "punch_out", "clock_in_at", "clock_out_at", 'target="_blank"'):
        assert needle in js, needle
    off = (FRONTEND / "offline.js").read_text()
    for needle in ("punch_in", "punch_out", "/v1/timeclock/clock-in", "/v1/timeclock/clock-out", "co:queue-changed"):
        assert needle in off, needle
    sw = (FRONTEND / "sw.js").read_text()
    assert "co-shell-v8.61.0" in sw and "co-shell-v5" not in sw and "timeclock" in sw
    css = (FRONTEND / "styles.css").read_text()
    assert ".clockbtn" in css and ".clocktimer" in css
    assert "Who is clocked in right now?" in (FRONTEND / "ai_drawer.js").read_text()


def test_openapi_lists_new_endpoints(client):
    paths = client.get("/openapi.json").json()["paths"]
    for p in ("/v1/csi/classify", "/v1/timeclock/active", "/v1/timeclock/clock-in", "/v1/timeclock/clock-out", "/v1/timeclock/punches"):
        assert p in paths
