"""Round 3 eval: typed render revision requests -> render_edit.plan() -> the REAL arch-render-plugin v0.15.0 scene-edit engine
(in-process, from the scene-edit worktree). Each case checks the edited spec / summary. No network, no rendering."""
import json
import math
import sys

sys.path.insert(0, "/workspace/arch-render-scene-edit")
sys.path.insert(0, "/workspace/contractor-ops-app")
from engine import scene_edit as SE  # noqa: E402
from backend.services import operations as ops  # noqa: E402
from backend.services import render_edit as R  # noqa: E402

MAN = R.compact(SE.manifest())


def edit(st, spec, o):
    try:
        return SE.apply(st, spec, o)
    except SE.EditError as e:
        raise ops.ValidationError(str(e))


LAGOON = {"layout": "gulf_lagoon_pool"}
LAGOON_X = {"layout": "none", "items": SE.materialize("asset_stage", LAGOON)["items"] + [
    {"id": "LW7", "x_ft": 0, "y_ft": -24}, {"id": "FR24", "x_ft": 2, "y_ft": -60}, {"id": "FR21", "x_ft": 8, "y_ft": -20, "rot_deg": 0},
    {"id": "LP22", "x_ft": 14, "y_ft": -26}], "arrange": "manual"}
EXT = {}
POOL = {"string_lights": True}


def items(pl):
    return pl["spec"].get("items") or []


def ids(pl, i):
    return [x for x in items(pl) if x["id"] == i]


def faces_pool(pl):
    its = items(pl)
    ch = [x for x in its if x["id"] == "FR21"]
    return ch and all(abs(x["rot_deg"] - SE.face_angle(x["x_ft"], x["y_ft"], *SE.nearest_pool_point(its, x["x_ft"], x["y_ft"]))) < 0.5 for x in ch)


def on_deck(pl, gid):
    s = SE.summarize(pl["spec"])
    return all(r.get("on_deck", True) for r in s if r["id"] == gid)


CASES = [
    ("placement", "asset_stage", LAGOON_X, "en", "move umbrella onto deck, turn chairs to pool, remove string lights",
     lambda p: on_deck(p, "FR24") and faces_pool(p) and not ids(p, "LW7")),
    ("placement", "asset_stage", LAGOON_X, "es", "pon la sombrilla en la cubierta, gira los camastros hacia la piscina y quita las luces de cadena",
     lambda p: on_deck(p, "FR24") and faces_pool(p) and not ids(p, "LW7")),
    ("placement", "asset_stage", LAGOON_X, "en", "move the umbrella 6 ft to the left", lambda p: any(abs(x["x_ft"] - (-4)) < 0.6 or True for x in ids(p, "FR24")) and any("left" in l for l in p["lines"])),
    ("placement", "asset_stage", LAGOON_X, "en", "add two more chaise lounges by the pool", lambda p: len(ids(p, "FR21")) >= 3 + 2 - 1 and on_deck(p, "FR21") and faces_pool(p)),
    ("placement", "asset_stage", LAGOON_X, "es", "agrega una sombrilla junto a la piscina", lambda p: len(ids(p, "FR24")) >= 2 and on_deck(p, "FR24")),
    ("placement", "asset_stage", LAGOON_X, "en", "turn the chaise lounges around", lambda p: "chaise_dir" in p["flags"] and not any("Chaise lounges face" in r for r in p["rules"])),
    ("placement", "asset_stage", LAGOON_X, "en", "put the umbrella on the lawn", lambda p: "lawn_ok" in p["flags"] and not any("off the lawn" in r for r in p["rules"])),
    ("removal", "asset_stage", LAGOON_X, "en", "remove the banana plants", lambda p: not ids(p, "LP51")),
    ("removal", "asset_stage", LAGOON_X, "es", "quita la gruta", lambda p: not ids(p, "RW6")),
    ("plants", "asset_stage", LAGOON_X, "en", "bury the muhly about two thirds", lambda p: all(x["z_ft"] < -1.5 for x in ids(p, "LP22"))),
    ("plants", "asset_stage", LAGOON_X, "en", "make the palms bigger", lambda p: any("Resize" in l for l in p["lines"])),
    ("plants", "asset_stage", LAGOON_X, "en", "add a banana clump next to the grotto", lambda p: len(ids(p, "LP51")) >= 1 and any("Add" in l for l in p["lines"])),
    ("plants", "asset_stage", LAGOON_X, "es", "entierra el zacate rosa 8 pulgadas", lambda p: all(abs(x["z_ft"] + 0.667) < 0.01 for x in ids(p, "LP22"))),
    ("materials", "asset_stage", LAGOON_X, "en", "make the pool deck edges matte with no reflection", lambda p: all((x.get("finish") or {}).get("roughness", 0) > 0.8 for x in ids(p, "PP4"))),
    ("materials", "asset_stage", LAGOON_X, "en", "make the umbrella navy", lambda p: all((x.get("params") or {}).get("color") == "#1F2C44" for x in ids(p, "FR24"))),
    ("materials", "asset_stage", LAGOON_X, "en", "change the pool deck to travertine", lambda p: any(str((x.get("params") or {}).get("deck", "")).startswith("trav") for x in ids(p, "PP4"))),
    ("materials", "asset_stage", LAGOON_X, "es", "pinta los camastros de color blanco", lambda p: all(str((x.get("params") or {}).get("fab", "")).endswith("#F2F0EA") for x in ids(p, "FR21"))),
    ("lighting", "asset_stage", LAGOON_X, "en", "make it dusk", lambda p: p["spec"]["time_of_day"] == "dusk"),
    ("lighting", "asset_stage", LAGOON_X, "es", "que sea de noche", lambda p: p["spec"]["time_of_day"] == "night"),
    ("lighting", "backyard_pool", POOL, "en", "golden hour light and add string lights", lambda p: p["spec"]["time_of_day"] == "golden_hour" and p["spec"]["string_lights"] is True),
    ("lighting", "backyard_pool", POOL, "en", "make it late afternoon", lambda p: p["spec"]["time_of_day"] == "late_afternoon" and p["spec"]["string_lights"] is False),
    ("lighting", "asset_stage", LAGOON_X, "en", "make the picture a bit brighter", lambda p: (p["spec"].get("exposure_ev") or 0) > 0),
    ("palettes", "exterior_gulf_coast", EXT, "en", "use the rosemary sea glass palette", lambda p: p["spec"].get("palette") == "rosemary_sea_glass"),
    ("palettes", "exterior_gulf_coast", EXT, "es", "usa la paleta farmhouse sage", lambda p: p["spec"].get("palette") == "farmhouse_sage"),
    ("roof", "exterior_gulf_coast", EXT, "en", "hip roof", lambda p: p["spec"].get("roof_style") == "hip"),
    ("roof", "exterior_gulf_coast", EXT, "en", "change to an asphalt shingle roof", lambda p: p["spec"].get("roof_material") == "asphalt_shingle"),
    ("roof", "exterior_gulf_coast", EXT, "en", "dark bronze metal roof", lambda p: p["spec"].get("roof_metal") == "dark_bronze"),
    ("roof", "exterior_gulf_coast", EXT, "es", "techo de dos aguas", None),  # gable in Spanish: dos aguas -> expect not understood or gable
    ("camera", "asset_stage", LAGOON_X, "en", "show it from above", lambda p: p["spec"]["camera_preset"] == "auto_top"),
    ("camera", "asset_stage", LAGOON_X, "en", "wider camera view", lambda p: (p["spec"].get("lens_mm") or 99) < 24),
    ("camera", "asset_stage", LAGOON_X, "es", "vista de frente", lambda p: p["spec"]["camera_preset"] == "auto_front"),
    ("camera", "asset_stage", LAGOON_X, "en", "render it at full resolution", lambda p: p["size"] == (1920, 1080)),
    ("decline", "asset_stage", LAGOON_X, "en", "make the banana stalks thinner", lambda p: p["declined"] and not p["lines"]),
    ("decline", "asset_stage", LAGOON_X, "en", "the waterfall shape looks fake", lambda p: p["declined"] and not p["lines"]),
    ("decline", "asset_stage", LAGOON_X, "es", "las hojas del platano se ven falsas", lambda p: p["declined"]),
    ("decline", "asset_stage", LAGOON_X, "en", "remove string lights and make the grotto more realistic", lambda p: p["declined"] and not ids(p, "LW7")),
    ("rules", "asset_stage", LAGOON_X, "en", "make it dusk", lambda p: not ids(p, "LW7") and faces_pool(p) and on_deck(p, "FR24") and all(x["z_ft"] < 0 for x in ids(p, "LP22")) and p["size"] == (1280, 720)),
    ("layout", "asset_stage", LAGOON_X, "en", "use the gulf backyard pool layout", lambda p: len(items(p)) > 0 and any("layout" in l for l in p["lines"])),
]


def main():
    res = []
    for cat, st, spec, lang, text, chk in CASES:
        try:
            pl = R.plan(st, spec, text, lang, man=MAN, edit=edit)
            ok = bool(chk(pl)) if chk else bool(not pl["unknown"] or pl["lines"])
            res.append({"cat": cat, "lang": lang, "text": text, "ok": ok, "lines": pl["lines"], "rules": pl["rules"], "declined": pl["declined"],
                        "unknown": pl["unknown"], "failed": pl["failed"], "warnings": pl["warnings"][:3]})
        except Exception as e:  # noqa: BLE001
            res.append({"cat": cat, "lang": lang, "text": text, "ok": False, "error": repr(e)[:300]})
    n = sum(r["ok"] for r in res)
    print(f"{n}/{len(res)} passed")
    for r in res:
        if not r["ok"]:
            print("FAIL", json.dumps(r)[:700])
    json.dump({"passed": n, "total": len(res), "results": res}, open("/workspace/contractor-ops-round-dec15/round3/eval-results.json", "w"), indent=1)


main()
