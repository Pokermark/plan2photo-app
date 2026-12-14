"""Phase 22 (v8.7.0): Plan Room & Estimate Import - sheet upload with magic-byte checks, auto revisions (older ones
superseded, full history), PE-stamp workflow (stamped_date auto-fill), delete promotes the previous revision, KPIs and
filters, authenticated file view / download; Sub Portal sees ONLY current stamped IFC / as-built sheets on assigned jobs
(no notes); estimate import from Claude JSON, CSV, PlanSwift CSV (auto-classified) and ASCII DXF takeoffs (layer -> CSI,
lengths, shoelace areas, block counts) into new / existing estimates, templates, 422 on corrupt files; RBAC; frontend
wiring (IIFE, unique ids, theme variables); version 8.9.2."""
import collections
import json
import re
from pathlib import Path

import pytest

from backend import models as m
from tests.test_phase15_accounting import _db, _job
from tests.test_subportal import app_, clients, login, make_sub, _top_level_lexical_names  # noqa: F401  (pytest fixtures)

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
PDF = b"%PDF-1.4\n%plan\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
DWG = b"AC1032" + b"\x00" * 64


def dxf(entities: str, insunits: int | None = 2) -> bytes:
    hdr = f"0\nSECTION\n2\nHEADER\n9\n$INSUNITS\n70\n{insunits}\n0\nENDSEC\n" if insunits is not None else ""
    return (hdr + "0\nSECTION\n2\nENTITIES\n" + entities + "0\nENDSEC\n0\nEOF\n").encode()


def line(layer, x1, y1, x2, y2):
    return f"0\nLINE\n8\n{layer}\n10\n{x1}\n20\n{y1}\n30\n0\n11\n{x2}\n21\n{y2}\n31\n0\n"


def lwpoly(layer, pts, closed=True):
    s = f"0\nLWPOLYLINE\n8\n{layer}\n90\n{len(pts)}\n70\n{1 if closed else 0}\n"
    return s + "".join(f"10\n{x}\n20\n{y}\n" for x, y in pts)


def insert(layer, block):
    return f"0\nINSERT\n8\n{layer}\n2\n{block}\n10\n0\n20\n0\n"


def up(c, jid, sheet="A-101", content=PDF, name="A-101.pdf", **form):
    return c.post(f"/v1/jobs/{jid}/plans", data={"sheet_number": sheet, **form}, files={"file": (name, content, "application/octet-stream")})


def _ok(r, code=201):
    assert r.status_code == code, r.text
    return r.json()


# ============================================================================= Plan Room
def test_upload_revisions_history_and_kpis(client):
    jid = _job(client, job_number="PLAN-1")
    a0 = _ok(up(client, jid, title="Floor Plan", notes="internal"))
    assert a0["sheet_number"] == "A-101" and a0["revision_number"] == 0 and a0["revision_display"] == "Rev 0"
    assert a0["is_current"] is True and a0["stamp_status"] == "draft" and a0["discipline"] == "architectural"
    assert a0["status_badge"] == "UNSTAMPED - NOT FOR CONSTRUCTION" and a0["mime_type"] == "application/pdf"
    assert a0["file_size_bytes"] == len(PDF) and a0["file_url"] == f"/v1/plans/{a0['id']}/file"
    assert a0["file_path"].startswith("plans/") and ".." not in a0["file_path"]
    # same sheet number (different case / spacing) -> Rev 1, Rev 0 superseded, title + discipline carried forward
    a1 = _ok(up(client, jid, sheet="a 101", stamp_status="out_for_pe_stamp", revision_label="Rev 1 - PE Redlines"))
    assert a1["revision_number"] == 1 and a1["sheet_number"] == "A-101" and a1["title"] == "Floor Plan"
    assert a1["revision_label"] == "Rev 1 - PE Redlines" and a1["revision_count"] == 2
    old = client.get(f"/v1/plans/{a0['id']}").json()
    assert old["is_current"] is False and old["stamp_status"] == "superseded" and old["prior_stamp_status"] == "draft"
    e = _ok(up(client, jid, sheet="E-202", content=PNG, name="e202.png", title="Lighting"))
    assert e["discipline"] == "electrical" and e["mime_type"] == "image/png"
    ls = _ok(up(client, jid, sheet="LS-100", content=dxf(line("LS-EXIT", 0, 0, 1, 1)), name="ls.dxf", stamp_status="stamped_ifc",
                engineer_name="R. Engineer, PE"))
    assert ls["discipline"] == "fire_life_safety" and ls["stamped_date"] and ls["status_badge"] == "STAMPED - IFC"
    _ok(up(client, jid, sheet="S-001", content=DWG, name="s.dwg", stamp_status="as_built"))
    lst = client.get(f"/v1/jobs/{jid}/plans").json()
    assert [s["sheet_number"] for s in lst["sheets"]] == ["A-101", "S-001", "LS-100", "E-202"]
    k = lst["summary"]
    assert (k["current_count"], k["stamped_ifc_count"], k["out_for_stamp_count"], k["draft_count"], k["as_built_count"],
            k["total_revisions"]) == (4, 1, 1, 1, 1, 5)
    a = next(s for s in lst["sheets"] if s["sheet_number"] == "A-101")
    assert a["revision_count"] == 2 and a["id"] == a1["id"]
    hist = client.get(f"/v1/jobs/{jid}/plans", params={"include_history": "true"}).json()["sheets"]
    assert len(hist) == 5 and [s["revision_number"] for s in hist if s["sheet_number"] == "A-101"] == [1, 0]
    assert [s["sheet_number"] for s in client.get(f"/v1/jobs/{jid}/plans", params={"discipline": "electrical"}).json()["sheets"]] == ["E-202"]
    assert [s["sheet_number"] for s in client.get(f"/v1/jobs/{jid}/plans", params={"stamp_status": "stamped_ifc"}).json()["sheets"]] == ["LS-100"]
    assert client.get(f"/v1/jobs/{jid}/plans", params={"discipline": "bogus"}).status_code == 422
    # other jobs are separate (Rev 0 again)
    other = _job(client, job_number="PLAN-2")
    assert _ok(up(client, other))["revision_number"] == 0


def test_upload_validation(client):
    jid = _job(client, job_number="PLAN-V")
    assert up(client, jid, content=b"not a pdf").status_code == 422                    # magic bytes must match
    assert up(client, jid, name="x.exe").status_code == 422
    assert up(client, jid, name="x.png", content=PDF).status_code == 422
    assert up(client, jid, name="x.dxf", content=b"\x00\x01binary").status_code == 422
    assert up(client, jid, sheet="  ").status_code == 422
    assert up(client, jid, discipline="bogus").status_code == 422
    assert up(client, jid, stamp_status="superseded").status_code == 422
    assert up(client, jid, stamped_date="12/01/2026").status_code == 422
    assert up(client, 999999).status_code == 404
    assert client.post(f"/v1/jobs/{jid}/plans", data={"sheet_number": "A-1"}).status_code == 422          # no file
    r = up(client, jid, name="../../etc/evil name.pdf")
    j = _ok(r)
    assert j["file_name"] == "evil name.pdf" and ".." not in j["file_path"]


def test_stamp_workflow_patch_and_file(client):
    jid = _job(client, job_number="PLAN-S")
    s = _ok(up(client, jid, sheet="M-101", title="HVAC Plan"))
    r = _ok(client.patch(f"/v1/plans/{s['id']}", json={"stamp_status": "out_for_pe_stamp", "engineer_name": "Gulf MEP, PE"}), 200)
    assert r["stamp_status"] == "out_for_pe_stamp" and r["stamped_date"] is None
    r = _ok(client.patch(f"/v1/plans/{s['id']}", json={"stamp_status": "stamped_ifc"}), 200)
    assert r["stamp_status"] == "stamped_ifc" and re.fullmatch(r"\d{4}-\d{2}-\d{2}", r["stamped_date"]) and r["is_stamped"] is True
    r = _ok(client.patch(f"/v1/plans/{s['id']}", json={"stamped_date": "2026-12-01", "title": "HVAC Plan L1", "discipline": "mechanical",
                                                      "revision_label": "IFC Set", "notes": "n"}), 200)
    assert r["stamped_date"] == "2026-12-01" and r["title"] == "HVAC Plan L1" and r["revision_label"] == "IFC Set"
    for bad in ({"stamp_status": "nope"}, {"stamped_date": "Dec 1"}, {"title": ""}, {"bogus": 1}, {"stamp_status": "superseded"},
                {"discipline": "x"}):
        assert client.patch(f"/v1/plans/{s['id']}", json=bad).status_code == 422, bad
    assert client.patch("/v1/plans/999999", json={"title": "x"}).status_code == 404
    f = client.get(f"/v1/plans/{s['id']}/file")
    assert f.status_code == 200 and f.content == PDF and f.headers["content-type"].startswith("application/pdf")
    assert f.headers["content-disposition"].startswith("inline") and f.headers["x-content-type-options"] == "nosniff"
    d = client.get(f"/v1/plans/{s['id']}/file", params={"download": "true"})
    assert d.headers["content-disposition"].startswith("attachment") and 'filename="A-101.pdf"' in d.headers["content-disposition"]
    dx = _ok(up(client, jid, sheet="C-1", content=dxf(line("C-TOPO", 0, 0, 3, 4)), name="site.dxf"))
    assert client.get(f"/v1/plans/{dx['id']}/file").headers["content-disposition"].startswith("attachment")
    # a superseded (history) revision's stamp status can't be changed
    s1 = _ok(up(client, jid, sheet="M-101"))
    assert client.patch(f"/v1/plans/{s['id']}", json={"stamp_status": "as_built"}).status_code == 422
    assert client.get(f"/v1/plans/{s['id']}").json()["stamp_status"] == "superseded" and s1["revision_number"] == 1


def test_delete_promotes_previous_revision(client):
    jid = _job(client, job_number="PLAN-D")
    r0 = _ok(up(client, jid, sheet="P-201", stamp_status="stamped_ifc"))
    r1 = _ok(up(client, jid, sheet="P-201"))
    r2 = _ok(up(client, jid, sheet="P-201"))
    assert r2["revision_number"] == 2
    # deleting a history revision doesn't change current
    assert _ok(client.delete(f"/v1/plans/{r1['id']}"), 200)["promoted_id"] is None
    assert client.get(f"/v1/plans/{r2['id']}").json()["is_current"] is True
    # deleting the current one promotes Rev 0 back exactly as it was (stamped IFC)
    out = _ok(client.delete(f"/v1/plans/{r2['id']}"), 200)
    assert out["promoted_id"] == r0["id"]
    back = client.get(f"/v1/plans/{r0['id']}").json()
    assert back["is_current"] is True and back["stamp_status"] == "stamped_ifc" and back["revision_count"] == 1
    assert client.get(f"/v1/plans/{r2['id']}").status_code == 404
    assert client.get(f"/v1/plans/{r2['id']}/file").status_code == 404
    # the next upload continues numbering after the highest remaining revision
    assert _ok(up(client, jid, sheet="P-201"))["revision_number"] == 1
    assert client.delete("/v1/plans/999999").status_code == 404


def test_plan_files_stored_on_disk_and_in_db(client):
    from backend.database import uploads_dir
    jid = _job(client, job_number="PLAN-F")
    s = _ok(up(client, jid))
    p = uploads_dir() / s["file_path"]
    assert p.is_file() and p.read_bytes() == PDF
    with _db() as db:
        assert db.get(m.PlanSheet, s["id"]).file_bytes == PDF
    p.unlink()                                                   # redeploy wiped the disk: DB copy still serves it
    assert client.get(f"/v1/plans/{s['id']}/file").content == PDF
    s2 = _ok(up(client, jid, sheet="A-900"))
    p2 = uploads_dir() / s2["file_path"]
    client.delete(f"/v1/plans/{s2['id']}")
    assert not p2.exists()


def test_plan_room_rbac(login, clients):
    o = login("owner")
    jid = o.get("/v1/jobs").json()[0]["id"]
    sid = _ok(up(o, jid, sheet="A-201"))["id"]
    for role in ("pm", "superintendent"):
        c = login(role)
        s = _ok(up(c, jid, sheet=f"A-3{role[:2]}"))
        assert c.patch(f"/v1/plans/{s['id']}", json={"stamp_status": "out_for_pe_stamp"}).status_code == 200
        assert c.delete(f"/v1/plans/{s['id']}").status_code == 200
    for role in ("field", "bookkeeper"):
        c = login(role)
        assert c.get(f"/v1/jobs/{jid}/plans").status_code == 200, role
        assert c.get(f"/v1/plans/{sid}/file").status_code == 200, role
        assert up(c, jid, sheet="A-999").status_code == 403, role
        assert c.patch(f"/v1/plans/{sid}", json={"stamp_status": "stamped_ifc"}).status_code == 403, role
        assert c.delete(f"/v1/plans/{sid}").status_code == 403, role
    assert login("field").post("/v1/accounting/estimates/import", json=[{"csi_division": "03", "description": "x"}]).status_code == 403
    assert login("field").get("/v1/accounting/estimates/import-template").status_code == 403
    assert login("bookkeeper").post("/v1/accounting/estimates/import", json=[{"csi_division": "03", "description": "x"}]).status_code == 201
    assert login("superintendent").post("/v1/accounting/estimates/import", json=[{"csi_division": "03", "description": "x"}]).status_code == 201


def test_sub_portal_sees_only_current_stamped_sheets(login, clients):
    o = login("owner")
    js = o.get("/v1/jobs").json()
    jid, other = js[0]["id"], js[1]["id"]
    sub, uid = make_sub(o, clients, "plans.sub@example.com", [jid], vendor="Coastal Electric LLC")
    ifc = _ok(up(o, jid, sheet="E-101", stamp_status="stamped_ifc", notes="INTERNAL: owner wants VE"))
    asb = _ok(up(o, jid, sheet="E-102", stamp_status="as_built"))
    draft = _ok(up(o, jid, sheet="E-103"))
    out = _ok(up(o, jid, sheet="E-104", stamp_status="out_for_pe_stamp"))
    old_ifc = _ok(up(o, jid, sheet="E-105", stamp_status="stamped_ifc"))
    new_draft = _ok(up(o, jid, sheet="E-105"))                     # stamped Rev 0 superseded by unstamped Rev 1
    other_ifc = _ok(up(o, other, sheet="E-101", stamp_status="stamped_ifc"))
    r = sub.get("/v1/subportal/plans")
    assert r.status_code == 200, r.text
    got = r.json()["sheets"]
    assert sorted(s["id"] for s in got) == sorted([ifc["id"], asb["id"]])
    for s in got:
        assert "notes" not in s and "uploaded_by" not in s and "file_path" not in s
        assert s["file_url"] == f"/v1/subportal/plans/{s['id']}/file" and s["job_number"]
    assert "INTERNAL" not in r.text
    f = sub.get(f"/v1/subportal/plans/{ifc['id']}/file")
    assert f.status_code == 200 and f.content == PDF
    for hidden in (draft, out, old_ifc, new_draft, other_ifc):
        assert sub.get(f"/v1/subportal/plans/{hidden['id']}/file").status_code == 404, hidden["sheet_number"]
    assert sub.get("/v1/subportal/plans", params={"job_id": other}).status_code == 403
    # main Plan Room + import routes are refused
    for url in (f"/v1/jobs/{jid}/plans", f"/v1/plans/{ifc['id']}", f"/v1/plans/{ifc['id']}/file", "/v1/accounting/estimates/import-template"):
        assert sub.get(url).status_code == 403, url
    assert up(sub, jid, sheet="E-900").status_code == 403
    assert sub.patch(f"/v1/plans/{ifc['id']}", json={"title": "x"}).status_code == 403
    assert sub.delete(f"/v1/plans/{ifc['id']}").status_code == 403
    assert sub.post("/v1/accounting/estimates/import", json=[{"csi_division": "03", "description": "x"}]).status_code == 403
    # office roles can't use the portal route
    assert o.get("/v1/subportal/plans").status_code == 403
    # moving a sheet back to draft hides it; unassigning hides everything
    o.patch(f"/v1/plans/{asb['id']}", json={"stamp_status": "draft"})
    assert [s["id"] for s in sub.get("/v1/subportal/plans").json()["sheets"]] == [ifc["id"]]
    assert o.delete(f"/v1/subcontractors/{uid}/jobs/{jid}").status_code in (200, 204)
    assert sub.get("/v1/subportal/plans").json()["sheets"] == []
    assert sub.get(f"/v1/subportal/plans/{ifc['id']}/file").status_code == 404


# ============================================================================= estimate import
CLAUDE_JSON = {"name": "Biloxi Retail Shell", "job_type": "commercial", "client_name": "Back Bay Owner LLC",
               "overhead_pct": 12, "profit_pct": 8, "contingency_pct": 3, "notes": "From Claude",
               "lines": [{"csi_division": "03 30 00", "description": "Slab on grade", "cost_type": "subcontract", "qty": 4800, "uom": "sf", "unit_cost": "$6.85"},
                         {"division": "Division 9", "spec_section": "09 29 00", "name": "Gyp board", "quantity": "9,600", "unit": "SF", "cost": 1.95},
                         {"code": "26", "description": "LED troffers", "quantity": 64, "unit": "EA", "unit_cost": 185, "is_allowance": "yes"},
                         {"description": "Install toilet partitions and accessories", "quantity": 1, "unit": "LS", "unit_cost": 6500},
                         {"csi_division": "77", "description": "Bogus division paint walls", "quantity": 1, "unit_cost": 10},
                         {"csi_division": "05", "description": "Neg", "quantity": -1, "unit_cost": 10},
                         {"csi_division": "05", "description": "Bad qty", "quantity": "lots", "unit_cost": 10},
                         "not a dict"]}


def test_import_claude_json_creates_estimate(client):
    r = client.post("/v1/accounting/estimates/import", json=CLAUDE_JSON)
    j = _ok(r)
    e = j["estimate"]
    assert j["format_detected"] == "json" and j["created"] is True and j["imported_count"] == 5 and j["skipped_count"] == 3
    assert e["title"] == "Biloxi Retail Shell" and e["contract_type"] == "commercial" and e["client_name"] == "Back Bay Owner LLC"
    assert (e["overhead_pct"], e["profit_pct"], e["contingency_pct"]) == (12, 8, 3) and e["estimate_number"].startswith("EST-")
    by = {ln["description"]: ln for ln in e["lines"]}
    assert by["Slab on grade"]["csi_division"] == "03" and by["Slab on grade"]["line_cost"] == 32880.0 and by["Slab on grade"]["unit"] == "SF"
    assert by["Slab on grade"]["cost_type"] == "subcontract"
    assert by["Gyp board"]["csi_division"] == "09" and by["Gyp board"]["quantity"] == 9600 and "09 29 00" in (by["Gyp board"]["notes"] or "")
    assert by["LED troffers"]["is_allowance"] is True and by["LED troffers"]["csi_division"] == "26"
    assert by["Install toilet partitions and accessories"]["csi_division"] == "10"
    assert by["Bogus division paint walls"]["csi_division"] == "09"                   # bad division -> auto-classified
    assert any("auto-classified" in w for w in j["warnings"]) and any("negative" in w for w in j["warnings"])
    assert e["pricing"]["grand_total"] > 0


def test_import_list_json_and_append_replace(client):
    j = _ok(client.post("/v1/accounting/estimates/import", json=[{"csi_division": "03", "description": "Footings", "quantity": 10, "unit_cost": 100}]))
    eid = j["estimate"]["id"]
    assert j["estimate"]["title"] == "Imported Estimate" and j["imported_count"] == 1
    a = _ok(client.post("/v1/accounting/estimates/import", json={"estimate_id": eid, "mode": "append",
                                                                 "lines": [{"csi_division": "04", "description": "CMU", "quantity": 2, "unit_cost": 50}]}))
    assert a["created"] is False and a["estimate"]["id"] == eid and a["estimate"]["line_count"] == 2
    rep = client.post(f"/v1/accounting/estimates/import?estimate_id={eid}&mode=replace",
                      files={"file": ("est.csv", b"division,description,qty,unit,rate\n06,Wood blocking,5,LF,3\n", "text/csv")})
    rj = _ok(rep)
    assert rj["format_detected"] == "csv" and rj["estimate"]["line_count"] == 1 and rj["estimate"]["lines"][0]["csi_division"] == "06"
    assert rj["mode"] == "replace"
    assert client.post("/v1/accounting/estimates/import", json={"estimate_id": 999999, "lines": [{"csi_division": "03", "description": "x"}]}).status_code == 404
    assert client.post("/v1/accounting/estimates/import", json={"mode": "bogus", "lines": [{"csi_division": "03", "description": "x"}]}).status_code == 422
    assert client.post("/v1/accounting/estimates/import", json={"lines": []}).status_code == 422
    assert client.post("/v1/accounting/estimates/import", json={"foo": 1}).status_code == 422
    assert client.post("/v1/accounting/estimates/import", content=b"{bad", headers={"Content-Type": "application/json"}).status_code == 422


def test_import_claude_csv_and_planswift_csv(client):
    csv_text = ("CSI Division,Sub Code,Description,Cost Type,Is Allowance,Quantity,Unit,Unit Cost\n"
                "03,03 30 00,Slab on grade,subcontract,FALSE,\"4,800\",SF,$6.85\n"
                "09 65 00,,LVT flooring allowance,allowance,TRUE,1,LS,\"$18,000.00\"\n"
                "08,,Hollow metal door frames,weird,no,12,EA,240\n")
    j = _ok(client.post("/v1/accounting/estimates/import", data={"name": "CSV Bid", "job_type": "residential"},
                        files={"file": ("claude.csv", csv_text.encode(), "text/csv")}))
    e = j["estimate"]
    assert j["format_detected"] == "csv" and j["imported_count"] == 3 and e["title"] == "CSV Bid" and e["contract_type"] == "residential"
    by = {ln["description"]: ln for ln in e["lines"]}
    assert by["Slab on grade"]["line_cost"] == 32880.0 and by["LVT flooring allowance"]["line_cost"] == 18000.0
    assert by["LVT flooring allowance"]["is_allowance"] is True and by["LVT flooring allowance"]["csi_division"] == "09"
    assert by["Hollow metal door frames"]["cost_type"] == "material" and any("not recognised" in w for w in j["warnings"])
    # PlanSwift-style export: title row, no division column -> auto-classified from the item name; totals row skipped
    ps = ("PlanSwift Takeoff Report - Job 2026-14\n"
          "Name,Qty,Units,Price Each,Cost\n"
          "Interior gypsum board walls,\"2,450.5\",SF,1.85,\"4,533.43\"\n"
          "Concrete sidewalk 4in,320,SF,7.10,2272\n"
          "Electrical receptacles,48,EA,95,4560\n"
          "Total,,,,\"11,365.43\"\n")
    p = _ok(client.post("/v1/accounting/estimates/import", files={"file": ("planswift.csv", ps.encode(), "text/csv")}))
    assert p["imported_count"] == 3 and p["skipped_count"] == 1 and p["format_detected"] == "csv"
    divs = {ln["description"]: ln["csi_division"] for ln in p["estimate"]["lines"]}
    assert divs["Interior gypsum board walls"] == "09" and divs["Electrical receptacles"] == "26"
    assert divs["Concrete sidewalk 4in"] in ("03", "32")
    assert next(ln for ln in p["estimate"]["lines"] if ln["description"].startswith("Interior"))["quantity"] == 2450.5
    assert p["estimate"]["title"] == "Imported - planswift"
    # tab-delimited + JSON-with-content forms
    tsv = "division\tdescription\tqty\tunit_cost\n31\tMass excavation\t500\t12\n"
    assert _ok(client.post("/v1/accounting/estimates/import", files={"file": ("x.tsv", tsv.encode(), "text/plain")}))["imported_count"] == 1
    c = _ok(client.post("/v1/accounting/estimates/import", json={"format": "csv", "content": "code,item,qty,price\n22,Water heater,1,1400\n"}))
    assert c["format_detected"] == "csv" and c["estimate"]["lines"][0]["line_cost"] == 1400.0
    assert client.post("/v1/accounting/estimates/import", files={"file": ("x.csv", b"foo,bar\n1,2\n", "text/csv")}).status_code == 422
    assert client.post("/v1/accounting/estimates/import", files={"file": ("x.csv", b"", "text/csv")}).status_code == 422


def test_import_dxf_takeoff(client):
    ents = (line("A-WALL", 0, 0, 120, 0) + line("A-WALL", 120, 0, 120, 240) +                   # inches: 10 ft + 20 ft
            lwpoly("A-FLOR", [(0, 0), (240, 0), (240, 120), (0, 120)]) +                         # 20 x 10 ft = 200 SF
            insert("A-DOOR", "DOOR-36") * 3 + insert("A-DOOR", "DOOR-72") +
            insert("E-LITE", "TROFFER-2X4") * 5 + line("M-DUCT", 0, 0, 0, 360) +
            "0\nTEXT\n8\nA-ANNO-TEXT\n10\n0\n20\n0\n1\nFLOOR PLAN\n" + "0\nTEXT\n8\nNOTES\n10\n0\n20\n0\n1\nx\n")
    j = _ok(client.post("/v1/accounting/estimates/import", files={"file": ("level1.dxf", dxf(ents, insunits=1), "application/dxf")}))
    assert j["format_detected"] == "dxf" and j["dxf"]["units"] == "inches"
    lines = j["estimate"]["lines"]
    assert all(ln["unit_cost"] == 0 and ln["line_cost"] == 0 for ln in lines)
    wall = next(ln for ln in lines if "[A-WALL]" in ln["description"])
    assert wall["csi_division"] == "09" and wall["unit"] == "LF" and wall["quantity"] == 30.0 and "2 LINE" in wall["description"]
    flor = next(ln for ln in lines if "[A-FLOR]" in ln["description"] and ln["unit"] == "SF")
    assert flor["quantity"] == 200.0 and flor["csi_division"] == "09"
    doors = {ln["description"]: ln for ln in lines if "[A-DOOR]" in ln["description"]}
    assert {ln["quantity"] for ln in doors.values()} == {3.0, 1.0} and all(ln["csi_division"] == "08" and ln["unit"] == "EA" for ln in doors.values())
    lite = next(ln for ln in lines if "[E-LITE]" in ln["description"])
    assert lite["csi_division"] == "26" and lite["quantity"] == 5.0
    duct = next(ln for ln in lines if "[M-DUCT]" in ln["description"])
    assert duct["csi_division"] == "23" and duct["quantity"] == 30.0
    assert not any("ANNO" in ln["description"] or "NOTES" in ln["description"] for ln in lines)
    assert j["skipped_count"] == 2 and any("$0" in w for w in j["warnings"])
    # no $INSUNITS -> feet with a warning; content-sniffed without .dxf extension; old-style POLYLINE/VERTEX
    poly = ("0\nPOLYLINE\n8\nC-PAVE\n66\n1\n70\n1\n" + "".join(f"0\nVERTEX\n8\nC-PAVE\n10\n{x}\n20\n{y}\n" for x, y in ((0, 0), (10, 0), (10, 10), (0, 10)))
            + "0\nSEQEND\n8\nC-PAVE\n")
    k = _ok(client.post("/v1/accounting/estimates/import", files={"file": ("site.txt", dxf(poly, insunits=None), "text/plain")}))
    assert k["format_detected"] == "dxf" and any("INSUNITS" in w for w in k["warnings"])
    pave = next(ln for ln in k["estimate"]["lines"] if ln["unit"] == "SF")
    assert pave["quantity"] == 100.0 and pave["csi_division"] == "32"


@pytest.mark.parametrize("bad", [b"AutoCAD Binary DXF\r\n\x1a\x00" + b"\x00" * 40, b"0\nSECTION\n2\nENTITIES\n0\nLINE\n8\nA\n10\nabc\n20\n0\n11\n1\n21\n1\n0\nENDSEC\n0\nEOF\n",
                                 b"0\nSECTION\n2\nENTITIES\n0\nLINE\n8\nA-WALL\n10\n0\n", b"0\nSECTION\n2\nHEADER\n0\nENDSEC\n0\nEOF\n",
                                 b"garbage\nmore\n0\nSECTION\n", b"0\nSECTION\n2\nENTITIES\n0\nTEXT\n8\nA\n1\nx\n0\nENDSEC\n0\nEOF\n"])
def test_import_corrupt_dxf_422(client, bad):
    r = client.post("/v1/accounting/estimates/import", files={"file": ("bad.dxf", bad, "application/dxf")})
    assert r.status_code == 422, r.text
    assert isinstance(r.json()["detail"], str)


def test_import_templates(client):
    c = client.get("/v1/accounting/estimates/import-template", params={"fmt": "csv"})
    assert c.status_code == 200 and c.headers["content-type"].startswith("text/csv") and "attachment" in c.headers["content-disposition"]
    assert c.text.splitlines()[0] == "csi_division,sub_code,description,cost_type,is_allowance,quantity,unit,unit_cost"
    j = client.get("/v1/accounting/estimates/import-template", params={"fmt": "json"})
    body = json.loads(j.text)
    assert body["job_type"] == "commercial" and len(body["lines"]) >= 4 and {"csi_division", "unit_cost"} <= set(body["lines"][0])
    assert client.get("/v1/accounting/estimates/import-template", params={"fmt": "xml"}).status_code == 422
    # the templates round-trip through the importer
    assert _ok(client.post("/v1/accounting/estimates/import", files={"file": ("t.csv", c.content, "text/csv")}))["imported_count"] == 5
    jj = _ok(client.post("/v1/accounting/estimates/import", files={"file": ("t.json", j.content, "application/json")}))
    assert jj["imported_count"] == 5 and jj["estimate"]["title"].startswith("Calhoun & Co")


def test_import_into_converted_estimate_refused(client):
    j = _ok(client.post("/v1/accounting/estimates/import", json=[{"csi_division": "03", "description": "x", "quantity": 1, "unit_cost": 1}]))
    with _db() as s:
        s.get(m.Estimate, j["estimate"]["id"]).status = "converted"
        s.commit()
    assert client.post("/v1/accounting/estimates/import", json={"estimate_id": j["estimate"]["id"], "lines": [{"csi_division": "03", "description": "y"}]}).status_code == 422


# ============================================================================= permissions / frontend / version
def test_role_permissions_table():
    from backend import auth
    P = auth.ROLE_PERMISSIONS
    for r in ("owner", "pm", "superintendent"):
        assert {"plans.view", "plans.manage", "estimates.import"} <= P[r], r
    assert "plans.view" in P["field"] and not {"plans.manage", "estimates.import"} & P["field"]
    assert {"plans.view", "estimates.import"} <= P["bookkeeper"] and "plans.manage" not in P["bookkeeper"]
    assert not {"plans.view", "plans.manage", "estimates.import"} & P["subcontractor"]
    assert all(p in auth.PERMISSIONS for p in ("plans.view", "plans.manage", "estimates.import"))


def test_frontend_plan_room_wiring():
    html = (FRONTEND / "index.html").read_text()
    assert 'data-tab="plans" data-perm="plans.view"' in html and 'id="tab-plans"' in html and "Plan Room" in html
    for needle in ('id="plKpis"', 'id="plDiscipline"', 'id="plStamp"', 'id="plHistory"', 'id="plUploadForm"', 'id="plList"',
                   'id="plEditForm"', 'id="estImpForm"', 'id="estImpTplCsv"', 'id="estImpTplJson"', 'id="subPlansList"',
                   'accept=".pdf,.dxf,.dwg,.png,.jpg,.jpeg,.webp"'):
        assert needle in html, needle
    assert html.index("/closeout.js") < html.index("/plans.js")
    js = (FRONTEND / "plans.js").read_text()
    assert _top_level_lexical_names(js) == set()
    assert js.lstrip().startswith("/*") and "(function () {" in js and js.rstrip().endswith("})();")
    for ep in ("/plans", "/v1/plans/", "/file", "include_history", "UNSTAMPED", "NOT FOR CONSTRUCTION", "STAMPED", "AS-BUILT"):
        assert ep in js, ep
    est = (FRONTEND / "estimating.js").read_text()
    assert "/v1/accounting/estimates/import" in est and "import-template" in est and _top_level_lexical_names(est) == set()
    sp = (FRONTEND / "subportal.js").read_text()
    assert "/v1/subportal/plans" in sp
    sw = (FRONTEND / "sw.js").read_text()
    assert 'const VERSION = "co-shell-v8.23.0"' in sw and '"/plans.js"' in sw


def test_plan_room_styles_use_theme_variables_defined_in_every_theme():
    css = (FRONTEND / "styles.css").read_text()
    block = css[css.index("/* Phase 22 (v8.7.0)"):]
    assert ".pl-" in block and "var(--" in block and not re.search(r"#[0-9a-fA-F]{3,8}\b", block)
    used = set(re.findall(r"var\((--[a-z0-9-]+)\)", block))
    assert "--r" not in used
    themes = (FRONTEND / "themes.css").read_text()
    parts = [p for p in re.split(r'(?=html\[data-theme=)', themes) if p.startswith("html[data-theme=") and "--bg:" in p]
    assert len(parts) >= 6
    for part in parts:
        for v in used:
            assert v + ":" in part, (part[:30], v)


def test_index_html_ids_unique_after_phase22():
    html = (FRONTEND / "index.html").read_text()
    dupes = [k for k, v in collections.Counter(re.findall(r'\sid="([^"]+)"', html)).items() if v > 1]
    assert dupes == []


def test_new_table_exists(env):
    from sqlalchemy import inspect
    from backend.database import get_engine
    cols = {c["name"] for c in inspect(get_engine()).get_columns("plan_sheets")}
    assert {"id", "company_id", "job_id", "sheet_number", "title", "discipline", "revision_number", "revision_label",
            "stamp_status", "engineer_name", "stamped_date", "file_name", "file_path", "mime_type", "file_size_bytes",
            "is_current", "notes", "uploaded_by", "created_at", "updated_at"} <= cols


def test_version_870(client):
    from backend import __version__
    assert __version__ == "8.23.0" and client.get("/health").json()["version"] == "8.23.0"
    assert 'version = "8.23.0"' in (ROOT / "pyproject.toml").read_text()
