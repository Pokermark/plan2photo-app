"""v8.29.1: plain-language render edits ("move the umbrella onto the deck, turn the chairs to the pool, remove the string lights").

What can change is discovered from the render service at run time: GET /v1/edit/manifest on arch-render-plugin (v0.15.0+) lists
every scene field (with its choices / ranges), every kit generator with typed parameters (colors, materials, sizes), the curated
models, layouts, palettes, named colors, time-of-day and camera presets and the edit ops. When the service is older or can't be
reached, the bundled snapshot (render_manifest_snapshot.json, kept fresh by tests/test_render_edit.py and
scripts/refresh_render_manifest.py) is used for reading - the edit itself always runs on the service (POST /v1/scenes/edit).

Flow: plan() turns a note into service edit ops (a deterministic EN / ES clause parser; Grok only for a clause it can't read),
applies Mark's standing render rules unless the note says otherwise, asks the service to apply everything, and returns a plain
summary. The Ask AI tool revise_render (ai_render.py) shows that summary on a Confirm card; Confirm starts a NEW draft revision
(revision_of = the draft it came from), so every earlier draft stays and can be brought back (restore). Finals are never made
here: a person approves one draft on the Rendering tab.

Mark's standing rules (the defaults unless the note says otherwise):
  - pink muhly grass planted about 2/3 of the stems deep (the clump sits 0.75 ft x scale into the ground)
  - umbrellas and outdoor furniture on the deck / patio, never on the lawn
  - pool deck and coping matte, no reflection
  - no string lights
  - chaise lounges face the pool
  - drafts at 1280x720; full resolution (1920x1080) only when asked
Anything that needs a new model or a generator rebuild (thinner banana stalks, a more natural waterfall shape...) is not
possible as a draft edit: the summary says so plainly - Chief of Staff handles those.
"""
from __future__ import annotations

import json
import math
import re
import sys
import time
import unicodedata
from pathlib import Path
from typing import Any, Callable, Optional

from . import operations as ops

SNAPSHOT = Path(__file__).with_name("render_manifest_snapshot.json")
MANIFEST_TTL = 600
_cache: dict = {"at": 0.0, "data": None}
DRAFT_SIZE = (1280, 720)
FULL_SIZE = (1920, 1080)
MUHLY_SINK_FT = 0.75           # per unit of scale; the same depth the render engine uses for LP22 at ground level (v0.14.1)
MATTE = {"roughness": 0.92, "specular": 0.08}
CHIEF = ("needs a new model or a generator rebuild, so it can't be done as a draft edit. Chief of Staff handles those.",
         "necesita un modelo nuevo o rehacer el generador, así que no se puede hacer como cambio de borrador. Chief of Staff se encarga de eso.")


# ----------------------------------------------------------------------------- manifest (discovery)
def compact(man: dict) -> dict:
    """The parts of the service manifest the parser uses, in a stable, smaller form (also the snapshot format)."""
    sets: list[list] = []
    def cs(ch):
        key = list(ch)
        if key not in sets:
            sets.append(key)
        return sets.index(key)
    gens = []
    for g in man.get("generators") or []:
        prm = {}
        for k, v in (g.get("params") or {}).items():
            d = {x: v[x] for x in ("kind", "default", "prefix", "min") if x in v}
            if v.get("choices"):
                d["cs"] = cs(v["choices"])
            prm[k] = d
        gens.append({"id": g["id"], "name": g.get("name") or g["id"], "category": g.get("category") or "", "dims_ft": g.get("dims_ft"), "params": prm})
    scenes = {}
    for st, s in (man.get("scene_types") or {}).items():
        scenes[st] = {"fields": [{k: f[k] for k in ("name", "kind", "choices", "min", "max", "default") if k in f} for f in s.get("fields") or []]}
    pals = [{"id": p.get("id"), "name": p.get("name") or p.get("id"), "styles": p.get("styles") or []} for p in (man.get("palettes") or []) if isinstance(p, dict)]
    return {"service_version": man.get("service_version"), "manifest_version": man.get("manifest_version"), "counts": man.get("counts") or {},
            "scene_types": scenes, "generators": gens, "choice_sets": sets,
            "models": [{"id": x["id"], "name": x.get("name") or x["id"]} for x in man.get("models") or [] if x.get("stage_ok")],
            "layouts": [{"id": x["id"], "label": x.get("label") or x["id"], "item_count": x.get("item_count")} for x in man.get("layouts") or []],
            "named_colors": man.get("named_colors") or {}, "palettes": pals, "time_of_day": man.get("time_of_day") or [],
            "camera_presets": man.get("camera_presets") or [], "resolution": man.get("resolution") or {}, "ops": man.get("ops") or {}}


def snapshot() -> dict:
    return {**json.loads(SNAPSHOT.read_text()), "source": "snapshot"}


def manifest(force: bool = False) -> dict:
    """The live manifest from the render service (cached 10 min); the bundled snapshot when the service has none / can't be reached."""
    from . import rendering
    now = time.time()
    if not force and _cache["data"] and now - _cache["at"] < MANIFEST_TTL:
        return _cache["data"]
    try:
        if not rendering.configured():
            raise ops.ServiceError("not configured")
        data = {**compact(rendering._call("GET", "/v1/edit/manifest")), "source": "live"}
    except (ops.ServiceError, ops.NotFoundError, ops.ValidationError):
        data = snapshot()
    _cache["data"], _cache["at"] = data, now
    return data


def gen_index(man: dict) -> dict:
    return {g["id"]: g for g in man.get("generators") or []}


def choices(man: dict, p: dict) -> list:
    return man["choice_sets"][p["cs"]] if "cs" in p else []


def service_edit(scene_type: str, spec: dict, op_list: list[dict]) -> dict:
    """POST /v1/scenes/edit on the render service (nothing renders; nothing is stored there)."""
    from . import rendering
    try:
        return rendering._call("POST", "/v1/scenes/edit", {"scene_type": scene_type, "spec": spec, "ops": op_list})
    except ops.NotFoundError:
        raise ops.ServiceError("The render service is older than v0.15.0 and can't edit scenes yet (POST /v1/scenes/edit is missing). "
                               "Redeploy arch-render-plugin.") from None


# ----------------------------------------------------------------------------- text helpers
def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s or "").lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.replace("'s", "").replace("’s", "")
    return re.sub(r"[^a-z0-9#/.\- ]+", " ", s)


def stem(w: str) -> str:
    for suf in ("ies", "es", "s"):
        if len(w) > 4 and w.endswith(suf):
            return w[: -len(suf)] + ("y" if suf == "ies" else "")
    return w


def toks(s: str) -> set:
    return {stem(w) for w in re.split(r"[\s_/\-]+", norm(s)) if w}


STOP = toks("the a an to of and or on in at by with for from my our this that it them these those is are be make put set use "
            "el la los las un una unos unas de del al en con por para y o que se lo le su sus mas muy please some")

NUM_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "a couple": 2, "couple": 2, "pair": 2,
             "uno": 1, "una": 1, "un": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6}

COLORS = {
    "dark red": "#7E2A22", "red": "#B03A2E", "rojo oscuro": "#7E2A22", "rojo": "#B03A2E", "navy": "#1F2C44", "azul marino": "#1F2C44",
    "light blue": "#A9C8E0", "azul claro": "#A9C8E0", "dark blue": "#23476E", "azul oscuro": "#23476E", "blue": "#3B6EA5", "azul": "#3B6EA5",
    "dark green": "#2F4F32", "verde oscuro": "#2F4F32", "green": "#4F7942", "verde": "#4F7942", "sage": "#9AA88E", "salvia": "#9AA88E",
    "white": "#F2F0EA", "blanco": "#F2F0EA", "blanca": "#F2F0EA", "black": "#1A1A1A", "negro": "#1A1A1A", "negra": "#1A1A1A",
    "charcoal": "#3A3D40", "carbon": "#3A3D40", "dark gray": "#4A4D50", "dark grey": "#4A4D50", "gris oscuro": "#4A4D50",
    "light gray": "#C4C6C4", "light grey": "#C4C6C4", "gris claro": "#C4C6C4", "gray": "#8A8D90", "grey": "#8A8D90", "gris": "#8A8D90",
    "tan": "#C8B08A", "beige": "#D8CBB0", "beis": "#D8CBB0", "brown": "#6B4E31", "cafe": "#6B4E31", "marron": "#6B4E31",
    "yellow": "#E8CF6A", "amarillo": "#E8CF6A", "amarilla": "#E8CF6A", "orange": "#D9822B", "naranja": "#D9822B", "teal": "#2E8B88",
    "aqua": "#6AB8C2", "turquoise": "#3FB8AF", "turquesa": "#3FB8AF", "pink": "#E5A3B8", "rosa": "#E5A3B8", "rosado": "#E5A3B8",
    "cream": "#EFE6D2", "crema": "#EFE6D2", "bronze": "#5A4632", "bronce": "#5A4632", "terracotta": "#C0643C", "terracota": "#C0643C",
    "coral": "#E07A5F", "olive": "#6B6B3A", "oliva": "#6B6B3A", "sand": "#D9C9A8", "arena": "#D9C9A8", "ivory": "#F3EEDC", "marfil": "#F3EEDC",
}

# noun -> (name keywords used to find items in the scene, generator id to add)
NOUNS = [
    (r"\bstring lights?\b|\bbistro lights?\b|\bcafe lights?\b|\bfestoon|\bluces de (cadena|bistro|guirnalda)|\bguirnaldas? de luces|\bguirnaldas?\b|\bluces colgantes", "string light", "LW7"),
    (r"\bumbrellas?\b|\bparasols?\b|\bsombrillas?\b", "umbrella", "FR24"),
    (r"\bchaises?\b|\bchaise lounges?\b|\blounge chairs?\b|\bloungers?\b|\bsun ?beds?\b|\btumbonas?\b|\bcamastros?\b|\breposeras?\b|\bchairs?\b|\bsillas?\b|\bcamastros?\b", "chaise", "FR21"),
    (r"\bmuhly\b|\bpink (muhly )?grass\b|\bzacate rosa\b|\bpasto rosa\b", "muhly", "LP22"),
    (r"\bbananas?\b|\bplatanos?\b|\bbananos?\b", "banana", "LP51"),
    (r"\bpalms?\b|\bpalm trees?\b|\bpalmeras?\b|\bpalmas?\b", "palm", None),
    (r"\bwaterfall\b|\bcascada\b", "waterfall", "WF7"),
    (r"\bgrotto\b|\bgruta\b|\bcueva\b", "grotto", "RW6"),
    (r"\bfire ?pit\b|\bfogata\b|\bfogon\b", "fire pit", None),
    (r"\bdining (set|table)\b|\bcomedor\b|\bmesa\b|\btables?\b", "table", "FR20"),
    (r"\bboulders?\b|\brocas?\b|\brocks?\b|\bpiedras?\b", "boulder", None),
    (r"\bpool\b|\bpiscina\b|\balberca\b", "pool", None),
]
# Spanish building words -> the service's English choice words (added to the clause, never replacing it)
ES_ALIAS = [(r"\bdos aguas\b", "gable"), (r"\bcuatro aguas\b", "hip"), (r"\btecho\b", "roof"), (r"\bteja asfaltica\b|\btejas?\b", "asphalt shingle"),
            (r"\bmetalico\b|\blamina\b|\bmetal\b", "metal"), (r"\bcubierta\b|\bterraza\b", "deck"), (r"\btravertino\b", "travertine trav"),
            (r"\blaja\b", "flagstone"), (r"\bconcreto\b|\bcemento\b", "concrete"), (r"\badoquin(es)?\b", "pavers paver"),
            (r"\bcascada\b", "waterfall"), (r"\bgruta\b", "grotto"), (r"\bpiedras?\b|\brocas?\b", "boulders"),
            (r"\bexuberante\b|\bfrondos[oa]\b", "lush"), (r"\bminim[oa]\b", "minimal"), (r"\bguijarro\b", "pebble"),
            (r"\bvidrio\b", "glass"), (r"\bblanco\b", "white"), (r"\bgris\b", "gray"), (r"\bpuerta\b", "door"), (r"\bpared(es)?\b|\bfachada\b", "wall facade"),
            (r"\bmolduras?\b|\bribetes?\b", "trim"), (r"\bcontraventanas?\b|\bpersianas?\b", "shutter"), (r"\bpilotes\b", "piling")]


def es_alias(c: str) -> str:
    extra = [en for rx, en in ES_ALIAS if re.search(rx, c)]
    return c + (" " + " ".join(extra) if extra else "")
POOL_RX = r"\bpool\b|\bpiscina\b|\balberca\b"
DECK_RX = r"\b(on|onto|to|back on|over to)( the)? (pool )?(deck|patio|pavers?|terrace)\b|\b(en|sobre|a)( la| el)? (cubierta|terraza|patio|deck|plataforma)\b"
LAWN_RX = r"\b(on|onto|to)( the)? (lawn|grass|yard)\b|\b(en|sobre)( el| la)? (cesped|pasto|zacate|jardin)\b"
DECLINE_RX = (r"\bthinner\b|\bthicker\b|\bskinnier\b|\bfatter\b|\bslimmer\b|\bshape\b|\blooks? (fake|weird|wrong|off|plastic|cartoon)|\bfake\b|"
              r"\bunrealistic\b|\bmore (realistic|natural|lifelike)\b|\bnew model\b|\bdifferent model\b|\bremodel\b|\brebuild\b|\bredesign\b|"
              r"\bmas (delgad|grues|realista|natural)|\bdelgad[oa]s?\b|\bgruesos?\b|\bforma\b|\bfalso|\bfalsa|\birreal|\bse ve (raro|mal|falso|falsa)|"
              r"\bmodelo nuevo\b|\botro modelo\b|\brehacer\b|\bthe leaves look\b|\blas hojas se ven\b")
REMOVE_RX = r"\b(remove|delete|take (out|away|off)|get rid of|drop|lose|no more|without|kill|quita|quitar|quite|quiten|elimina|eliminar|saca|sacar|borra|borrar|sin)\b"
ADD_RX = r"\b(add|include|another|more|put in|place (a|an|two|three|\d+)|agrega|agregar|agreguen|anade|anadir|pon (una?|dos|tres|\d+|mas)|otra|otro|mas)\b"
TURN_RX = r"\b(turn|rotate|face|facing|point|spin|swing|flip|gira|girar|voltea|voltear|orienta|orientar|mirando|mire|miren)\b"
MOVE_RX = r"\b(move|shift|slide|relocate|bring|push|pull|put|place|mueve|mover|muevan|pasa|pasar|coloca|colocar|pon|poner|lleva|llevar|acerca|aleja)\b"
SINK_RX = r"\b(bury|buried|sink|sunk|deeper|plant .*deep|entierra|enterrar|enterrad|hunde|hundir|mas profund)"
BIG_RX = r"\b(bigger|larger|taller|wider|enlarge|grow|mas grande|mas alt|agranda)\b"
SMALL_RX = r"\b(smaller|shorter|tinier|shrink|mas pequen|mas chic|mas baj|achica)\b"
MATTE_RX = r"\b(matte|matt|flat finish|no (reflection|shine|gloss)|non[- ]?reflective|not shiny|less shiny|dull|mate|sin (reflejo|brillo)|opaco)\b"
GLOSS_RX = r"\b(glossy|shiny|polished|reflective|wet look|brillante|pulido|con brillo)\b"


def _rx(p: str, s: str) -> bool:
    return re.search(p, s) is not None


def split_clauses(text: str) -> list[str]:
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    parts = re.split(r"\s*(?:[;\n]|,|\.(?=\s|$)|\band then\b|\bthen\b|\by luego\b|\bluego\b|\balso\b|\btambien\b)\s*", t, flags=re.I)
    out = []
    verb = r"(?:remove|delete|add|move|turn|rotate|make|put|change|set|use|bury|sink|swap|replace|paint|quita|elimina|agrega|mueve|gira|haz|pon|cambia|usa|entierra|pinta)\b"
    for p in parts:
        p = p.strip(" -")
        if not p:
            continue
        out.extend(x.strip() for x in re.split(r"\s+(?:and|y|e)\s+(?=" + verb + ")", p, flags=re.I) if x.strip())
    return out[:20]


def find_color(c: str, man: dict) -> Optional[str]:
    m = re.search(r"#[0-9a-fA-F]{6}\b", c)
    if m:
        return m.group(0).upper()
    from . import paint_colors as pc                     # v8.67.0: paint brand colors ("SW 7029", "BM HC-172")
    hit = pc.find_in_text(c)
    if hit and hit["status"] == "found":
        return hit["hex"]
    for name in sorted(COLORS, key=len, reverse=True):
        if re.search(r"\b" + re.escape(name) + r"\b", c):
            return COLORS[name]
    for k, v in (man.get("named_colors") or {}).items():
        if isinstance(v, str) and v.startswith("#") and re.search(r"\b" + re.escape(k.replace("_", " ")) + r"\b", c):
            return v
    return None


def _num(c: str) -> Optional[float]:
    m = re.search(r"(-?\d+(?:\.\d+)?)", c.replace(",", "."))
    if m:
        return float(m.group(1))
    for w, n in NUM_WORDS.items():
        if re.search(r"\b" + w + r"\b", c):
            return float(n)
    return None


def _count(c: str) -> int:
    m = re.search(r"\b(\d+)\b", c)
    if m and int(m.group(1)) <= 20:
        return int(m.group(1))
    for w, n in NUM_WORDS.items():
        if w not in ("a couple",) and re.search(r"\b" + w + r"\b", c) and w not in ("un", "una", "uno", "one"):
            return n
    return 1


def _fraction(c: str) -> Optional[float]:
    if _rx(r"\b(2/3|two[- ]thirds|dos tercios)\b", c):
        return 2 / 3
    if _rx(r"\b(1/2|half|halfway|mitad|medio)\b", c):
        return 0.5
    if _rx(r"\b(1/3|a third|one[- ]third|un tercio)\b", c):
        return 1 / 3
    if _rx(r"\b(3/4|three[- ]quarters|tres cuartos)\b", c):
        return 0.75
    return None


# ----------------------------------------------------------------------------- scene context
class Ctx:
    def __init__(self, scene_type: str, spec: dict, items: list[dict], man: dict, lang: str):
        self.scene_type, self.spec, self.items, self.man, self.lang = scene_type, spec, items, man, lang
        self.gens = gen_index(man)
        self.fields = {f["name"]: f for f in ((man.get("scene_types") or {}).get(scene_type) or {}).get("fields") or []}
        self.flags: set = set()
        self.snapped: set = set()          # item indexes the note itself moves onto the deck

    def T(self, en: str, es: str) -> str:
        return es if self.lang == "es" else en

    def full_name(self, it: dict) -> str:
        g = self.gens.get(it["id"])
        return (g or {}).get("name") or it.get("name") or it["id"]

    def match(self, word: str) -> list[dict]:
        ws = [w for w in re.split(r"[|,]", word) if w]
        return [it for it in self.items if any(w in norm(self.full_name(it)) or w.lower() == it["id"].lower() for w in ws)]

    def pools(self) -> list[dict]:
        return [it for it in self.items if it["id"].startswith("PP") and it["id"] != "PP16" and (self.gens.get(it["id"]) or {}).get("category") == "pool_models"]

    def stage(self) -> bool:
        return self.scene_type == "asset_stage"

    def label(self, it_or_gid) -> str:
        gid = it_or_gid["id"] if isinstance(it_or_gid, dict) else it_or_gid
        g = self.gens.get(gid)
        return ((g or {}).get("name") or gid).split(":")[0].split(",")[0]


def _noun(c: str, ctx: Ctx):
    best = None
    for rx, word, gid in NOUNS:
        mt = re.search(rx, c)
        if mt and (best is None or mt.start() < best[0]):
            best = (mt.start(), word, gid)
    if best:
        return best[1], best[2]
    # any word in the clause that names an item already in the scene
    for w in sorted(toks(c) - STOP, key=len, reverse=True):
        if len(w) >= 4 and not w.isdigit():
            hits = [it for it in ctx.items if w in toks(ctx.full_name(it))]
            if hits:
                return w, None
    return None, None


def _catalog_find(c: str, ctx: Ctx, word: Optional[str]) -> Optional[str]:
    """Best generator / model for 'add a ...' from the catalog by name words."""
    words = (toks(c) - STOP - toks("add another more agrega anade pon otra otro next near by pool deck"))
    if word:
        words |= toks(word)
    best, bs = None, 0
    for g in ctx.man.get("generators") or []:
        nt = toks(g["name"])
        s = len(words & nt)
        if word and not (toks(word) <= nt):
            continue
        if s > bs:
            best, bs = g["id"], s
    if not best:
        for mdl in ctx.man.get("models") or []:
            s = len(words & toks(mdl["name"]))
            if s > bs:
                best, bs = mdl["id"], s
    return best


# ----------------------------------------------------------------------------- one clause -> ops
def parse_clause(c0: str, ctx: Ctx) -> dict:
    """{ops, en, es} | {decline} | {note} | {unknown}"""
    c = es_alias(norm(c0))
    T = ctx.T
    from . import render_edit_plain as P
    pr = P.plain_clause(c0, ctx, sys.modules[__name__])
    if pr:
        return pr
    if _rx(DECLINE_RX, c):
        return {"decline": c0}
    if _rx(r"\b(undo|go back|revert|previous draft|deshacer|volver al? (borrador )?anterior|regresa)\b", c):
        return {"note": T("To go back, open an earlier draft in the Gallery and tap 'Go back to this draft'.",
                          "Para volver, abra un borrador anterior en la Galería y toque 'Volver a este borrador'.")}
    if _rx(r"\b(full|high|higher|alta)[- ]?(res|resolution|resolucion|hd|quality|calidad)\b|\b1920\b|\bfull hd\b|\bresolucion completa\b", c):
        ctx.flags.add("full_res")
        return {"ops": [], "en": "Render this draft at full resolution (1920x1080)", "es": "Hacer este borrador en resolución completa (1920x1080)"}
    if _rx(r"\b4k\b", c):
        ctx.flags.add("res_4k")
        return {"ops": [], "en": "Render this draft at 4K (3840x2160)", "es": "Hacer este borrador en 4K (3840x2160)"}
    # string lights: a scene switch or the LW7 generator
    if _rx(NOUNS[0][0], c):
        want = not _rx(REMOVE_RX, c) and (_rx(ADD_RX, c) or _rx(r"\b(keep|leave|turn on|enciende|deja)\b", c))
        if want:
            ctx.flags.add("keep_string_lights")
        if "string_lights" in ctx.fields:
            return {"ops": [{"op": "set", "field": "string_lights", "value": bool(want)}],
                    "en": "String lights " + ("on" if want else "off"), "es": "Luces de cadena " + ("encendidas" if want else "apagadas")}
        if ctx.stage():
            if want:
                near = "pool" if ctx.pools() else None
                op = {"op": "add", "id": "LW7", "count": 1, **({"near": "pool", "offset_ft": 10} if near else {"at": {"x_ft": 0, "y_ft": -12}})}
                return {"ops": [op], "en": "Add bistro string lights", "es": "Agregar luces de cadena"}
            n = len(ctx.match("string light"))
            ctx.flags.add("user_lights_off")
            return {"ops": [{"op": "remove", "select": {"name": "string light"}}],
                    "en": f"Remove the string lights ({n})", "es": f"Quitar las luces de cadena ({n})"}
    # lighting / time of day / sky
    tod = None
    for rx, v in ((r"\bgolden hour\b|\bhora dorada\b", "golden_hour"), (r"\blate afternoon\b|\btarde\b", "late_afternoon"),
                  (r"\bmidday\b|\bnoon\b|\bmediodia\b|\bmid day\b", "midday"), (r"\bmorning\b|\bmanana\b|\bsunrise\b|\bamanecer\b", "morning"),
                  (r"\bdusk\b|\btwilight\b|\bsunset\b|\bevening\b|\batardecer\b|\banochecer\b|\bcrepusculo\b|\bblue hour\b", "dusk"),
                  (r"\bnight\b|\bnighttime\b|\bnoche\b|\bde noche\b", "night")):
        if _rx(rx, c):
            tod = v
            break
    if tod and "time_of_day" in ctx.fields and tod in (ctx.fields["time_of_day"].get("choices") or [tod]):
        return {"ops": [{"op": "set", "field": "time_of_day", "value": tod}],
                "en": f"Time of day: {tod.replace('_', ' ')}", "es": f"Hora del día: {tod.replace('_', ' ')}"}
    for rx, v in ((r"\bovercast\b|\bnublado\b|\bcloudy\b", "overcast"), (r"\bpartly cloudy\b|\bparcialmente nublado\b", "partly_cloudy"),
                  (r"\bclear sky\b|\bblue sky\b|\bcielo (despejado|azul)\b|\bdespejado\b", "clear_blue"), (r"\bmist|\bfog|\bniebla\b|\bneblina\b", "misty")):
        if _rx(rx, c) and v in (ctx.fields.get("sky", {}).get("choices") or []):
            return {"ops": [{"op": "set", "field": "sky", "value": v}], "en": f"Sky: {v.replace('_', ' ')}", "es": f"Cielo: {v.replace('_', ' ')}"}
    if _rx(r"\b(dramatic|dramatica|dramatico)\b", c) and "lighting_preset" in ctx.fields:
        return {"ops": [{"op": "set", "field": "lighting_preset", "value": "dramatic"}], "en": "Lighting: dramatic", "es": "Iluminación: dramática"}
    if _rx(r"\b(soft|softer) (light|lighting)\b|\bluz suave\b", c) and "lighting_preset" in ctx.fields:
        return {"ops": [{"op": "set", "field": "lighting_preset", "value": "soft"}], "en": "Lighting: soft", "es": "Iluminación: suave"}
    noun, gid = _noun(c, ctx)
    if _rx(r"\b(brighter|lighter|darker|more light|less light|mas (clara|brillante|oscura)|mas luz|menos luz)\b", c) and \
            (noun is None or _rx(r"\b(picture|image|render|photo|scene|overall|exposure|foto|imagen|escena|exposicion)\b", c)) and \
            "exposure_ev" in ctx.fields and not find_color(c, ctx.man):
        up = _rx(r"\b(brighter|lighter|more light|mas (clara|brillante)|mas luz)\b", c)
        cur = float(ctx.spec.get("exposure_ev") or 0.0)
        v = round(cur + (0.5 if up else -0.5), 2)
        return {"ops": [{"op": "set", "field": "exposure_ev", "value": v}],
                "en": f"Exposure {'brighter' if up else 'darker'} ({v:+.1f} EV)", "es": f"Exposición {'más clara' if up else 'más oscura'} ({v:+.1f} EV)"}
    # camera / view
    if _rx(r"\b(camera|view|angle|shot|lens|zoom|camara|vista|angulo|toma|lente)\b|\bbird|\baerial\b|\boverhead\b|\btop view\b|\bfrom above\b|\bdesde arriba\b|\baerea\b|\bcloser\b|\bwider\b|\bmas cerca\b", c) \
            and not (noun and _rx(TURN_RX, c) and not _rx(r"\b(camera|camara)\b", c)):
        r_ = _camera(c, ctx)
        if r_:
            return r_
    # layouts / palettes / roof and other scene fields
    if _rx(r"\b(layout|diseno|distribucion|plano de)\b", c):
        best = _best_choice(c, [(lay["id"], lay["id"]) for lay in ctx.man.get("layouts") or []])
        if best and "layout" in ctx.fields:
            ctx.flags.add("layout")
            return {"ops": [{"op": "set", "field": "layout", "value": best}], "en": f"Use the {best.replace('_', ' ')} layout",
                    "es": f"Usar el diseño {best.replace('_', ' ')}"}
    if _rx(r"\b(palette|color scheme|scheme|paleta|esquema|combinacion)\b", c) and "palette" in ctx.fields:
        best = _best_choice(c, [(p["id"], p["id"] + " " + p.get("name", "")) for p in ctx.man.get("palettes") or []])
        if best:
            return {"ops": [{"op": "set", "field": "palette", "value": best}], "en": f"Color palette: {best.replace('_', ' ')}",
                    "es": f"Paleta de colores: {best.replace('_', ' ')}"}
    if ctx.stage():
        r_ = _item_clause(c, c0, ctx, noun, gid)
        if r_:
            return r_
    r_ = _field_clause(c, ctx)
    if r_:
        return r_
    return {"unknown": c0}


def _best_choice(c: str, pairs: list[tuple[str, str]]) -> Optional[str]:
    ct = toks(c) - STOP
    best, bs, tie = None, 0, False
    for val, text in pairs:
        s = len(ct & (toks(text) - STOP))
        if s > bs:
            best, bs, tie = val, s, False
        elif s == bs and s:
            tie = True
    return best if bs and not tie else None


def _camera(c: str, ctx: Ctx):
    T = ctx.T
    f = ctx.fields
    cam = (f.get("camera_preset") or {}).get("choices") or []
    def pick(*words):
        for w in words:
            for v in cam:
                if w in v:
                    return v
        return None
    v = None
    if _rx(r"\bbird|\baerial\b|\boverhead\b|\btop\b|\bfrom above\b|\bplan view\b|\bdesde arriba\b|\baerea\b|\bcenital\b", c):
        v = pick("top", "aerial", "bird", "overhead")
    elif _rx(r"\bfront\b|\bstraight on\b|\bfrente\b|\bfrontal\b", c):
        v = pick("front", "street")
    elif _rx(r"\bthree[- ]quarter\b|\b3/4\b|\bcorner\b|\besquina\b|\btres cuartos\b", c):
        v = pick("three_quarter", "corner")
    if v:
        return {"ops": [{"op": "set", "field": "camera_preset", "value": v}], "en": f"Camera: {v.replace('_', ' ')}", "es": f"Cámara: {v.replace('_', ' ')}"}
    if "lens_mm" in f and _rx(r"\b(wider|wide angle|zoom out|further|farther back|pull back|mas (amplia|abierta|lejos)|gran angular|aleja)\b", c):
        cur = float(ctx.spec.get("lens_mm") or 24.0)
        nv = max(float(f["lens_mm"].get("min") or 10), round(cur * 0.75, 1))
        return {"ops": [{"op": "set", "field": "lens_mm", "value": nv}], "en": f"Wider view (lens {nv:g} mm)", "es": f"Vista más amplia (lente {nv:g} mm)"}
    if "lens_mm" in f and _rx(r"\b(closer|tighter|zoom in|push in|mas cerca|acerca|acercar)\b", c):
        cur = float(ctx.spec.get("lens_mm") or 24.0)
        nv = min(float(f["lens_mm"].get("max") or 200), round(cur * 1.35, 1))
        return {"ops": [{"op": "set", "field": "lens_mm", "value": nv}], "en": f"Closer view (lens {nv:g} mm)", "es": f"Vista más cercana (lente {nv:g} mm)"}
    if "eye_height_ft" in f and _rx(r"\b(lower|eye level|mas baja|nivel de los ojos)\b", c):
        return {"ops": [{"op": "set", "field": "eye_height_ft", "value": 5.0}], "en": "Camera at eye level (5 ft)", "es": "Cámara a la altura de los ojos (5 ft)"}
    if "eye_height_ft" in f and _rx(r"\b(higher|raise|mas alta|sube)\b", c):
        cur = float(ctx.spec.get("eye_height_ft") or 5.5)
        return {"ops": [{"op": "set", "field": "eye_height_ft", "value": round(cur + 4, 1)}], "en": f"Camera higher ({cur + 4:g} ft)", "es": f"Cámara más alta ({cur + 4:g} ft)"}
    return None


def _field_clause(c: str, ctx: Ctx):
    """Scene-level fields: choices (roof style, deck material, rock feature, finishes...), numbers with their field words, colors."""
    ct = toks(c) - STOP
    color = find_color(c, ctx.man)
    best = None
    for name, f in ctx.fields.items():
        if name in ("items", "quality", "device", "resolution_x", "resolution_y", "samples", "adaptive_threshold", "layout", "palette"):
            continue
        ftoks = toks(name) - toks("ft in color material preset style type")
        fhit = len(ct & ftoks)
        if f.get("choices"):
            for v in f["choices"]:
                if v is None or isinstance(v, bool):
                    continue
                vt = toks(str(v)) - STOP
                hit = len(ct & vt)
                if not hit:
                    continue
                full = vt <= ct
                if not full and not fhit:
                    continue
                score = hit * 2 + fhit + (2 if full else 0)
                if best is None or score > best[0]:
                    best = (score, name, v)
        elif f.get("kind") in ("number", "integer") and fhit and len(ftoks) and fhit >= min(2, len(ftoks)):
            n = _num(c)
            if n is not None:
                lo, hi = f.get("min"), f.get("max")
                n = max(lo, n) if lo is not None else n
                n = min(hi, n) if hi is not None else n
                score = 3 + fhit
                if best is None or score > best[0]:
                    best = (score, name, int(n) if f["kind"] == "integer" else n)
        elif name.endswith("_color") and color and fhit:
            score = 3 + fhit
            if best is None or score > best[0]:
                best = (score, name, color)
    if best:
        _s, name, v = best
        nice = name.replace("_", " ")
        return {"ops": [{"op": "set", "field": name, "value": v}], "en": f"{nice.capitalize()}: {str(v).replace('_', ' ')}",
                "es": f"{nice.capitalize()}: {str(v).replace('_', ' ')}"}
    return None


def _direction(c: str):
    n = _num(c) or 4.0
    for rx, d in ((r"\b(left|izquierda)\b", (-n, 0)), (r"\b(right|derecha)\b", (n, 0)),
                  (r"\b(back|further back|away|atras|al fondo)\b", (0, n)), (r"\b(forward|front|toward the camera|adelante|al frente)\b", (0, -n))):
        if _rx(rx, c):
            return d
    return None


def _item_clause(c: str, c0: str, ctx: Ctx, noun: Optional[str], gid: Optional[str]):
    T = ctx.T
    is_pool_deck = _rx(r"\b(pool deck|deck edges?|coping|pool edges?|edges? of the pool|bordes?|orillas?|cubierta de la (piscina|alberca)|deck)\b", c) and \
        (_rx(MATTE_RX, c) or _rx(GLOSS_RX, c))
    if is_pool_deck and ctx.pools():
        if _rx(GLOSS_RX, c):
            ctx.flags.add("glossy_deck")
            fin = {"roughness": 0.25, "specular": 0.5}
        else:
            fin = dict(MATTE)
        ops_ = []
        for p in ctx.pools():
            g = ctx.gens.get(p["id"]) or {}
            prm = {**{k: v.get("default") for k, v in (g.get("params") or {}).items()}, **(p.get("params") or {})}
            match = "|".join(str(prm[k]) for k in ("deck", "coping") if prm.get(k))
            ops_.append({"op": "finish", "select": {"id": p["id"]}, "match": match, **fin})
        glossy = "glossy_deck" in ctx.flags
        return {"ops": ops_, "en": "Pool deck and coping " + ("glossy" if glossy else "matte, no reflection"),
                "es": "Cubierta y bordes de la piscina " + ("con brillo" if glossy else "mate, sin reflejo")}
    if noun is None:
        if _rx(ADD_RX, c):
            gid2 = _catalog_find(c, ctx, None)
            if gid2:
                return _add(c, ctx, gid2)
        return None
    sel = {"name": noun}
    hits = ctx.match(noun)
    if noun == "pool":
        hits = ctx.pools()
        if not hits:
            return None
        sel = {"id": sorted({h["id"] for h in hits})}
    nm = ctx.label(hits[0]) if hits else noun
    if _rx(r"\b(replace|swap|instead of|cambia .* por|reemplaza|en vez de)\b", c):
        m = re.search(r"\b(?:with|for|por|con)\b (.+)$", c)
        if m:
            gid2 = _catalog_find(m.group(1), ctx, None)
            if gid2:
                return {"ops": [{"op": "swap", "select": sel, "id": gid2}], "en": f"Replace the {nm} with {ctx.label(gid2)}",
                        "es": f"Cambiar {nm} por {ctx.label(gid2)}"}
    if _rx(REMOVE_RX, c):
        return {"ops": [{"op": "remove", "select": sel}], "en": f"Remove the {nm} ({len(hits)})", "es": f"Quitar {nm} ({len(hits)})"}
    if _rx(ADD_RX, c) or (not hits and _rx(MOVE_RX, c)):
        g2 = gid or _catalog_find(c, ctx, noun)
        if g2:
            return _add(c, ctx, g2)
    if not hits:
        return {"note": T(f"There is no {noun} in this draft to change.", f"No hay {noun} en este borrador para cambiar.")}
    if _rx(SINK_RX, c) or (noun == "muhly" and _rx(r"\b(stems?|tallos?)\b", c)):
        fr = _fraction(c)
        if "muhly" in noun:
            ctx.flags.add("muhly_depth")
        n_in = re.search(r"(\d+(?:\.\d+)?)\s*(in|inch|inches|pulgadas?|\")\b", c)
        n_ft = re.search(r"(\d+(?:\.\d+)?)\s*(ft|feet|foot|pies?)\b", c)
        if n_in:
            op = {"op": "sink", "select": sel, "depth_ft": round(float(n_in.group(1)) / 12, 3)}
            txt = f"{n_in.group(1)} in"
        elif n_ft:
            op = {"op": "sink", "select": sel, "depth_ft": float(n_ft.group(1))}
            txt = f"{n_ft.group(1)} ft"
        else:
            fr = fr or 1 / 3
            op = {"op": "sink", "select": sel, "fraction": round(fr, 3)}
            txt = f"{round(fr * 100)}%"
        return {"ops": [op], "en": f"Plant the {nm} deeper ({txt} into the ground)", "es": f"Plantar {nm} más profundo ({txt} bajo tierra)"}
    if _rx(TURN_RX, c):
        if _rx(POOL_RX, c) or _rx(r"\b(water|agua)\b", c):
            if "chaise" in noun:
                ctx.flags.add("chaise_dir")
            return {"ops": [{"op": "rotate", "select": sel, "face": "pool"}], "en": f"Turn the {nm} ({len(hits)}) to face the pool",
                    "es": f"Girar {nm} ({len(hits)}) hacia la piscina"}
        if "chaise" in noun:
            ctx.flags.add("chaise_dir")
        if _rx(r"\b(around|backwards|180|de espaldas|al reves|media vuelta)\b", c):
            return {"ops": [{"op": "rotate", "select": sel, "by_deg": 180}], "en": f"Turn the {nm} around", "es": f"Voltear {nm}"}
        n = _num(c)
        if n is not None:
            d = -n if _rx(r"\b(counter|anti|left|izquierda)\b", c) else n
            return {"ops": [{"op": "rotate", "select": sel, "by_deg": d}], "en": f"Turn the {nm} {d:g} degrees", "es": f"Girar {nm} {d:g} grados"}
        tn, _g = _noun(re.sub(noun, " ", c, count=1), ctx) if noun else (None, None)
        if tn and tn != noun and ctx.match(tn):
            return {"ops": [{"op": "rotate", "select": sel, "face": {"name": tn}}], "en": f"Turn the {nm} toward the {tn}",
                    "es": f"Girar {nm} hacia {tn}"}
    if _rx(DECK_RX, c):
        ctx.snapped.update(h["index"] for h in hits)
        return {"ops": [{"op": "snap", "select": sel, "surface": "deck"}], "en": f"Move the {nm} ({len(hits)}) onto the deck",
                "es": f"Mover {nm} ({len(hits)}) a la cubierta"}
    if _rx(LAWN_RX, c):
        ctx.flags.add("lawn_ok")
        return {"ops": [{"op": "move", "select": sel, "by": {"dy_ft": -8}}], "en": f"Move the {nm} out onto the lawn (8 ft)",
                "es": f"Mover {nm} al césped (8 ft)"}
    if _rx(MOVE_RX, c) or _rx(r"\b(closer|nearer|next to|near|beside|by the|junto a|cerca|al lado)\b", c):
        if _rx(r"\b(closer to|nearer|next to|near|beside|by the|junto a|cerca de|al lado de)\b", c):
            tgt = "pool" if _rx(POOL_RX, c) else None
            if not tgt:
                rest = re.split(r"\b(?:closer to|nearer|next to|near|beside|by|junto a|cerca de|al lado de)\b", c)[-1]
                tn, _g = _noun(rest, ctx)
                tgt = {"name": tn} if tn and tn != noun and ctx.match(tn) else None
            if tgt:
                op = {"op": "move", "select": sel, "near": tgt, "offset_ft": 4}
                out = [op] + ([{"op": "snap", "select": sel, "surface": "deck"}] if tgt == "pool" else [])
                where = T("the pool", "la piscina") if tgt == "pool" else tgt["name"]
                return {"ops": out, "en": f"Move the {nm} next to {where}", "es": f"Mover {nm} junto a {where}"}
        d = _direction(c)
        if d:
            return {"ops": [{"op": "move", "select": sel, "by": {"dx_ft": d[0], "dy_ft": d[1]}}],
                    "en": f"Move the {nm} {abs(d[0] or d[1]):g} ft {'left' if d[0] < 0 else 'right' if d[0] > 0 else 'back' if d[1] > 0 else 'forward'}",
                    "es": f"Mover {nm} {abs(d[0] or d[1]):g} ft {'a la izquierda' if d[0] < 0 else 'a la derecha' if d[0] > 0 else 'atrás' if d[1] > 0 else 'adelante'}"}
    if _rx(BIG_RX, c) or _rx(SMALL_RX, c) or _rx(r"\b(twice|double|half the size|doble|mitad)\b", c):
        f = 2.0 if _rx(r"\b(twice|double|doble)\b", c) else 0.5 if _rx(r"\b(half|mitad)\b", c) else None
        pct = re.search(r"(\d+)\s*%", c)
        if f is None:
            big = _rx(BIG_RX, c)
            f = (1 + int(pct.group(1)) / 100 if big else 1 - int(pct.group(1)) / 100) if pct else (1.25 if big else 0.8)
            if _rx(r"\b(much|a lot|mucho)\b", c):
                f = 1.5 if big else 0.6
        return {"ops": [{"op": "scale", "select": sel, "by": round(f, 3)}], "en": f"Resize the {nm} (x{f:g})", "es": f"Cambiar tamaño de {nm} (x{f:g})"}
    if _rx(MATTE_RX, c) or _rx(GLOSS_RX, c):
        fin = dict(MATTE) if _rx(MATTE_RX, c) else {"roughness": 0.25, "specular": 0.5}
        return {"ops": [{"op": "finish", "select": sel, **fin}], "en": f"{nm}: {'matte' if fin['roughness'] > 0.5 else 'glossy'} finish",
                "es": f"{nm}: acabado {'mate' if fin['roughness'] > 0.5 else 'brillante'}"}
    # parameters: colors, materials, numbers
    g = ctx.gens.get(hits[0]["id"]) or {}
    prm = g.get("params") or {}
    color = find_color(c, ctx.man)
    if color:
        cps = [k for k, v in prm.items() if v.get("kind") == "color"]
        if cps:
            k = next((k for k in cps if toks(k) & toks(c)), None) or next((k for k in cps if k in ("color", "fab", "finish", "canopy")), cps[0])
            v = (prm[k].get("prefix") or "") + color
            return {"ops": [{"op": "params", "select": {"id": hits[0]["id"]}, "params": {k: v}}], "en": f"{nm}: {k} {color}",
                    "es": f"{nm}: {k} {color}"}
        return {"ops": [{"op": "finish", "select": sel, "color": color}], "en": f"{nm}: color {color}", "es": f"{nm}: color {color}"}
    ct = toks(c) - STOP
    alias = {"travertine": "trav", "travertino": "trav", "flagstone": "flagstone", "laja": "flagstone", "pavers": "paver", "adoquin": "paver",
             "concrete": "concrete", "concreto": "concrete", "granite": "granite", "granito": "granite", "pebble": "pebble", "glass": "glass"}
    ct2 = ct | {alias[w] for w in list(ct) if w in alias}
    bestp = None
    for k, v in prm.items():
        cv = ct2 - toks(k) - toks(noun) - toks("pool piscina alberca")
        for ch in choices(ctx.man, v):
            hit = len(cv & toks(ch))
            sc = hit * 2 + (1 if toks(k) & ct else 0)
            if hit and (bestp is None or sc > bestp[0]):
                bestp = (sc, k, ch)
    if bestp:
        _s, k, ch = bestp
        return {"ops": [{"op": "params", "select": {"id": hits[0]["id"]}, "params": {k: ch}}], "en": f"{nm}: {k} {ch.replace('_', ' ')}",
                "es": f"{nm}: {k} {ch.replace('_', ' ')}"}
    n = _num(c)
    if n is not None:
        k = next((k for k, v in prm.items() if v.get("kind") in ("number", "int") and toks(k) & ct), None)
        if k:
            v = int(n) if prm[k]["kind"] == "int" else n
            return {"ops": [{"op": "params", "select": {"id": hits[0]["id"]}, "params": {k: v}}], "en": f"{nm}: {k} {v}", "es": f"{nm}: {k} {v}"}
    return None


def _add(c: str, ctx: Ctx, gid: str) -> dict:
    n = _count(c)
    g = ctx.gens.get(gid) or {}
    cat = g.get("category") or ""
    op: dict = {"op": "add", "id": gid, "count": n}
    if _rx(POOL_RX, c) or cat.startswith("furniture") or not ctx.items:
        if ctx.pools():
            op.update(near="pool", offset_ft=6 if cat.startswith("furniture") else 10)
    m = re.search(r"\b(?:next to|near|beside|by|junto a|cerca de|al lado de)\b (.+)$", c)
    if m and "near" not in op:
        tn, _g = _noun(m.group(1), ctx)
        if tn and ctx.match(tn):
            op.update(near={"name": tn}, offset_ft=4)
    if "near" not in op:
        op["at"] = {"x_ft": 0.0, "y_ft": -8.0}
    if cat.startswith("furniture") and not _rx(LAWN_RX, c):
        op["onto"] = "deck"
    if "chaise" in g.get("name", "").lower() and ctx.pools():
        op["face"] = "pool"
    if _rx(LAWN_RX, c):
        ctx.flags.add("lawn_ok")
    nm = ctx.label(gid)
    return {"ops": [op], "en": f"Add {n} x {nm}" + (" on the deck" if op.get("onto") else ""),
            "es": f"Agregar {n} x {nm}" + (" en la cubierta" if op.get("onto") else "")}


# ----------------------------------------------------------------------------- Mark's standing rules
def rule_ops(ctx: Ctx) -> tuple[list[dict], list[tuple[str, str]]]:
    out, lines = [], []
    f = ctx.flags
    if not ctx.stage():
        if "string_lights" in ctx.fields and ctx.spec.get("string_lights") and "keep_string_lights" not in f:
            out.append({"op": "set", "field": "string_lights", "value": False})
            lines.append(("No string lights", "Sin luces de cadena"))
        return out, lines
    items = ctx.items
    pools = ctx.pools()
    for p in pools:
        if "glossy_deck" in f or p.get("finish"):
            continue
        g = ctx.gens.get(p["id"]) or {}
        prm = {**{k: v.get("default") for k, v in (g.get("params") or {}).items()}, **(p.get("params") or {})}
        match = "|".join(str(prm[k]) for k in ("deck", "coping") if prm.get(k))
        out.append({"op": "finish", "select": {"index": p["index"]}, "match": match, **MATTE})
    if pools and "glossy_deck" not in f and any(not p.get("finish") for p in pools):
        lines.append(("Pool deck and coping matte, no reflection", "Cubierta y bordes de la piscina mate, sin reflejo"))
    if "muhly_depth" not in f:
        mu = [it for it in items if "muhly" in norm(ctx.full_name(it)) and float(it.get("z_ft") or 0) == 0]
        for it in mu:
            out.append({"op": "sink", "select": {"index": it["index"]}, "depth_ft": round(MUHLY_SINK_FT * float(it.get("scale") or 1.0), 3)})
        if mu:
            lines.append((f"Pink muhly planted with about 2/3 of the stems buried ({len(mu)})", f"Muhly rosa plantada con unos 2/3 de los tallos enterrados ({len(mu)})"))
    if "lawn_ok" not in f:
        off = [it for it in items if it.get("on_deck") is False and it["index"] not in ctx.snapped]
        for it in off:
            out.append({"op": "snap", "select": {"index": it["index"]}, "surface": "deck"})
        if off:
            lines.append((f"Umbrellas and furniture moved off the lawn onto the deck ({len(off)})", f"Sombrillas y muebles movidos del césped a la cubierta ({len(off)})"))
    if "chaise_dir" not in f and pools:
        ch = [it for it in items if "chaise" in norm(ctx.full_name(it))]
        if ch:
            out.append({"op": "rotate", "select": {"id": sorted({it["id"] for it in ch})}, "face": "pool"})
            lines.append((f"Chaise lounges face the pool ({len(ch)})", f"Camastros mirando hacia la piscina ({len(ch)})"))
    if "keep_string_lights" not in f and "user_lights_off" not in f:
        sl = [it for it in items if "string light" in norm(ctx.full_name(it))]
        if sl:
            out.append({"op": "remove", "select": {"name": "string light"}})
            lines.append((f"String lights removed ({len(sl)})", f"Luces de cadena quitadas ({len(sl)})"))
    return out, lines


# ----------------------------------------------------------------------------- the whole note
LlmFn = Callable[[str, "Ctx"], list]


def plan(scene_type: str, spec: dict, text: str, lang: str = "en", *, man: Optional[dict] = None,
         edit: Callable[[str, dict, list], dict] = service_edit, llm: Optional[LlmFn] = None, rules: bool = True) -> dict:
    """Turn a plain-language note into an edited spec. Nothing renders and nothing is stored."""
    man = man or manifest()
    lang = "es" if str(lang or "").lower().startswith("es") else "en"
    base = edit(scene_type, spec or {}, [])
    bspec, items = base["spec"], base.get("items") or []
    ctx = Ctx(scene_type, bspec, items, man, lang)
    from . import render_edit_plain as P
    if lang == "en":
        text = P.tidy(text)
    user_ops: list[tuple[list, str, str]] = []
    declined, notes, unknown = [], [], []
    clauses: list[str] = []
    for cl in split_clauses(text):
        # "the lawn looks thin, can you fill it in": a follow-on with no subject of its own continues the clause before it
        if clauses and re.fullmatch(r"(can you |please )?(fill|thicken|fix|brighten|darken)( it| that| them)?( in| up)?|"
                                    r"(can you |please )?(make|get)( it| that| them)? (thicker|fuller|denser|lusher|brighter|darker)", cl.strip(" .?!"), re.I):
            clauses[-1] = clauses[-1] + " " + cl
        else:
            clauses.append(cl)
    for cl in clauses:
        r = parse_clause(cl, ctx)
        if "decline" in r:
            declined.append(r["decline"])
        elif "note" in r:
            notes.append(r["note"])
        elif "unknown" in r:
            got = None
            if llm is not None:
                try:
                    got = llm(cl, ctx)
                except Exception:
                    got = None
            if got:
                user_ops.append((got, cl, cl))
            else:
                unknown.append(cl)
        else:
            user_ops.append((r["ops"], r["en"], r["es"]))
    r_ops, r_lines = rule_ops(ctx) if rules else ([], [])
    cur = edit(scene_type, bspec, r_ops) if r_ops else base
    warnings = list(cur.get("warnings") or [])
    done, failed = [], []
    flat = [o for o_, _e, _s in user_ops for o in o_]
    if flat:
        try:
            res = edit(scene_type, cur["spec"], flat)
            cur = res
            warnings += res.get("warnings") or []
            done = [(e, s) for _o, e, s in user_ops]
        except ops.ValidationError:
            for o_, e, s in user_ops:                         # find the clause that can't apply; keep the rest
                if not o_:
                    done.append((e, s))
                    continue
                try:
                    res = edit(scene_type, cur["spec"], o_)
                    cur = res
                    warnings += res.get("warnings") or []
                    done.append((e, s))
                except ops.ValidationError as exc:
                    failed.append((e, s, str(exc)[:300]))
    else:
        done = [(e, s) for o_, e, s in user_ops]
    out_spec = dict(cur["spec"])
    size = (3840, 2160) if "res_4k" in ctx.flags else FULL_SIZE if "full_res" in ctx.flags else DRAFT_SIZE
    pick = 1 if lang == "es" else 0
    return {"scene_type": scene_type, "spec": out_spec, "size": size,
            "lines": [d[pick] for d in done], "rules": [x[pick] for x in r_lines],
            "failed": [(f[pick], f[2]) for f in failed], "declined": declined, "notes": notes, "unknown": unknown,
            "warnings": warnings[:12], "changes": (cur.get("changes") or [])[:80], "flags": sorted(ctx.flags),
            "has_changes": bool(done and any(o_ for o_, _e, _s in user_ops)) or bool(r_ops) or size != DRAFT_SIZE,
            "manifest_source": man.get("source", "live"), "service_version": man.get("service_version")}


def summary_text(pl: dict, title: str, lang: str) -> str:
    es = lang == "es"
    w, h = pl["size"]
    L = [title + (f" - borrador nuevo {w}x{h}" if es else f" - new draft {w}x{h}")]
    if pl["lines"]:
        L.append("Cambios:" if es else "Changes:")
        L += ["- " + x for x in pl["lines"]]
    if pl["rules"]:
        L.append("Reglas fijas de Mark (a menos que diga otra cosa):" if es else "Mark's standing rules (unless you say otherwise):")
        L += ["- " + x for x in pl["rules"]]
    if pl["declined"] or pl["failed"] or pl["unknown"]:
        L.append("No se puede en este borrador:" if es else "Not done in this draft:")
    for x, why in pl["failed"]:
        L.append("- " + ("No se pudo aplicar: " if es else "Couldn't apply: ") + x + " (" + why + ")")
    for d in pl["declined"]:
        L.append("- " + f'"{d}" ' + (CHIEF[1] if es else CHIEF[0]))
    for u in pl["unknown"]:
        if es:
            L.append("- " + "No entendí: " + f'"{u}"' + " - dígalo de otra forma o con el nombre del objeto.")
        else:
            from . import render_edit_plain as P
            L.append("- " + f'"{u}": ' + P.cant_do_reply(pl.get("scene_type") or ""))
    warns = [str(w) for w in pl["warnings"] if "nothing matched" not in str(w)][:5]
    if pl["notes"] or warns:
        L.append("Notas:" if es else "Notes:")
    for n in pl["notes"]:
        L.append("- " + n)
    for wv in warns:
        L.append("- " + wv)
    L.append('- ' + ("El borrador anterior se queda en la Galería; puede volver a él cuando quiera. El final lo aprueba una persona."
             if es else "The earlier draft stays in the Gallery - you can go back to it any time. A person approves the final."))
    return "\n".join(L)


def llm_ops(provider: str = "grok"):
    """Grok fallback for one clause the parser can't read: asks for service edit ops as JSON (validated by the service)."""
    from . import ai_assistant as ai
    if not ai.provider_key(provider):
        return None

    def run(clause: str, ctx: Ctx) -> list:
        items = [{"index": it["index"], "id": it["id"], "name": ctx.label(it), "x": it.get("x_ft"), "y": it.get("y_ft")} for it in ctx.items][:150]
        fields = {k: (f.get("choices") or f.get("kind")) for k, f in ctx.fields.items() if k != "items"}
        prompt = ("You edit a 3D render scene. Return ONLY JSON {\"ops\": [...]} using these ops: " + json.dumps(ctx.man.get("ops") or {}) +
                  "\nScene type: " + ctx.scene_type + "\nScene fields: " + json.dumps(fields, default=str)[:6000] +
                  "\nItems: " + json.dumps(items)[:8000] +
                  "\nIf the request needs a new 3D model or a different shape, return {\"ops\": []}.\nRequest: " + clause)
        cfg = ai.PROVIDERS[provider]
        r = ai._http_post(cfg["url"], {"Authorization": f"Bearer {ai.provider_key(provider)}"},
                          {"model": ai.provider_model(provider), "temperature": 0, "messages": [{"role": "user", "content": prompt}]})
        text = r["choices"][0]["message"]["content"] or ""
        mt = re.search(r"\{.*\}", text, re.S)
        got = json.loads(mt.group(0)).get("ops") if mt else None
        return [o for o in (got or []) if isinstance(o, dict) and o.get("op") in (ctx.man.get("ops") or {})][:12]
    return run
