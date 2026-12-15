"""v8.28.0: cost-coding help (CSI MasterFormat only - the company's configured cost codes are the source of truth).

suggest(): description + vendor (+ job) -> CSI division with a short reason and a confidence. Order of evidence:
  1. what a person confirmed before for this vendor (VendorCodeDefault, learned from approvals and Ask AI reclasses),
  2. the app's keyword rules (services/csi.py) and vendor name hints (services/ocr.py),
  3. whether that division is in the job's budget.
Low confidence picks are flagged so a person confirms them. Nothing here changes a record; reclasses go through
operations / accounting (audited) after the person confirms in Ask AI."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models as m
from . import operations as ops
from .csi import classify_text

# Common MasterFormat sections per division (reference only - the app codes to divisions + the job's own sub-codes).
SECTIONS: dict[str, list[tuple[str, str]]] = {
    "01": [("01 50 00", "Temporary facilities and controls (portable toilets, fencing, temp power)"), ("01 54 00", "Construction aids / equipment rental"),
           ("01 74 00", "Cleaning and waste management (dumpsters)"), ("01 31 00", "Project management and supervision")],
    "02": [("02 41 00", "Demolition"), ("02 32 00", "Geotechnical investigations"), ("02 82 00", "Asbestos remediation")],
    "03": [("03 11 00", "Concrete forming"), ("03 21 00", "Reinforcement bars (rebar)"), ("03 30 00", "Cast-in-place concrete (slabs, footings)"),
           ("03 35 00", "Concrete finishing"), ("03 41 00", "Precast structural concrete")],
    "04": [("04 20 00", "Unit masonry (brick, CMU block)"), ("04 22 00", "Concrete unit masonry"), ("04 43 00", "Stone masonry"), ("04 05 13", "Masonry mortar")],
    "05": [("05 12 00", "Structural steel framing"), ("05 21 00", "Steel joists"), ("05 31 00", "Steel decking"),
           ("05 40 00", "Cold-formed metal framing (LOAD-BEARING metal studs, joists, trusses)"), ("05 50 00", "Metal fabrications (rails, stairs)")],
    "06": [("06 10 00", "Rough carpentry (framing lumber, sheathing, blocking)"), ("06 17 53", "Shop-fabricated wood trusses"),
           ("06 20 00", "Finish carpentry (trim)"), ("06 41 00", "Architectural wood casework (cabinets)")],
    "07": [("07 21 00", "Thermal insulation"), ("07 25 00", "Weather barriers / house wrap"), ("07 31 13", "Asphalt shingles"),
           ("07 41 13", "Metal roof panels"), ("07 46 46", "Fiber-cement siding (Hardie)"), ("07 46 33", "Vinyl siding"),
           ("07 52 00", "Modified bituminous / membrane roofing"), ("07 62 00", "Sheet metal flashing and trim, gutters"),
           ("07 92 00", "Joint sealants (caulk)"), ("07 11 00", "Dampproofing / waterproofing")],
    "08": [("08 11 13", "Hollow metal doors and frames"), ("08 14 16", "Flush wood doors"), ("08 33 23", "Overhead coiling doors"),
           ("08 41 13", "Aluminum-framed storefronts"), ("08 51 13", "Aluminum windows"), ("08 53 13", "Vinyl windows"),
           ("08 56 00", "Impact / hurricane windows and shutters"), ("08 71 00", "Door hardware"), ("08 80 00", "Glazing")],
    "09": [("09 21 16", "Gypsum board (drywall)"), ("09 22 16", "Non-structural metal framing (interior metal studs)"),
           ("09 30 00", "Tiling"), ("09 51 13", "Acoustical panel ceilings"), ("09 65 00", "Resilient flooring (LVP, VCT)"),
           ("09 68 00", "Carpeting"), ("09 91 00", "Painting"), ("09 64 00", "Wood flooring")],
    "10": [("10 14 00", "Signage"), ("10 21 13", "Toilet compartments"), ("10 28 00", "Toilet / bath accessories"), ("10 44 00", "Fire extinguishers")],
    "11": [("11 31 00", "Residential appliances"), ("11 40 00", "Food service equipment")],
    "12": [("12 35 30", "Residential casework"), ("12 36 00", "Countertops"), ("12 21 00", "Window blinds")],
    "13": [("13 34 19", "Metal building systems (pre-engineered)"), ("13 11 00", "Swimming pools")],
    "14": [("14 20 00", "Elevators"), ("14 42 00", "Wheelchair lifts")],
    "21": [("21 13 13", "Wet-pipe sprinkler systems"), ("21 11 00", "Facility fire-suppression water service")],
    "22": [("22 11 00", "Facility water distribution"), ("22 13 00", "Sanitary sewerage (in-building)"), ("22 33 00", "Water heaters"),
           ("22 40 00", "Plumbing fixtures")],
    "23": [("23 31 00", "HVAC ducts"), ("23 81 26", "Split-system air conditioners"), ("23 34 00", "HVAC fans"), ("23 09 00", "HVAC controls")],
    "25": [("25 50 00", "Integrated automation / building controls")],
    "26": [("26 05 00", "Electrical basics (wire, conduit)"), ("26 24 16", "Panelboards"), ("26 27 26", "Wiring devices"),
           ("26 32 13", "Generators"), ("26 51 00", "Interior lighting"), ("26 56 00", "Exterior lighting")],
    "27": [("27 10 00", "Structured cabling (data)"), ("27 41 00", "Audio-video systems")],
    "28": [("28 31 00", "Fire detection and alarm"), ("28 13 00", "Access control"), ("28 23 00", "Video surveillance")],
    "31": [("31 10 00", "Site clearing"), ("31 23 00", "Excavation and fill"), ("31 25 00", "Erosion and sedimentation controls (silt fence)"),
           ("31 31 16", "Termite control"), ("31 62 00", "Driven piles (coastal pilings)")],
    "32": [("32 12 16", "Asphalt paving"), ("32 13 13", "Concrete paving / sidewalks / drives"), ("32 31 00", "Fences and gates"),
           ("32 90 00", "Planting / landscaping / sod")],
    "33": [("33 10 00", "Water utilities (site water lines, taps)"), ("33 30 00", "Sanitary sewerage utilities"),
           ("33 40 00", "Storm drainage utilities"), ("33 71 00", "Electrical utility service")],
}

VENDOR_TRADES: list[tuple[str, str, str]] = [            # (pattern, division, why) - extra Gulf Coast trade hints
    (r"fire protection|sprinkler", "21", "fire sprinkler contractor"), (r"fire alarm|alarm|security", "28", "alarm / security"),
    (r"electric", "26", "electrical"), (r"plumb", "22", "plumbing"), (r"hvac|heating|cooling|air cond|mechanical", "23", "HVAC / mechanical"),
    (r"roof", "07", "roofing"), (r"siding|hardie|gutter|insulation|waterproof", "07", "envelope / siding / insulation"),
    (r"glass|glazing|storefront|window|door", "08", "openings"), (r"drywall|paint|tile|floor|carpet|acoustic", "09", "finishes"),
    (r"lumber|truss|millwork|building supply|home depot|lowe'?s|84 lumber|ply", "06", "lumber / building supply"),
    (r"ready[- ]?mix|concrete|rebar|pump", "03", "concrete"), (r"masonry|brick|block|stone", "04", "masonry"),
    (r"steel|iron|metal build|weld", "05", "metals"), (r"dirt|excavat|grading|site ?work|piling|pile", "31", "earthwork / piling"),
    (r"paving|asphalt|fence|landscap|sod", "32", "exterior improvements"), (r"utility|water|sewer|septic|drain", "33", "utilities"),
    (r"rental|sunbelt|united rentals|dumpster|waste|porta|portable toilet|fuel|gas station|chevron|shell|exxon|valero|circle k|murphy",
     "01", "general requirements (rentals, fuel, dumpsters, temp facilities)"),
    (r"cabinet|counter", "12", "casework / countertops"), (r"appliance", "11", "appliances"), (r"elevator", "14", "conveying"),
    (r"low voltage|data|cabling|av ", "27", "communications"),
]


SPECIAL: list[tuple[str, str, float, str]] = [   # phrases the general keyword rules get wrong
    (r"(interior|non[- ]?load|partition|drywall|ceiling|furring|track).{0,40}metal stud|metal stud.{0,40}(interior|partition|drywall|non[- ]?load)",
     "09", 7, "interior / non-load-bearing metal studs are 09 22 16 (with the drywall)"),
    (r"(load[- ]?bearing|structural|cold[- ]?formed).{0,30}(stud|framing|joist|truss)", "05", 7,
     "load-bearing cold-formed metal framing is 05 40 00"),
    (r"hardie|fiber[- ]?cement|lp smart ?side", "07", 5, "fiber-cement siding is 07 46 46"),
    (r"dumpster|roll[- ]?off|porta[- ]?(john|potty)|portable toilet", "01", 5, "dumpsters / portable toilets are general requirements (01)"),
    (r"storefront|curtain ?wall|impact window|hurricane shutter", "08", 5, "storefronts / impact openings are 08"),
    (r"piling|pile driv|driven pile", "31", 5, "driven piles are 31 62 00"),
]


def vendor_key(v: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(v or "").lower()).strip()[:200]


def active_codes(session: Session, cid: int) -> dict[str, str]:
    return {c["code"]: c["title"] for c in ops.list_cost_codes(session, cid) if c["active"]}


def learned(session: Session, cid: int, vendor: str) -> Optional[m.VendorCodeDefault]:
    k = vendor_key(vendor)
    if not k:
        return None
    return session.scalar(select(m.VendorCodeDefault).where(m.VendorCodeDefault.company_id == cid, m.VendorCodeDefault.vendor_key == k))


def learn(session: Session, cid: int, vendor: str, csi_code: str, who: str) -> None:
    """Remember the division a person confirmed for this vendor (suggestion only, never applied silently)."""
    k = vendor_key(vendor)
    if not k or not csi_code:
        return
    row = learned(session, cid, vendor)
    if row is None:
        session.add(m.VendorCodeDefault(company_id=cid, vendor_key=k, vendor_name=str(vendor)[:200], csi_code=str(csi_code)[:2],
                                        confirmations=1, last_by=(who or "")[:120]))
    elif row.csi_code == csi_code:
        row.confirmations = (row.confirmations or 0) + 1
        row.last_by, row.updated_at = (who or "")[:120], datetime.now(timezone.utc)
    else:                                                   # a person picked a different code: start over with it
        row.csi_code, row.confirmations, row.last_by = str(csi_code)[:2], 1, (who or "")[:120]
        row.updated_at = datetime.now(timezone.utc)
    session.flush()


def suggest(session: Session, cid: int, description: str = "", vendor: str = "", job_id: Optional[int] = None) -> dict:
    codes = active_codes(session, cid)
    budget = {}
    if job_id:
        try:
            budget = {b["code"]: b for b in ops.budget_codes(session, cid, int(job_id))}
        except ops.ServiceError:
            budget = {}
    cands: dict[str, dict] = {}

    def add(code: str, score: float, why: str):
        if code not in codes:
            return
        c = cands.setdefault(code, {"score": 0.0, "why": []})
        c["score"] += score
        c["why"].append(why)
    lr = learned(session, cid, vendor) if vendor else None
    if lr is not None:
        add(lr.csi_code, 6 + min(lr.confirmations or 1, 5), f"you confirmed {lr.csi_code} for {lr.vendor_name} "
            f"{lr.confirmations} time{'s' if (lr.confirmations or 1) != 1 else ''} before")
    text = f"{description or ''} {vendor or ''}".strip()
    for pat, code, score, why in SPECIAL:
        if text and re.search(pat, text, re.I):
            add(code, score, why)
    if text:
        r = classify_text(text, use_ai=False)
        if r.get("csi_division") and r.get("confidence") in ("high", "medium"):
            add(r["csi_division"], 5 if r["confidence"] == "high" else 3, f"the words in the description point to {r['csi_division']}")
    for pat, code, why in VENDOR_TRADES:
        if vendor and re.search(pat, vendor, re.I):
            add(code, 3, f"vendor looks like {why}")
        elif description and re.search(pat, description, re.I):
            add(code, 1.5, f"description mentions {why}")
    for code in list(cands):
        if code in budget:
            cands[code]["score"] += 1
            cands[code]["why"].append("it is in this job's budget")
    ranked = sorted(cands.items(), key=lambda kv: -kv[1]["score"])
    if not ranked:
        return {"csi_code": None, "title": None, "confidence": "low", "needs_confirmation": True,
                "reason": "Nothing in the description or vendor points to a division - please pick one.",
                "alternatives": [], "in_budget": False, "sections": [], "source": "company cost codes"}
    top, info = ranked[0]
    second = ranked[1][1]["score"] if len(ranked) > 1 else 0
    conf = "high" if info["score"] >= 7 and info["score"] - second >= 3 else ("medium" if info["score"] >= 3.5 else "low")
    return {"csi_code": top, "title": codes.get(top), "label": f"{top} {codes.get(top, '')}", "confidence": conf,
            "needs_confirmation": conf != "high", "reason": "; ".join(dict.fromkeys(info["why"])),
            "in_budget": top in budget if budget else None,
            "alternatives": [{"csi_code": c, "title": codes.get(c), "why": "; ".join(dict.fromkeys(i["why"]))} for c, i in ranked[1:4]],
            "sections": [{"section": s, "title": t} for s, t in SECTIONS.get(top, [])][:6], "source": "company cost codes"}


def review_job(session: Session, cid: int, job_id: int, limit: int = 60) -> dict:
    """Possible miscodes on a job: receipts / bills, timesheets and commitments whose code disagrees with a confident
    suggestion, or whose division is not in the job's budget. Read only."""
    job = ops.get_job(session, cid, job_id)
    budget = {b["code"] for b in ops.budget_codes(session, cid, job.id)}
    out = []

    def check(kind: str, rid: int, cur: str, desc: str, vendor: str, amount: float, status: str):
        s = suggest(session, cid, desc, vendor, job.id)
        reasons = []
        if s["csi_code"] and s["csi_code"] != cur and s["confidence"] in ("high", "medium"):
            reasons.append(f"looks like {s['label']} ({s['reason']})")
        if budget and cur not in budget:
            reasons.append(f"{cur} is not in this job's budget")
        if reasons:
            out.append({"kind": kind, "id": rid, "current": cur, "suggested": s["csi_code"] if s["csi_code"] != cur else None,
                        "confidence": s["confidence"], "description": (desc or "")[:160], "vendor": vendor, "amount": amount,
                        "status": status, "why": "; ".join(reasons)})
    for r in session.scalars(select(m.Receipt).where(m.Receipt.company_id == cid, m.Receipt.job_id == job.id,
                                                     m.Receipt.status != "flagged").order_by(m.Receipt.id.desc()).limit(400)):
        check("receipt", r.id, r.csi_code, r.description or "", r.vendor or "", float(r.amount or 0), r.status)
    for t in session.scalars(select(m.TimesheetEntry).where(m.TimesheetEntry.company_id == cid, m.TimesheetEntry.job_id == job.id,
                                                            m.TimesheetEntry.status != "flagged").order_by(m.TimesheetEntry.id.desc()).limit(400)):
        check("timesheet", t.id, t.csi_code, t.notes or "", "", float((t.regular_hours or 0) + (t.overtime_hours or 0)), t.status)
    for c in session.scalars(select(m.Commitment).where(m.Commitment.company_id == cid, m.Commitment.job_id == job.id,
                                                        m.Commitment.status != "void")):
        check("commitment", c.id, c.csi_division, c.description or "", c.vendor_name or "", float(c.original_amount or 0), c.status)
    out.sort(key=lambda x: (0 if x["suggested"] else 1, -abs(x["amount"] or 0)))
    return {"job": {"id": job.id, "job_number": job.job_number, "name": job.name}, "possible_miscodes": out[:limit],
            "count": len(out), "budget_codes": sorted(budget),
            "note": "Suggestions only. A reclass changes the record's cost code after you confirm, and is in the audit log."}


def reclass(session: Session, cid: int, kind: str, rid: int, new_code: str, who: str, channel: str = "ai") -> dict:
    """Change one record's CSI division through the normal service paths (audited), and learn the vendor default."""
    from . import accounting as acct
    new = ops.require_cost_code(session, cid, new_code)
    if kind == "receipt":
        r = ops.get_receipt(session, cid, rid)
        change = ops._apply_csi_override(session, cid, r, "receipt", new, who, channel)
        learn(session, cid, r.vendor, new, who)
        return {"kind": kind, "id": r.id, "change": change, "vendor": r.vendor}
    if kind == "timesheet":
        t = ops.get_timesheet(session, cid, rid)
        change = ops._apply_csi_override(session, cid, t, "timesheet", new, who, channel)
        if change:
            for punch in session.scalars(select(m.TimePunch).where(m.TimePunch.timesheet_id == t.id)):
                punch.csi_division, punch.csi_confidence = t.csi_code, "manual"
        return {"kind": kind, "id": t.id, "change": change}
    if kind == "commitment":
        c = acct.get_commitment(session, cid, rid)
        old = c.csi_division
        acct.update_commitment(session, cid, rid, {"csi_division": new}, who, channel)
        learn(session, cid, c.vendor_name, new, who)
        return {"kind": kind, "id": c.id, "change": {"from": old, "to": new} if old != new else None, "vendor": c.vendor_name}
    if kind == "cost_entry":
        e = acct.get_cost_entry(session, cid, rid)
        old = e.division_code
        acct.update_cost_entry(session, cid, rid, {"division_code": new}, who, channel)
        return {"kind": kind, "id": e.id, "change": {"from": old, "to": new} if old != new else None}
    raise ops.ValidationError("kind must be receipt, timesheet, commitment or cost_entry")
