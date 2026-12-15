"""v8.26.1: color schemes (palettes) for the Rendering tab's "Color scheme" picker.

A scheme fills every color field of a scene at once (roof, siding / walls, trim, accents, door, shutters; commercial surfaces and
interior pieces too); each color can still be changed after. The palettes come from the render service's presets when it has them
(raw color_schemes / color_palettes / palettes: name -> {label, style, scenes?, colors: {role or field: hex|name} or [hex, ...]});
until then the app's own built-in list is used, so the picker always works. Nothing here calls the service."""
from __future__ import annotations

import re
from typing import Any, Optional

ROLES = ("body", "trim", "roof", "accent", "secondary", "door", "shutters")
ROLE_FIELDS = {
    "body": ("siding_color", "facade_color", "wall_color", "cabinet_color", "builtin_color"),
    "trim": ("trim_color",),
    "roof": ("roof_color",),
    "accent": ("accent_color", "awning_color"),
    "secondary": ("island_color", "vanity_color", "wainscot_color", "sofa_color"),
    "door": ("door_color",),
    "shutters": ("shutter_color",),
}
FALLBACK_SERVICE_KEYS = ("color_schemes", "color_palettes", "palettes", "exterior_palettes")
_HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")

BUILTIN = (
    ("coastal_classic", "Coastal classic", "coastal", dict(body="#EEEAE0", trim="#F0F0EA", roof="#4A4843", accent="#6F8FA6", secondary="#D5DCD3")),
    ("sea_breeze", "Sea breeze", "coastal", dict(body="#D5DCD3", trim="#EEEAE0", roof="#B7BBBC", accent="#2E5E86", secondary="#9AA88E")),
    ("gulf_sunset", "Gulf sunset", "warm", dict(body="#E3D3B5", trim="#EEEAE0", roof="#5A4632", accent="#B5653E", secondary="#D9C9A8")),
    ("modern_charcoal", "Modern charcoal", "modern", dict(body="#B9BEC0", trim="#1A1A1A", roof="#3A3D40", accent="#A88B63", secondary="#4A4843")),
    ("farmhouse_white", "Farmhouse white", "farmhouse", dict(body="#F0F0EA", trim="#1A1A1A", roof="#3A3D40", accent="#2C4535", secondary="#D6CDB7")),
    ("bayou_green", "Bayou green", "traditional", dict(body="#D6CDB7", trim="#F0F0EA", roof="#3B3129", accent="#2C4535", secondary="#7A2B22")),
    ("navy_and_stone", "Navy & stone", "traditional", dict(body="#1F2C44", trim="#EEEAE0", roof="#B7BBBC", accent="#A88B63", secondary="#D6CDB7")),
    ("industrial_slate", "Industrial slate", "modern", dict(body="#A9AAA5", trim="#3B3129", roof="#4A4843", accent="#7A2B22", secondary="#B7BBBC")),
)


def _hex(v: Any, named: dict) -> Optional[str]:
    if not isinstance(v, str):
        return None
    if _HEX.match(v):
        return v.upper()
    n = named.get(v)
    if isinstance(n, dict):
        n = n.get("hex")
    return n.upper() if isinstance(n, str) and _HEX.match(n) else None


def _rgb(h: str) -> tuple:
    return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))


def _nearest(hexv: str, options: list) -> Optional[Any]:
    best, bd = None, 10 ** 9
    for o in options:
        oh = o.get("hex")
        if isinstance(oh, str) and _HEX.match(oh):
            d = sum((a - b) ** 2 for a, b in zip(_rgb(hexv), _rgb(oh)))
            if d < bd:
                best, bd = o.get("value"), d
    return best


def _roles_from(entry: Any, named: dict) -> dict:
    """service entry -> {role or field name: #HEX}"""
    src = entry.get("colors") if isinstance(entry, dict) and "colors" in entry else entry.get("roles") if isinstance(entry, dict) and "roles" in entry else entry
    out = {}
    if isinstance(src, dict):
        for k, v in src.items():
            h = _hex(v, named)
            if h and isinstance(k, str):
                out[k] = h
    elif isinstance(src, list):
        for role, v in zip(ROLES, src):
            h = _hex(v, named)
            if h:
                out[role] = h
    return out


def _values(roles: dict, fields: list) -> dict:
    """roles / field names -> {field name: value} for the fields this scene really has"""
    by_name = {f["name"]: f for f in fields}
    vals = {}
    for k, h in roles.items():
        if k in by_name and by_name[k].get("kind") == "color":
            vals[k] = h
        for fname in ROLE_FIELDS.get(k, ()):
            if fname in by_name and by_name[fname].get("kind") == "color":
                vals.setdefault(fname, h)
    if "roof" in roles and "roof_color" not in by_name:                 # preset-only roofs (metal): the nearest preset by color
        for fname, f in by_name.items():
            if fname.startswith("roof_") and f.get("kind") == "select" and any(o.get("hex") for o in f.get("options", [])):
                near = _nearest(roles["roof"], f["options"])
                if near is not None:
                    vals[fname] = near
    return vals


def service_palettes(scene_key: str, fields: list, raw: dict) -> list:
    """v0.11.0 render service palettes[] -> picker cards. applies_to[scene] gives the exact field values for that scene."""
    pals = raw.get("palettes")
    if not isinstance(pals, list):
        return []
    names = {f["name"] for f in fields}
    out = []
    for p in pals:
        if not isinstance(p, dict) or not p.get("id"):
            continue
        ap = p.get("applies_to")
        vals = ap.get(scene_key) if isinstance(ap, dict) else None
        if not isinstance(vals, dict):
            continue
        vals = {k: v for k, v in vals.items() if k in names and v not in (None, "")}
        if not vals:
            continue
        sw = [h.upper() for h in (p.get("swatches") or []) if isinstance(h, str) and _HEX.match(h)][:6]
        thumb = p.get("thumbnail")
        styles = [str(x)[:30] for x in (p.get("styles") or []) if isinstance(x, str)]
        labels = {}
        surf = p.get("surfaces") if isinstance(p.get("surfaces"), dict) else {}
        for k, v in vals.items():
            if not (isinstance(v, str) and _HEX.match(v)):
                continue
            for role in surf.values():
                if isinstance(role, dict) and isinstance(role.get("hex"), str) and role["hex"].upper() == v.upper() and isinstance(role.get("name"), str):
                    labels[k] = role["name"][:40]
                    break
        out.append({"key": "pal-" + str(p["id"]), "labels": labels, "label": str(p.get("name") or p["id"])[:60], "style": styles[0] if styles else "",
                    "styles": styles, "scheme": str(p.get("scheme") or "")[:20], "description": str(p.get("description") or "")[:300],
                    "swatches": sw, "thumbnail": thumb if isinstance(thumb, str) and thumb.startswith("data:image/") else None,
                    "values": vals, "source": "service"})
    return out


def schemes_for(scene_key: str, fields: list, raw: dict) -> list:
    pals = service_palettes(scene_key, fields, raw)
    if pals:
        return pals + [x for x in _legacy_schemes(scene_key, fields, raw) if x["source"] != "built-in"]
    return _legacy_schemes(scene_key, fields, raw)


def _legacy_schemes(scene_key: str, fields: list, raw: dict) -> list:
    named = raw.get("named_colors") or {}
    out, seen = [], set()

    def add(key, label, style, roles, source):
        vals = _values(roles, fields)
        if not vals or key in seen:
            return
        seen.add(key)
        sw = []
        for h in list(roles.values()) + [v for v in vals.values() if isinstance(v, str) and _HEX.match(v)]:
            if h not in sw:
                sw.append(h)
        out.append({"key": key, "label": label, "style": style or "", "swatches": sw[:6], "values": vals, "source": source})

    for sk in FALLBACK_SERVICE_KEYS:
        data = raw.get(sk)
        if not isinstance(data, dict):
            continue
        for key, entry in data.items():
            if not isinstance(entry, dict):
                continue
            only = entry.get("scenes") or entry.get("scene_types")
            if isinstance(only, list) and only and scene_key not in only:
                continue
            label = str(entry.get("label") or entry.get("name") or key.replace("_", " ").title())[:40]
            add("svc-" + str(key), label, str(entry.get("style") or "")[:20], _roles_from(entry, named), "service")
    for key, label, style, roles in BUILTIN:
        add(key, label, style, roles, "built-in")
    return out
