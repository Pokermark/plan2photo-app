"""Phase 22 (v8.7.0): one-click estimate import - AI JSON / CSV, PlanSwift CSV and DXF CAD takeoffs.

- JSON: a list of line dicts, or {name, job_type, client_name, overhead_pct, profit_pct, contingency_pct, notes,
  lines: [...]}. Line keys: csi_division | division | code, sub_code | spec_section, description | name, cost_type,
  is_allowance, quantity | qty, unit | uom, unit_cost | cost (or a line total: total | amount | extended).
- CSV (AI export & PlanSwift): case-insensitive, flexible headers; '$' and ',' stripped from numbers. Every division goes
  through normalize_csi_code; a row with no usable division is auto-classified from its description (rules only).
- DXF: self-contained ASCII DXF reader (ezdxf is not required). ENTITIES grouped by layer: entity / INSERT block counts,
  LINE + LWPOLYLINE + POLYLINE + ARC + CIRCLE lengths, closed polyline areas (shoelace). Each layer maps to a CSI
  division from its name (CAD layer prefix hints A- / S- / M- / E- / P- / FP- / LS- / C-) and becomes draft takeoff lines
  at unit_cost 0, ready to price. Binary / corrupt files are refused with HTTP 422.
Lines are added to a NEW estimate, or appended to / replacing the lines of an existing one (estimate_id).
"""
from __future__ import annotations

import csv
import io
import json
import math
import re
from collections import defaultdict
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models as m
from . import estimating as est
from .csi import ALL_CSI_TITLES, classify_text, normalize_csi_code
from .operations import ServiceError, ValidationError, audit


class ImportError422(ServiceError):
    status_code = 422


MAX_IMPORT_BYTES = 25 * 1024 * 1024
MAX_LINES = 2000
FORMATS = ("json", "csv", "dxf")
HEADER_KEYS = ("name", "title", "job_type", "contract_type", "client_name", "client_email", "client_phone",
               "project_address", "overhead_pct", "profit_pct", "contingency_pct", "notes", "scope_summary",
               "exclusions", "payment_terms", "valid_until", "job_id", "ms_tax_enabled")
K_DIV = ("csi_division", "division", "csi", "code", "csi_code", "cost_code", "masterformat", "div")
K_SUB = ("sub_code", "spec_section", "section", "subcode", "spec")
K_DESC = ("description", "name", "item", "scope", "item_name", "desc", "line_item")
K_TYPE = ("cost_type", "type", "category")
K_ALLOW = ("is_allowance", "allowance")
K_QTY = ("quantity", "qty", "count", "takeoff_qty", "takeoff_quantity", "amount_qty")
K_UNIT = ("unit", "uom", "units", "unit_of_measure")
K_COST = ("unit_cost", "cost", "rate", "price", "unit_price", "price_each", "cost_each", "each")
K_TOTAL = ("total", "line_total", "extended", "extended_cost", "amount", "total_cost", "line_cost")
K_VENDOR = ("vendor", "vendor_name", "supplier", "sub", "subcontractor")
K_NOTES = ("notes", "note", "comments", "comment")
TOTAL_ROWS = ("total", "totals", "grand total", "subtotal", "sub total", "sub-total")
TEMPLATE_LINES = [
    {"csi_division": "03", "sub_code": "03 30 00", "description": "4in slab on grade, 3000 psi w/ 6x6 WWF", "cost_type": "subcontract",
     "is_allowance": False, "quantity": 4800, "unit": "SF", "unit_cost": 6.85},
    {"csi_division": "05", "sub_code": "05 40 00", "description": "Cold-formed metal stud framing, 6in 16ga", "cost_type": "material",
     "is_allowance": False, "quantity": 2100, "unit": "LF", "unit_cost": 4.25},
    {"csi_division": "09", "sub_code": "09 29 00", "description": "5/8in Type X gypsum board, level 4 finish", "cost_type": "labor",
     "is_allowance": False, "quantity": 9600, "unit": "SF", "unit_cost": 1.95},
    {"csi_division": "09", "sub_code": "09 65 00", "description": "LVT flooring allowance", "cost_type": "allowance",
     "is_allowance": True, "quantity": 1, "unit": "LS", "unit_cost": 18000},
    {"csi_division": "26", "sub_code": "26 51 00", "description": "2x4 LED troffers, installed", "cost_type": "subcontract",
     "is_allowance": False, "quantity": 64, "unit": "EA", "unit_cost": 185},
]


# ----------------------------------------------------------------------------- helpers
def _norm_key(k: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(k or "").strip().lower()).strip("_")


def _first(d: dict, keys: tuple) -> Any:
    for k in keys:
        v = d.get(k)
        if v is not None and str(v).strip() != "":
            return v
    return None


def _num(v: Any) -> Optional[float]:
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if isinstance(v, bool):
        raise ValueError("not a number")
    if isinstance(v, (int, float)):
        f = float(v)
    else:
        s = str(v).strip().replace("$", "").replace(",", "").replace(" ", "")
        neg = s.startswith("(") and s.endswith(")")
        s = s.strip("()")
        f = float(s)
        f = -f if neg else f
    if f != f or math.isinf(f):
        raise ValueError("not a number")
    return f


def _truthy(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    return str(v or "").strip().lower() in ("1", "y", "yes", "true", "t", "x", "allowance", "allow")


def _division(raw: Any) -> Optional[str]:
    if raw is None or str(raw).strip() == "":
        return None
    try:
        code = normalize_csi_code(raw)
    except ValueError:
        return None
    return code if code in ALL_CSI_TITLES else None


def detect_format(filename: str, text: str, declared: Optional[str] = None) -> str:
    if declared:
        f = str(declared).strip().lower()
        if f not in FORMATS:
            raise ImportError422(f"format must be one of: {', '.join(FORMATS)}")
        return f
    ext = Path(filename or "").suffix.lower()
    if ext in (".json",):
        return "json"
    if ext == ".dxf":
        return "dxf"
    if ext in (".csv", ".tsv"):
        return "csv"
    s = text.lstrip()
    if s[:1] in ("{", "["):
        return "json"
    if re.match(r"0\s*\r?\n\s*SECTION", s) or (s[:12].strip() in ("0", "999") and "ENTITIES" in s[:200000].upper()):
        return "dxf"
    return "csv"


def decode(content: bytes) -> str:
    if content.startswith(b"AutoCAD Binary DXF"):
        raise ImportError422("Binary DXF files aren't supported - re-save / export the drawing as ASCII DXF")
    if b"\x00" in content[:8192]:
        raise ImportError422("That file is binary, not a CSV, JSON or ASCII DXF file (DWG? export it as ASCII DXF)")
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return content.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ImportError422("Couldn't read the file's text encoding")


# ----------------------------------------------------------------------------- JSON / CSV -> raw rows
def parse_json(text: str) -> tuple[list[dict], dict]:
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as e:
        raise ImportError422(f"Invalid JSON: {e.msg} (line {e.lineno})")
    return rows_from_payload(payload)


def rows_from_payload(payload: Any) -> tuple[list[dict], dict]:
    header: dict = {}
    if isinstance(payload, dict):
        header = {k: payload[k] for k in HEADER_KEYS if k in payload}
        if isinstance(payload.get("estimate"), dict):
            inner = payload["estimate"]
            header.update({k: inner[k] for k in HEADER_KEYS if k in inner and k not in header})
            payload = {**inner, **{k: v for k, v in payload.items() if k != "estimate"}}
        lines = None
        for k in ("lines", "line_items", "items", "takeoff"):
            if isinstance(payload.get(k), list):
                lines = payload[k]
                break
        if lines is None:
            raise ImportError422("JSON must be a list of lines or an object with a 'lines' list")
    elif isinstance(payload, list):
        lines = payload
    else:
        raise ImportError422("JSON must be a list of lines or an object with a 'lines' list")
    rows = []
    for i, ln in enumerate(lines, 1):
        rows.append({_norm_key(k): v for k, v in ln.items()} if isinstance(ln, dict) else {"__bad__": i})
    return rows, header


def parse_csv(text: str) -> list[dict]:
    body = text.strip("\ufeff")
    lines = [ln for ln in body.splitlines() if ln.strip()]
    if not lines:
        raise ImportError422("The CSV file is empty")
    sample = "\n".join(lines[:20])
    delim = max((",", "\t", ";", "|"), key=lambda d: sample.count(d))
    # skip PlanSwift / spreadsheet title rows above the real header
    start = 0
    for i, ln in enumerate(lines[:15]):
        keys = {_norm_key(c) for c in next(csv.reader([ln], delimiter=delim))}
        if keys & set(K_DESC + K_DIV) and keys & set(K_QTY + K_COST + K_TOTAL + K_DIV + K_UNIT):
            start = i
            break
    reader = csv.DictReader(io.StringIO("\n".join(lines[start:])), delimiter=delim)
    if not reader.fieldnames:
        raise ImportError422("The CSV file has no header row")
    keys = [_norm_key(h) for h in reader.fieldnames]
    if not set(keys) & set(K_DESC + K_DIV):
        raise ImportError422("CSV header needs a description (or name / item) column and/or a csi_division column")
    out = []
    for raw in reader:
        row = {}
        for h, v in raw.items():
            if h is None:
                continue
            nk = _norm_key(h)
            if nk not in row or (row[nk] in (None, "") and v not in (None, "")):
                row[nk] = v.strip() if isinstance(v, str) else v
        out.append(row)
    return out


def build_lines(rows: list[dict], warnings: list[str], fmt: str) -> tuple[list[dict], int]:
    """raw rows -> estimating line dicts (validated); returns (lines, skipped)."""
    lines: list[dict] = []
    skipped = 0
    label = "Row" if fmt == "csv" else "Line"
    for i, r in enumerate(rows, 1 if fmt != "csv" else 2):
        if "__bad__" in r:
            skipped += 1
            warnings.append(f"{label} {i}: not an object - skipped")
            continue
        desc = _first(r, K_DESC)
        desc = str(desc).strip() if desc is not None else ""
        div_raw = _first(r, K_DIV)
        sub_raw = _first(r, K_SUB)
        if not desc and div_raw is None:
            if any(str(v).strip() for v in r.values() if v is not None):
                skipped += 1
                warnings.append(f"{label} {i}: no description or CSI division - skipped")
            continue
        if desc.lower() in TOTAL_ROWS and _first(r, K_QTY) is None:
            skipped += 1
            warnings.append(f"{label} {i}: '{desc}' looks like a totals row - skipped")
            continue
        div = _division(div_raw) or _division(sub_raw)
        if div is None:
            if desc:
                res = classify_text(desc, use_ai=False)
                div = res["csi_division"]
                why = f"'{div_raw}' isn't a CSI division" if div_raw is not None else "no CSI division"
                warnings.append(f"{label} {i}: {why} - auto-classified '{desc[:60]}' as {div} {ALL_CSI_TITLES.get(div, '')}"
                                f" ({res.get('confidence', 'low')} confidence)")
            else:
                skipped += 1
                warnings.append(f"{label} {i}: '{div_raw}' isn't a CSI MasterFormat division - skipped")
                continue
        try:
            qty = _num(_first(r, K_QTY))
            unit_cost = _num(_first(r, K_COST))
            total = _num(_first(r, K_TOTAL))
        except (ValueError, TypeError):
            skipped += 1
            warnings.append(f"{label} {i}: quantity / unit cost isn't a number - skipped")
            continue
        if any(v is not None and v < 0 for v in (qty, unit_cost, total)):
            skipped += 1
            warnings.append(f"{label} {i}: negative quantity or cost - skipped (enter credits as change orders)")
            continue
        ct_raw = _first(r, K_TYPE)
        try:
            ct = est._cost_type(ct_raw) if ct_raw is not None else "material"
        except ValidationError:
            warnings.append(f"{label} {i}: cost_type '{ct_raw}' not recognised - set to material")
            ct = "material"
        line = {"csi_division": div, "description": (desc or f"{ALL_CSI_TITLES.get(div, div)} (imported)")[:300],
                "cost_type": ct, "is_allowance": _truthy(_first(r, K_ALLOW)) or ct == "allowance",
                "quantity": qty if qty is not None else 1.0,
                "unit": (str(_first(r, K_UNIT) or ("LS" if qty is None else "EA")).strip().upper()[:12] or "EA")}
        if unit_cost is not None:
            line["unit_cost"] = unit_cost
        elif total is not None:
            line["line_cost"] = total
        else:
            line["unit_cost"] = 0.0
        if sub_raw is not None:
            line["_sub_code"] = str(sub_raw).strip()[:40]
        v = _first(r, K_VENDOR)
        if v is not None:
            line["vendor_name"] = str(v)[:200]
        n = _first(r, K_NOTES)
        if n is not None:
            line["notes"] = str(n)[:2000]
        lines.append(line)
        if len(lines) >= MAX_LINES:
            warnings.append(f"Stopped at {MAX_LINES} lines")
            break
    return lines, skipped


# ----------------------------------------------------------------------------- DXF
_UNITS = {1: ("inches", 1 / 12), 2: ("feet", 1.0), 4: ("millimeters", 1 / 304.8), 5: ("centimeters", 1 / 30.48),
          6: ("meters", 3.280839895), 3: ("miles", 5280.0), 10: ("yards", 3.0)}
_ANNOTATION = re.compile(r"(^|[-_ ])(TEXT|TXT|ANNO|DIMS?|NOTE|NOTES|TTLB|TITLE|GRID|VPORT|VIEWPORT|IDEN|PATT|HTCH|HATCH|SYMB)($|[-_ ])")
_SKIP_LAYERS = ("DEFPOINTS",)
_TEXTY = {"TEXT", "MTEXT", "DIMENSION", "HATCH", "ATTDEF", "ATTRIB", "VIEWPORT", "LEADER", "MLEADER", "TOLERANCE", "POINT"}
_PREFIX_HINT = (("FP", "21", "fire protection sprinkler"), ("FA", "28", "fire alarm"), ("LS", "28", "life safety fire alarm egress"),
                ("A", None, "architectural"), ("I", "09", "interior finishes"), ("S", "05", "structural steel"),
                ("M", "23", "mechanical hvac ductwork"), ("E", "26", "electrical"), ("P", "22", "plumbing piping"),
                ("C", "31", "civil sitework earthwork"), ("L", "32", "landscape exterior improvements"),
                ("Q", "11", "equipment"), ("T", "27", "telecommunications data"), ("F", "21", "fire protection"))
_TOKEN_HINT = {"WALL": ("09", "interior wall partition drywall"), "DOOR": ("08", "doors frames hardware"),
               "GLAZ": ("08", "glazing windows storefront"), "WIND": ("08", "windows"), "FLOR": ("09", "flooring"),
               "FLR": ("09", "flooring"), "CLNG": ("09", "ceiling acoustical"), "CEIL": ("09", "ceiling"),
               "ROOF": ("07", "roofing"), "CASE": ("12", "casework cabinets"), "FURN": ("12", "furnishings"),
               "EQPM": ("11", "equipment"), "STRS": ("05", "stairs railings"), "STAIR": ("05", "stairs"),
               "COLS": ("05", "columns"), "BEAM": ("05", "steel beams"), "FNDN": ("03", "concrete foundation footings"),
               "FOOT": ("03", "concrete footings"), "SLAB": ("03", "concrete slab"), "CONC": ("03", "concrete"),
               "MASN": ("04", "masonry cmu"), "CMU": ("04", "masonry cmu"), "INSL": ("07", "insulation"),
               "DUCT": ("23", "hvac ductwork"), "HVAC": ("23", "hvac"), "DIFF": ("23", "diffusers hvac"),
               "PIPE": ("22", "plumbing piping"), "FIXT": ("22", "plumbing fixtures"), "SPRK": ("21", "fire sprinkler"),
               "LITE": ("26", "lighting fixtures"), "LIGHT": ("26", "lighting"), "POWR": ("26", "power receptacles"),
               "POWER": ("26", "power"), "DEVC": ("26", "electrical devices"), "PANL": ("26", "electrical panels"),
               "COMM": ("27", "communications data"), "DATA": ("27", "data cabling"), "ALRM": ("28", "fire alarm"),
               "EXIT": ("28", "exit signs egress life safety"), "SIGN": ("10", "signage specialties"),
               "TOPO": ("31", "earthwork grading"), "GRAD": ("31", "grading"), "PAVE": ("32", "paving"),
               "PKNG": ("32", "parking paving striping"), "STRM": ("33", "storm drainage utilities"),
               "SSWR": ("33", "sanitary sewer utilities"), "WATR": ("33", "water utilities"), "UTIL": ("33", "site utilities"),
               "PLNT": ("32", "landscaping planting"), "FENC": ("32", "fencing"), "TOIL": ("10", "toilet accessories partitions")}


def _pairs(text: str) -> list[tuple[int, str]]:
    raw = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if raw and raw[-1].strip() == "":
        raw = raw[:-1]
    if len(raw) < 4:
        raise ImportError422("That DXF file is empty or truncated")
    out = []
    for i in range(0, len(raw) - 1, 2):
        try:
            code = int(raw[i].strip())
        except ValueError:
            raise ImportError422(f"Corrupt DXF: expected a group code on line {i + 1}, found '{raw[i].strip()[:30]}'")
        out.append((code, raw[i + 1].strip()))
    return out


def _f(v: str) -> float:
    try:
        x = float(v)
    except ValueError:
        raise ImportError422(f"Corrupt DXF: '{v[:30]}' is not a number")
    if x != x or math.isinf(x):
        raise ImportError422("Corrupt DXF: invalid coordinate")
    return x


def _poly_len(pts: list[tuple[float, float]], closed: bool) -> float:
    n = len(pts)
    if n < 2:
        return 0.0
    tot = sum(math.dist(pts[i], pts[i + 1]) for i in range(n - 1))
    return tot + (math.dist(pts[-1], pts[0]) if closed and n > 2 else 0.0)


def _shoelace(pts: list[tuple[float, float]]) -> float:
    n = len(pts)
    if n < 3:
        return 0.0
    return abs(sum(pts[i][0] * pts[(i + 1) % n][1] - pts[(i + 1) % n][0] * pts[i][1] for i in range(n))) / 2.0


def parse_dxf(text: str) -> dict:
    """ASCII DXF -> {units, factor, layers: {name: {entities, types, inserts, length, area, closed}}}."""
    pairs = _pairs(text)
    if not any(c == 0 and v.upper() == "SECTION" for c, v in pairs[:50000]):
        raise ImportError422("That file isn't a DXF drawing (no SECTION found)")
    insunits = 0
    for i, (c, v) in enumerate(pairs):
        if c == 9 and v.upper() == "$INSUNITS":
            for c2, v2 in pairs[i + 1:i + 4]:
                if c2 == 70:
                    try:
                        insunits = int(v2)
                    except ValueError:
                        insunits = 0
                    break
            break
    # ENTITIES section bounds
    start = end = None
    for i in range(len(pairs) - 1):
        if pairs[i] == (0, "SECTION") and pairs[i + 1][0] == 2 and pairs[i + 1][1].upper() == "ENTITIES":
            start = i + 2
            break
    if start is None:
        raise ImportError422("That DXF has no ENTITIES section (nothing drawn to take off)")
    for j in range(start, len(pairs)):
        if pairs[j][0] == 0 and pairs[j][1].upper() in ("ENDSEC", "EOF"):
            end = j
            break
    if end is None:
        raise ImportError422("Corrupt DXF: ENTITIES section never ends (file truncated?)")
    # split into entities
    ents: list[tuple[str, list[tuple[int, str]]]] = []
    cur_type, cur = None, []
    for c, v in pairs[start:end]:
        if c == 0:
            if cur_type is not None:
                ents.append((cur_type, cur))
            cur_type, cur = v.upper(), []
        elif cur_type is not None:
            cur.append((c, v))
    if cur_type is not None:
        ents.append((cur_type, cur))
    layers: dict[str, dict] = defaultdict(lambda: {"entities": 0, "types": defaultdict(int), "inserts": defaultdict(int),
                                                   "length": 0.0, "area": 0.0, "closed": 0})
    poly: Optional[dict] = None

    def finish_poly():
        nonlocal poly
        if poly is not None:
            L = layers[poly["layer"]]
            L["length"] += _poly_len(poly["pts"], poly["closed"])
            if poly["closed"]:
                L["area"] += _shoelace(poly["pts"])
                L["closed"] += 1
            poly = None

    for etype, codes in ents:
        layer = next((v for c, v in codes if c == 8), "0") or "0"
        if etype == "VERTEX" and poly is not None:
            x = next((_f(v) for c, v in codes if c == 10), None)
            y = next((_f(v) for c, v in codes if c == 20), None)
            if x is not None and y is not None:
                poly["pts"].append((x, y))
            continue
        if etype == "SEQEND":
            finish_poly()
            continue
        finish_poly()
        L = layers[layer]
        L["entities"] += 1
        L["types"][etype] += 1
        if etype == "LINE":
            g = {c: _f(v) for c, v in codes if c in (10, 20, 11, 21)}
            if {10, 20, 11, 21} <= set(g):
                L["length"] += math.dist((g[10], g[20]), (g[11], g[21]))
        elif etype == "LWPOLYLINE":
            pts, x = [], None
            flags = 0
            for c, v in codes:
                if c == 10:
                    x = _f(v)
                elif c == 20 and x is not None:
                    pts.append((x, _f(v)))
                    x = None
                elif c == 70:
                    try:
                        flags = int(v)
                    except ValueError:
                        flags = 0
            closed = bool(flags & 1) or (len(pts) > 2 and math.dist(pts[0], pts[-1]) < 1e-9)
            if closed and len(pts) > 2 and math.dist(pts[0], pts[-1]) < 1e-9:
                pts = pts[:-1]
            L["length"] += _poly_len(pts, closed)
            if closed and len(pts) > 2:
                L["area"] += _shoelace(pts)
                L["closed"] += 1
        elif etype == "POLYLINE":
            flags = 0
            for c, v in codes:
                if c == 70:
                    try:
                        flags = int(v)
                    except ValueError:
                        flags = 0
            poly = {"layer": layer, "pts": [], "closed": bool(flags & 1)} if not flags & (16 | 64) else None
        elif etype == "CIRCLE":
            r = next((_f(v) for c, v in codes if c == 40), 0.0)
            L["length"] += 2 * math.pi * abs(r)
        elif etype == "ARC":
            g = {c: _f(v) for c, v in codes if c in (40, 50, 51)}
            if {40, 50, 51} <= set(g):
                sweep = (g[51] - g[50]) % 360 or 360.0
                L["length"] += abs(g[40]) * math.radians(sweep)
        elif etype == "INSERT":
            L["inserts"][next((v for c, v in codes if c == 2), "BLOCK") or "BLOCK"] += 1
    finish_poly()
    name, factor = _UNITS.get(insunits, ("unknown (assumed feet)", 1.0))
    return {"insunits": insunits, "units": name, "factor": factor, "entity_count": sum(L["entities"] for L in layers.values()),
            "layers": {k: {**v, "types": dict(v["types"]), "inserts": dict(v["inserts"])} for k, v in layers.items()}}


def classify_layer(layer: str) -> tuple[str, str]:
    """CAD layer name -> (CSI division, how)."""
    up = layer.upper().strip()
    parts = [p for p in re.split(r"[-_ .|$]+", up) if p]
    head = parts[0] if parts else ""
    prefix = None
    for pre, div, words in _PREFIX_HINT:
        if head == pre or (len(head) <= 3 and head.startswith(pre) and len(pre) > 1):
            prefix = (pre, div, words)
            break
    words = []
    token_div = None
    for p in parts[1:] if prefix else parts:
        for tok, (d, w) in _TOKEN_HINT.items():
            if p.startswith(tok):
                words.append(w)
                token_div = token_div or d
                break
    text = " ".join(([prefix[2]] if prefix else []) + words + [layer.replace("-", " ").replace("_", " ")])
    res = classify_text(text, use_ai=False)
    if token_div:
        # a CAD layer token (A-DOOR, E-LITE, P-FIXT ...) is more specific than any keyword hit on the expanded text
        return token_div, f"CAD layer token ({', '.join(words[:2])}) -> {token_div} {ALL_CSI_TITLES.get(token_div, '')}"
    if res.get("matched"):
        return res["csi_division"], res.get("reason", "rules")
    if prefix and prefix[1]:
        return prefix[1], f"CAD layer prefix {prefix[0]}-"
    return "01", "no trade words in the layer name - defaulted to 01 General Requirements"


def dxf_lines(text: str, warnings: list[str], filename: str = "") -> tuple[list[dict], int, dict]:
    info = parse_dxf(text)
    f = info["factor"]
    if info["insunits"] not in _UNITS:
        warnings.append("DXF has no drawing units ($INSUNITS) - lengths and areas assume 1 drawing unit = 1 foot; verify scale")
    lines: list[dict] = []
    skipped = 0
    src = Path(filename).name if filename else "DXF"
    for layer in sorted(info["layers"]):
        L = info["layers"][layer]
        up = layer.upper()
        if up in _SKIP_LAYERS or _ANNOTATION.search(up):
            skipped += 1
            warnings.append(f"Layer '{layer}': annotation / title-block layer - skipped")
            continue
        measurable = L["length"] > 0 or L["area"] > 0 or L["inserts"]
        if not measurable:
            skipped += 1
            only = ", ".join(sorted(L["types"]))
            warnings.append(f"Layer '{layer}': nothing measurable ({only}) - skipped")
            continue
        div, how = classify_layer(layer)
        stats = ", ".join(f"{n} {t}" for t, n in sorted(L["types"].items()))
        if L["area"] > 0:
            sf = round(L["area"] * f * f, 2)
            lines.append({"csi_division": div, "description": f"[{layer}] {L['closed']} closed area(s) - {sf:,.2f} SF ({stats})"[:300],
                          "cost_type": "material", "quantity": sf, "unit": "SF", "unit_cost": 0.0,
                          "notes": f"DXF takeoff from {src}, layer {layer}. CSI: {how}"[:2000]})
        if L["length"] > 0:
            lf = round(L["length"] * f, 2)
            what = "LF of linework incl. area perimeters" if L["area"] > 0 else "LF of linework"
            lines.append({"csi_division": div, "description": f"[{layer}] {lf:,.2f} {what} ({stats})"[:300],
                          "cost_type": "material", "quantity": lf, "unit": "LF", "unit_cost": 0.0,
                          "notes": f"DXF takeoff from {src}, layer {layer}. CSI: {how}"[:2000]})
        for block, n in sorted(L["inserts"].items()):
            lines.append({"csi_division": div, "description": f"[{layer}] {n} x block '{block}'"[:300],
                          "cost_type": "material", "quantity": float(n), "unit": "EA", "unit_cost": 0.0,
                          "notes": f"DXF takeoff from {src}, layer {layer}, block {block}. CSI: {how}"[:2000]})
        if len(lines) >= MAX_LINES:
            warnings.append(f"Stopped at {MAX_LINES} lines")
            break
    if not lines:
        raise ImportError422("No measurable linework, closed areas or blocks were found in that DXF")
    warnings.append(f"DXF takeoff: {info['entity_count']} entities on {len(info['layers'])} layers (units: {info['units']}). "
                    f"Every line is priced at $0 - enter unit costs before sending the proposal.")
    return lines, skipped, info


# ----------------------------------------------------------------------------- import into an estimate
def _match_subcode(session: Session, company_id: int, div: str, code: Optional[str]) -> Optional[int]:
    if not code:
        return None
    want = re.sub(r"[^0-9A-Z]", "", code.upper())
    for sc in session.scalars(select(m.CostSubcode).where(m.CostSubcode.company_id == company_id,
                                                          m.CostSubcode.csi_division == div,
                                                          m.CostSubcode.job_id.is_(None))):
        if re.sub(r"[^0-9A-Z]", "", str(sc.code).upper()) == want:
            return sc.id
    return None


def run_import(session: Session, company_id: int, *, content: Optional[bytes] = None, filename: str = "",
               payload: Any = None, fmt: Optional[str] = None, estimate_id: Optional[int] = None, mode: str = "append",
               overrides: Optional[dict] = None, actor: str = "Office", channel: str = "api") -> dict:
    warnings: list[str] = []
    mode = (mode or "append").strip().lower()
    if mode not in ("append", "replace"):
        raise ImportError422("mode must be 'append' or 'replace'")
    header: dict = {}
    dxf_info = None
    if payload is not None:
        if isinstance(payload, (dict, list)) and fmt in (None, "json"):
            fmt = "json"
            rows, header = rows_from_payload(payload)
            lines, skipped = build_lines(rows, warnings, "json")
        else:
            raise ImportError422("JSON body must be the estimate JSON (a list of lines or {name, lines: [...]})")
    else:
        if not content:
            raise ImportError422("Upload a CSV, JSON or DXF file")
        if len(content) > MAX_IMPORT_BYTES:
            raise ImportError422("That file is too large (max 25 MB)")
        text = decode(content)
        fmt = detect_format(filename, text, fmt)
        if fmt == "json":
            rows, header = parse_json(text)
            lines, skipped = build_lines(rows, warnings, "json")
        elif fmt == "csv":
            lines, skipped = build_lines(parse_csv(text), warnings, "csv")
        else:
            lines, skipped, dxf_info = dxf_lines(text, warnings, filename)
    if not lines:
        raise ImportError422("No importable lines were found" + (f" ({warnings[0]})" if warnings else ""))
    hdr = {**header, **{k: v for k, v in (overrides or {}).items() if v not in (None, "")}}
    if estimate_id:
        e = est.get_estimate(session, company_id, int(estimate_id))
        if e.status == "converted":
            raise ImportError422("That estimate was already converted to a job - import into a new estimate instead")
        if mode == "replace":
            for ln in est._lines(session, e.id):
                session.delete(ln)
            session.flush()
        created = False
    else:
        data: dict = {"title": str(hdr.get("name") or hdr.get("title") or "").strip()
                      or (f"Imported - {Path(filename).stem}" if filename else "Imported Estimate")}
        jt = str(hdr.get("job_type") or hdr.get("contract_type") or "").strip().lower()
        if jt:
            if jt in m.PROJECT_TYPES:
                data["contract_type"] = jt
            else:
                warnings.append(f"job_type '{jt}' isn't commercial / residential - choose the contract type before pricing")
        for k in ("client_name", "client_email", "client_phone", "project_address", "notes", "scope_summary", "exclusions",
                  "payment_terms", "valid_until", "job_id", "ms_tax_enabled"):
            if hdr.get(k) not in (None, ""):
                data[k] = hdr[k]
        for k in ("overhead_pct", "profit_pct", "contingency_pct"):
            if hdr.get(k) not in (None, ""):
                try:
                    data[k] = _num(hdr[k])
                except ValueError:
                    warnings.append(f"{k} '{hdr[k]}' isn't a number - default used")
        if not data.get("contract_type"):
            data["_allow_untyped"] = True        # v8.55.0: imported without a type - saved, but priced only after a type is chosen
            if not jt:
                warnings.append("No job type in the file - choose commercial or residential before pricing")
        e = est.create_estimate(session, company_id, data, actor, channel)
        created = True
    imported = 0
    base = len(est._lines(session, e.id))
    for i, ln in enumerate(lines):
        sub = ln.pop("_sub_code", None)
        sc_id = _match_subcode(session, company_id, ln["csi_division"], sub)
        if sc_id:
            ln["subcode_id"] = sc_id
        elif sub:
            ln["notes"] = (f"Spec section {sub}" + (f" - {ln['notes']}" if ln.get("notes") else ""))[:2000]
        ln["sort_order"] = base + i
        try:
            est.add_line(session, company_id, e.id, ln, actor, channel, _audit=False)
            imported += 1
        except ServiceError as ex:
            skipped += 1
            warnings.append(f"'{ln.get('description', '')[:50]}': {ex} - skipped")
    session.flush()
    session.refresh(e)
    audit(session, company_id, "estimate.import", "estimate", e.id, actor, channel,
          {"format": fmt, "file_name": filename or None, "imported": imported, "skipped": skipped, "mode": mode,
           "created": created})
    out = {"estimate": est.estimate_json(session, e), "created": created, "mode": mode if not created else "create",
           "imported_count": imported, "skipped_count": skipped, "warnings": warnings, "format_detected": fmt}
    if dxf_info:
        out["dxf"] = {"units": dxf_info["units"], "entity_count": dxf_info["entity_count"], "layer_count": len(dxf_info["layers"])}
    return out


def template(fmt: str) -> tuple[str, str, str]:
    """-> (content, filename, media type)"""
    if fmt == "json":
        body = {"name": "Calhoun & Co - Sample Retail Build-Out", "job_type": "commercial", "client_name": "Gulf Coast Owner LLC",
                "overhead_pct": 10, "profit_pct": 10, "contingency_pct": 3,
                "notes": "Lines use Calhoun & Co CSI MasterFormat divisions (2-digit) + optional 6-digit spec section.",
                "lines": TEMPLATE_LINES}
        return json.dumps(body, indent=2), "calhoun-co-estimate-import-template.json", "application/json"
    buf = io.StringIO()
    cols = ["csi_division", "sub_code", "description", "cost_type", "is_allowance", "quantity", "unit", "unit_cost"]
    w = csv.DictWriter(buf, fieldnames=cols, lineterminator="\n")
    w.writeheader()
    for ln in TEMPLATE_LINES:
        w.writerow({k: ("TRUE" if ln[k] is True else "FALSE" if ln[k] is False else ln[k]) for k in cols})
    return buf.getvalue(), "calhoun-co-estimate-import-template.csv", "text/csv"
