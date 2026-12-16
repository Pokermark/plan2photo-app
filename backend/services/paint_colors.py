"""v8.67.0: paint-brand color lookup (Sherwin-Williams, Benjamin Moore, Behr).

People can say "Sherwin-Williams 7029", "SW 7029", "sherwin williams #5705", "SW Agreeable Gray", "Benjamin Moore HC-172",
"BM Revere Pewter" or "Behr N520-1" and the render uses that color's hex. The data is a static file in the repo
(backend/assets/paint_colors.json, sources and licenses in backend/assets/PAINT_COLORS_README.md); nothing calls a paint
company's site. A brand color that isn't in the data is reported as not found - never guessed."""
from __future__ import annotations

import difflib
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

DATA = Path(__file__).resolve().parent.parent / "assets" / "paint_colors.json"
NOTE = "Screen colors are close but not exact. Always check a real paint chip."
# common full names that the open dataset lists in a shorter form
ALIASES = {("benjamin_moore", "revere pewter"): "HC-172", ("benjamin_moore", "edgecomb gray"): "HC-173",
           ("benjamin_moore", "edgecomb grey"): "HC-173"}
BRANDS = {
    "sherwin_williams": {"name": "Sherwin-Williams", "short": "SW"},
    "benjamin_moore": {"name": "Benjamin Moore", "short": "BM"},
    "behr": {"name": "Behr", "short": "Behr"},
}
_BRAND_RX = [
    ("sherwin_williams", r"(?:\bsherwin[\s\-]*(?:williams?|willaims|willams)\b|\bsw\b|\bs[\.\s]w\.?(?=\s|#|\d))"),
    ("benjamin_moore", r"(?:\bbenjamin[\s\-]*moore\b|\bben[\s\-]*moore\b|\bbm\b|\bb[\.\s]m\.?(?=\s|#|\d))"),
    ("behr", r"\bbehr\b"),
]
_BRAND_ANY = re.compile("|".join(rx for _, rx in _BRAND_RX), re.I)
# a code that is clearly a paint code even without a brand: BM "HC-172", "OC-17", "2121-30"; Behr "N520-1", "PPU18-01", "S340-4"
_BM_CODE = re.compile(r"^(?:(?:hc|oc|cc|ac|af|cw|csp|2143|2163)[\s\-]?\d{1,4}|\d{3,4}[\s\-]\d{2}|\d{3})$", re.I)
_BEHR_CODE = re.compile(r"^(?:[a-z]{1,3}\d{1,3}[a-z]?[\s\-]\d{1,2}|\d{3}[a-f][\s\-]\d)$", re.I)
_FILLER = re.compile(r"\b(?:paint|paints|colou?r|colors|in|the|shade|of|by|brand|code|no|number|num|#)\b|#", re.I)


@lru_cache(maxsize=1)
def _load() -> dict:
    raw = json.loads(DATA.read_text(encoding="utf-8"))
    out = {}
    for key, b in raw["brands"].items():
        rows = [{"brand": key, "code": c, "name": n, "hex": h.upper()} for c, n, h in b["colors"]]
        by_code: dict[str, list] = {}
        by_name: dict[str, list] = {}
        for r in rows:
            by_code.setdefault(_code_key(r["code"]), []).append(r)
            by_name.setdefault(_name_key(r["name"]), []).append(r)
        out[key] = {"rows": rows, "by_code": by_code, "by_name": by_name}
    return out


def _code_key(s: str) -> str:
    s = re.sub(r"[^a-z0-9]", "", str(s).lower())
    return s.lstrip("0") or s


def _name_key(s: str) -> str:
    s = str(s).lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def label(r: dict) -> str:
    return f"{BRANDS[r['brand']]['short']} {r['code']} {r['name']}"


def public(r: dict) -> dict:
    return {"brand": r["brand"], "brand_name": BRANDS[r["brand"]]["name"], "short": BRANDS[r["brand"]]["short"], "code": r["code"],
            "name": r["name"], "hex": r["hex"], "label": label(r)}


def counts() -> dict:
    return {k: len(v["rows"]) for k, v in _load().items()}


def _brand_in(text: str) -> tuple[Optional[str], str]:
    for key, rx in _BRAND_RX:
        m = re.search(rx, text, re.I)
        if m:
            return key, (text[:m.start()] + " " + text[m.end():])
    return None, text


def _looks_like_code(s: str) -> bool:
    return bool(re.search(r"\d", s)) and bool(re.fullmatch(r"[a-z0-9\s\-\.#]*", s.strip(), re.I))


def _by_code(brand: str, code: str) -> list:
    d = _load()[brand]
    k = _code_key(code.replace("#", ""))
    hits = d["by_code"].get(k, [])
    if not hits and brand == "sherwin_williams" and k.isdigit():
        hits = d["by_code"].get(k, [])
    return hits


def _by_name(brand: str, name: str, fuzzy: bool = True) -> tuple[list, Optional[str]]:
    d = _load()[brand]
    k = _name_key(name)
    if not k:
        return [], None
    if k in d["by_name"]:
        return d["by_name"][k], None
    if (brand, k) in ALIASES:
        return d["by_code"].get(_code_key(ALIASES[(brand, k)]), []), None
    # "revere pewter" vs dataset "Revere Pewter"; partial: names that start with / contain the words
    part = [r for nk, rows in d["by_name"].items() if re.search(r"(?:^| )" + re.escape(k) + r"(?: |$)", nk) for r in rows]
    if part:
        return part, None
    if fuzzy:
        near = difflib.get_close_matches(k, list(d["by_name"]), n=1, cutoff=0.86)
        if near:
            return d["by_name"][near[0]], near[0]
    return [], None


def _clean_rest(s: str) -> str:
    s = _FILLER.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip(" -:,.")


def lookup(text: Any) -> Optional[dict]:
    """A whole color value ("SW 7029", "Benjamin Moore HC-172", "Behr Silver Drop") ->
    {"status": "found", ...color} | {"status": "not_found", "query", "message", "suggestions": [...]} | None when the text
    doesn't mention a paint brand or a brand-style code (so the normal color words still apply)."""
    raw = str(text or "").strip()
    if not raw or len(raw) > 120:
        return None
    brand, rest = _brand_in(raw)
    rest_c = _clean_rest(rest)
    if brand is None:
        tok = rest_c.replace(" ", "")
        if _BM_CODE.match(rest_c) and re.search(r"[a-z\-]", rest_c, re.I) and not rest_c.isdigit():
            for b in ("benjamin_moore",):
                hits = _by_code(b, rest_c)
                if hits:
                    return {"status": "found", **public(hits[0])}
        if _BEHR_CODE.match(rest_c) and re.search(r"[a-z]", rest_c, re.I):
            hits = _by_code("behr", rest_c)
            if hits:
                return {"status": "found", **public(hits[0])}
        return None
    if not rest_c:
        return {"status": "not_found", "query": raw, "message": _msg(raw, brand, []), "suggestions": []}
    if _looks_like_code(rest_c):
        hits = _by_code(brand, rest_c)
        if hits:
            return {"status": "found", **public(hits[0])}
        return {"status": "not_found", "query": raw, "message": _msg(raw, brand, []), "suggestions": []}
    hits, _ = _by_name(brand, rest_c)
    if len(hits) == 1 or (hits and len({h["hex"] for h in hits}) == 1):
        return {"status": "found", **public(hits[0])}
    if hits:
        return {"status": "not_found", "query": raw, "ambiguous": True,
                "message": f"More than one {BRANDS[brand]['name']} color matches '{raw}': " +
                           ", ".join(label(h) for h in hits[:6]) + ". Say the color number.",
                "suggestions": [public(h) for h in hits[:6]]}
    sugg = _suggest(brand, rest_c)
    return {"status": "not_found", "query": raw, "message": _msg(raw, brand, sugg), "suggestions": [public(h) for h in sugg]}


def _suggest(brand: str, name: str, n: int = 5) -> list:
    d = _load()[brand]
    k = _name_key(name)
    near = difflib.get_close_matches(k, list(d["by_name"]), n=n, cutoff=0.6)
    return [d["by_name"][x][0] for x in near]


def _msg(raw: str, brand: Optional[str], sugg: list) -> str:
    b = BRANDS[brand]["name"] if brand else "paint"
    s = f"I couldn't find that color: '{raw.strip()}' isn't in the {b} color list."
    if sugg:
        s += " Did you mean " + ", ".join(label(h) for h in sugg) + "?"
    else:
        s += " Check the brand and number, or give a color name or a hex code like #D1CBC1."
    return s


def find_in_text(text: str) -> Optional[dict]:
    """Find a paint-brand color mentioned inside a sentence ("make the siding Sherwin-Williams 7029").
    -> {"status": "found", ..., "span": (a, b)} | {"status": "not_found", ...} | None."""
    t = str(text or "")
    m = _BRAND_ANY.search(t)
    if m:
        brand, _ = _brand_in(m.group(0))
        tail = t[m.end():]
        # code right after the brand: "#5705", "7029", "HC-172", "N520-1"
        cm = re.match(r"[\s:,\-]*(?:#\s*|no\.?\s*|number\s*)?([a-z]{0,3}\d[\da-z]*(?:[\s\-]\d+[a-z]?)?)(?![\w])", tail, re.I)
        if cm and not (re.fullmatch(r"\d{1,2}", cm.group(1)) and re.match(r"\s*(?:x|by|ft|feet|foot|inch|in\b|')", tail[cm.end():], re.I)):
            res = lookup(m.group(0) + " " + cm.group(1))
            if res:
                res["span"] = (m.start(), m.end() + cm.end())
                return res
        # name after the brand: take 1-5 words and try the longest match first
        words = list(re.finditer(r"[A-Za-z][A-Za-z'\-]*", tail))
        lead = 0
        while lead < len(words) and words[lead].group(0).lower() in ("paint", "color", "colour", "in", "the"):
            lead += 1
        ws = words[lead:]
        for n in range(min(5, len(ws)), 0, -1):
            if n > 1 and ws[n - 1].start() - ws[0].start() > 60:
                continue
            phrase = tail[ws[0].start():ws[n - 1].end()]
            if brand:
                hits, _ = _by_name(brand, phrase, fuzzy=False)
                if hits and len({h["hex"] for h in hits}) == 1:
                    return {"status": "found", **public(hits[0]), "span": (m.start(), m.end() + ws[n - 1].end())}
        if ws:
            phrase = tail[ws[0].start():ws[min(3, len(ws)) - 1].end()]
            q = m.group(0) + " " + phrase
            sugg = _suggest(brand, phrase) if brand else []
            return {"status": "not_found", "query": (m.group(0) + " " + phrase).strip(), "message": _msg(q, brand, sugg),
                    "suggestions": [public(h) for h in sugg], "span": (m.start(), m.end() + ws[min(3, len(ws)) - 1].end())}
        return {"status": "not_found", "query": m.group(0), "message": _msg(m.group(0), brand, []), "suggestions": [],
                "span": (m.start(), m.end())}
    # brand-less codes like "HC-172" or "N520-1"
    for cm in re.finditer(r"\b([a-z]{1,3}-?\d{1,4}-\d{1,2}|\d{3,4}-\d{2}|hc[\s\-]?\d{2,3})\b", t, re.I):
        res = lookup(cm.group(1))
        if res and res["status"] == "found":
            res["span"] = (cm.start(), cm.end())
            return res
    return None


def search(q: str, brand: Optional[str] = None, limit: int = 20) -> list[dict]:
    """Picker search: brand + number or name, or just a name / number. Exact matches first, then starts-with, then contains."""
    q = str(q or "").strip()
    if not q:
        return []
    b, rest = _brand_in(q)
    if brand in BRANDS:
        b = brand
    rest = _clean_rest(rest) or q
    keys = [b] if b else list(BRANDS)
    exact, starts, contains = [], [], []
    code_q = _code_key(rest) if _looks_like_code(rest) else None
    nq = _name_key(rest)
    for k in keys:
        d = _load()[k]
        if code_q:
            for r in d["rows"]:
                ck = _code_key(r["code"])
                (exact if ck == code_q else starts if ck.startswith(code_q) else contains if code_q in ck else []).append(r)
        if nq and not (code_q and code_q.isdigit()):
            for r in d["rows"]:
                nk = _name_key(r["name"])
                if nk == nq:
                    exact.append(r)
                elif nk.startswith(nq) or any(w.startswith(nq) for w in nk.split()):
                    starts.append(r)
                elif nq in nk:
                    contains.append(r)
    out, seen = [], set()
    for r in exact + starts + contains:
        key = (r["brand"], r["code"], r["name"])
        if key not in seen:
            seen.add(key)
            out.append(public(r))
        if len(out) >= limit:
            break
    return out


def label_for_hex_text(value: Any) -> Optional[str]:
    """If a stored value is a brand label ("SW 7029 Agreeable Gray"), return it."""
    s = str(value or "")
    return s if _BRAND_ANY.search(s) else None
