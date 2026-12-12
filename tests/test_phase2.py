"""Phase 2: receipt OCR + Setup (jobs, budget lines, crew) + MCP scan tool."""
import asyncio
import io
import json
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

from backend.services import ocr
from tests.conftest import division

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "gulf_coast_lumber_receipt.png"
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
needs_tesseract = pytest.mark.skipif(ocr.tesseract_info() is None, reason="tesseract not installed")


def _receipt_png(lines: list[str]) -> bytes:
    f = ImageFont.truetype(FONT, 26)
    img = Image.new("RGB", (760, 60 + 40 * len(lines)), "white")
    d = ImageDraw.Draw(img)
    for i, line in enumerate(lines):
        d.text((40, 30 + 40 * i), line, fill="black", font=f)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


# ----------------------------------------------------------------------------- OCR end-to-end
@needs_tesseract
def test_scan_endpoint_reads_sample_lumber_receipt(client):
    r = client.post("/v1/receipts/scan", files={"file": ("receipt.png", FIXTURE.read_bytes(), "image/png")})
    assert r.status_code == 200, r.text
    s = r.json()
    assert s["engine"].startswith("tesseract")
    assert s["vendor"] == "Gulf Coast Lumber & Supply"
    assert s["receipt_date"] == "2026-12-09"
    assert s["amount"] == 749.65 and s["subtotal"] == 700.61 and s["tax"] == 49.04   # total, not subtotal
    assert s["totals_consistent"] is True and s["amount_source"] == "total line"
    assert s["suggested_csi_code"] == "06" and s["suggested_csi_name"] == "Wood, Plastics, and Composites"
    assert s["confidence"] == "high"
    assert "PLYWOOD" in s["description"].upper() and "STUD" in s["description"].upper()
    assert "GULF COAST LUMBER" in s["raw_text"].upper()
    # nothing was saved
    assert not [x for x in client.get("/v1/receipts").json() if x["vendor"] == s["vendor"]]


@needs_tesseract
def test_scan_then_submit_flow_posts_to_costing(client, seeded):
    s = client.post("/v1/receipts/scan", files={"file": ("r.png", FIXTURE.read_bytes(), "image/png")}).json()
    jid = seeded["ocean_springs_job_id"]
    before = division(client.get(f"/v1/jobs/{jid}/costing").json(), s["suggested_csi_code"])
    r = client.post("/v1/receipts", data={"job_id": jid, "csi_code": s["suggested_csi_code"], "vendor": s["vendor"],
                                          "amount": str(s["amount"]), "receipt_date": s["receipt_date"],
                                          "submitted_by": "Luis Ortega", "description": s["description"]},
                    files={"file": ("r.png", FIXTURE.read_bytes(), "image/png")})
    assert r.status_code == 201 and r.json()["has_file"]
    after = division(client.get(f"/v1/jobs/{jid}/costing").json(), "06")
    assert round(after["actual_materials"]["pending"] - before["actual_materials"]["pending"], 2) == 749.65


@needs_tesseract
def test_scan_electrical_receipt_suggests_26(client):
    png = _receipt_png(["COAST ELECTRIC SUPPLY", "880 Division St, Biloxi, MS", "12/03/2026 10:15",
                        "12-2 ROMEX NM-B 250FT        2  198.00", "20A SINGLE POLE BREAKER     6   53.94",
                        "1/2 EMT CONDUIT 10FT        20  84.60", "SUBTOTAL                     336.54",
                        "TAX                           23.56", "AMOUNT DUE                   360.10"])
    s = client.post("/v1/receipts/scan", files={"file": ("e.png", png, "image/png")}).json()
    assert s["suggested_csi_code"] == "26" and s["amount"] == 360.10 and s["receipt_date"] == "2026-12-03"
    assert s["vendor"] == "Coast Electric Supply"


def test_scan_rejects_pdf_and_garbage(client):
    assert client.post("/v1/receipts/scan", files={"file": ("r.pdf", b"%PDF-1.4", "application/pdf")}).status_code == 422
    assert client.post("/v1/receipts/scan", files={"file": ("x.png", b"not an image", "image/png")}).status_code == 422
    assert client.post("/v1/receipts/scan").status_code == 422


# ----------------------------------------------------------------------------- parser units
@pytest.mark.parametrize("items,code", [
    ("3/4 PEX PIPE 100FT  89.00\n1/2 PVC ELBOW  12.40\nSHARKBITE COUPLING 23.10", "22"),
    ("12-2 ROMEX 250FT 99.00\n20A BREAKER 8.99\nGFCI RECEPTACLE 19.97", "26"),
    ("1/2 SHEETROCK 4X8  14.20\nJOINT COMPOUND 5GAL 18.98\nINTERIOR PAINT 5GAL 189.00", "09"),
    ("CONCRETE 80LB BAG  6.48\n#4 REBAR 20FT 14.97\nWIRE MESH 32.00", "03"),
    ("FLEX DUCT 8IN 25FT 42.00\nSUPPLY REGISTER 6X10 9.48\nDUCT TAPE 7.98", "23"),
    ("UNLEADED FUEL 18.2 GAL  58.42", "01"),
    ("ARCH SHINGLES BUNDLE 38.50\nSYNTHETIC UNDERLAYMENT 99.00\nDRIP EDGE 10FT 8.25", "07"),
    ("MISC 4.00", "01"),
])
def test_csi_keyword_mapping(items, code):
    p = ocr.parse_receipt_text("SOME STORE\n12/01/2026\n" + items + "\nTOTAL 100.00")
    assert p["suggested_csi_code"] == code


def test_total_preferred_over_subtotal_and_fallbacks():
    p = ocr.parse_receipt_text("ACME SUPPLY\nSUBTOTAL 90.00\nTAX 6.30\nTOTAL 96.30\nCASH 100.00\nCHANGE 3.70")
    assert p["amount"] == 96.30 and p["totals_consistent"]
    p = ocr.parse_receipt_text("ACME SUPPLY\nTOTAL 50.00\nAMOUNT DUE 53.50")
    assert p["amount"] == 53.50
    p = ocr.parse_receipt_text("ACME SUPPLY\nSUBTOTAL 90.00\nTAX 6.30")
    assert p["amount"] == 96.30 and p["amount_source"] == "subtotal + tax"
    p = ocr.parse_receipt_text("ACME SUPPLY\nSUBTOTAL 90.00\nTAX 6.30\nTOTAL 99.99")
    assert p["totals_consistent"] is False and p["confidence"] != "high" and p["warnings"]


@pytest.mark.parametrize("line,iso", [("Date: 12/09/2026", "2026-12-09"), ("12-09-26 08:01", "2026-12-09"),
                                      ("2026-12-09", "2026-12-09"), ("Dec 9, 2026", "2026-12-09"),
                                      ("December 09 2026", "2026-12-09")])
def test_date_formats(line, iso):
    assert ocr.parse_receipt_text("STORE NAME\n" + line + "\nTOTAL 1.00")["receipt_date"] == iso


def test_vendor_skips_address_and_phone():
    p = ocr.parse_receipt_text("*** RECEIPT ***\n1420 Pass Road\n(228) 555-0142\nBAYOU HARDWARE\nTOTAL 5.00")
    assert p["vendor"] == "Bayou Hardware"


# ----------------------------------------------------------------------------- vision hook
@needs_tesseract
def test_vision_provider_misconfigured_falls_back_to_local(monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_VISION_PROVIDER", "openai")
    monkeypatch.delenv("CONTRACTOR_OPS_VISION_API_KEY", raising=False)
    s = ocr.scan_receipt(FIXTURE.read_bytes(), "image/png")
    assert s["engine"].startswith("tesseract") and any("Vision provider failed" in w for w in s["warnings"])
    assert s["amount"] == 749.65


def test_vision_provider_used_when_configured(monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_VISION_PROVIDER", "xai")
    monkeypatch.setenv("CONTRACTOR_OPS_VISION_API_KEY", "test-key")
    monkeypatch.setenv("CONTRACTOR_OPS_VISION_MODEL", "test-vision-model")
    calls = {}

    def fake_post(url, body, headers, timeout=60):
        calls.update(url=url, model=body["model"], auth=headers.get("Authorization"))
        content = json.dumps({"vendor": "Coastal Plumbing Supply", "receipt_date": "2026-12-04", "subtotal": 100,
                              "tax": 7, "total": 107, "line_items": ["3/4 PEX pipe", "PVC fittings"]})
        return {"choices": [{"message": {"content": content}}]}
    monkeypatch.setattr(ocr, "_post_json", fake_post)
    s = ocr.scan_receipt(FIXTURE.read_bytes(), "image/png")
    assert calls["url"] == "https://api.x.ai/v1/chat/completions" and calls["auth"] == "Bearer test-key"
    assert s["engine"] == "vision:xai:test-vision-model" and s["amount"] == 107 and s["suggested_csi_code"] == "22"


# ----------------------------------------------------------------------------- setup: jobs & budget lines
def test_budget_line_edit_delete_and_isolation(client, seeded):
    jid = seeded["biloxi_job_id"]
    lines = client.get(f"/v1/jobs/{jid}/budget-lines").json()
    l02 = next(l for l in lines if l["csi_code"] == "02")
    r = client.patch(f"/v1/jobs/{jid}/budget-lines/{l02['id']}", json={"budget_amount": "12,500", "description": "Demo (revised)"})
    assert r.status_code == 422          # decimal field rejects commas at schema level
    r = client.patch(f"/v1/jobs/{jid}/budget-lines/{l02['id']}", json={"budget_amount": 12500, "description": "Demo (revised)"})
    assert r.status_code == 200 and r.json()["budget_amount"] == 12500.0
    d02 = division(client.get(f"/v1/jobs/{jid}/costing").json(), "02")
    assert d02["budget"] == 12500.0 and d02["alert"] == "ok"          # 10,010.50 / 12,500 = 80%
    assert client.patch(f"/v1/jobs/{jid}/budget-lines/{l02['id']}", json={"csi_code": "15"}).status_code == 422
    moved = client.patch(f"/v1/jobs/{jid}/budget-lines/{l02['id']}", json={"csi_code": "Division 31"}).json()
    assert moved["csi_code"] == "31"
    # wrong job id for that line -> 404
    assert client.patch(f"/v1/jobs/{seeded['ocean_springs_job_id']}/budget-lines/{l02['id']}",
                        json={"budget_amount": 1}).status_code == 404
    # other company cannot touch it
    b = client.post("/v1/companies", json={"name": "Other Co"}).json()
    hb = {"X-Company-Id": str(b["id"])}
    assert client.patch(f"/v1/jobs/{jid}/budget-lines/{l02['id']}", headers=hb, json={"budget_amount": 1}).status_code == 404
    assert client.delete(f"/v1/jobs/{jid}/budget-lines/{l02['id']}", headers=hb).status_code == 404
    d = client.delete(f"/v1/jobs/{jid}/budget-lines/{l02['id']}")
    assert d.status_code == 200 and d.json()["deleted"]
    assert l02["id"] not in [l["id"] for l in client.get(f"/v1/jobs/{jid}/budget-lines").json()]
    acts = [a["action"] for a in client.get("/v1/audit-log").json()]
    assert "budget_line.update" in acts and "budget_line.delete" in acts


def test_job_create_and_edit_from_setup(client):
    j = client.post("/v1/jobs", json={"job_number": "2611", "name": "Gulfport Office Renovation", "client_name": "Client",
                                      "city_state": "Gulfport, MS", "project_type": "residential",
                                      "pre_tax_contract_amount": 85000, "status": "bidding"}).json()
    assert j["ms_contractors_tax"] == 0
    j = client.patch(f"/v1/jobs/{j['id']}", json={"project_type": "commercial", "status": "active", "jobtread_job_id": None}).json()
    assert j["ms_contractors_tax"] == 3082.90 and j["total_contract_amount"] == 88082.90 and j["status"] == "active"
    j = client.patch(f"/v1/jobs/{j['id']}", json={"pre_tax_contract_amount": 10000}).json()
    assert j["ms_contractors_tax"] == 0


# ----------------------------------------------------------------------------- setup: crew
def test_crew_edit_preserves_timesheet_snapshots(client, seeded):
    jid = seeded["ocean_springs_job_id"]
    e = client.post("/v1/employees", json={"name": "New Hire", "role": "field", "burdened_hourly_rate": 30}).json()
    old = client.post("/v1/timesheets", json={"job_id": jid, "csi_code": "06", "employee_id": e["id"],
                                              "work_date": "2026-12-08", "regular_hours": 8, "overtime_hours": 2}).json()
    assert old["labor_cost"] == 330.0
    upd = client.patch(f"/v1/employees/{e['id']}", json={"burdened_hourly_rate": 36, "role": "superintendent",
                                                         "overtime_multiplier": 2}).json()
    assert upd["burdened_hourly_rate"] == 36.0 and upd["role"] == "superintendent" and upd["overtime_multiplier"] == 2.0
    again = next(t for t in client.get(f"/v1/timesheets?employee_id={e['id']}").json() if t["id"] == old["id"])
    assert again["labor_cost"] == 330.0 and again["hourly_rate_snapshot"] == 30.0 and again["overtime_multiplier_snapshot"] == 1.5
    new = client.post("/v1/timesheets", json={"job_id": jid, "csi_code": "06", "employee_id": e["id"],
                                              "work_date": "2026-12-10", "regular_hours": 8, "overtime_hours": 2}).json()
    assert new["labor_cost"] == 8 * 36 + 2 * 36 * 2 == 432.0
    # approving the old entry after the raise still uses the old snapshot
    ok = client.post(f"/v1/timesheets/{old['id']}/status", json={"status": "approved"}).json()
    assert ok["labor_cost"] == 330.0
    # deactivate
    client.patch(f"/v1/employees/{e['id']}", json={"active": False})
    assert e["id"] not in [x["id"] for x in client.get("/v1/employees?active_only=true").json()]
    assert e["id"] in [x["id"] for x in client.get("/v1/employees").json()]
    assert client.post("/v1/timesheets", json={"job_id": jid, "csi_code": "06", "employee_id": e["id"],
                                               "work_date": "2026-12-11", "regular_hours": 8}).status_code == 422
    client.patch(f"/v1/employees/{e['id']}", json={"active": True})
    assert e["id"] in [x["id"] for x in client.get("/v1/employees?active_only=true").json()]
    assert client.patch(f"/v1/employees/{e['id']}", json={"overtime_multiplier": 5}).status_code == 422
    assert client.patch(f"/v1/employees/{e['id']}", json={"name": "  "}).status_code == 422
    other = client.post("/v1/companies", json={"name": "Other"}).json()
    assert client.patch(f"/v1/employees/{e['id']}", headers={"X-Company-Id": str(other["id"])},
                        json={"burdened_hourly_rate": 1}).status_code == 404
    log = [a for a in client.get("/v1/audit-log").json() if a["action"] == "employee.update"]
    assert log and log[-1]["detail"]["before"]["burdened_hourly_rate"] == 30.0


# ----------------------------------------------------------------------------- UI + health + MCP
def test_ui_has_setup_and_scan(client):
    html = client.get("/").text
    assert 'data-tab="setup"' in html and 'id="tab-setup"' in html and 'id="scanStatus"' in html
    assert "newJobForm" in html and "newCrewForm" in html and "linesTable" in html
    assert client.get("/setup.js").status_code == 200
    assert "/v1/receipts/scan" in client.get("/app.js").text


def test_health_reports_ocr(client):
    h = client.get("/health").json()
    assert h["vision_provider"] is None
    if ocr.tesseract_info():
        assert h["ocr_engine"].startswith("tesseract")


@needs_tesseract
def test_mcp_scan_receipt_photo_and_attach(seeded):
    from mcp import Client

    from mcp_server import server
    from tests.test_mcp import payload

    async def run():
        async with Client(server.mcp) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            assert "scan_receipt_photo" in names
            s = payload(await c.call_tool("scan_receipt_photo", {"file_path": str(FIXTURE)}))
            assert s["vendor"] == "Gulf Coast Lumber & Supply" and s["amount"] == 749.65
            assert s["suggested_csi_code"] == "06" and s["receipt_date"] == "2026-12-09"
            r = payload(await c.call_tool("log_receipt", {
                "job_id": seeded["biloxi_job_id"], "csi_code": s["suggested_csi_code"], "vendor": s["vendor"],
                "amount": s["amount"], "receipt_date": s["receipt_date"], "description": s["description"],
                "attach_file_path": str(FIXTURE)}))
            assert r["has_file"] and r["amount"] == 749.65
            bad = (await c.call_tool("scan_receipt_photo", {"file_path": "/nonexistent.png"})).model_dump(by_alias=True)
            assert bad["isError"]
    asyncio.run(run())
