"""v8.24.0 (Phase 38, Layer 1): free-form rendering requests for Ask AI.

The render service (arch-render-plugin) publishes every field it accepts in GET /v1/presets (JSON schema per scene type:
numbers with ranges, choice lists, colors). This module turns what a person actually says - "40 by 60 metal shop, 6/12 roof,
sage green walls, dark bronze trim, midday" - into those exact fields:

- field_catalog(): every field of a scene as a structured, typed list (kind, units, range, choices, default, which building
  type it applies to) - what the assistant is shown instead of bare choice lists.
- normalize(): lenient in, strict out. Accepts friendly names ("width", "pitch", "walls"), units ("40'", "6/12", "8 ft 6 in"),
  color words ("sage green" -> #9AA88E) and near-miss choices ("noon" -> midday). Anything that is only offered as presets is
  mapped to the NEAREST preset and recorded in notes, numbers outside the service's range are clamped and recorded, and
  fields that don't apply to the chosen building type are dropped and recorded. The result then still goes through
  rendering.clean_options() (the service's own schema), and the service's POST /v1/specs/validate when it has it.
- summary(): the plain-language "what will be rendered" text shown on the Confirm card (English or Spanish).
No network calls here.
"""
from __future__ import annotations

import difflib
import re
from typing import Any, Optional

from . import operations as ops

# ----------------------------------------------------------------------------- colors
# Common paint / siding / metal-panel color names -> sRGB hex (approximations of the usual trade colors; the render service
# accepts any #RRGGBB, and its own named colors are used as-is when the words match one of them).
COLOR_WORDS: dict[str, str] = {
    "white": "#F2F1EC", "bright white": "#F7F7F4", "polar white": "#F0F0EA", "snow white": "#F4F4F0", "off white": "#EEEADF",
    "ivory": "#EFE8D4", "cream": "#EFE6CF", "eggshell": "#EFE9DB", "alabaster": "#EDEAE0", "coastal white": "#EEEAE0",
    "light stone": "#D6CDB7", "stone": "#C8BEA8", "sand": "#D9C9A8", "tan": "#C8AD85", "saddle tan": "#A88B63", "beige": "#D8C8A8",
    "khaki": "#B9A77E", "taupe": "#8B7D6B", "greige": "#C9C0B1", "light gray": "#C8C9C6", "light grey": "#C8C9C6", "gray": "#9A9C9B",
    "grey": "#9A9C9B", "ash gray": "#A9AAA5", "ash grey": "#A9AAA5", "mist gray": "#B9BEC0", "pewter": "#8E918F", "slate gray": "#6D7376",
    "slate grey": "#6D7376", "dark gray": "#55585A", "dark grey": "#55585A", "charcoal": "#3A3D40", "charcoal gray": "#3A3D40",
    "burnished slate": "#4A4843", "black": "#1A1A1A", "matte black": "#1C1C1C", "galvalume": "#B7BBBC", "silver": "#C0C3C4",
    "dark bronze": "#3B3129", "bronze": "#5A4632", "medium bronze": "#5E4A36", "brown": "#5B4330", "dark brown": "#3E2C20",
    "chocolate": "#4A3324", "copper": "#B0693C", "copper penny": "#B0693C", "rust": "#8B3E22", "terracotta": "#B5653E",
    "red": "#9E2B25", "barn red": "#7C2A22", "rustic red": "#7A2B22", "colonial red": "#7F2A26", "brick red": "#8E3B2B",
    "burgundy": "#6B2430", "maroon": "#5E1F24", "crimson": "#A3232B", "orange": "#D2702A", "yellow": "#E3C04B",
    "pale yellow": "#EFE3B8", "butter yellow": "#F0DE9C", "gold": "#C9A044", "green": "#3F6B44", "sage": "#9AA88E",
    "sage green": "#9AA88E", "light sage": "#B5C0A9", "olive": "#6B6B3A", "olive green": "#6B6B3A", "fern green": "#4F7942",
    "forest green": "#2F4A3A", "hunter green": "#2C4535", "evergreen": "#24402F", "dark green": "#24402F", "mint": "#BFD8C2",
    "seafoam": "#A8CDBF", "seafoam green": "#A8CDBF", "teal": "#2E6E6A", "turquoise": "#40A6A0", "blue": "#3A5F8C",
    "light blue": "#A9C3D8", "sky blue": "#8DB8DA", "haint blue": "#A9D2D5", "harbor blue": "#6F8FA6", "gallery blue": "#4F7FA8",
    "hawaiian blue": "#2F6D9A", "ocean blue": "#2E5E86", "slate blue": "#4D6378", "navy": "#1F2C44", "navy blue": "#1F2C44",
    "dark blue": "#1F2C44", "sea salt": "#D5DCD3", "purple": "#5C3D6E", "pink": "#E3B3B5",
}
_NAMED_ALIASES = {"natural oak": "natural_oak", "oak": "natural_oak", "wood": "natural_oak"}
_HEX = re.compile(r"^#?([0-9A-Fa-f]{6})$")


def _key(s: str) -> str:
    return re.sub(r"[^a-z0-9#]+", " ", str(s).lower()).strip()


def _hex_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def resolve_color(value: Any, service_named: dict) -> tuple[str, Optional[str], str]:
    """-> (value for the service, note or None, words for the summary). Raises ValidationError when it can't be a color."""
    raw = str(value or "").strip()
    from . import paint_colors as pc                                              # v8.67.0: "SW 7029", "BM HC-172", "Behr ..."
    hit = pc.lookup(raw)
    if hit and hit["status"] == "found":
        return hit["hex"], None, f"{hit['label']} ({hit['hex']})"
    if hit and hit["status"] == "not_found":
        raise ops.ValidationError(hit["message"])
    k = _key(raw).replace(" color", "").replace(" colour", "").strip()
    m = _HEX.match(raw.replace(" ", ""))
    if m:
        return "#" + m.group(1).upper(), None, "#" + m.group(1).upper()
    sk = k.replace(" ", "_")
    if sk in service_named:
        h = str(service_named[sk])
        return sk, None, f"{k} ({h})" if h.startswith("#") else k
    if k in _NAMED_ALIASES and _NAMED_ALIASES[k] in service_named:
        return _NAMED_ALIASES[k], None, k
    if k in COLOR_WORDS:
        return COLOR_WORDS[k], None, f"{k} ({COLOR_WORDS[k]})"
    # "light sage", "dark navy": a known color with light / dark in front
    mm = re.match(r"^(light|pale|dark|deep)\s+(.+)$", k)
    if mm and mm.group(2) in COLOR_WORDS:
        r, g, b = _hex_rgb(COLOR_WORDS[mm.group(2)])
        f = 1.25 if mm.group(1) in ("light", "pale") else 0.7
        out = "#%02X%02X%02X" % tuple(max(0, min(255, int(c * f + (25 if f > 1 else 0)))) for c in (r, g, b))
        return out, f"'{raw}' made as a {mm.group(1)}er shade of {mm.group(2)} ({out})", f"{k} ({out})"
    words = list(COLOR_WORDS) + [n.replace("_", " ") for n in service_named]
    near = difflib.get_close_matches(k, words, n=1, cutoff=0.72)
    if near:
        w = near[0]
        v = service_named.get(w.replace(" ", "_")) and w.replace(" ", "_") or COLOR_WORDS.get(w)
        return v, f"color '{raw}' read as '{w}'", f"{w} ({COLOR_WORDS.get(w, service_named.get(w.replace(' ', '_'), ''))})"
    raise ops.ValidationError(f"I don't know the color '{raw}' - say a common color name or give a hex code like #9AA88E")


# ----------------------------------------------------------------------------- friendly words -> service fields / choices
# Field aliases per scene (the model usually sends the real field names; people and sketches use these words).
_ALIASES_COMMON = {"time": "time_of_day", "light": "time_of_day", "lighting": "time_of_day", "camera": "camera_preset", "view": "camera_preset",
                   "angle": "camera_preset", "pitch": "roof_pitch", "roof pitch": "roof_pitch", "trim": "trim_color", "variation": "seed"}
FIELD_ALIASES: dict[str, dict[str, str]] = {
    "exterior_gulf_coast": {"width": "house_width_ft", "length": "house_depth_ft", "depth": "house_depth_ft", "floors": "stories",
                            "wall_color": "siding_color", "walls": "siding_color", "color": "siding_color", "siding": "siding_style",
                            "roof": "roof_metal", "roof_color": "roof_metal", "porch_depth": "front_porch_depth_ft",
                            "pier_height": "pier_height_ft", "piling_height": "pier_height_ft", "piling_height_ft": "pier_height_ft"},
    "exterior_commercial": {"width": "shop_width_ft", "length": "shop_length_ft", "depth": "building_depth_ft", "type": "building_type",
                            "building": "building_type", "wall_color": "facade_color", "walls": "facade_color", "color": "facade_color",
                            "siding_color": "facade_color", "eave_height": "eave_height_ft", "wall_height": "eave_height_ft",
                            "roof": "roof_color", "doors": "roll_up_doors", "overhead_doors": "roll_up_doors", "garage_doors": "roll_up_doors",
                            "windows": "shop_windows", "units": "units_per_floor", "piling_height": "piling_height_ft", "stories": "floors"},
    "interior_commercial": {"space": "space_type", "type": "space_type", "walls": "wall_color", "color": "wall_color", "floor": "floor_finish",
                            "ceiling": "ceiling_style", "time_of_day": "lighting_mood"},
}
for _a in ("interior_kitchen", "interior_bathroom", "interior_living_room"):
    FIELD_ALIASES[_a] = {"width": "room_width_ft", "length": "room_depth_ft", "depth": "room_depth_ft", "height": "room_height_ft",
                         "ceiling_height": "room_height_ft", "time_of_day": "lighting_mood", "mood": "lighting_mood"}
FIELD_ALIASES["backyard_pool"] = {"length": "pool_length_ft", "width": "pool_width_ft", "shape": "pool_shape"}

# Choice synonyms: word -> service value (only used when that value is offered for the field).
CHOICE_WORDS: dict[str, str] = {
    "noon": "midday", "mid day": "midday", "middle of the day": "midday", "afternoon": "late_afternoon", "sunset": "golden_hour",
    "dusk": "golden_hour", "evening": "golden_hour", "golden": "golden_hour", "sunrise": "morning", "dawn": "morning", "am": "morning",
    "front": "front_three_quarter", "3 4": "front_three_quarter", "three quarter": "front_three_quarter", "corner": "front_three_quarter",
    "street": "street_elevation", "elevation": "street_elevation", "straight on": "street_elevation", "head on": "street_elevation",
    "aerial": "aerial_three_quarter", "drone": "aerial_three_quarter", "birds eye": "aerial_three_quarter", "bird s eye": "aerial_three_quarter",
    "overhead": "aerial_three_quarter", "metal shop": "metal_shop", "shop": "metal_shop", "metal building": "metal_shop",
    "barn": "metal_shop", "garage": "metal_shop", "pole barn": "metal_shop", "steel building": "metal_shop", "pemb": "metal_shop",
    "warehouse": "light_industrial", "office warehouse": "light_industrial", "industrial": "light_industrial",
    "retail": "strip_mall", "shopping center": "strip_mall", "strip center": "strip_mall", "bakery": "bakery_restaurant",
    "restaurant": "bakery_restaurant", "cafe": "bakery_restaurant", "condo": "condo_multifamily", "condos": "condo_multifamily",
    "apartments": "condo_multifamily", "multifamily": "condo_multifamily", "gable": "gable_end", "end": "gable_end", "side": "sidewall",
    "long side": "sidewall", "standing seam": "standing_seam_charcoal", "charcoal": "standing_seam_charcoal", "dark gray": "standing_seam_charcoal",
    "black": "standing_seam_charcoal", "dark bronze": "bronze", "brown": "bronze", "silver": "galvalume", "bare metal": "galvalume",
    "board and batten": "board_and_batten", "b b": "board_and_batten", "lap": "lap_siding", "clapboard": "lap_siding",
    "piers": "raised_piers", "pilings": "raised_piers", "raised": "raised_piers", "on slab": "slab", "night": "evening",
}
YES = {"yes", "y", "true", "on", "1", "with", "si", "sí"}
NO = {"no", "n", "false", "off", "0", "without", "none"}


MATERIAL_WORDS = (                       # (words the person says, a word the service's choice contains)
    (("comp shingle", "comp shingles", "composition", "composition shingle", "asphalt", "asphalt shingle", "architectural shingle",
      "architectural asphalt", "dimensional shingle", "shingle", "shingles", "3 tab", "three tab"), "shingle"),
    (("metal", "standing seam", "metal roof", "tin", "galvalume"), "metal"),
    (("tile", "clay tile", "concrete tile"), "tile"),
)


def _material_choice(s: str, choices: list):
    """'comp shingle' / 'asphalt' / 'architectural' -> a choice whose name has 'shingle' (when the service offers one)."""
    for words, stem in MATERIAL_WORDS:
        if any(re.search(r"\b" + re.escape(w) + r"\b", s) for w in words):
            hit = [c for c in choices if isinstance(c, str) and stem in c.lower()]
            if hit:
                a = [c for c in hit if "architect" in c.lower()]
                return (a or hit)[0]
    return None


def _enum(d: dict) -> Optional[list]:
    if "enum" in d:
        return list(d["enum"])
    for alt in d.get("anyOf") or []:
        if "enum" in alt:
            return list(alt["enum"])
    if d.get("const") is not None:
        return [d["const"]]
    return None


def _kind(name: str, d: dict) -> str:
    if _enum(d) is not None:
        return "choice"
    t = d.get("type") or next((a.get("type") for a in d.get("anyOf") or [] if a.get("type") != "null"), None)
    if t == "boolean":
        return "yes_no"
    if t in ("integer", "number"):
        return "integer" if t == "integer" else "number"
    if t == "string" and name.endswith("_color"):
        return "color"
    return "other"


def _num_range(d: dict) -> tuple[Optional[float], Optional[float]]:
    lo, hi = d.get("minimum"), d.get("maximum")
    for alt in d.get("anyOf") or []:
        lo = alt.get("minimum", lo); hi = alt.get("maximum", hi)
    return lo, hi


def _applies_to(desc: str, building_types: list) -> Optional[list]:
    """'metal_shop: ...' / 'strip_mall: ...' at the start of a field description = only for that building / space type."""
    m = re.match(r"^\s*([a-z_]+(?:\s*/\s*[a-z_]+)*)\s*:", desc or "")
    if not m:
        return None
    names = [x.strip() for x in m.group(1).split("/")]
    hit = [n for n in names if n in building_types]
    return hit or None


# What a field means in plain words, put in front of the service's own description (the model reads these).
FIELD_HINTS = {"facade_color": "THE WALL COLOR of the building (metal shop wall panels, stucco tint, condo siding).",
               "roof_color": "metal_shop: color of the ROOF panels only (not the walls).",
               "trim_color": "Trim color (eave, rake, corners, door and window trim).",
               "siding_color": "THE WALL / siding color of the house.", "wall_color": "THE WALL paint color of the room."}
CONTROLLED = {"quality", "resolution_x", "resolution_y", "samples", "adaptive_threshold", "device"}


def _scene(raw: dict, scene_type: str) -> dict:
    sc = (raw.get("scene_types") or {}).get(scene_type)
    if not sc:
        raise ops.ValidationError("scene_type must be one of: " + ", ".join((raw.get("scene_types") or {}).keys()))
    return sc


def _type_field(props: dict) -> Optional[str]:
    for f in ("building_type", "space_type"):
        if f in props:
            return f
    return None


def field_catalog(raw: dict, scene_type: str) -> dict:
    """Every field the deployed service accepts for one scene, structured for the assistant."""
    sc = _scene(raw, scene_type)
    props = (sc.get("json_schema") or {}).get("properties") or {}
    defaults = sc.get("defaults") or {}
    tf = _type_field(props)
    types = [x for x in (_enum(props[tf]) or [])] if tf else []
    out = []
    for name, d in props.items():
        if name in CONTROLLED:
            continue
        k = _kind(name, d)
        if k == "other":
            continue
        f: dict[str, Any] = {"name": name, "kind": k, "default": defaults.get(name, d.get("default"))}
        desc = (d.get("description") or "").strip()
        if name in FIELD_HINTS:
            desc = FIELD_HINTS[name] + (" " + desc if desc else "")
        if desc:
            f["help"] = desc[:260]
        if k in ("number", "integer"):
            lo, hi = _num_range(d)
            f["min"], f["max"] = lo, hi
            f["units"] = "rise per 12 in of run" if name.endswith("pitch") else "inches" if name.endswith("_in") else "feet" if name.endswith("_ft") else None
        elif k == "choice":
            f["choices"] = [v for v in _enum(d) if v is not None]
        elif k == "color":
            f["accepts"] = "any color name (e.g. sage green, dark bronze), a paint brand color (e.g. SW 7029, Sherwin-Williams Agreeable Gray, BM HC-172, Behr N520-1) or #RRGGBB"
        at = _applies_to(desc, types) if tf and name != tf else None
        if at:
            f["only_for"] = {tf: at}
        out.append({k2: v for k2, v in f.items() if v is not None})
    return {"scene_type": scene_type, "description": (sc.get("description") or "").strip()[:400],
            "type_field": tf, "fields": out}


def _num(v: Any, name: str) -> float:
    if isinstance(v, bool):
        raise ops.ValidationError(f"{name}: expected a number")
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().lower().replace("’", "'").replace("”", '"')
    m = re.match(r"^(-?\d+(?:\.\d+)?)\s*(?:/|:|in)\s*12\b", s)                     # 6/12, 6:12, 6 in 12
    if m:
        return float(m.group(1))
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(?:'|ft|feet|foot)\s*(?:-?\s*(\d+(?:\.\d+)?)\s*(?:\"|in|inch|inches))?$", s)   # 8' 6", 8 ft 6 in
    if m:
        return float(m.group(1)) + (float(m.group(2)) / 12 if m.group(2) else 0.0)
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(?:\"|in|inch|inches)$", s)
    if m:
        return float(m.group(1)) / 12 if name.endswith("_ft") else float(m.group(1))
    m = re.match(r"^(-?\d+(?:\.\d+)?)", s)
    if m:
        return float(m.group(1))
    words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "no": 0, "none": 0}
    if s in words:
        return float(words[s])
    raise ops.ValidationError(f"{name}: '{v}' is not a number")


def _choice(v: Any, choices: list, name: str, default: Any = None) -> tuple[Any, Optional[str]]:
    if v in choices:
        return v, None
    s = _key(v)
    for c in choices:
        if c is not None and _key(c) == s:
            return c, None
    syn = CHOICE_WORDS.get(s)
    if syn in choices:
        return syn, (None if _key(syn).replace(" ", "") == s.replace(" ", "") else f"{name.replace('_', ' ')}: '{v}' -> {str(syn).replace('_', ' ')}")
    for word, val in sorted(CHOICE_WORDS.items(), key=lambda kv: -len(kv[0])):        # a synonym inside a longer phrase
        if val in choices and re.search(r"\b" + re.escape(word) + r"\b", s):
            return val, f"{name.replace('_', ' ')}: '{v}' -> {str(val).replace('_', ' ')} (nearest choice)"
    mat = _material_choice(s, choices)                                  # roof / siding material words -> the choice that names it
    if mat is not None:
        return mat, f"{name.replace('_', ' ')}: '{v}' -> {str(mat).replace('_', ' ')}"
    known = CHOICE_WORDS.get(s) or next((val for w, val in CHOICE_WORDS.items() if re.search(r"\b" + re.escape(w) + r"\b", s)), None)
    if known and default in choices:                                  # a real option, just not offered for this scene
        return default, (f"{name.replace('_', ' ')}: '{v}' ({str(known).replace('_', ' ')}) is not offered here - using "
                         f"{str(default).replace('_', ' ')}")
    labels = {(_key(c) if c is not None else ""): c for c in choices}
    near = difflib.get_close_matches(s, list(labels), n=1, cutoff=0.5)
    if near:
        c = labels[near[0]]
        return c, f"{name.replace('_', ' ')}: '{v}' is not offered - using the nearest choice, {str(c).replace('_', ' ')}"
    raise ops.ValidationError(f"{name.replace('_', ' ')}: '{v}' is not offered. Choices: " + ", ".join(str(c) for c in choices if c is not None))


def normalize(raw: dict, scene_type: str, options: Optional[dict]) -> dict:
    """Friendly / partial values -> exact service fields. Returns {"options", "notes", "dropped"}."""
    sc = _scene(raw, scene_type)
    props = (sc.get("json_schema") or {}).get("properties") or {}
    named = raw.get("named_colors") or {}
    aliases = {**_ALIASES_COMMON, **FIELD_ALIASES.get(scene_type, {})}
    notes: list[str] = []
    dropped: list[str] = []
    shown: dict[str, str] = {}
    src: dict[str, Any] = {}
    for k, v in (options or {}).items():
        if v in ("", None):
            continue
        kk = str(k).strip()
        name = kk if kk in props else aliases.get(_key(kk).replace(" ", "_")) or aliases.get(_key(kk)) or kk
        if name not in props:
            low = {p.lower(): p for p in props}
            name = low.get(kk.lower().replace(" ", "_"), name)
        if name in CONTROLLED:
            dropped.append(f"{kk} (the app sets the draft / final size)")
            continue
        if name not in props:
            dropped.append(f"{kk} (not something the render service can set for this scene)")
            continue
        if name in src and src[name] != v:
            notes.append(f"{name.replace('_', ' ')} was given twice - used '{v}'")
        src[name] = v
    tf = _type_field(props)
    out: dict[str, Any] = {}
    if tf and tf in src:                                                    # the type first: it decides what applies
        out[tf], n = _choice(src[tf], _enum(props[tf]) or [], tf)
        notes += [n] if n else []
    types = _enum(props[tf]) or [] if tf else []
    cur_type = out.get(tf) or (sc.get("defaults") or {}).get(tf)
    for name, v in src.items():
        if name == tf:
            continue
        d = props[name]
        k = _kind(name, d)
        at = _applies_to(d.get("description") or "", types) if tf else None
        if at and cur_type not in at:
            dropped.append(f"{name.replace('_', ' ')} (only for {', '.join(a.replace('_', ' ') for a in at)})")
            continue
        if k == "choice":
            ch = _enum(d) or []
            if isinstance(v, bool) or (isinstance(v, (int, float)) and v in ch):
                if v in ch:
                    out[name] = v
                    continue
            if all(isinstance(c, (int, float)) and not isinstance(c, bool) for c in ch if c is not None):
                n_ = _num(v, name)
                best = min((c for c in ch if c is not None), key=lambda c: abs(c - n_))
                if best != n_:
                    notes.append(f"{name.replace('_', ' ')}: {n_:g} is not offered - using {best}")
                out[name] = best
                continue
            if any(isinstance(c, str) for c in ch) and name.endswith(("roof_metal",)) and _key(v) not in CHOICE_WORDS:
                try:                                                          # a color asked for a preset-only roof: nearest preset
                    hexv, _, _ = resolve_color(v, named)
                    if hexv.startswith("#"):
                        pal = {"standing_seam_charcoal": "#3A3D40", "galvalume": "#B7BBBC", "bronze": "#5A4632"}
                        r0 = _hex_rgb(hexv)
                        best = min((c for c in ch if c in pal), key=lambda c: sum((a - b) ** 2 for a, b in zip(_hex_rgb(pal[c]), r0)))
                        out[name] = best
                        notes.append(f"{name.replace('_', ' ')}: only preset metal roofs are offered - '{v}' -> nearest, {best.replace('_', ' ')}")
                        continue
                except ops.ValidationError:
                    pass
            out[name], n = _choice(v, ch, name, (sc.get("defaults") or {}).get(name, d.get("default")))
            notes += [n] if n else []
        elif k == "yes_no":
            if isinstance(v, bool):
                out[name] = v
            else:
                s = _key(v)
                if s in YES:
                    out[name] = True
                elif s in NO:
                    out[name] = False
                else:
                    raise ops.ValidationError(f"{name.replace('_', ' ')}: say yes or no")
        elif k in ("number", "integer"):
            n_ = _num(v, name)
            lo, hi = _num_range(d)
            if lo is not None and n_ < lo:
                notes.append(f"{name.replace('_', ' ')}: {n_:g} is below the service's minimum - using {lo:g}")
                n_ = lo
            if hi is not None and n_ > hi:
                notes.append(f"{name.replace('_', ' ')}: {n_:g} is above the service's maximum - using {hi:g}")
                n_ = hi
            if k == "integer" and n_ != int(n_):
                notes.append(f"{name.replace('_', ' ')}: rounded {n_:g} to {round(n_)}")
            out[name] = int(round(n_)) if k == "integer" else round(n_, 2)
        elif k == "color":
            val, n, words = resolve_color(v, named)
            out[name] = val
            shown[name] = words
            notes += [n] if n else []
            if words.startswith(("SW ", "BM ", "Behr ")) and " (" in words:     # v8.67.0: keep the brand label with the draft
                out.setdefault("_paint", {})[name] = words.rsplit(" (", 1)[0]
    return {"options": out, "notes": notes, "dropped": dropped, "shown": shown}


# ----------------------------------------------------------------------------- plain-language summary
_LABELS_ES = {
    "Draft": "Borrador", "for job": "para el trabajo", "Will render": "Se va a renderizar", "Changed to fit what the service offers":
    "Cambiado para ajustarse a lo que ofrece el servicio", "Not used": "No se usa", "Everything else": "Todo lo demás",
    "uses the service's standard choices": "usa las opciones estándar del servicio", "From the attached picture": "De la imagen adjunta",
    "Guessed": "Supuesto", "Nothing renders until you tap Confirm": "No se renderiza nada hasta que toque Confirmar",
    "The Full HD final only runs after someone approves the draft on the Rendering tab":
    "El final Full HD solo se hace después de que alguien apruebe el borrador en la pestaña Renderizado",
}
_FIELD_ES = {
    "building type": "tipo de edificio", "shop width": "ancho del taller", "shop length": "largo del taller", "eave height": "altura del alero",
    "roof pitch": "pendiente del techo", "shop front": "frente del taller", "roll up doors": "puertas enrollables",
    "roll up door width": "ancho de puerta enrollable", "roll up door height": "alto de puerta enrollable", "walk doors": "puertas de paso",
    "shop windows": "ventanas", "facade color": "color de paredes", "roof color": "color del techo", "trim color": "color de molduras",
    "wainscot": "zócalo", "wainscot color": "color del zócalo", "time of day": "hora del día", "camera preset": "vista de cámara",
    "house width": "ancho de la casa", "camera view": "vista de cámara", "metal roof": "techo metálico", "house depth": "fondo de la casa", "stories": "pisos", "siding color": "color del revestimiento",
    "roof metal": "techo metálico", "floors": "pisos", "units per floor": "unidades por piso", "piling height": "altura de pilotes",
    "pier height": "altura de pilares", "wall color": "color de paredes", "space type": "tipo de espacio", "lighting mood": "iluminación",
    "landscaping": "paisajismo", "parked cars": "autos estacionados", "dock doors": "puertas de muelle", "drive in doors": "puertas a nivel",
}


def _fmt_val(name: str, v: Any, named: dict, shown: Optional[dict] = None) -> str:
    if shown and name in shown:
        w = shown[name]
        return w if "#" in w or not (isinstance(v, str) and v.startswith("#")) else f"{w} ({v})"
    if isinstance(v, bool):
        return "yes" if v else "no"
    if name.endswith("pitch") and isinstance(v, (int, float)):
        return f"{v:g}/12"
    if name.endswith("_ft") and isinstance(v, (int, float)):
        return f"{v:g} ft"
    if name.endswith("_in") and isinstance(v, (int, float)):
        return f"{v:g} in"
    if isinstance(v, str) and v.startswith("#"):
        words = [w for w, h in COLOR_WORDS.items() if h.upper() == v.upper()]
        return f"{words[0]} ({v})" if words else v
    if isinstance(v, str) and v in named and str(named[v]).startswith("#"):
        return f"{v.replace('_', ' ')} ({named[v]})"
    return str(v).replace("_", " ")


_LABEL_EN = {"facade_color": "wall color", "camera_preset": "camera view", "roof_metal": "metal roof"}


def _label(name: str) -> str:
    return _LABEL_EN.get(name) or re.sub(r"_(ft|in)$", "", name).replace("_", " ")


def summary(raw: dict, scene_type: str, scene_label: str, opts: dict, *, job_text: str, size: str, notes=(), dropped=(),
            read_lines=(), guessed=(), lang: str = "en", shown: Optional[dict] = None) -> str:
    named = raw.get("named_colors") or {}
    es = lang == "es"
    L = (lambda s: _LABELS_ES.get(s, s)) if es else (lambda s: s)
    F = (lambda s: _FIELD_ES.get(s, s)) if es else (lambda s: s)
    parts = [(f"Borrador de renderizado ({size}, rápido) de {scene_label} para el trabajo {job_text}." if es else
              f"Draft rendering ({size}, fast) of {scene_label} for job {job_text}.")]
    items = [f"{F(_label(k))}: {_fmt_val(k, v, named, shown)}" for k, v in opts.items()]
    parts.append(L("Will render") + ": " + ("; ".join(items) if items else "-") + ".")
    if read_lines:
        parts.append(L("From the attached picture") + ": " + "; ".join(read_lines) + ".")
    if guessed:
        parts.append(L("Guessed") + ": " + "; ".join(guessed) + ".")
    if notes:
        parts.append(L("Changed to fit what the service offers") + ": " + "; ".join(notes) + ".")
    if dropped:
        parts.append(L("Not used") + ": " + "; ".join(dropped) + ".")
    parts.append(("Todo lo demás usa las opciones estándar del servicio. No se renderiza nada hasta que toque Confirmar. El final Full HD "
                  "solo se hace después de que alguien vea el borrador y toque Aprobar y hacer versión final (Approve & make Final) en la "
                  "pestaña Renderizado.") if es else
                 ("Everything else uses the service's standard choices. Nothing renders until you tap Confirm. The Full HD final only "
                  "runs after someone looks at the draft and taps Approve & make Final on the Rendering tab."))
    return "\n".join(parts)
