"""Phase 36 (v8.20.0): On-Screen Takeoff - scale math, length / area, assemblies, Send to Estimate without duplicates,
permissions by Security Group, exports, Spanish and version. The plan PDF is drawn here with reportlab (36 x 24 in. SAMPLE)."""
import io
import math
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.services import takeoff as tk

PW = {"owner": ("owner@demo.local", "Demo-Owner-2026"), "pm": ("pm@demo.local", "Demo-PM-2026"),
      "bookkeeper": ("bookkeeper@demo.local", "Demo-Books-2026"), "superintendent": ("super@demo.local", "Demo-Super-2026"),
      "field": ("field@demo.local", "Demo-Field-2026")}
ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"


def sample_pdf() -> bytes:
    from reportlab.pdfgen import canvas
    b = io.BytesIO()
    c = canvas.Canvas(b, pagesize=(36 * 72, 24 * 72))
    c.drawString(72, 72, "SAMPLE PLAN 1/4in = 1ft-0in")
    c.rect(144, 144, 40 * 18, 30 * 18)
    c.showPage()
    c.drawString(72, 72, "SAMPLE PAGE 2")
    c.save()
    return b.getvalue()


@pytest.fixture()
def login(seeded, monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    for k in ("XAI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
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


def commercial_job(c):
    return next(j for j in c.get("/v1/jobs").json() if j.get("project_type") == "commercial")


def setup_sheet(c, job_id):
    r = c.post(f"/v1/jobs/{job_id}/plans", files={"file": ("A101.pdf", sample_pdf(), "application/pdf")},
               data={"sheet_number": "A-101", "title": "SAMPLE Floor Plan"})
    assert r.status_code == 201, r.text
    src = c.get("/v1/takeoff/sources", params={"job_id": job_id}).json()
    s = next(x for x in src if x["kind"] == "plan")
    assert c.get(s["file_url"]).content[:4] == b"%PDF"
    sh = c.put("/v1/takeoff/sheets", json={"job_id": job_id, "source_kind": "plan", "source_id": s["id"], "page": 1,
                                           "page_w": 2592, "page_h": 1728, "scale": {"standard": "arch_1_4"}})
    assert sh.status_code == 200, sh.text
    return sh.json()


# ----------------------------------------------------------------------------- pure math
def test_scale_math():
    assert tk.ft_per_unit_for_scale("arch_1_4") == pytest.approx(4 / 72)          # 1/4" = 1'-0": 1 in. of paper = 4 ft
    assert tk.ft_per_unit_for_scale("eng_20") == pytest.approx(20 / 72)
    assert tk.scale_label(tk.ft_per_unit_for_scale("arch_3_16")) == '3/16" = 1\'-0"'
    f = tk.calibrate((0, 0), (144, 0), 8, 0)                                      # 2 in. of paper = 8 ft -> 1/4" scale
    assert f == pytest.approx(4 / 72) and tk.scale_label(f) == '1/4" = 1\'-0"'
    f2 = tk.calibrate((10, 10), (10, 82), 6, 3)                                   # 1 in. = 6.25 ft: not a standard scale
    assert f2 * 72 == pytest.approx(6.25) and tk.scale_label(f2) == '1" = 6.25\''
    for bad in (((0, 0), (0, 0.5), 10, 0), ((0, 0), (100, 0), 0, 0), ((0, 0), (100, 0), -2, 0)):
        with pytest.raises(tk.ValidationError):
            tk.calibrate(*bad)
    with pytest.raises(tk.ValidationError):
        tk.ft_per_unit_for_scale("nope")


def test_length_and_area():
    assert tk.polyline_length([(0, 0), (3, 4), (3, 10)]) == pytest.approx(11)
    assert tk.polygon_area([(0, 0), (100, 0), (100, 100), (0, 100)]) == pytest.approx(10000)
    assert tk.polygon_area([(0, 0), (0, 100), (100, 100), (100, 0)]) == pytest.approx(10000)     # either winding
    f = 4 / 72
    sq = {"points": [(0, 0), (720, 0), (720, 540), (0, 540)], "holes": [[(72, 72), (144, 72), (144, 144), (72, 144)]]}
    assert tk.measure_value("area", sq, f) == pytest.approx(40 * 30 - 4 * 4)       # 40 x 30 ft room minus a 4 x 4 ft cut-out
    assert tk.measure_value("linear", {"points": [(0, 0), (720, 0), (720, 540)]}, f) == pytest.approx(70)
    assert tk.measure_value("count", {"points": [(1, 1), (2, 2), (3, 3)]}, f) == 3
    assert tk.basis_amounts("wall", 70, 9) == {"lf": 70, "sf": 630, "ea": 0.0}
    assert tk.with_waste(100, 10) == pytest.approx(110)


def test_assembly_expansion():
    wall = next(a for a in tk.STARTER_ASSEMBLIES if a["name"].startswith("Wood stud wall"))
    comps = tk.clean_components(wall["components"], "wall")
    out = {c["key"]: c for c in tk.expand_assembly(comps, "wall", 100, 9)}
    assert out["studs"]["quantity"] == pytest.approx(100 * 0.75 * 1.10)
    assert out["plates"]["quantity"] == pytest.approx(300 * 1.10)
    assert out["drywall"]["quantity"] == pytest.approx(900 * 2 * 1.12)
    assert out["framing_labor"]["quantity"] == pytest.approx(900 * 0.02)
    slab = next(a for a in tk.STARTER_ASSEMBLIES if a["name"].startswith("Slab"))
    c = {x["key"]: x for x in tk.expand_assembly(tk.clean_components(slab["components"], "area"), "area", 2700)}
    assert c["concrete"]["quantity"] == pytest.approx(2700 * 4 / 12 / 27 * 1.05, abs=0.01)      # 33.33 CY + 5%
    for a in tk.STARTER_ASSEMBLIES:                                                  # never a price in the starter library
        assert all("cost" not in k or k == "cost_type" for comp in a["components"] for k in comp)
    with pytest.raises(tk.ValidationError):
        tk.clean_components([{"name": "x", "basis": "sf", "factor": 1, "unit": "SF"}], "count")


# ----------------------------------------------------------------------------- API flow
def test_takeoff_flow_send_to_estimate_no_duplicates(login):
    pm = login("pm")
    job = commercial_job(pm)
    sh = setup_sheet(pm, job["id"])
    assert sh["scale_label"] == '1/4" = 1\'-0"'
    asm = pm.get("/v1/takeoff/assemblies").json()
    assert {"Doors (count)", "Flooring"} <= {a["name"] for a in asm}
    wall_asm = next(a for a in asm if a["name"].startswith("Wood stud wall"))
    # a wall item needs a height
    assert pm.post("/v1/takeoff/items", json={"job_id": job["id"], "kind": "wall", "name": "Partitions"}).status_code == 422
    wall = pm.post("/v1/takeoff/items", json={"job_id": job["id"], "kind": "wall", "name": "Partitions", "height_ft": 9,
                                              "assembly_id": wall_asm["id"]}).json()
    slab = pm.post("/v1/takeoff/items", json={"job_id": job["id"], "kind": "area", "name": "Concrete slab on grade", "unit_cost": 6.5,
                                              "waste_pct": 5}).json()
    assert slab["csi_division"] == "03" and slab["unit"] == "SF" and slab["price_source"] == "entered"
    door = pm.post("/v1/takeoff/items", json={"job_id": job["id"], "kind": "count", "name": "Hollow metal doors"}).json()
    assert door["unit_cost"] is None                                                # no price invented
    pts = [[144, 144], [864, 144], [864, 684]]                                       # 40 ft + 30 ft at 1/4"
    m1 = pm.post("/v1/takeoff/measures", json={"item_id": wall["id"], "sheet_id": sh["id"], "points": pts})
    assert m1.status_code == 201 and m1.json()["value"] == pytest.approx(70)
    pm.post("/v1/takeoff/measures", json={"item_id": slab["id"], "sheet_id": sh["id"],
                                          "points": [[144, 144], [864, 144], [864, 684], [144, 684]]})
    pm.post("/v1/takeoff/measures", json={"item_id": door["id"], "sheet_id": sh["id"], "points": [[200, 144], [400, 144]]})
    assert pm.post("/v1/takeoff/measures", json={"item_id": slab["id"], "sheet_id": sh["id"], "points": [[1, 1], [2, 2]]}).status_code == 422
    d = pm.get("/v1/takeoff", params={"job_id": job["id"]}).json()
    t = {i["name"]: i["totals"] for i in d["items"]}
    assert t["Partitions"]["quantity"] == pytest.approx(630) and t["Concrete slab on grade"]["quantity"] == pytest.approx(1200)
    assert t["Concrete slab on grade"]["total_cost"] == pytest.approx(round(1200 * 1.05 * 6.5, 2))
    assert t["Hollow metal doors"]["quantity"] == 2

    r1 = pm.post("/v1/takeoff/send-to-estimate", json={"job_id": job["id"]})
    assert r1.status_code == 200, r1.text
    r1 = r1.json()
    n_rows = len(tk.estimate_rows(d))
    assert r1["created"] == n_rows and r1["updated"] == 0
    est = pm.get(f"/v1/estimates/{r1['estimate_id']}").json()
    tk_lines = [ln for ln in est["lines"] if ln["description"].startswith(("Partitions", "Concrete slab", "Hollow metal"))]
    assert len(tk_lines) == n_rows
    slab_line = next(ln for ln in tk_lines if ln["description"] == "Concrete slab on grade")
    assert slab_line["quantity"] == pytest.approx(1260) and slab_line["csi_division"] == "03" and slab_line["unit"] == "SF"
    door_line = next(ln for ln in tk_lines if ln["description"] == "Hollow metal doors")
    # office types a price on the estimate; re-send must keep it (takeoff has none) and not duplicate anything
    assert pm.patch(f"/v1/estimates/lines/{door_line['id']}", json={"unit_cost": 850}).status_code == 200
    pm.post("/v1/takeoff/measures", json={"item_id": door["id"], "sheet_id": sh["id"], "points": [[600, 144]]})
    r2 = pm.post("/v1/takeoff/send-to-estimate", json={"job_id": job["id"]}).json()
    assert r2["estimate_id"] == r1["estimate_id"] and r2["created"] == 0 and r2["updated"] == n_rows
    est2 = pm.get(f"/v1/estimates/{r1['estimate_id']}").json()
    assert len(est2["lines"]) == len(est["lines"])
    dl = next(ln for ln in est2["lines"] if ln["id"] == door_line["id"])
    assert dl["quantity"] == 3 and dl["unit_cost"] == 850
    assert r2["pricing"] == est2["pricing"]                                         # tax etc. from the estimate's own rules
    # deleting an item removes its line on the next send
    assert pm.delete(f"/v1/takeoff/items/{door['id']}").status_code == 200
    r3 = pm.post("/v1/takeoff/send-to-estimate", json={"job_id": job["id"]}).json()
    assert r3["removed"] == 1 and len(pm.get(f"/v1/estimates/{r1['estimate_id']}").json()["lines"]) == len(est["lines"]) - 1
    # re-scaling a sheet re-figures its measurements
    pm.put("/v1/takeoff/sheets", json={"job_id": job["id"], "source_kind": "plan", "source_id": sh["source_id"], "page": 1,
                                        "scale": {"standard": "arch_1_8"}})
    d2 = pm.get("/v1/takeoff", params={"job_id": job["id"]}).json()
    assert next(i for i in d2["items"] if i["name"] == "Partitions")["totals"]["measured"] == pytest.approx(140)
    # exports
    csv_txt = pm.get("/v1/takeoff/export.csv", params={"job_id": job["id"]}).text
    assert "Partitions" in csv_txt and "2x4 studs" in csv_txt
    pdf = pm.get("/v1/takeoff/export.pdf", params={"job_id": job["id"]})
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"
    from pypdf import PdfReader
    rd = PdfReader(io.BytesIO(pdf.content))
    assert any("scale" in (p.extract_text() or "") and "Takeoff - Page 1" in (p.extract_text() or "") for p in rd.pages)


def test_ms_tax_follows_estimate_rules(login):
    pm = login("pm")
    job = commercial_job(pm)
    sh = setup_sheet(pm, job["id"])
    it = pm.post("/v1/takeoff/items", json={"job_id": job["id"], "kind": "area", "name": "Concrete slab on grade", "unit_cost": 10}).json()
    pm.post("/v1/takeoff/measures", json={"item_id": it["id"], "sheet_id": sh["id"],
                                          "points": [[144, 144], [864, 144], [864, 684], [144, 684]]})
    r = pm.post("/v1/takeoff/send-to-estimate", json={"job_id": job["id"]}).json()
    est = pm.get(f"/v1/estimates/{r['estimate_id']}").json()
    from backend.services import estimating
    from backend import models as m
    from backend.database import SessionLocal
    with SessionLocal() as s:
        e = s.get(m.Estimate, r["estimate_id"])
        assert r["pricing"] == estimating.estimate_pricing(e, estimating._lines(s, e.id))
    assert est["pricing"] == r["pricing"]


def test_permissions_follow_security_groups(login):
    owner, pm = login("owner"), login("pm")
    job = commercial_job(owner)
    sh = setup_sheet(pm, job["id"])
    sup, bk, fld = login("superintendent"), login("bookkeeper"), login("field")
    assert fld.get("/v1/takeoff", params={"job_id": job["id"]}).status_code == 403
    assert fld.get("/v1/takeoff/assemblies").status_code == 403
    for c in (sup, bk):
        assert c.get("/v1/takeoff", params={"job_id": job["id"]}).status_code == 200
        assert c.post("/v1/takeoff/items", json={"job_id": job["id"], "kind": "count", "name": "Doors"}).status_code == 403
        assert c.post("/v1/takeoff/send-to-estimate", json={"job_id": job["id"]}).status_code == 403
        assert c.put("/v1/takeoff/sheets", json={"job_id": job["id"], "source_kind": "plan", "source_id": sh["source_id"], "page": 1,
                                                 "scale": {"standard": "arch_1_8"}}).status_code == 403
    assert pm.post("/v1/takeoff/items", json={"job_id": job["id"], "kind": "count", "name": "Doors"}).status_code == 201
    g = next(x for x in owner.get("/v1/security").json()["groups"] if x.get("role_template") == "pm")
    assert owner.patch(f"/v1/security/groups/{g['id']}", json={"save": False}).status_code == 200
    pm2 = login("pm")
    assert pm2.post("/v1/takeoff/items", json={"job_id": job["id"], "kind": "count", "name": "Windows"}).status_code == 403
    assert pm2.get("/v1/takeoff", params={"job_id": job["id"]}).status_code == 200
    assert owner.post("/v1/takeoff/items", json={"job_id": job["id"], "kind": "count", "name": "Windows"}).status_code == 201
    from backend.auth import ROLE_PERMISSIONS
    assert "takeoff.view" not in ROLE_PERMISSIONS["field"] and "takeoff.edit" not in ROLE_PERMISSIONS["superintendent"]


def test_frontend_spanish_version():
    html = (FRONTEND / "index.html").read_text()
    assert 'id="tab-takeoff"' in html and 'data-perm="takeoff.view"' in html and "/takeoff.js" in html
    js = (FRONTEND / "takeoff.js").read_text()
    for needle in ("/v1/takeoff/send-to-estimate", "/v1/takeoff/sheets", "IntersectionObserver", "/vendor/pdfjs/pdf.min.mjs", "pointerdown"):
        assert needle in js, needle
    assert (FRONTEND / "vendor" / "pdfjs" / "pdf.min.mjs").exists() and (FRONTEND / "vendor" / "pdfjs" / "pdf.worker.min.mjs").exists()
    sw = (FRONTEND / "sw.js").read_text()
    assert "co-shell-v8.26.0" in sw and '"/takeoff.js"' in sw
    d = (FRONTEND / "i18n_dict.js").read_text()
    for en, es in (("Send to Estimate", "Enviar al presupuesto"), ("Set scale", "Fijar escala"), ("Assemblies", "Ensamblajes")):
        assert f'"{en}": "{es}"' in d
    from backend import __version__
    assert __version__ == "8.26.0"
    from backend.services.security import ITEM_RIGHT
    assert ITEM_RIGHT["takeoff.edit"] == "save" and ITEM_RIGHT["takeoff.view"] is None
