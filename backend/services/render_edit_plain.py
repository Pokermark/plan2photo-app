"""v8.34.0: plain-language render fix requests from testers (designers, realtors) and phone dictation.

Runs before the v8.29 clause parser in render_edit.plan():
  1. tidy() cleans dictation ("um can you like ... please", trailing "period") and fixes common misspellings
     (a small dictionary plus fuzzy matching against the words the editor knows).
  2. plain_clause() reads everyday requests the clause parser missed: grass / lawn / landscaping density, brightness on every
     scene type, colors and materials by surface (siding, trim, roof, door, cabinets, counters, floors, deck), adding chairs /
     plants, camera ("show more of the yard", "back up"), and vague notes ("looks fake", "too busy", "make it pop", "cozy")
     which become one sensible concrete change that the reply names in plain words.
  3. When a request truly can't be done as a draft edit, cant_do_reply() says so in plain words and lists what can be changed.
Only fields the render service says the scene has (its edit manifest) are used, so nothing is sent that the service rejects.
"""
from __future__ import annotations

import difflib
import re
from typing import Optional

# ----------------------------------------------------------------------------- 1. tidy: dictation + spelling
LEAD_FILLER = re.compile(
    r"^(?:(?:um+|uh+|hmm+|hey|hi|ok|okay|so|well|alright|yeah|please|like|and|also|now)\b[\s,]*)+"
    r"(?:(?:can|could|would|will)\s+(?:you|we|u)\s+(?:please\s+)?)?", re.I)
LEAD_POLITE = re.compile(r"^(?:(?:can|could|would|will)\s+(?:you|we|u)\s+(?:please\s+)?)", re.I)
LEAD_WANT = re.compile(r"^(?:i\s+(?:want|would\s+like|need)\s+(?:you\s+to\s+|the\s+)?|let'?s\s+|please\s+)", re.I)
TAIL_FILLER = re.compile(
    r"(?:[\s,]*(?:\bplease\b|\bthanks\b|\bthank\s+you\b|\bperiod\b|\bexclamation\s+(?:point|mark)\b|\bquestion\s+mark\b|"
    r"\bif\s+possible\b|\bpls\b|\bplz\b|\bthx\b|\bfor\s+me\b))+\s*[.!]*$", re.I)

SPELL = {
    "brite": "bright", "bryter": "brighter", "brigther": "brighter", "lite": "light", "ligth": "light", "drak": "dark",
    "gras": "grass", "garss": "grass", "mor": "more", "moar": "more", "colr": "color",
    "sidng": "siding", "sidding": "siding", "cabnets": "cabinets", "cabints": "cabinets", "flore": "floor",
    "fens": "fence", "fance": "fence", "umbrela": "umbrella", "chiar": "chair", "whit": "white", "wite": "white",
    "gry": "gray", "greay": "gray", "shingels": "shingles", "landscapng": "landscaping", "lanscaping": "landscaping",
    "pachy": "patchy", "spars": "sparse", "camra": "camera", "golde": "golden", "plz": "please", "pls": "please",
}
VOCAB = set("""grass lawn turf sparse patchy thicker denser density fuller thin bare landscaping plants plant shrub shrubs bushes
brighter brighten bright darker dark light lighting golden hour sunset evening dusk morning midday night shadowy
siding trim roof door doors shutters cabinet cabinets counter counters countertop countertops floor floors flooring sofa
island vanity ceiling brick stone metal shingle shingles tile tiles vinyl plank planks quartz marble travertine flagstone pavers
fence fences string furniture chair chairs chaise lounge lounges umbrella umbrellas table tree trees palm palms
camera zoom angle view wider lower higher pool deck patio fake busy cluttered bland boring cozy warm inviting realistic natural
color colors colour paint painted remove delete change make show more less add white black gray grey blue navy green sage red
brown tan beige cream charcoal bronze""".split())
NO_FUZZY = set("""there their where these those three through house houses should would could about after before other which while
front thing things looks look like some more most much very really just still sight singles loose""".split())


def _fuzzy(w: str) -> str:
    if len(w) < 5 or w in VOCAB or w in NO_FUZZY or not w.isalpha() or (w.endswith("s") and w[:-1] in VOCAB) or \
            (w.endswith("es") and w[:-2] in VOCAB) or (w.endswith("ed") and w[:-2] in VOCAB) or (w.endswith("ing") and w[:-3] in VOCAB):
        return w
    m = difflib.get_close_matches(w, VOCAB, n=1, cutoff=0.86)
    return m[0] if m else w


def tidy(text: str) -> str:
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    parts = []
    for sent in re.split(r"(?<=[.;\n])\s+", t):
        s = sent.strip()
        prev = None
        while prev != s:
            prev = s
            s = LEAD_FILLER.sub("", s).strip()
            s = LEAD_POLITE.sub("", s).strip()
            s = LEAD_WANT.sub("", s).strip()
        s = TAIL_FILLER.sub("", s).strip()
        s = re.sub(r"\b(?:um+|uh+)\b\s*", "", s, flags=re.I)
        if s:
            parts.append(s)
    t = " ".join(parts) if parts else t
    words = []
    for w in t.split(" "):
        core = w.strip(",.!?;:")
        low = core.lower()
        rep = SPELL.get(low) or _fuzzy(low)
        words.append(w.replace(core, rep) if core and rep != low else w)
    t = " ".join(words)
    t = re.sub(r"\bgolden\s+(?:our|hower|hpur)\b", "golden hour", t, flags=re.I)
    t = re.sub(r"\bto\s+(sparse|dark|bright|busy|thin|patchy|small|big)\b", r"too \1", t, flags=re.I)
    t = re.sub(r"\b(siding|trim|walls?|cabinets?|door|shutters?)\s+too\s+", r"\1 to ", t, flags=re.I)
    t = re.sub(r"\bnavy\s+blew\b", "navy blue", t, flags=re.I)
    t = re.sub(r"\bloose\s+(the|that|this)\b", r"lose \1", t, flags=re.I)
    return t.strip()


# ----------------------------------------------------------------------------- helpers
def rx(p: str, s: str) -> bool:
    return re.search(p, s) is not None


GRASS = r"\b(grass|lawn|turf|sod)\b"
LESS_DENSE = r"\b(less\s+(grass|dense)|sparser|thinner|not\s+so\s+(thick|dense)|reduce)\b"
DENSE_UP = (r"\b(sparse|patchy|patches|thin|thinner|bare|spotty|brown\s+spots|dead\s+spots|fuller|full|thick|thicker|"
            r"dense|denser|lush|lusher|fill\s+(it\s+)?in|more|greener|healthy|healthier)\b")
LANDSCAPE = r"\b(landscaping|landscape|plantings|shrubs|bushes|greenery|vegetation|plants)\b"
LAND_UP = r"\b(more|bare|sparse|empty|plain|lush|lusher|fuller|add|missing|lacking|needs?)\b"
LAND_DOWN = r"\b(less|fewer|minimal|simpler|too\s+much)\b"


def _choices(ctx, field) -> list:
    return list((ctx.fields.get(field) or {}).get("choices") or [])


def _has(ctx, field) -> bool:
    return field in ctx.fields


def _default(ctx, field):
    return (ctx.fields.get(field) or {}).get("default")


def _cur(ctx, field):
    v = ctx.spec.get(field)
    return _default(ctx, field) if v is None else v


def _set(field, value, en, es):
    return {"ops": [{"op": "set", "field": field, "value": value}], "en": en, "es": es}


def _grass(c: str, ctx) -> Optional[dict]:
    if not rx(GRASS, c) or rx(r"\bmuhly\b|\bpink\b|\bpampas\b|\bfountain\b|\bmonkey\b", c):
        return None
    if rx(r"\b(bury|buried|sink|stems?)\b", c) or rx(r"\b(remove|delete|get\s+rid|no\s+grass)\b", c):
        return None
    down = rx(LESS_DENSE, c) and not rx(r"\btoo\s+(sparse|thin|patchy)\b", c)
    up = not down and (rx(DENSE_UP, c) or rx(r"\b(add|want|need)\b.*\b(grass|lawn|turf)\b", c))
    if not (up or down):
        return None
    ops_, said = [], []
    if _has(ctx, "lawn_style") and ctx.spec.get("lawn_style") == "flat" and up:
        ops_.append({"op": "set", "field": "lawn_style", "value": "grass_3d"})
        said.append("real 3D grass")
    if _has(ctx, "grass_density"):
        order = [v for v in ("low", "medium", "high") if v in _choices(ctx, "grass_density")] or ["low", "medium", "high"]
        cur = _cur(ctx, "grass_density") or "medium"
        i = order.index(cur) if cur in order else 1
        j = max(0, i - 1) if down else len(order) - 1
        if j != i:
            ops_.append({"op": "set", "field": "grass_density", "value": order[j]})
            said.append(f"{'less dense' if down else 'thick, dense'} grass ({order[j]} density)")
        elif not ops_:
            return {"note": f"The grass is already {'at the lowest density' if down else 'at the thickest, densest setting'}."}
    if not ops_:
        return None
    return {"ops": ops_, "en": "Grass: " + " and ".join(said), "es": f"Cesped: {'menos denso' if down else 'mas espeso y denso'}"}


def _landscaping(c: str, ctx) -> Optional[dict]:
    if not rx(LANDSCAPE, c):
        return None
    if ctx.stage() and rx(r"\b(add|put|place)\b.*\b(plants?|shrubs?|bushes)\b", c):
        return None          # "add some plants by the pool": add real plants (see _add_things)
    if rx(r"\b(remove|delete|get\s+rid)\b", c):
        return None
    down = rx(LAND_DOWN, c)
    if not (down or rx(LAND_UP, c)):
        return None
    for field, hi, lo in (("landscaping_density", "lush", "minimal"), ("landscaping", "lush_gulf_coast", "light")):
        if _has(ctx, field):
            want = lo if down else hi
            if _cur(ctx, field) == want:
                if not down and field == "landscaping" and _has(ctx, "foundation_plantings") and not _cur(ctx, "foundation_plantings"):
                    return _set("foundation_plantings", True, "Landscaping: foundation plantings added along the front of the house",
                                "Paisajismo: plantas al frente")
                if not down and _has(ctx, "grass_density") and _cur(ctx, "grass_density") != "high":
                    return _set("grass_density", "high", "More plants: the plantings are already lush, so the lawn grass is made thicker and fuller",
                                "Mas plantas: cesped mas espeso")
                return {"note": f"The landscaping is already {'light' if down else 'lush'}."}
            return _set(field, want, f"Landscaping: {'lighter, fewer plants' if down else 'lush, more plants and shrubs'}",
                        f"Paisajismo: {'mas ligero' if down else 'mas plantas'}")
    if ctx.stage() and _has(ctx, "grass_density") and not down and _cur(ctx, "grass_density") != "high":
        return _set("grass_density", "high", "Landscaping: thicker, denser lawn grass around the scene", "Paisajismo: cesped mas espeso")
    return None


BRIGHT_UP = (r"\b(brighter|brighten|bright|lighter|more\s+light|too\s+dark|very\s+dark|dark|dingy|gloomy|dim|underexposed|"
             r"can'?t\s+see|hard\s+to\s+see|shadowy)\b")
BRIGHT_DOWN = r"\b(darker|darken|too\s+bright|overexposed|washed\s+out|less\s+light)\b"
SURFACE_WORDS = r"\b(siding|trim|roof|door|cabinets?|walls?|floor|sofa|brick|wood|colou?r|paint|bark|deck)\b"


def _bright(c: str, ctx) -> Optional[dict]:
    if rx(r"\b(golden|sunset|dusk|evening|night|morning|midday|noon|afternoon)\b", c):
        return None
    down = rx(BRIGHT_DOWN, c)
    up = rx(BRIGHT_UP, c) and not down
    if not (up or down):
        return None
    if rx(SURFACE_WORDS, c) and not rx(r"\b(picture|image|photo|render|scene|room|it|lighting|too\s+dark|overall|here)\b", c):
        return None
    if _has(ctx, "exposure_ev"):
        cur = float(ctx.spec.get("exposure_ev") or 0.0)
        step = 0.8 if rx(r"\b(much|a\s+lot|way|very|too)\b", c) else 0.5
        v = round(max(-4.0, min(4.0, cur + (step if up else -step))), 2)
        if v == cur:
            return {"note": "The brightness is already at the limit."}
        return _set("exposure_ev", v, f"{'Brighter' if up else 'Darker'} picture ({v:+.1f} EV)", f"{'Mas clara' if up else 'Mas oscura'} ({v:+.1f} EV)")
    if _has(ctx, "lighting_mood"):
        cur = _cur(ctx, "lighting_mood")
        if up:
            if cur == "bright_coastal":
                return {"note": "The lighting is already on the brightest setting (bright coastal daylight)."}
            return _set("lighting_mood", "bright_coastal", "Brighter lighting (bright coastal daylight)", "Iluminacion mas clara")
        if cur == "warm_evening":
            return {"note": "The lighting is already warm evening light."}
        return _set("lighting_mood", "warm_evening", "Darker, warmer evening lighting", "Iluminacion de tarde")
    if _has(ctx, "time_of_day"):
        ch = _choices(ctx, "time_of_day")
        cur = _cur(ctx, "time_of_day") or "golden_hour"
        if up:
            if cur in ("dusk", "night") and "golden_hour" in ch:
                return _set("time_of_day", "golden_hour", "Brighter: golden hour light instead of dusk", "Mas clara: hora dorada")
            if "midday" in ch and cur != "midday":
                return _set("time_of_day", "midday", "Brighter: sunny midday light", "Mas clara: luz de mediodia")
            return {"note": "It's already in bright midday light, which is the brightest time of day this scene has."}
        if "dusk" in ch and cur != "dusk":
            return _set("time_of_day", "dusk", "Darker: dusk light", "Mas oscura: anochecer")
    return None


def _find_color(c: str, ctx, R):
    named = ctx.man.get("named_colors") or {}
    for phrase, key in (("sage green", "sage"), ("sage", "sage"), ("navy blue", "navy"), ("navy", "navy"), ("haint blue", "haint_blue"),
                        ("coastal white", "coastal_white"), ("greige", "greige")):
        if rx(r"\b" + phrase + r"\b", c) and key in named:
            return named[key], phrase
    col = R.find_color(c, ctx.man)
    if not col:
        return None, None
    name = next((n for n in sorted(R.COLORS, key=len, reverse=True) if rx(r"\b" + re.escape(n) + r"\b", c)), col)
    return col, name


SURFACES = [
    (r"\bsiding\b|\bexterior\s+walls?\b|\bhouse\s+colou?r\b", ["siding_color", "facade_color"], "Siding"),
    (r"\btrim\b|\bfascia\b|\bcorner\s+boards?\b", ["trim_color"], "Trim"),
    (r"\bfront\s+door\b|\bdoor\b", ["front_door_color"], "Front door"),
    (r"\bshutters?\b", ["shutter_color"], "Shutters"),
    (r"\bcabinets?\b|\bcabinetry\b|\bcupboards?\b", ["cabinet_color"], "Cabinets"),
    (r"\bisland\b", ["island_color"], "Island"),
    (r"\bvanity\b", ["vanity_color"], "Vanity"),
    (r"\bsofa\b|\bcouch\b", ["sofa_color"], "Sofa"),
    (r"\bbuilt[- ]?ins?\b|\bbookshel(?:f|ves)\b", ["builtin_color"], "Built-ins"),
]


PAINT_SURFACES = SURFACES[:0] + [
    (r"\bwalls?\b|\bpared(?:es)?\b", ["siding_color", "facade_color", "wall_color"], "Walls"),
    (r"\bfacade\b|\bfachada\b", ["facade_color", "siding_color"], "Facade"),
    (r"\broof\b|\btecho\b", ["roof_color"], "Roof"),
    (r"\baccent\b|\bawnings?\b", ["accent_color", "awning_color"], "Accent"),
    (r"\bwainscot(?:ing)?\b", ["wainscot_color"], "Wainscot"),
] + SURFACES


def _paint_color(c: str, ctx, R) -> Optional[dict]:
    """v8.67.0: "make the siding Sherwin-Williams 7029", "trim in SW Agreeable Gray", "walls BM HC-172", "Behr ..."."""
    from . import paint_colors as pc
    hit = pc.find_in_text(c)
    if not hit:
        return None
    if hit["status"] != "found":
        return {"note": hit["message"]}
    rest = c[:hit["span"][0]] + " " + c[hit["span"][1]:]
    target = None
    for srx, fields, label in PAINT_SURFACES:
        if rx(srx, rest):
            target = (fields, label)
            break
    if target is None:                                   # no surface named: the main wall / siding color
        target = (["siding_color", "facade_color", "wall_color", "cabinet_color"], "Walls")
    fields, label = target
    for f in fields:
        if _has(ctx, f):
            if str(_cur(ctx, f) or "").upper() == hit["hex"].upper():
                return {"note": f"The {label.lower()} is already {hit['label']}."}
            return _set(f, hit["hex"], f"{label}: {hit['label']} ({hit['hex']})", f"{label}: {hit['label']} ({hit['hex']})")
    return {"note": f"This scene has no {label.lower()} color to change."}


def _surface_color(c: str, ctx, R) -> Optional[dict]:
    for srx, fields, label in SURFACES:
        if not rx(srx, c):
            continue
        col, name = _find_color(c, ctx, R)
        if not col:
            return None
        for f in fields:
            if _has(ctx, f):
                if str(_cur(ctx, f) or "").upper() == col.upper():
                    return {"note": f"The {label.lower()} is already {name}."}
                return _set(f, col, f"{label}: {name}", f"{label}: {name}")
        return {"note": f"This scene has no {label.lower()} color to change."}
    return None


def _materials(c: str, ctx, R=None) -> Optional[dict]:
    if rx(r"\bbrick\b", c) and not rx(r"\b(fireplace|path|walkway|pavers?|pier|piers|foundation)\b", c):
        if "brick" in _choices(ctx, "siding_style"):
            return _set("siding_style", "brick", "Exterior walls: brick", "Paredes: ladrillo")
        if "brick_red" in _choices(ctx, "facade"):
            return _set("facade", "brick_red", "Facade: red brick", "Fachada: ladrillo rojo")
        if _has(ctx, "siding_style"):
            return {"note": "Brick walls aren't available on this house scene yet (it offers lap siding and board and batten). "
                            "You can change the siding color, trim, roof or door instead."}
    if rx(r"\bstucco\b", c) and "stucco" in _choices(ctx, "siding_style"):
        return _set("siding_style", "stucco", "Exterior walls: stucco", "Paredes: estuco")
    if rx(r"\broof\b", c) and _has(ctx, "roof_material"):
        if rx(r"\bshingles?\b|\basphalt\b", c):
            if _cur(ctx, "roof_material") == "asphalt_shingle":
                return {"note": "The roof is already asphalt shingle."}
            return _set("roof_material", "asphalt_shingle", "Roof: asphalt shingles", "Techo: tejas asfalticas")
        if rx(r"\bmetal\b|\bstanding\s+seam\b|\btin\b", c) and R is not None and not R.find_color(c, ctx.man) and \
                not any(rx(r"\b" + k.replace("_", r"\s+") + r"\b", c) for k in _choices(ctx, "roof_metal")):
            if (_cur(ctx, "roof_material") or "standing_seam_metal") == "standing_seam_metal":
                return {"note": "The roof is already standing seam metal."}
            return _set("roof_material", "standing_seam_metal", "Roof: standing seam metal", "Techo: metal")
    if rx(r"\b(deck|patio)\b", c) and rx(r"\bstone\b|\bflagstone\b|\btravertine\b|\bpavers?\b|\bconcrete\b", c) and _has(ctx, "deck_material"):
        ch = _choices(ctx, "deck_material")
        want = "travertine_pavers" if rx(r"\btravertine\b", c) else "flagstone" if rx(r"\bstone\b|\bflagstone\b", c) else \
            "concrete_pavers" if rx(r"\bpavers?\b", c) else "broom_concrete"
        if want in ch:
            if _cur(ctx, "deck_material") == want:
                return {"note": f"The pool deck is already {want.replace('_', ' ')}."}
            return _set("deck_material", want, f"Pool deck: {want.replace('_', ' ')}", f"Cubierta: {want.replace('_', ' ')}")
    if rx(r"\b(floors?|flooring)\b", c):
        lvp = rx(r"\blvp\b|\blvt\b|\bvinyl\b|\blaminate\b|\bluxury\s+plank", c)
        tile = rx(r"\btiles?\b|\bporcelain\b|\bceramic\b", c)
        wood = rx(r"\bhardwood\b|\bwood\b|\boak\b", c)
        if lvp and "FL9" in _choices(ctx, "floor_material"):
            return _set("floor_material", "FL9", "Floor: light wood-look plank (LVP look)", "Piso: tablones claros tipo LVP")
        if tile:
            if "large_format_tile" in _choices(ctx, "flooring"):
                return _set("flooring", "large_format_tile", "Floor: large format tile", "Piso: loseta")
            if "tile" in _choices(ctx, "flooring"):
                return _set("flooring", "tile", "Floor: tile", "Piso: loseta")
            if "FL5" in _choices(ctx, "floor_material"):
                return _set("floor_material", "FL5", "Floor: beige tile", "Piso: loseta beige")
        if wood and "white_oak" in _choices(ctx, "flooring"):
            return _set("flooring", "white_oak", "Floor: white oak wood", "Piso: roble blanco")
    return None


def _add_things(c: str, ctx, R) -> Optional[dict]:
    if not ctx.stage():
        if rx(r"\b(add|more)\b.*\b(furniture|staging|decor)\b", c) and _has(ctx, "staging_level"):
            if _cur(ctx, "staging_level") == "lived_in":
                return {"note": "The room is already fully staged (lived-in)."}
            return _set("staging_level", "lived_in", "More furniture and decor (lived-in staging)", "Mas muebles")
        return None
    if not rx(r"\b(add|put|place|include|more|another|some)\b", c) or rx(R.REMOVE_RX, c):
        return None
    if rx(r"\b(chairs?|loungers?|chaise|sunbed)\b", c) and not rx(r"\bdining\b|\badirondack\b", c):
        return R._add(c, ctx, "FR21")
    if rx(r"\badirondack\b", c):
        return R._add(c, ctx, "FR22")
    if rx(r"\b(plants?|shrubs?|bushes)\b", c) and not rx(GRASS, c):
        n = R._count(c)
        cnt = max(2, n) if n == 1 else n
        op = {"op": "add", "id": "LP7", "count": cnt}
        if ctx.pools():
            op.update(near="pool", offset_ft=12)
        else:
            op["at"] = {"x_ft": 0.0, "y_ft": 10.0}
        return {"ops": [op], "en": f"Add {cnt} x {ctx.label('LP7')}" + (" near the pool" if ctx.pools() else ""),
                "es": f"Agregar {cnt} x {ctx.label('LP7')}"}
    return None


def _camera(c: str, ctx) -> Optional[dict]:
    wide = rx(r"\b(show|see)\s+(me\s+)?more\b|\bzoom\s+out\b|\bback\s+(up|away)\b|\bpull\s+back\b|\bwider\b|\bfurther\s+(back|away)\b|"
              r"\bstep\s+back\b|\bmore\s+of\s+the\s+(yard|house|room|pool|scene)\b", c)
    zin = rx(r"\bzoom\s+in\b|\bcloser\b|\bclose[- ]up\b", c)
    low = rx(r"\blower\s+(the\s+)?(camera|angle|view|shot)\b|\bfrom\s+(a\s+)?lower\b", c)
    if not (wide or zin or low):
        return None
    if rx(r"\b(add|remove|move)\b", c) and not rx(r"\b(show|see|zoom|camera|view)\b", c):
        return None
    f = ctx.fields
    if low:
        if _has(ctx, "eye_height_ft"):
            return _set("eye_height_ft", 5.0, "Lower camera angle (eye level, 5 ft)", "Camara mas baja (5 ft)")
        if "eye_level_galley" in _choices(ctx, "camera_preset"):
            return _set("camera_preset", "eye_level_galley", "Lower camera angle (eye level)", "Camara a nivel de ojos")
        return {"note": "This scene's camera height is fixed. You can ask for another view instead: " +
                        ", ".join(v.replace("_", " ") for v in _choices(ctx, "camera_preset")) + "."}
    lens = "lens_mm" if _has(ctx, "lens_mm") else "camera_lens_mm" if _has(ctx, "camera_lens_mm") else None
    if lens:
        cur = float(ctx.spec.get(lens) or 24.0)
        lo = float(f[lens].get("min") or 10)
        hi = float(f[lens].get("max") or 200)
        nv = max(lo, round(cur * 0.75, 1)) if wide else min(hi, round(cur * 1.35, 1))
        if nv == cur:
            return {"note": "The view is already as " + ("wide" if wide else "close") + " as it can go."}
        return _set(lens, nv, f"{'Wider view, showing more' if wide else 'Closer view'} (lens {nv:g} mm)",
                    f"{'Vista mas amplia' if wide else 'Vista mas cercana'} (lente {nv:g} mm)")
    cams = _choices(ctx, "camera_preset")
    if wide:
        for v in ("street_elevation", "wide_doorway", "wide_corner", "pool_corner", "aerial_three_quarter"):
            if v in cams and _cur(ctx, "camera_preset") != v:
                return _set("camera_preset", v, f"Wider view, showing more ({v.replace('_', ' ')})", f"Vista mas amplia ({v.replace('_', ' ')})")
    if zin:
        for v in ("porch_closeup", "vanity_hero", "island_hero", "fireplace_hero", "from_patio"):
            if v in cams and _cur(ctx, "camera_preset") != v:
                return _set("camera_preset", v, f"Closer view ({v.replace('_', ' ')})", f"Vista mas cercana ({v.replace('_', ' ')})")
    return None


def _vague(c: str, ctx) -> Optional[dict]:
    ops_, en = [], []

    def push(field, value, words):
        if _has(ctx, field) and _cur(ctx, field) != value:
            ops_.append({"op": "set", "field": field, "value": value})
            en.append(words)
    if rx(r"\blooks?\s+(fake|artificial|cartoonish|cgi|like\s+a\s+video\s+game)\b|\btoo\s+cgi\b|\bfake\s+looking\b|\bunrealistic\b", c) and \
            not rx(r"\b(waterfall|banana|leaves|water|rock|grotto|trees?|palms?)\b", c):
        push("lawn_style", "grass_3d", "real 3D grass")
        push("grass_density", "high", "a thicker, denser lawn")
        push("landscaping_density", "lush", "lusher plantings")
        if not ops_:
            push("staging_level", "lived_in", "lived-in staging")
        if ops_:
            return {"ops": ops_, "en": "More natural look: " + ", ".join(en), "es": "Aspecto mas natural: " + ", ".join(en)}
        return None
    if rx(r"\btoo\s+busy\b|\bcluttered\b|\btoo\s+much\s+(stuff|going\s+on)\b|\bsimplify\b|\bless\s+busy\b|\btoo\s+crowded\b", c):
        push("landscaping_density", "minimal", "lighter landscaping")
        push("landscaping", "light", "lighter landscaping")
        push("staging_level", "staged", "simpler staging")
        if ctx.stage():
            plants = [it for it in ctx.items if str(it["id"]).startswith("LP") and it["id"] not in ("LP21", "LP22")]
            if len(plants) > 12:
                idx = [it["index"] for it in plants[::3]][:30]
                ops_.extend({"op": "remove", "select": {"index": i}} for i in sorted(idx, reverse=True))
                en.append(f"about a third of the shrubs and plants removed ({len(idx)})")
        if ops_:
            return {"ops": ops_, "en": "Less busy: " + ", ".join(en), "es": "Menos recargado: " + ", ".join(en)}
        return None
    if rx(r"\bmake\s+it\s+pop\b|\bpop\s+more\b|\bbland\b|\bboring\b|\bmore\s+(striking|dramatic|eye[- ]catching)\b|\bstand\s+out\b", c):
        if _has(ctx, "time_of_day"):
            push("time_of_day", "golden_hour", "warm golden hour light")
        push("lighting_preset", "dramatic", "more dramatic light")
        push("lighting_mood", "bright_coastal", "bright lighting")
        push("landscaping", "lush_gulf_coast", "lush landscaping")
        push("grass_density", "high", "a thick green lawn")
        if _has(ctx, "exposure_ev"):
            cur = float(ctx.spec.get("exposure_ev") or 0)
            if cur < 1.0:
                ops_.append({"op": "set", "field": "exposure_ev", "value": round(cur + 0.3, 2)})
                en.append("a slightly brighter picture")
        if ops_:
            return {"ops": ops_, "en": "More pop: " + ", ".join(en), "es": "Mas impacto: " + ", ".join(en)}
        return None
    if rx(r"\bcozy\b|\bcosy\b|\bcozier\b|\binviting\b|\bwarm(er)?\s+(feel|look)\b|\bhomey\b", c):
        push("staging_level", "lived_in", "lived-in staging")
        push("lighting_mood", "warm_evening", "warm evening lighting")
        push("fire", "lit", "the fireplace lit")
        if _has(ctx, "time_of_day"):
            push("time_of_day", "golden_hour", "warm golden hour light")
        if ops_:
            return {"ops": ops_, "en": "Cozier: " + ", ".join(en), "es": "Mas acogedor: " + ", ".join(en)}
        return None
    return None


FENCE_IDS = {"SE1", "SE2", "SE3", "SE4", "SE5", "MC23", "PP15"}


def _fence(c: str, ctx, R) -> Optional[dict]:
    """'lose the fence' / 'get rid of the fence': remove the fence pieces themselves (not 'fence-line' planting beds).
    Mark's rule is no fence, so adding one is declined in plain words."""
    if not rx(r"\bfenc(e|es|ing)\b", c) or rx(r"\bfence[- ]line\b", c):
        return None
    if not ctx.stage():
        return None
    fences = [it for it in ctx.items if it["id"] in FENCE_IDS]
    if rx(R.REMOVE_RX, c) or rx(r"\b(lose|drop|no)\b", c):
        if not fences:
            return {"note": "There is no fence in this draft. Mark's standard is a natural tree line with no fence."}
        ids = sorted({it["id"] for it in fences})
        return {"ops": [{"op": "remove", "select": {"id": ids}}], "en": f"Remove the fence ({len(fences)} piece{'s' if len(fences) != 1 else ''})",
                "es": f"Quitar la cerca ({len(fences)})"}
    if rx(R.ADD_RX, c) or rx(r"\b(put|build|install)\b", c):
        return {"note": "Fences aren't added: Mark's standard for yards is a natural tree line with no fence. "
                        "I can add shrubs or trees along the edge instead if you want more privacy."}
    return None


def plain_clause(c0: str, ctx, R) -> Optional[dict]:
    """A plain-language reading of one clause, or None to let the v8.29 clause parser try."""
    c = R.es_alias(R.norm(c0))
    for fn in (_grass, _landscaping, _vague):
        r = fn(c, ctx)
        if r:
            return r
    r = _fence(c, ctx, R)
    if r:
        return r
    r = _paint_color(c, ctx, R)
    if r:
        return r
    r = _surface_color(c, ctx, R)
    if r:
        return r
    r = _materials(c, ctx, R)
    if r:
        return r
    for fn in (_bright, _camera):
        r = fn(c, ctx)
        if r:
            return r
    return _add_things(c, ctx, R)


CAN_DO = {
    "asset_stage": "move, add, remove, turn or resize things in the scene (furniture, plants, umbrellas, fences, lights), change colors and "
                   "finishes, grass thickness, time of day, brightness and the camera",
    "exterior_gulf_coast": "change siding, trim, door and shutter colors, the roof (metal or shingles, roof color), landscaping, grass thickness, "
                           "time of day and the camera view",
    "backyard_pool": "change the pool shape, deck and coping materials, landscaping, grass thickness, lighting and time of day",
    "interior_kitchen": "change cabinet and island colors, countertops, flooring, lighting and staging",
    "interior_bathroom": "change the vanity, countertop, tile, flooring, fixtures and lighting",
    "interior_living_room": "change the sofa and built-in colors, flooring, fireplace, lighting and staging",
}


def cant_do_reply(scene_type: str) -> str:
    can = CAN_DO.get(scene_type, "change colors, materials, lighting, time of day and the camera")
    return f"I can't do that one as a draft edit. In this scene I can {can}. Tell me which of those you'd like."
