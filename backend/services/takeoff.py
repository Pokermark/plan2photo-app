"""Phase 36 (v8.20.0): PlanSwift-style on-screen takeoff.

Plan PDFs (Plan Room sheets or PDF files on the job) are drawn in the browser with pdf.js; this module keeps the math and the
records. Every point is stored in PDF page units (1/72 inch) on the unrotated page at scale 1, origin top-left - the same
space pdf.js uses at scale 1 - so the scale is simply feet per page unit:
  standard scale  1/4" = 1'-0"  -> 4 ft per paper inch -> 4 / 72 ft per unit
  calibrated      a known dimension of D feet drawn d units long -> D / d ft per unit
Length = sum of segment lengths x scale; area = shoelace area x scale^2 minus cut-outs; count = markers; wall area = length x
height. Assemblies turn one measurement into several estimate items with plain default factors the office can edit. Costs are
never invented: an item's unit cost is blank unless someone types it or the same item / unit already has a price on an earlier
estimate line of this company (the source is shown). Send to Estimate upserts lines by a takeoff key, so re-sending updates
instead of duplicating; Mississippi contractor's tax stays with the estimate's own rules (commercial over $10,000 only).
"""
from __future__ import annotations

import csv
import io
import math
import re
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models as m
from . import operations as ops
from .operations import ConflictError, NotFoundError, ValidationError, audit

PT_PER_IN = 72.0
KINDS = ("linear", "area", "count", "wall")
KIND_UNIT = {"linear": "LF", "area": "SF", "count": "EA", "wall": "SF"}
UNITS = ("LF", "SF", "SY", "CY", "SQ", "EA", "HR", "GAL", "TON", "LS")
COST_TYPES = ("material", "labor", "subcontract", "equipment")
KEY_PREFIX = "tk:"
COLORS = ("#e6194b", "#3cb44b", "#4363d8", "#f58231", "#911eb4", "#46a3a3", "#f032e6", "#9a6324", "#808000", "#000075")
USD = "$"

# Standard scales: ft of real world per inch on paper
STANDARD_SCALES: dict[str, tuple[str, float]] = {
    "arch_1_16": ('1/16" = 1\'-0"', 16.0), "arch_3_32": ('3/32" = 1\'-0"', 32.0 / 3), "arch_1_8": ('1/8" = 1\'-0"', 8.0),
    "arch_3_16": ('3/16" = 1\'-0"', 16.0 / 3), "arch_1_4": ('1/4" = 1\'-0"', 4.0), "arch_3_8": ('3/8" = 1\'-0"', 8.0 / 3),
    "arch_1_2": ('1/2" = 1\'-0"', 2.0), "arch_3_4": ('3/4" = 1\'-0"', 4.0 / 3), "arch_1": ('1" = 1\'-0"', 1.0),
    "arch_1_1_2": ('1-1/2" = 1\'-0"', 2.0 / 3), "arch_3": ('3" = 1\'-0"', 1.0 / 3),
    "eng_10": ("1\" = 10'", 10.0), "eng_20": ("1\" = 20'", 20.0), "eng_30": ("1\" = 30'", 30.0), "eng_40": ("1\" = 40'", 40.0),
    "eng_50": ("1\" = 50'", 50.0), "eng_60": ("1\" = 60'", 60.0), "eng_100": ("1\" = 100'", 100.0),
}

# Starter assembly library. Factors are plain DEFAULTS (shown with their note) for the office to edit; no prices anywhere.
STARTER_ASSEMBLIES: list[dict] = [
    {"name": "Wood stud wall (2x4 @ 16 in. o.c., drywall both sides)", "measure_kind": "wall",
     "description": "Draw the wall run; the wall height on the takeoff item gives the wall area.",
     "components": [
         {"key": "studs", "name": "2x4 studs @ 16 in. o.c.", "csi_division": "06", "cost_type": "material", "unit": "EA", "basis": "lf", "factor": 0.75, "waste_pct": 10, "note": "12 in. / 16 in. = 0.75 stud per LF; add corners, ends and openings by hand"},
         {"key": "plates", "name": "2x4 plates (1 bottom + 2 top)", "csi_division": "06", "cost_type": "material", "unit": "LF", "basis": "lf", "factor": 3.0, "waste_pct": 10, "note": "3 LF of plate per LF of wall"},
         {"key": "drywall", "name": "1/2 in. gypsum board, both sides", "csi_division": "09", "cost_type": "material", "unit": "SF", "basis": "sf", "factor": 2.0, "waste_pct": 12, "note": "2 SF of board per SF of wall (both faces)"},
         {"key": "tape_mud", "name": "Tape, mud and finish (SF of board)", "csi_division": "09", "cost_type": "material", "unit": "SF", "basis": "sf", "factor": 2.0, "waste_pct": 0, "note": "finish both faces"},
         {"key": "framing_labor", "name": "Framing labor", "csi_division": "06", "cost_type": "labor", "unit": "HR", "basis": "sf", "factor": 0.02, "waste_pct": 0, "note": "DEFAULT 0.02 hr per SF of wall - set your crew's rate"},
         {"key": "drywall_labor", "name": "Drywall hang + finish labor", "csi_division": "09", "cost_type": "labor", "unit": "HR", "basis": "sf", "factor": 0.034, "waste_pct": 0, "note": "DEFAULT 0.017 hr per SF of board x 2 faces - set your crew's rate"},
     ]},
    {"name": "Slab on grade (4 in.)", "measure_kind": "area", "description": "Draw the slab outline (cut out openings).",
     "components": [
         {"key": "concrete", "name": "Concrete, 4 in. slab", "csi_division": "03", "cost_type": "material", "unit": "CY", "basis": "sf", "factor": round(4 / 12 / 27, 6), "waste_pct": 5, "note": "4 in. / 12 / 27 = 0.012346 CY per SF"},
         {"key": "vapor", "name": "Vapor retarder (10 mil)", "csi_division": "07", "cost_type": "material", "unit": "SF", "basis": "sf", "factor": 1.0, "waste_pct": 10, "note": "laps"},
         {"key": "mesh", "name": "Welded wire / reinforcing", "csi_division": "03", "cost_type": "material", "unit": "SF", "basis": "sf", "factor": 1.0, "waste_pct": 10, "note": "laps"},
         {"key": "finish_labor", "name": "Place and finish labor", "csi_division": "03", "cost_type": "labor", "unit": "HR", "basis": "sf", "factor": 0.012, "waste_pct": 0, "note": "DEFAULT 0.012 hr per SF - set your crew's rate"},
     ]},
    {"name": "Roofing (shingles over underlayment)", "measure_kind": "area",
     "description": "Draw the roof in plan. Put the pitch factor in the factors (6/12 = 1.118, 8/12 = 1.202, 12/12 = 1.414).",
     "components": [
         {"key": "shingles", "name": "Roofing shingles", "csi_division": "07", "cost_type": "material", "unit": "SQ", "basis": "sf", "factor": 0.01, "waste_pct": 10, "note": "1 square = 100 SF; multiply by the pitch factor"},
         {"key": "underlayment", "name": "Underlayment", "csi_division": "07", "cost_type": "material", "unit": "SF", "basis": "sf", "factor": 1.0, "waste_pct": 10, "note": "multiply by the pitch factor"},
         {"key": "roof_labor", "name": "Roofing labor", "csi_division": "07", "cost_type": "labor", "unit": "HR", "basis": "sf", "factor": 0.02, "waste_pct": 0, "note": "DEFAULT 2 hr per square - set your crew's rate"},
     ]},
    {"name": "Paint walls (primer + 2 coats)", "measure_kind": "wall", "description": "Draw the wall run; height x length = paint area.",
     "components": [
         {"key": "primer", "name": "Primer", "csi_division": "09", "cost_type": "material", "unit": "GAL", "basis": "sf", "factor": round(1 / 350, 6), "waste_pct": 5, "note": "DEFAULT 350 SF per gallon"},
         {"key": "paint", "name": "Finish paint, 2 coats", "csi_division": "09", "cost_type": "material", "unit": "GAL", "basis": "sf", "factor": round(2 / 350, 6), "waste_pct": 5, "note": "DEFAULT 350 SF per gallon per coat"},
         {"key": "paint_labor", "name": "Painting labor", "csi_division": "09", "cost_type": "labor", "unit": "HR", "basis": "sf", "factor": 0.008, "waste_pct": 0, "note": "DEFAULT 0.008 hr per SF - set your crew's rate"},
     ]},
    {"name": "Flooring", "measure_kind": "area", "description": "Draw the room outline.",
     "components": [
         {"key": "flooring", "name": "Flooring", "csi_division": "09", "cost_type": "material", "unit": "SF", "basis": "sf", "factor": 1.0, "waste_pct": 10, "note": "cuts / pattern"},
         {"key": "underlay", "name": "Underlayment", "csi_division": "09", "cost_type": "material", "unit": "SF", "basis": "sf", "factor": 1.0, "waste_pct": 5, "note": ""},
         {"key": "floor_labor", "name": "Flooring install labor", "csi_division": "09", "cost_type": "labor", "unit": "HR", "basis": "sf", "factor": 0.03, "waste_pct": 0, "note": "DEFAULT 0.03 hr per SF - set your crew's rate"},
     ]},
    {"name": "Doors (count)", "measure_kind": "count", "description": "Click each door.",
     "components": [
         {"key": "door", "name": "Door, frame and trim", "csi_division": "08", "cost_type": "material", "unit": "EA", "basis": "ea", "factor": 1.0, "waste_pct": 0, "note": ""},
         {"key": "hardware", "name": "Door hardware set", "csi_division": "08", "cost_type": "material", "unit": "EA", "basis": "ea", "factor": 1.0, "waste_pct": 0, "note": ""},
         {"key": "door_labor", "name": "Door install labor", "csi_division": "08", "cost_type": "labor", "unit": "HR", "basis": "ea", "factor": 1.5, "waste_pct": 0, "note": "DEFAULT 1.5 hr per door - set your crew's rate"},
     ]},
    {"name": "Windows (count)", "measure_kind": "count", "description": "Click each window.",
     "components": [
         {"key": "window", "name": "Window unit", "csi_division": "08", "cost_type": "material", "unit": "EA", "basis": "ea", "factor": 1.0, "waste_pct": 0, "note": ""},
         {"key": "window_labor", "name": "Window install labor", "csi_division": "08", "cost_type": "labor", "unit": "HR", "basis": "ea", "factor": 1.0, "waste_pct": 0, "note": "DEFAULT 1 hr per window - set your crew's rate"},
     ]},
]


# ----------------------------------------------------------------------------- pure math (tested directly)
def ft_per_unit_for_scale(key: str) -> float:
    if key not in STANDARD_SCALES:
        raise ValidationError("Pick a scale from the list")
    return STANDARD_SCALES[key][1] / PT_PER_IN


def _pt(p) -> tuple[float, float]:
    try:
        x, y = float(p[0]), float(p[1])
    except (TypeError, ValueError, IndexError, KeyError):
        raise ValidationError("Each point needs an x and a y") from None
    if not (math.isfinite(x) and math.isfinite(y)):
        raise ValidationError("Bad point")
    return x, y


def calibrate(p1, p2, feet: Any, inches: Any = 0) -> float:
    """Known dimension: two points on the sheet and their real length -> feet per page unit."""
    try:
        real = float(feet or 0) + float(inches or 0) / 12.0
    except (TypeError, ValueError):
        raise ValidationError("Enter the real length in feet and inches") from None
    d = math.dist(_pt(p1), _pt(p2))
    if real <= 0:
        raise ValidationError("The real length must be more than zero")
    if d < 1:
        raise ValidationError("Pick two points farther apart on the sheet")
    return real / d


def scale_label(ft_per_unit: float) -> str:
    """How the sheet scale reads, e.g. 1/4" = 1'-0" (standard) or 1" = 6.25' (calibrated)."""
    ft_per_in = ft_per_unit * PT_PER_IN
    for _, (label, v) in STANDARD_SCALES.items():
        if abs(v - ft_per_in) / v < 0.005:
            return label
    return f'1" = {ft_per_in:.2f}\''


def polyline_length(points) -> float:
    pts = [_pt(p) for p in points]
    return sum(math.dist(a, b) for a, b in zip(pts, pts[1:]))


def polygon_area(points) -> float:
    pts = [_pt(p) for p in points]
    if len(pts) < 3:
        return 0.0
    s = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(pts, pts[1:] + pts[:1]))
    return abs(s) / 2.0


def measure_value(kind: str, geom: dict, ft_per_unit: float) -> float:
    """Real-world value of one measurement: LF (linear, wall), SF (area, holes cut out) or EA (count)."""
    pts = geom.get("points") or []
    if kind in ("linear", "wall"):
        return polyline_length(pts) * ft_per_unit
    if kind == "area":
        a = polygon_area(pts) - sum(polygon_area(h) for h in (geom.get("holes") or []))
        return max(a, 0.0) * ft_per_unit * ft_per_unit
    if kind == "count":
        return float(len(pts))
    raise ValidationError("Unknown measurement kind")


def basis_amounts(kind: str, measured: float, height_ft: Optional[float]) -> dict:
    """The quantities an assembly can multiply: lf, sf, ea."""
    if kind == "linear":
        return {"lf": measured, "sf": 0.0, "ea": 0.0}
    if kind == "wall":
        return {"lf": measured, "sf": measured * float(height_ft or 0), "ea": 0.0}
    if kind == "area":
        return {"lf": 0.0, "sf": measured, "ea": 0.0}
    return {"lf": 0.0, "sf": 0.0, "ea": measured}


def with_waste(q: float, waste_pct: Any) -> float:
    return q * (1 + float(waste_pct or 0) / 100.0)


def expand_assembly(components: list[dict], kind: str, measured: float, height_ft: Optional[float] = None) -> list[dict]:
    """One measurement -> several items: qty = basis (lf / sf / ea) x factor x (1 + waste %)."""
    base = basis_amounts(kind, measured, height_ft)
    out = []
    for c in components:
        raw = base[c["basis"]] * float(c["factor"])
        out.append({**c, "base_qty": round(base[c["basis"]], 4), "quantity": round(with_waste(raw, c.get("waste_pct")), 2)})
    return out


# ----------------------------------------------------------------------------- validation helpers
def _div(v: Any, text: str = "") -> str:
    s = re.sub(r"\D", "", str(v or ""))[:2]
    if s:
        if not 1 <= int(s) <= 49:
            raise ValidationError("CSI division must be 01-49")
        return s.zfill(2)
    from .csi import classify_text
    res = classify_text(text, use_ai=False)
    return str(res.get("csi_division") or "01")[:2].zfill(2)


def _num(v: Any, field: str, lo: float = 0.0, hi: float = 1e9, allow_none: bool = False) -> Optional[float]:
    if v in (None, ""):
        if allow_none:
            return None
        raise ValidationError(f"{field} is required")
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ValidationError(f"{field} must be a number") from None
    if not (lo <= f <= hi):
        raise ValidationError(f"{field} must be between {lo:g} and {hi:g}")
    return f


def _color(v: Any, i: int) -> str:
    s = str(v or "").strip()
    return s if re.fullmatch(r"#[0-9A-Fa-f]{6}", s) else COLORS[i % len(COLORS)]


def clean_components(comps: Any, measure_kind: str) -> list[dict]:
    if not isinstance(comps, list) or not comps:
        raise ValidationError("An assembly needs at least one item")
    ok_bases = {"linear": ("lf",), "wall": ("lf", "sf"), "area": ("sf",), "count": ("ea",)}[measure_kind]
    out, keys = [], set()
    for i, c in enumerate(comps, 1):
        name = str(c.get("name") or "").strip()[:200]
        if not name:
            raise ValidationError(f"Item {i}: name is required")
        basis = str(c.get("basis") or "").lower()
        if basis not in ok_bases:
            raise ValidationError(f"Item {i}: for a {measure_kind} measurement the basis must be " + " or ".join(ok_bases))
        unit = str(c.get("unit") or "EA").upper()
        if unit not in UNITS:
            raise ValidationError(f"Item {i}: unit must be one of " + ", ".join(UNITS))
        ct = str(c.get("cost_type") or "material").lower()
        if ct not in COST_TYPES:
            raise ValidationError(f"Item {i}: cost type must be one of " + ", ".join(COST_TYPES))
        key = re.sub(r"[^a-z0-9_]", "_", str(c.get("key") or name).lower())[:30].strip("_") or f"c{i}"
        while key in keys:
            key += "_2"
        keys.add(key)
        out.append({"key": key, "name": name, "csi_division": _div(c.get("csi_division"), name), "cost_type": ct, "unit": unit,
                    "basis": basis, "factor": _num(c.get("factor"), f"Item {i} factor", 0, 1e6),
                    "waste_pct": _num(c.get("waste_pct") or 0, f"Item {i} waste %", 0, 100), "note": str(c.get("note") or "")[:200]})
    return out


# ----------------------------------------------------------------------------- assemblies (company library)
def ensure_library(db: Session, cid: int) -> None:
    if db.scalar(select(m.TakeoffAssembly.id).where(m.TakeoffAssembly.company_id == cid).limit(1)) is None:
        for a in STARTER_ASSEMBLIES:
            db.add(m.TakeoffAssembly(company_id=cid, name=a["name"], measure_kind=a["measure_kind"], description=a["description"],
                                     components=clean_components(a["components"], a["measure_kind"]), is_starter=True, updated_by="starter library"))
        db.flush()


def serialize_assembly(a: m.TakeoffAssembly) -> dict:
    return {"id": a.id, "name": a.name, "measure_kind": a.measure_kind, "description": a.description, "components": a.components or [],
            "is_starter": a.is_starter, "updated_by": a.updated_by}


def list_assemblies(db: Session, cid: int) -> list[dict]:
    ensure_library(db, cid)
    rows = [serialize_assembly(a) for a in db.scalars(select(m.TakeoffAssembly).where(m.TakeoffAssembly.company_id == cid).order_by(m.TakeoffAssembly.id))]
    db.commit()
    return rows


def _assembly(db: Session, cid: int, aid: Any) -> m.TakeoffAssembly:
    a = db.get(m.TakeoffAssembly, int(aid))
    if a is None or a.company_id != cid:
        raise NotFoundError("Assembly not found")
    return a


def save_assembly(db: Session, cid: int, data: dict, actor: str, aid: Optional[int] = None) -> dict:
    ensure_library(db, cid)
    a = _assembly(db, cid, aid) if aid else m.TakeoffAssembly(company_id=cid, is_starter=False)
    kind = str(data.get("measure_kind") or a.measure_kind or "").lower()
    if kind not in KINDS:
        raise ValidationError("Measurement must be linear, area, count or wall")
    name = str(data.get("name") if data.get("name") is not None else a.name or "").strip()
    if not name:
        raise ValidationError("Assembly name is required")
    a.name, a.measure_kind = name[:200], kind
    if "description" in data:
        a.description = str(data.get("description") or "")[:500]
    a.components = clean_components(data.get("components", a.components), kind)
    a.updated_by = actor[:120]
    if not aid:
        db.add(a)
    db.flush()
    audit(db, cid, "takeoff.assembly_save", "takeoff_assembly", a.id, actor, "web", {"name": a.name, "components": len(a.components)})
    db.commit()
    return serialize_assembly(a)


def delete_assembly(db: Session, cid: int, aid: int, actor: str) -> dict:
    a = _assembly(db, cid, aid)
    if db.scalar(select(m.TakeoffItem.id).where(m.TakeoffItem.assembly_id == a.id).limit(1)):
        raise ConflictError("Takeoff items use this assembly - change them first")
    audit(db, cid, "takeoff.assembly_delete", "takeoff_assembly", aid, actor, "web", {"name": a.name})
    db.delete(a)
    db.commit()
    return {"deleted": aid}


# ----------------------------------------------------------------------------- plan sources
def sources(db: Session, cid: int, job_id: int) -> list[dict]:
    """PDFs this job's takeoff can open: current Plan Room sheets and PDF files stored on the job."""
    ops.get_job(db, cid, job_id)
    out = []
    for s in db.scalars(select(m.PlanSheet).where(m.PlanSheet.company_id == cid, m.PlanSheet.job_id == job_id, m.PlanSheet.is_current.is_(True))
                        .order_by(m.PlanSheet.sheet_number)):
        if (s.mime_type or "").endswith("pdf") or (s.file_name or "").lower().endswith(".pdf"):
            out.append({"kind": "plan", "id": s.id, "name": f"{s.sheet_number} {s.title}".strip(), "group": "Plan Room",
                        "revision": s.revision_number, "file_url": f"/v1/takeoff/source/plan/{s.id}/file"})
    for f in db.scalars(select(m.StoredFile).where(m.StoredFile.company_id == cid, m.StoredFile.job_id == job_id).order_by(m.StoredFile.id)):
        if (f.mime or "").endswith("pdf") or (f.name or "").lower().endswith(".pdf"):
            out.append({"kind": "file", "id": f.id, "name": f.name, "group": "Job files", "file_url": f"/v1/takeoff/source/file/{f.id}/file"})
    return out


def source_bytes(db: Session, cid: int, kind: str, sid: int) -> tuple[bytes, str]:
    if kind == "plan":
        from . import plans
        s = plans.get_sheet(db, cid, sid)
        return plans.file_bytes(db, s), (s.file_name or "plan.pdf")
    if kind == "file":
        f = db.get(m.StoredFile, sid)
        if f is None or f.company_id != cid:
            raise NotFoundError("File not found")
        if not f.file_bytes:
            raise ConflictError("This file has not been downloaded into Contractor Ops yet")
        return f.file_bytes, f.name or "file.pdf"
    raise ValidationError("kind must be plan or file")


# ----------------------------------------------------------------------------- sheets (scale per page)
def _iso(d: Optional[datetime]) -> Optional[str]:
    return d.replace(tzinfo=d.tzinfo or timezone.utc).isoformat() if d else None


def serialize_sheet(s: m.TakeoffSheet) -> dict:
    return {"id": s.id, "job_id": s.job_id, "source_kind": s.source_kind, "source_id": s.source_id, "page": s.page, "name": s.name,
            "ft_per_unit": s.ft_per_unit, "scale_label": s.scale_label, "scale_method": s.scale_method,
            "page_w": s.page_w, "page_h": s.page_h, "updated_by": s.updated_by, "updated_at": _iso(s.updated_at)}


def _sheet(db: Session, cid: int, sid: Any) -> m.TakeoffSheet:
    s = db.get(m.TakeoffSheet, int(sid))
    if s is None or s.company_id != cid:
        raise NotFoundError("Sheet not found")
    return s


def save_sheet(db: Session, cid: int, data: dict, actor: str) -> dict:
    """Open / calibrate a sheet page. scale: {standard: key} or {p1, p2, feet, inches}. A new scale re-figures the page."""
    job = ops.get_job(db, cid, int(data.get("job_id") or 0))
    kind, sid, page = str(data.get("source_kind") or ""), int(data.get("source_id") or 0), int(data.get("page") or 1)
    if kind not in ("plan", "file"):
        raise ValidationError("source_kind must be plan or file")
    if kind == "plan":
        from . import plans
        if plans.get_sheet(db, cid, sid).job_id != job.id:
            raise ValidationError("That plan sheet is on another job")
    else:
        f = db.get(m.StoredFile, sid)
        if f is None or f.company_id != cid or f.job_id != job.id:
            raise ValidationError("That file is not on this job")
    s = db.scalar(select(m.TakeoffSheet).where(m.TakeoffSheet.company_id == cid, m.TakeoffSheet.job_id == job.id,
                                               m.TakeoffSheet.source_kind == kind, m.TakeoffSheet.source_id == sid, m.TakeoffSheet.page == page))
    if s is None:
        s = m.TakeoffSheet(company_id=cid, job_id=job.id, source_kind=kind, source_id=sid, page=page, name=f"Page {page}")
        db.add(s)
    if data.get("name"):
        s.name = str(data["name"])[:200]
    for k in ("page_w", "page_h"):
        if data.get(k) is not None:
            setattr(s, k, _num(data[k], k, 1, 100000))
    sc = data.get("scale") or {}
    if sc:
        if sc.get("standard"):
            s.ft_per_unit, s.scale_method = ft_per_unit_for_scale(str(sc["standard"])), "standard"
        else:
            s.ft_per_unit, s.scale_method = calibrate(sc.get("p1"), sc.get("p2"), sc.get("feet"), sc.get("inches")), "calibrated"
        s.scale_label = scale_label(s.ft_per_unit)
        db.flush()
        for ms in db.scalars(select(m.TakeoffMeasure).where(m.TakeoffMeasure.sheet_id == s.id)):
            ms.value = measure_value(ms.item.kind, ms.geometry or {}, s.ft_per_unit)
        audit(db, cid, "takeoff.scale", "takeoff_sheet", s.id, actor, "web", {"job_id": job.id, "scale": s.scale_label, "method": s.scale_method})
    s.updated_by = actor[:120]
    db.commit()
    return serialize_sheet(s)


# ----------------------------------------------------------------------------- items (layers) and measurements
def _item(db: Session, cid: int, iid: Any) -> m.TakeoffItem:
    it = db.get(m.TakeoffItem, int(iid or 0))
    if it is None or it.company_id != cid:
        raise NotFoundError("Takeoff item not found")
    return it


def last_price(db: Session, cid: int, description: str, unit: str) -> Optional[dict]:
    """A real price only: the newest earlier estimate line of this company with the same description and unit."""
    row = db.execute(select(m.EstimateLine.id, m.EstimateLine.unit_cost, m.Estimate.estimate_number)
                     .join(m.Estimate, m.Estimate.id == m.EstimateLine.estimate_id)
                     .where(m.Estimate.company_id == cid, m.EstimateLine.unit == unit.upper(), m.EstimateLine.unit_cost > 0,
                            m.EstimateLine.takeoff_key.is_(None), m.EstimateLine.description.ilike(description.strip()))
                     .order_by(m.EstimateLine.id.desc()).limit(1)).first()
    return {"unit_cost": float(row[1]), "source": f"estimate {row[2]} line #{row[0]}"} if row else None


def save_item(db: Session, cid: int, data: dict, actor: str, iid: Optional[int] = None) -> dict:
    it = _item(db, cid, iid) if iid else None
    if it is None:
        job = ops.get_job(db, cid, int(data.get("job_id") or 0))
        kind = str(data.get("kind") or "").lower()
        if kind not in KINDS:
            raise ValidationError("Measurement must be linear, area, count or wall")
        n = len(list(db.scalars(select(m.TakeoffItem.id).where(m.TakeoffItem.job_id == job.id))))
        it = m.TakeoffItem(company_id=cid, job_id=job.id, kind=kind, color=_color(data.get("color"), n), unit=KIND_UNIT[kind],
                           waste_pct=0.0, sort_order=n, visible=True, created_by=actor[:120])
        db.add(it)
    name = str(data.get("name") if data.get("name") is not None else it.name or "").strip()
    if not name:
        raise ValidationError("Give the takeoff item a name (e.g. 'Interior partitions')")
    it.name = name[:200]
    if "color" in data:
        it.color = _color(data["color"], it.sort_order or 0)
    if "csi_division" in data or not it.csi_division:
        it.csi_division = _div(data.get("csi_division"), name)
    if "cost_code" in data:
        it.cost_code = (str(data.get("cost_code") or "").strip()[:40]) or None
    if data.get("unit"):
        u = str(data["unit"]).upper()
        if u not in UNITS:
            raise ValidationError("unit must be one of " + ", ".join(UNITS))
        it.unit = u
    if "waste_pct" in data:
        it.waste_pct = _num(data.get("waste_pct") or 0, "Waste %", 0, 100)
    if "height_ft" in data:
        it.height_ft = _num(data.get("height_ft"), "Wall height", 0.5, 200, allow_none=True)
    if it.kind == "wall" and not it.height_ft:
        raise ValidationError("A wall item needs the wall height (ft)")
    if "unit_cost" in data:
        it.unit_cost = _num(data.get("unit_cost"), "Unit cost", 0, 1e9, allow_none=True)
        it.price_source = "entered" if it.unit_cost is not None else None
    if "assembly_id" in data:
        if data["assembly_id"] in (None, "", 0):
            it.assembly_id = None
        else:
            a = _assembly(db, cid, data["assembly_id"])
            if a.measure_kind != it.kind:
                raise ValidationError(f"That assembly is for {a.measure_kind} measurements; this item is {it.kind}")
            it.assembly_id = a.id
    if "visible" in data:
        it.visible = bool(data["visible"])
    if it.unit_cost is None and not it.assembly_id:
        lp = last_price(db, cid, it.name, it.unit)
        if lp:
            it.unit_cost, it.price_source = lp["unit_cost"], lp["source"]
    it.updated_by = actor[:120]
    db.flush()
    audit(db, cid, "takeoff.item_save", "takeoff_item", it.id, actor, "web", {"job_id": it.job_id, "name": it.name, "kind": it.kind})
    db.commit()
    return serialize_item(db, it)


def delete_item(db: Session, cid: int, iid: int, actor: str) -> dict:
    it = _item(db, cid, iid)
    audit(db, cid, "takeoff.item_delete", "takeoff_item", it.id, actor, "web", {"job_id": it.job_id, "name": it.name})
    for ms in db.scalars(select(m.TakeoffMeasure).where(m.TakeoffMeasure.item_id == it.id)):
        db.delete(ms)
    db.delete(it)
    db.commit()
    return {"deleted": iid}


def _geom(kind: str, data: dict) -> dict:
    pts = [list(_pt(p)) for p in (data.get("points") or [])]
    need = {"linear": 2, "wall": 2, "area": 3, "count": 1}[kind]
    if len(pts) < need:
        raise ValidationError(f"A {kind} measurement needs at least {need} point" + ("s" if need > 1 else ""))
    if len(pts) > 5000:
        raise ValidationError("Too many points")
    g = {"points": pts}
    if kind == "area" and data.get("holes"):
        g["holes"] = [[list(_pt(p)) for p in h] for h in data["holes"] if len(h) >= 3]
    return g


def save_measure(db: Session, cid: int, data: dict, actor: str, mid: Optional[int] = None) -> dict:
    if mid:
        ms = db.get(m.TakeoffMeasure, int(mid))
        if ms is None or ms.company_id != cid:
            raise NotFoundError("Measurement not found")
        it, sh = ms.item, ms.sheet
    else:
        it, sh = _item(db, cid, data.get("item_id")), _sheet(db, cid, data.get("sheet_id") or 0)
        if it.job_id != sh.job_id:
            raise ValidationError("That item and sheet are on different jobs")
        ms = m.TakeoffMeasure(company_id=cid, item_id=it.id, sheet_id=sh.id, created_by=actor[:120])
    if it.kind != "count" and not sh.ft_per_unit:
        raise ValidationError("Set the scale on this sheet first (Scale button)")
    if "points" in data or not mid:
        ms.geometry = _geom(it.kind, data)
    ms.value = measure_value(it.kind, ms.geometry or {}, sh.ft_per_unit or 1.0)
    if not mid:
        db.add(ms)
    db.flush()
    audit(db, cid, "takeoff.measure_save", "takeoff_measure", ms.id, actor, "web",
          {"job_id": it.job_id, "item": it.name, "sheet": sh.name, "value": round(ms.value, 2)})
    db.commit()
    return serialize_measure(ms)


def delete_measure(db: Session, cid: int, mid: int, actor: str) -> dict:
    ms = db.get(m.TakeoffMeasure, int(mid))
    if ms is None or ms.company_id != cid:
        raise NotFoundError("Measurement not found")
    audit(db, cid, "takeoff.measure_delete", "takeoff_measure", ms.id, actor, "web", {"job_id": ms.item.job_id, "item": ms.item.name})
    db.delete(ms)
    db.commit()
    return {"deleted": mid}


def serialize_measure(ms: m.TakeoffMeasure) -> dict:
    return {"id": ms.id, "item_id": ms.item_id, "sheet_id": ms.sheet_id, "geometry": ms.geometry, "value": round(ms.value or 0, 4),
            "created_by": ms.created_by}


def item_totals(it: m.TakeoffItem, measures: list, comps: Optional[list] = None) -> dict:
    measured = sum(x.value or 0 for x in measures)
    base = basis_amounts(it.kind, measured, it.height_ft)
    qty = base["sf"] if it.kind in ("area", "wall") else base["lf"] if it.kind == "linear" else base["ea"]
    out = {"measured": round(measured, 2), "measured_unit": "LF" if it.kind in ("linear", "wall") else KIND_UNIT[it.kind],
           "quantity": round(qty, 2), "quantity_with_waste": round(with_waste(qty, it.waste_pct), 2),
           "wall_lf": round(base["lf"], 2) if it.kind == "wall" else None}
    out["total_cost"] = round(out["quantity_with_waste"] * it.unit_cost, 2) if it.unit_cost is not None and not comps else None
    if comps:
        out["components"] = expand_assembly(comps, it.kind, measured, it.height_ft)
    return out


def serialize_item(db: Session, it: m.TakeoffItem, measures: Optional[list] = None, asm: Optional[m.TakeoffAssembly] = None) -> dict:
    measures = measures if measures is not None else list(db.scalars(select(m.TakeoffMeasure).where(m.TakeoffMeasure.item_id == it.id)))
    asm = asm or (db.get(m.TakeoffAssembly, it.assembly_id) if it.assembly_id else None)
    return {"id": it.id, "job_id": it.job_id, "name": it.name, "kind": it.kind, "color": it.color, "csi_division": it.csi_division,
            "cost_code": it.cost_code, "unit": it.unit, "waste_pct": it.waste_pct, "height_ft": it.height_ft, "unit_cost": it.unit_cost,
            "price_source": it.price_source, "assembly_id": it.assembly_id, "assembly_name": asm.name if asm else None, "visible": it.visible,
            "measures": [serialize_measure(x) for x in measures], "totals": item_totals(it, measures, asm.components if asm else None)}


def job_takeoff(db: Session, cid: int, job_id: int) -> dict:
    job = ops.get_job(db, cid, job_id)
    ensure_library(db, cid)
    items = list(db.scalars(select(m.TakeoffItem).where(m.TakeoffItem.company_id == cid, m.TakeoffItem.job_id == job.id)
                            .order_by(m.TakeoffItem.sort_order, m.TakeoffItem.id)))
    meas = list(db.scalars(select(m.TakeoffMeasure).where(m.TakeoffMeasure.item_id.in_([i.id for i in items])))) if items else []
    asms = {a.id: a for a in db.scalars(select(m.TakeoffAssembly).where(m.TakeoffAssembly.company_id == cid).order_by(m.TakeoffAssembly.id))}
    by_item: dict[int, list] = {}
    for x in meas:
        by_item.setdefault(x.item_id, []).append(x)
    sheets = list(db.scalars(select(m.TakeoffSheet).where(m.TakeoffSheet.company_id == cid, m.TakeoffSheet.job_id == job.id).order_by(m.TakeoffSheet.id)))
    out = {"job": {"id": job.id, "job_number": job.job_number, "name": job.name, "project_type": job.project_type},
           "sheets": [serialize_sheet(s) for s in sheets],
           "items": [serialize_item(db, i, by_item.get(i.id, []), asms.get(i.assembly_id)) for i in items],
           "assemblies": [serialize_assembly(a) for a in asms.values()],
           "scales": [{"key": k, "label": v[0], "group": "Architectural" if k.startswith("arch") else "Engineering"} for k, v in STANDARD_SCALES.items()],
           "units": list(UNITS)}
    db.commit()
    return out


# ----------------------------------------------------------------------------- estimate lines
def estimate_rows(data: dict) -> list[dict]:
    """The line items a job's takeoff sends to its estimate, each with a stable takeoff key."""
    rows = []
    for it in data["items"]:
        t = it["totals"]
        if t.get("components"):
            for c in t["components"]:
                if c["quantity"] <= 0:
                    continue
                rows.append({"takeoff_key": f"{KEY_PREFIX}{it['id']}:{c['key']}", "description": f"{it['name']} - {c['name']}"[:300],
                             "csi_division": c["csi_division"], "cost_type": c["cost_type"], "unit": c["unit"], "quantity": c["quantity"],
                             "unit_cost": None, "notes": f"Takeoff: {c['base_qty']} {c['basis'].upper()} x {c['factor']} + {c['waste_pct']}% waste"})
        elif t["quantity_with_waste"] > 0:
            rows.append({"takeoff_key": f"{KEY_PREFIX}{it['id']}", "description": it["name"][:300], "csi_division": it["csi_division"],
                         "cost_type": "material", "unit": it["unit"], "quantity": t["quantity_with_waste"], "unit_cost": it["unit_cost"],
                         "notes": f"Takeoff: {t['quantity']} {it['unit']} + {it['waste_pct']}% waste"
                                  + (f"; price from {it['price_source']}" if it.get("price_source") else "")})
    return rows


def send_to_estimate(db: Session, cid: int, job_id: int, actor: str, estimate_id: Optional[int] = None) -> dict:
    from . import estimating as est
    data = job_takeoff(db, cid, job_id)
    rows = estimate_rows(data)
    if not rows:
        raise ValidationError("Nothing measured yet - draw some takeoff first")
    job = ops.get_job(db, cid, job_id)
    if estimate_id:
        e = est.get_estimate(db, cid, int(estimate_id))
        if e.job_id != job.id:
            raise ValidationError("That estimate is for another job")
    else:
        tk = select(m.EstimateLine.estimate_id).where(m.EstimateLine.takeoff_key.is_not(None))
        e = db.scalar(select(m.Estimate).where(m.Estimate.company_id == cid, m.Estimate.job_id == job.id, m.Estimate.id.in_(tk))
                      .order_by(m.Estimate.id.desc())) or \
            db.scalar(select(m.Estimate).where(m.Estimate.company_id == cid, m.Estimate.job_id == job.id, m.Estimate.status == "draft")
                      .order_by(m.Estimate.id.desc()))
        if e is None:
            e = est.create_estimate(db, cid, {"title": f"Takeoff - {job.name}"[:200], "job_id": job.id,
                                              "contract_type": job.project_type if job.project_type in m.PROJECT_TYPES else None,
                                              "_allow_untyped": job.project_type not in m.PROJECT_TYPES}, actor, "web")
    existing = {ln.takeoff_key: ln for ln in db.scalars(select(m.EstimateLine).where(m.EstimateLine.estimate_id == e.id, m.EstimateLine.takeoff_key.is_not(None)))}
    created = updated = 0
    seen = set()
    for i, r in enumerate(rows):
        seen.add(r["takeoff_key"])
        payload = {k: r[k] for k in ("description", "csi_division", "cost_type", "unit", "quantity", "notes")}
        if r["unit_cost"] is not None:
            payload["unit_cost"] = r["unit_cost"]
        ln = existing.get(r["takeoff_key"])
        if ln is None:
            ln = est.add_line(db, cid, e.id, {**payload, "sort_order": 1000 + i}, actor, "web", _audit=False)
            ln.takeoff_key = r["takeoff_key"]
            created += 1
        else:
            payload.pop("csi_division")
            ln.csi_division = est._division(r["csi_division"])
            est.update_line(db, cid, ln.id, payload, actor, "web")       # keeps a price typed on the estimate when the takeoff has none
            updated += 1
    removed = 0
    for key, ln in existing.items():
        if key not in seen:
            db.delete(ln)
            removed += 1
    db.flush()
    audit(db, cid, "takeoff.send_to_estimate", "estimate", e.id, actor, "web",
          {"job_id": job.id, "created": created, "updated": updated, "removed": removed})
    db.commit()
    out = est.estimate_json(db, e)
    return {"estimate_id": e.id, "estimate_number": e.estimate_number, "created": created, "updated": updated, "removed": removed,
            "pricing": out.get("pricing")}


# ----------------------------------------------------------------------------- exports
def _money(v: Optional[float]) -> str:
    return "" if v is None else USD + f"{v:,.2f}"


def export_csv(db: Session, cid: int, job_id: int) -> str:
    d = job_takeoff(db, cid, job_id)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Job", f"{d['job']['job_number']} - {d['job']['name']}"])
    w.writerow([])
    w.writerow(["Item", "Part", "CSI", "Kind", "Measured", "Measured unit", "Wall height ft", "Quantity", "Unit", "Waste %",
                "Quantity with waste", "Unit cost", "Total", "Price source / factor"])
    for it in d["items"]:
        t = it["totals"]
        w.writerow([it["name"], it["assembly_name"] or "", it["csi_division"], it["kind"], t["measured"], t["measured_unit"], it["height_ft"] or "",
                    t["quantity"], it["unit"], it["waste_pct"], t["quantity_with_waste"],
                    "" if it["unit_cost"] is None or t.get("components") else it["unit_cost"], "" if t["total_cost"] is None else t["total_cost"],
                    it["price_source"] or ""])
        for c in t.get("components") or []:
            w.writerow(["", c["name"], c["csi_division"], c["cost_type"], c["base_qty"], c["basis"].upper(), "", "", c["unit"], c["waste_pct"],
                        c["quantity"], "", "", f"{c['factor']} per {c['basis'].upper()} - {c['note']}"])
    w.writerow([])
    w.writerow(["Sheet", "Page", "Scale", "Method"])
    for s in d["sheets"]:
        w.writerow([s["name"], s["page"], s["scale_label"] or "not set", s["scale_method"] or ""])
    return buf.getvalue()


def _hex(c: str):
    from reportlab.lib import colors
    try:
        return colors.HexColor(c)
    except Exception:
        return colors.red


def export_pdf(db: Session, cid: int, job_id: int) -> bytes:
    """Summary pages (reportlab) + each measured sheet page with the takeoff drawn on it (pypdf overlay)."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import landscape, letter
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.pdfgen import canvas
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    d = job_takeoff(db, cid, job_id)
    st = getSampleStyleSheet()
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(letter), leftMargin=36, rightMargin=36, topMargin=36, bottomMargin=36,
                            title=f"Takeoff {d['job']['job_number']}")
    flow = [Paragraph(f"Takeoff - {d['job']['job_number']} {d['job']['name']}", st["Title"]),
            Paragraph(datetime.now().strftime("Printed %b %d, %Y"), st["Normal"]), Spacer(1, 10)]
    rows = [["Item", "CSI", "Measured", "Qty", "Unit", "Waste %", "Qty + waste", "Unit cost", "Total"]]
    for it in d["items"]:
        t = it["totals"]
        rows.append([it["name"] + (f" ({it['assembly_name']})" if it["assembly_name"] else ""), it["csi_division"],
                     f"{t['measured']:,.2f} {t['measured_unit']}", f"{t['quantity']:,.2f}", it["unit"], f"{it['waste_pct']:g}",
                     f"{t['quantity_with_waste']:,.2f}", "" if t.get("components") else _money(it["unit_cost"]), _money(t["total_cost"])])
        for c in t.get("components") or []:
            rows.append(["   - " + c["name"], c["csi_division"], f"{c['base_qty']:,.2f} {c['basis'].upper()} x {c['factor']:g}", "", c["unit"],
                         f"{c['waste_pct']:g}", f"{c['quantity']:,.2f}", "", ""])
    tbl = Table(rows, repeatRows=1, colWidths=[250, 36, 110, 60, 40, 50, 80, 70, 70])
    tbl.setStyle(TableStyle([("FONTSIZE", (0, 0), (-1, -1), 8), ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1f2c44")),
                             ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
                             ("ALIGN", (2, 1), (-1, -1), "RIGHT")]))
    flow += [tbl, Spacer(1, 10),
             Paragraph("Sheets: " + ("; ".join(f"{s['name']} p{s['page']} - {s['scale_label'] or 'scale not set'}" for s in d["sheets"]) or "none"), st["Normal"]),
             Paragraph("Costs are blank where no price was entered or found on an earlier estimate. Assembly factors are the office's defaults.", st["Italic"])]
    doc.build(flow)
    try:
        from pypdf import PdfReader, PdfWriter, Transformation
    except ImportError:
        return buf.getvalue()
    writer = PdfWriter()
    for p in PdfReader(io.BytesIO(buf.getvalue())).pages:
        writer.add_page(p)
    items = {it["id"]: it for it in d["items"]}
    for s in d["sheets"]:
        ms = [(items[x["item_id"]], x) for it in d["items"] for x in it["measures"] if x["sheet_id"] == s["id"]]
        if not ms:
            continue
        try:
            raw, _ = source_bytes(db, cid, s["source_kind"], s["source_id"])
            page = PdfReader(io.BytesIO(raw)).pages[s["page"] - 1]
        except Exception:
            continue
        x0, y0, x1, y1 = (float(v) for v in page.mediabox)
        if int(page.get("/Rotate", 0) or 0) % 360:
            writer.add_page(page)                                     # rotated page: shown without markup
            continue
        h = y1 - y0
        ob = io.BytesIO()
        c = canvas.Canvas(ob, pagesize=(x1 - x0, h))
        for it, x in ms:
            col = _hex(it["color"])
            c.setStrokeColor(col)
            c.setFillColor(col)
            c.setLineWidth(2)
            pts = [(p[0], h - p[1]) for p in x["geometry"]["points"]]
            if it["kind"] == "count":
                for px, py in pts:
                    c.circle(px, py, 5, stroke=1, fill=1)
                continue
            path = c.beginPath()
            path.moveTo(*pts[0])
            for p in pts[1:]:
                path.lineTo(*p)
            if it["kind"] == "area":
                path.close()
                c.setFillAlpha(0.18)
                c.drawPath(path, stroke=1, fill=1)
                c.setFillAlpha(1)
                for hole in x["geometry"].get("holes") or []:
                    hp = c.beginPath()
                    hp.moveTo(hole[0][0], h - hole[0][1])
                    for q in hole[1:]:
                        hp.lineTo(q[0], h - q[1])
                    hp.close()
                    c.setDash(4, 3)
                    c.drawPath(hp, stroke=1, fill=0)
                    c.setDash()
            else:
                c.drawPath(path, stroke=1, fill=0)
            c.setFont("Helvetica-Bold", 8)
            c.drawString(pts[0][0] + 4, pts[0][1] + 4, f"{it['name']}: {x['value']:,.1f} {'SF' if it['kind'] == 'area' else 'LF'}")
        c.setFillColor(colors.black)
        c.setFont("Helvetica-Bold", 10)
        c.drawString(18, 18, f"Takeoff - {s['name']} - scale {s['scale_label'] or 'not set'}")
        c.save()
        over = PdfReader(io.BytesIO(ob.getvalue())).pages[0]
        if x0 or y0:
            over.add_transformation(Transformation().translate(x0, y0))
        writer.add_page(page).merge_page(over)                         # attach to the writer first (pypdf 7)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()
