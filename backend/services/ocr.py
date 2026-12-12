"""Receipt photo OCR -> structured receipt fields + CSI MasterFormat division suggestion.

Default engine: Tesseract 5 running locally (pytesseract + Pillow); no API keys and no data leaves the box.
Optional upgrade: a vision LLM, enabled through environment variables:
    CONTRACTOR_OPS_VISION_PROVIDER = openai | xai | anthropic      (unset or 'local' = Tesseract only)
    CONTRACTOR_OPS_VISION_API_KEY  = <key>
    CONTRACTOR_OPS_VISION_MODEL    = <model name>   (required, e.g. a vision-capable model from that provider)
    CONTRACTOR_OPS_VISION_BASE_URL = <optional override for OpenAI-compatible endpoints>
If the vision call fails for any reason, the scan falls back to local OCR and adds a warning.
Every result is a SUGGESTION: the person submitting reviews the fields before saving.
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import urllib.request
from datetime import date
from decimal import Decimal
from typing import Any, Optional

from .csi import CSI_TITLES


class OcrUnavailable(RuntimeError):
    """No OCR engine available (tesseract binary / pytesseract missing)."""


class ImageError(ValueError):
    """Upload could not be read as an image."""


MAX_SCAN_BYTES = 15 * 1024 * 1024

# ----------------------------------------------------------------------------- CSI keyword map
# (regex, weight). Matched against item lines (x2), vendor name (x3) and full text (x1).
CSI_KEYWORDS: dict[str, list[tuple[str, int]]] = {
    "01": [(r"\bfuel\b|\bgasoline\b|\bdiesel\b|\bunleaded\b", 3), (r"porta(ble)?[- ]?(john|toilet|potty)", 3),
           (r"\bdumpster\b|\broll[- ]?off\b", 3), (r"\brental\b|\brent\b", 2), (r"\bsafety\b|\bgloves?\b|\bhard ?hat\b|\bvest\b", 2),
           (r"\btarp\b|\bgenerator\b|\bice\b|\bwater\b|\bblades?\b|\bdrill bits?\b|\btape measure\b|\btools?\b", 1)],
    "02": [(r"\bdemo(lition)?\b|\babatement\b|\basbestos\b|\bhaul[- ]?off\b", 3)],
    "03": [(r"\bconcrete\b|\bready[- ]?mix\b|\breadymix\b", 3), (r"\brebar\b|#[345] bar|\bwire mesh\b|\bremesh\b", 3),
           (r"\bquikrete\b|\bsakrete\b|\bportland\b|\bcement\b(?! glue)", 2), (r"\bform ties?\b|\bchairs?\b|\banchor bolts?\b", 1)],
    "04": [(r"\bmortar\b|\bbricks?\b|\bcmu\b|\bmasonry\b|\bstone veneer\b|\bconcrete block\b", 3)],
    "05": [(r"\blintels?\b|\bangle iron\b|\bstructural steel\b|\bsteel (beam|plate|tube)\b|\bi[- ]?beam\b", 3)],
    "06": [(r"\blumber\b|\bplywood\b|\bosb\b|\bcdx\b|\bsyp\b|\bstuds?\b|\bjoists?\b|\blvl\b|\bframing\b", 3),
           (r"\b2\s?x\s?(4|6|8|10|12)\b|\b4\s?x\s?(4|6)\b", 3), (r"\btreated\b|\bp\.?t\.?\b|\bsheathing\b|\btruss(es)?\b", 2),
           (r"\btrim\b|\bmoulding\b|\bmolding\b|\bhurricane (strap|tie)s?\b|\bsimpson\b|\bjoist hangers?\b", 2),
           (r"\bnails?\b|\bscrews?\b|\bfasteners?\b|\b\d{1,2}d\b", 1)],
    "07": [(r"\bshingles?\b|\broofing\b|\bunderlayment\b|\bfelt\b|\bflashing\b|\bdrip edge\b|\bice (&|and) water\b", 3),
           (r"\binsulation\b|\bhouse ?wrap\b|\btyvek\b|\bsealant\b|\bcaulk\b|\bgutters?\b|\bsoffit\b|\bmetal roof\b", 2)],
    "08": [(r"\bdoors?\b|\bwindows?\b|\bhinges?\b|\blocksets?\b|\bdeadbolts?\b|\bstorefront\b|\bglazing\b|\bglass\b", 2)],
    "09": [(r"\bdrywall\b|\bsheetrock\b|\bgypsum\b|\bjoint compound\b|\bcorner bead\b|\bmud\b", 3),
           (r"\bpaint\b|\bprimer\b|\bstain\b|\btiles?\b|\bthinset\b|\bgrout\b|\bflooring\b|\bcarpet\b|\blvp\b|\bvinyl plank\b", 3),
           (r"\bmetal studs?\b|\bceiling tiles?\b|\bact grid\b|\btexture\b|\brollers?\b|\bbrush(es)?\b", 2)],
    "10": [(r"\bgrab bars?\b|\btoilet partitions?\b|\bfire extinguishers?\b|\bsignage\b|\bmailbox(es)?\b|\btowel bars?\b", 3)],
    "22": [(r"\bpipe\b|\bpvc\b|\bcpvc\b|\bpex\b|\babs\b|\bfittings?\b|\belbows?\b|\bcouplings?\b|\bsharkbite\b", 3),
           (r"\bvalves?\b|\bfaucets?\b|\btoilets?\b|\bwater heater\b|\bdrains?\b|\bp[- ]?trap\b|\bplumbing\b|\bcopper\b|\bpvc cement\b", 2)],
    "23": [(r"\bducts?\b|\bductwork\b|\bhvac\b|\bflex duct\b|\bplenum\b|\bdiffusers?\b|\bregisters?\b|\bgrilles?\b", 3),
           (r"\bcondensers?\b|\bair handler\b|\brefrigerant\b|\bthermostats?\b|\bmini[- ]?split\b|\bair filters?\b", 2)],
    "26": [(r"\bwire\b|\bromex\b|\bthhn\b|\bbreakers?\b|\bpanels?\b|\bconduit\b|\bemt\b|\bjunction box(es)?\b|\bj[- ]?box\b", 3),
           (r"\boutlets?\b|\breceptacles?\b|\bswitch(es)?\b|\bgfci\b|\bwire nuts?\b|\belectrical\b|\blight fixtures?\b|\bmeter base\b", 2)],
    "31": [(r"\bfill dirt\b|\bexcavat\w*\b|\bgrading\b|\bsilt fence\b|\berosion\b|\btopsoil\b", 3)],
    "32": [(r"\basphalt\b|\bpavers?\b|\bsod\b|\blandscap\w*\b|\bmulch\b|\bfenc(e|ing)\b|\bplants?\b", 2)],
    "33": [(r"\bsewer\b|\bwater (main|meter|tap)\b|\bseptic\b|\bmanhole\b|\bstorm drain\b", 3)],
}
VENDOR_HINTS: list[tuple[str, str]] = [
    (r"lumber|building supply|truss|millwork", "06"), (r"electric", "26"), (r"plumb", "22"), (r"drywall|paint|tile|floor", "09"),
    (r"ready[- ]?mix|concrete|rebar", "03"), (r"glass|door|window", "08"), (r"roof", "07"), (r"hvac|heating|air cond|mechanical", "23"),
    (r"rental|fuel|gas station|chevron|shell|exxon|texaco|valero|circle k|race ?trac|murphy", "01"),
]

# ----------------------------------------------------------------------------- text parsing
MONEY_RE = re.compile(r"(?<![\d.,])-?[$S]?\s?(\d{1,3}(?:,\d{3})+|\d+)[.,](\d{2})(?![\d%])")
NON_ITEM = re.compile(r"sub\s*-?\s*total|\btotal\b|\btax\b|\bvisa\b|master\s*card|\bamex\b|discover|\bdebit\b|\bcredit\b|"
                      r"\bcash\b|\bchange\b|\bbalance\b|\btender\w*\b|\bauth\w*\b|\bapproved\b|\bsavings?\b|\bpaid\b|\bdue\b|"
                      r"card\s*#|\*{3,}|\bchip\b|\bref\b", re.I)
MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def _amounts(line: str) -> list[Decimal]:
    return [Decimal(a.replace(",", "") + "." + b) for a, b in MONEY_RE.findall(line)]


def _valid_date(y: int, m: int, d: int) -> Optional[date]:
    if y < 100:
        y += 2000
    try:
        dt = date(y, m, d)
    except ValueError:
        return None
    return dt if 2000 <= dt.year <= 2100 else None


def find_date(lines: list[str]) -> Optional[date]:
    ordered = [l for l in lines if re.search(r"date", l, re.I)] + lines
    for line in ordered:
        s = line.replace("O", "0") if re.search(r"\d", line) else line
        for m in re.finditer(r"\b(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\b", s):
            dt = _valid_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            if dt:
                return dt
        for m in re.finditer(r"\b(\d{1,2})[-/.](\d{1,2})[-/.](\d{4}|\d{2})\b", s):
            dt = _valid_date(int(m.group(3)), int(m.group(1)), int(m.group(2)))
            if dt:
                return dt
        for m in re.finditer(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2}),?\s+(\d{4})\b", line, re.I):
            dt = _valid_date(int(m.group(3)), MONTHS[m.group(1).lower()[:3]], int(m.group(2)))
            if dt:
                return dt
    return None


def find_vendor(lines: list[str]) -> Optional[str]:
    for line in lines[:8]:
        s = re.sub(r"[^A-Za-z0-9&'.,\- ]", " ", line)
        s = re.sub(r"\s{2,}", " ", s).strip(" .,-")
        letters = sum(c.isalpha() for c in s)
        if letters < 4 or letters < len(s.replace(" ", "")) * 0.6:
            continue
        low = s.lower()
        if re.match(r"^\d", s) or re.search(r"\b(receipt|welcome|invoice|store #|thank|www\.|\.com|phone|tel)\b", low):
            continue
        if re.search(r"\b(rd|road|st|street|ave|avenue|hwy|highway|blvd|suite|ste)\b\.?", low) and re.search(r"\d", s):
            continue
        return s.title() if s.isupper() else s
    return None


def find_totals(lines: list[str]) -> dict:
    out: dict[str, Any] = {"total": None, "subtotal": None, "tax": None, "total_source": None}
    best_rank = -1
    for line in lines:
        low = line.lower()
        amts = _amounts(line)
        if not amts:
            continue
        val = amts[-1]
        if re.search(r"sub\s*-?\s*total", low):
            out["subtotal"] = val
            continue
        if re.search(r"\btax\b", low) and not re.search(r"grand\s*total|total\s*due|amount\s*due", low):
            out["tax"] = val
            continue
        rank = -1
        if re.search(r"grand\s*total|total\s*due|amount\s*due|balance\s*due|total\s*sale|invoice\s*total", low):
            rank = 2
        elif re.search(r"\btotal\b|\btotai\b|\bt0tal\b", low):
            rank = 1
        if rank >= best_rank and rank >= 0:
            best_rank, out["total"], out["total_source"] = rank, val, "total line"
    if out["total"] is None:
        cands = [a for l in lines if not re.search(r"sub\s*-?\s*total|\btax\b|\bchange\b", l, re.I) for a in _amounts(l)]
        if out["subtotal"] is not None and out["tax"] is not None:
            out["total"], out["total_source"] = out["subtotal"] + out["tax"], "subtotal + tax"
        elif cands:
            out["total"], out["total_source"] = max(cands), "largest amount"
    return out


def _alpha(s: str) -> int:
    return sum(c.isalpha() for c in MONEY_RE.sub(" ", s))


def find_items(lines: list[str]) -> list[str]:
    # Two-line items (description line, then "qty @ price   extended") are merged first.
    merged: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        if (not _amounts(line) and _alpha(line) >= 3 and _amounts(nxt) and _alpha(nxt) < 3
                and not NON_ITEM.search(line) and not NON_ITEM.search(nxt)):
            merged.append(line + "   " + nxt)
            i += 2
            continue
        merged.append(line)
        i += 1
    items = []
    for line in merged:
        if not _amounts(line) or NON_ITEM.search(line):
            continue
        t = MONEY_RE.sub(" ", line)
        t = re.sub(r"\b\d+\s*@\s*", " ", t)
        t = re.sub(r"(^|\s)(\d{5,}|qty|ea|@)(?=\s|$)", " ", t, flags=re.I)
        t = re.sub(r"[^A-Za-z0-9#/&\-\.\" ]", " ", t)
        t = re.sub(r"\s{2,}", " ", t).strip(" -.")
        if sum(c.isalpha() for c in t) >= 3:
            items.append(t)
    return items


def suggest_csi(vendor: Optional[str], items: list[str], text: str) -> dict:
    scores: dict[str, int] = {}
    hits: dict[str, list[str]] = {}

    def add(code: str, pts: int, kw: str):
        scores[code] = scores.get(code, 0) + pts
        if kw and kw.lower() not in hits.setdefault(code, []):
            hits[code].append(kw.lower())

    items_text = "\n".join(items).lower()
    full = text.lower()
    for code, pats in CSI_KEYWORDS.items():
        for pat, w in pats:
            for m in re.finditer(pat, items_text):
                add(code, w * 2, m.group(0))
            n_full = len(re.findall(pat, full))
            if n_full:
                add(code, w, "")
    if vendor:
        for pat, code in VENDOR_HINTS:
            if re.search(pat, vendor, re.I):
                add(code, 6, f"vendor: {vendor}")
    if not scores:
        return {"code": "01", "name": CSI_TITLES["01"], "matched": [], "confidence": "low",
                "reason": "No construction keywords found - defaulted to 01 General Requirements"}
    ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    code, top = ranked[0]
    second = ranked[1][1] if len(ranked) > 1 else 0
    conf = "high" if top >= 8 and top >= 2 * second else "medium" if top >= 4 else "low"
    return {"code": code, "name": CSI_TITLES[code], "matched": hits.get(code, [])[:6], "confidence": conf,
            "scores": dict(ranked[:4]), "reason": "Keyword match on items/vendor"}


def parse_receipt_text(text: str) -> dict:
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    vendor = find_vendor(lines)
    rdate = find_date(lines)
    totals = find_totals(lines)
    items = find_items(lines)
    csi = suggest_csi(vendor, items, text or "")
    warnings: list[str] = []
    consistent = None
    if totals["total"] is not None and totals["subtotal"] is not None and totals["tax"] is not None:
        consistent = abs(totals["subtotal"] + totals["tax"] - totals["total"]) <= Decimal("0.02")
        if not consistent:
            warnings.append("Subtotal + tax does not equal total - double-check the amount")
    if rdate is None:
        warnings.append("No date found")
    if vendor is None:
        warnings.append("No vendor name found")
    if totals["total"] is None:
        warnings.append("No total found")
    found = sum(x is not None for x in (vendor, rdate, totals["total"]))
    if found == 3 and totals["total_source"] == "total line" and consistent is not False:
        confidence = "high"
    elif totals["total"] is not None and found >= 2:
        confidence = "medium"
    else:
        confidence = "low"
    desc = ""
    if items:
        shown = items[:4]
        desc = "Items: " + ", ".join(shown) + (f" (+{len(items) - 4} more)" if len(items) > 4 else "")
        desc = desc[:300]
    return {
        "vendor": vendor, "receipt_date": rdate.isoformat() if rdate else None,
        "amount": float(totals["total"]) if totals["total"] is not None else None,
        "subtotal": float(totals["subtotal"]) if totals["subtotal"] is not None else None,
        "tax": float(totals["tax"]) if totals["tax"] is not None else None,
        "amount_source": totals["total_source"], "totals_consistent": consistent,
        "description": desc, "line_items": items[:25],
        "suggested_csi_code": csi["code"], "suggested_csi_name": csi["name"],
        "csi_confidence": csi["confidence"], "csi_matched_keywords": csi["matched"],
        "confidence": confidence, "warnings": warnings,
    }


# ----------------------------------------------------------------------------- engines
def _load_image(data: bytes):
    try:
        from PIL import Image, ImageOps
    except ImportError as exc:  # pragma: no cover
        raise OcrUnavailable("Pillow is not installed") from exc
    if not data:
        raise ImageError("Empty upload")
    if len(data) > MAX_SCAN_BYTES:
        raise ImageError("Image is larger than 15 MB")
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception as exc:
        raise ImageError("Could not read the image. Use a JPG, PNG or WEBP photo "
                         "(iPhone HEIC: set Camera > Formats > Most Compatible, or upload a screenshot).") from exc
    img = ImageOps.exif_transpose(img)
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    return img


def _prep(img):
    from PIL import ImageFilter, ImageOps
    g = ImageOps.grayscale(img)
    w, h = g.size
    if w < 1400:                                   # upscale small/phone-compressed images
        f = 1400 / w
        g = g.resize((int(w * f), int(h * f)))
    elif w > 3000:
        f = 3000 / w
        g = g.resize((int(w * f), int(h * f)))
    g = ImageOps.autocontrast(g, cutoff=1)
    return g.filter(ImageFilter.SHARPEN)


def tesseract_info() -> Optional[str]:
    try:
        import pytesseract
        return f"tesseract {pytesseract.get_tesseract_version()} (local)"
    except Exception:
        return None


def _score(parsed: dict) -> int:
    return sum(parsed.get(k) is not None for k in ("vendor", "receipt_date", "amount")) * 2 + \
        (1 if parsed.get("amount_source") == "total line" else 0) + (1 if parsed.get("totals_consistent") else 0)


def local_ocr(data: bytes) -> tuple[str, dict, str]:
    try:
        import pytesseract
    except ImportError as exc:
        raise OcrUnavailable("pytesseract is not installed (pip install pytesseract) ") from exc
    engine = tesseract_info()
    if engine is None:
        raise OcrUnavailable("Tesseract binary not found (apt-get install tesseract-ocr)")
    img = _prep(_load_image(data))
    best: Optional[tuple[str, dict]] = None
    for psm in (6, 4, 11):
        text = pytesseract.image_to_string(img, lang="eng", config=f"--oem 1 --psm {psm}")
        parsed = parse_receipt_text(text)
        if best is None or _score(parsed) > _score(best[1]):
            best = (text, parsed)
        if _score(best[1]) >= 7:
            break
    return best[0], best[1], engine


# ----------------------------------------------------------------------------- optional vision LLM
VISION_PROMPT = ("Read this purchase receipt. Reply with ONLY a JSON object with keys: vendor (store name), "
                 "receipt_date (YYYY-MM-DD), subtotal (number or null), tax (number or null), total (number, the final "
                 "amount paid), line_items (array of short item descriptions). No commentary.")


def vision_config() -> Optional[dict]:
    provider = (os.environ.get("CONTRACTOR_OPS_VISION_PROVIDER") or "").strip().lower()
    if provider in ("", "local", "tesseract", "none"):
        return None
    return {"provider": provider, "key": os.environ.get("CONTRACTOR_OPS_VISION_API_KEY"),
            "model": os.environ.get("CONTRACTOR_OPS_VISION_MODEL"), "base": os.environ.get("CONTRACTOR_OPS_VISION_BASE_URL")}


def _post_json(url: str, body: dict, headers: dict, timeout: int = 60) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def _vision_scan(data: bytes, mime: str, cfg: dict) -> tuple[dict, str]:
    if not cfg["key"] or not cfg["model"]:
        raise RuntimeError("CONTRACTOR_OPS_VISION_API_KEY and CONTRACTOR_OPS_VISION_MODEL must both be set")
    b64 = base64.b64encode(data).decode()
    if cfg["provider"] == "anthropic":
        r = _post_json(cfg["base"] or "https://api.anthropic.com/v1/messages",
                       {"model": cfg["model"], "max_tokens": 800, "messages": [{"role": "user", "content": [
                           {"type": "image", "source": {"type": "base64", "media_type": mime, "data": b64}},
                           {"type": "text", "text": VISION_PROMPT}]}]},
                       {"x-api-key": cfg["key"], "anthropic-version": "2023-06-01"})
        text = "".join(c.get("text", "") for c in r.get("content", []))
    elif cfg["provider"] in ("openai", "xai", "openai-compatible"):
        base = cfg["base"] or ("https://api.x.ai/v1" if cfg["provider"] == "xai" else "https://api.openai.com/v1")
        r = _post_json(base.rstrip("/") + "/chat/completions",
                       {"model": cfg["model"], "messages": [{"role": "user", "content": [
                           {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
                           {"type": "text", "text": VISION_PROMPT}]}]},
                       {"Authorization": f"Bearer {cfg['key']}"})
        text = r["choices"][0]["message"]["content"]
    else:
        raise RuntimeError(f"Unknown vision provider '{cfg['provider']}'")
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise RuntimeError("Vision model did not return JSON")
    return json.loads(m.group(0)), text


def _from_vision(v: dict, raw: str) -> dict:
    items = [str(x) for x in (v.get("line_items") or [])][:25]
    parsed = parse_receipt_text(raw)                      # reuse warnings/structure
    vendor = (v.get("vendor") or "").strip() or None
    total = v.get("total")
    try:
        rdate = date.fromisoformat(str(v.get("receipt_date"))[:10]).isoformat()
    except ValueError:
        rdate = None
    csi = suggest_csi(vendor, items, "\n".join(items))
    parsed.update({
        "vendor": vendor, "receipt_date": rdate, "amount": float(total) if total is not None else None,
        "subtotal": v.get("subtotal"), "tax": v.get("tax"), "amount_source": "vision model", "line_items": items,
        "description": ("Items: " + ", ".join(items[:4]) + (f" (+{len(items) - 4} more)" if len(items) > 4 else ""))[:300] if items else "",
        "suggested_csi_code": csi["code"], "suggested_csi_name": csi["name"], "csi_confidence": csi["confidence"],
        "csi_matched_keywords": csi["matched"],
        "confidence": "high" if vendor and rdate and total is not None else "medium" if total is not None else "low",
        "warnings": [],
    })
    return parsed


def scan_receipt(data: bytes, content_type: Optional[str] = None, filename: Optional[str] = None) -> dict:
    """Main entry: returns structured fields + suggested CSI division + raw_text + engine."""
    warnings: list[str] = []
    ct = (content_type or "").split(";")[0].strip().lower()
    if ct == "application/pdf" or (filename or "").lower().endswith(".pdf"):
        raise ImageError("PDF scanning is not supported yet - upload a photo (JPG/PNG) of the receipt")
    cfg = vision_config()
    if cfg:
        try:
            _load_image(data)  # validate
            v, raw = _vision_scan(data, ct if ct.startswith("image/") else "image/jpeg", cfg)
            out = _from_vision(v, raw)
            out.update(raw_text=raw, engine=f"vision:{cfg['provider']}:{cfg['model']}")
            return out
        except ImageError:
            raise
        except Exception as exc:  # fall back to local OCR
            warnings.append(f"Vision provider failed ({str(exc)[:120]}); used local OCR instead")
    text, parsed, engine = local_ocr(data)
    parsed["warnings"] = warnings + parsed["warnings"]
    parsed.update(raw_text=text, engine=engine)
    return parsed
