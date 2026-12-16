"""v8.43.0 Photo mode: options, upload + edit-by-typing + label + full resolution + save-to-photos, structure retry, no network."""
from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from backend.api.main import app
from backend.services import photo_mode as svc


def _png(w=640, h=360, color=(200, 180, 160)):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "PNG")
    return buf.getvalue()


@pytest.fixture()
def client(seeded, monkeypatch):
    monkeypatch.setenv("RUNPOD_API_KEY", "test-key-not-real")
    calls = {"n": 0, "sizes": {}}

    def fake_call(method, path, payload=None):
        calls["n"] += 1
        size = (payload or {}).get("input", {}).get("size", "1280*720")
        w, h = map(int, size.split("*"))
        url = f"https://image.runpod.ai/fake/{calls['n']}.jpg"
        calls["sizes"][url] = (w, h)
        return {"id": f"sync-{calls['n']}", "status": "COMPLETED", "delayTime": 10, "executionTime": 1000,
                "output": {"result": url, "cost": 0.02}}

    monkeypatch.setattr(svc, "_call", fake_call)
    monkeypatch.setattr(svc, "_download", lambda url: _png(*calls["sizes"].get(url, (1280, 720)), color=(195, 175, 155)))
    monkeypatch.setattr(svc, "structure_score", lambda a, b: 0.9)
    return TestClient(app), calls


def _job(c):
    return c.get("/v1/jobs").json()[0]["id"]


def test_options_and_health(client):
    c, _ = client
    o = c.get("/v1/photo-mode/options").json()
    assert o["configured"] is True and o["model"] == "Qwen-Image-Edit-2511" and o["license"] == "Apache-2.0"
    assert o["price_per_image_usd"] == 0.02
    assert {m["key"] for m in o["modes"]} == {"stage", "remodel", "exterior"}
    assert o["draft_long_side"] == 1280 and o["full_long_side"] == 2048
    h = c.get("/health").json()
<<<<<<< HEAD
    assert h["status"] == "ok" and h["version"].startswith("8.59")
=======
    assert h["status"] == "ok" and h["version"].startswith("8.58")
>>>>>>> d768656 (v8.58.0: photo mode health test accepts version 8.58)


def test_start_revise_label_save_full(client):
    c, calls = client
    jid = _job(c)
    r = c.post("/v1/photo-mode/edits", data={"job_id": str(jid), "mode": "stage", "instructions": "gray sofa, oak table",
               "colors": json.dumps([{"area": "Sofa / upholstery", "name": "Charcoal", "hex": "#3D3F41"}]), "label": "1", "seed": "7"},
               files={"photo": ("r.png", _png(1600, 900), "image/png")})
    assert r.status_code == 201, r.text
    e = r.json()
    assert e["status"] == "succeeded" and (e["width"], e["height"]) == (1280, 720)
    assert e["cost_usd"] == 0.02 and e["label"] is True and e["structure_ok"] is True
    assert c.get(f"/v1/photo-mode/edits/{e['id']}/image?before=1").status_code == 200
    plain = c.get(f"/v1/photo-mode/edits/{e['id']}/image?label=0").content
    labeled = c.get(f"/v1/photo-mode/edits/{e['id']}/image?label=1").content
    assert plain != labeled
    r2 = c.post(f"/v1/photo-mode/edits/{e['id']}/revise", json={"changes": "make the sofa navy"})
    assert r2.status_code == 201 and r2.json()["parent_id"] == e["id"] and r2.json()["status"] == "succeeded"
    assert c.patch(f"/v1/photo-mode/edits/{e['id']}", json={"label": False}).json()["label"] is False
    s = c.post(f"/v1/photo-mode/edits/{e['id']}/save")
    assert s.status_code == 201 and s.json()["photo"]["id"]
    f = c.post(f"/v1/photo-mode/edits/{e['id']}/full")
    assert f.status_code == 201, f.text
    assert f.json()["stage"] == "full" and (f.json()["width"], f.json()["height"]) == (1600, 900)
    assert f.json()["full_method"] in ("upscale", "lanczos") and f.json()["cost_usd"] == 0.0 and f.json()["status"] == "succeeded"
    lst = c.get(f"/v1/photo-mode/edits?job_id={jid}").json()
    assert len(lst["edits"]) == 3 and lst["pending"] == 0
    assert c.delete(f"/v1/photo-mode/edits/{r2.json()['id']}").status_code == 200
    assert len(c.get(f"/v1/photo-mode/edits?job_id={jid}").json()["edits"]) == 2


def test_structure_retry_keeps_best(client, monkeypatch):
    c, _ = client
    scores = iter([0.3, 0.4, 0.8])
    monkeypatch.setattr(svc, "structure_score", lambda a, b: next(scores, 0.8))
    r = c.post("/v1/photo-mode/edits", data={"job_id": str(_job(c)), "mode": "stage", "instructions": "sofa", "label": "0"},
               files={"photo": ("r.png", _png(800, 600), "image/png")})
    e = r.json()
    assert e["status"] == "succeeded" and e["attempts"] == 3 and e["structure_score"] == 0.8
    assert e["cost_usd"] == pytest.approx(0.06)


def test_rejects_bad_photo_and_mode(client):
    c, _ = client
    jid = _job(c)
    assert c.post("/v1/photo-mode/edits", data={"job_id": str(jid), "mode": "stage"},
                  files={"photo": ("x.bin", b"not-a-picture", "application/octet-stream")}).status_code == 422
    assert c.post("/v1/photo-mode/edits", data={"job_id": str(jid), "mode": "fly"},
                  files={"photo": ("r.png", _png(), "image/png")}).status_code == 422


def test_no_key_is_503(seeded, monkeypatch):
    monkeypatch.delenv("RUNPOD_API_KEY", raising=False)
    c = TestClient(app)
    assert c.get("/v1/photo-mode/options").json()["configured"] is False
    r = c.post("/v1/photo-mode/edits", data={"job_id": str(_job(c)), "mode": "stage"}, files={"photo": ("r.png", _png(), "image/png")})
    assert r.status_code == 503


def test_prompt_short_and_commercial_license():
    p = svc.build_prompt("stage", "gray sofa", [{"area": "Sofa / upholstery", "name": "Charcoal", "hex": "#3D3F41"}])
    assert "Virtually stage this empty room" in p and "charcoal" in p and "Keep the walls" in p and len(p) < 400
    assert "ceiling" not in p                              # naming things not in the photo made the model zoom out
    p2 = svc.build_prompt("stage", "gray sofa", [], room="living room", keep="radiator, fireplace")
    assert "empty living room" in p2 and "the radiator, the fireplace" in p2
    r = svc.build_prompt("stage", "", [], revision="make the sofa navy.")
    assert r.startswith("Make the sofa navy") and "exactly the same" in r
    lic = (Path(__file__).resolve().parent.parent / "docs" / "MODEL_SOURCES.md").read_text()
    assert "Apache" in lic and "Qwen-Image-Edit-2511" in lic and "FLUX.1-dev" in lic
    assert svc.MODEL_LICENSE == "Apache-2.0"


def test_target_size_and_frontend_wired():
    assert svc.target_size(1920, 1080) == (1280, 720)
    assert svc.target_size(1024, 770) == (1280, 960)
    assert svc.target_size(3000, 4000) == (960, 1280)
    assert max(svc.target_size(3000, 2000, 1536)) == 1536
    root = Path(__file__).resolve().parent.parent / "frontend"
    assert '<script src="/photo_mode.js"></script>' in (root / "index.html").read_text()
    js = (root / "photo_mode.js").read_text()
    assert "Photo mode" in js and "/v1/photo-mode/edits" in js


def test_testers_may_use_photo_mode_only_their_own():
    from backend.api.main import TESTER_ALLOWED
    assert TESTER_ALLOWED.match("/v1/photo-mode/edits") and TESTER_ALLOWED.match("/v1/photo-mode/edits/3/image")
    assert not TESTER_ALLOWED.match("/v1/jobs")

    class Tp:
        role, company_id, user_id, kind = "tester", 1, 99, "user"

    class Cp:
        role, company_id, user_id, kind = "owner", 1, 1, "user"
    from sqlalchemy import select
    from backend import photo_models as pm
    q_t = str(svc._scope(select(pm.PhotoEdit), Tp()).compile(compile_kwargs={"literal_binds": True}))
    q_c = str(svc._scope(select(pm.PhotoEdit), Cp()).compile(compile_kwargs={"literal_binds": True}))
    assert "created_by_user_id = 99" in q_t
    assert "created_by_role != 'tester'" in q_c


def test_round2_prompts_and_checks():
    from backend.services import photo_quality as pq
    p = svc.build_prompt("stage", "gray sofa", [], room="bedroom", keep="radiator")
    assert "bed with a headboard" in p and "without covering or removing the radiator" in p
    e = svc.build_prompt("exterior", "sage siding, fresh mulch beds", [{"area": "Siding / body", "name": "Sage green", "hex": "#9CAF88"}])
    assert "no round trimmed boxwood balls, no fence, no string lights" in e and "dark textured bark" in e
    assert "clearly visible" in e
    # openings: a window that became a door, and a lost door
    before = [{"type": "window", "box": [0.1, 0.1, 0.3, 0.5]}, {"type": "door", "box": [0.6, 0.3, 0.75, 0.9]}]
    after = [{"type": "door", "box": [0.1, 0.1, 0.3, 0.5]}, {"type": "door", "box": [0.6, 0.3, 0.75, 0.9]}]
    oc = pq.openings_check(_png(), _png(), before, after)
    assert oc["changed"] and oc["changed"][0]["from"] == "window" and not oc["ok"]
    same = pq.openings_check(_png(), _png(), before, before)
    assert same["ok"]
    r = pq.clean_reading({"scene": "interior", "room": "Living Room", "fixed_features": ["Radiator", "walls", "Fireplace"],
                          "openings": [{"type": "window", "box": [0.1, 0.1, 0.3, 0.4]}, {"type": "door", "box": [0.5, 0.5, 0.5, 0.9]}]})
    assert r["fixed_features"] == ["radiator", "fireplace"] and len(r["openings"]) == 1 and r["room"] == "living room"


def test_round2_color_check_and_analyze(client):
    from backend.services import photo_quality as pq
    c, _ = client
    green = _png(400, 300, (150, 170, 130))
    yellow = _png(400, 300, (215, 190, 110))
    assert pq.color_distance(green, "siding / body", "#9CAF88") < pq.color_distance(yellow, "siding / body", "#9CAF88")
    a = c.post("/v1/photo-mode/analyze", files={"photo": ("r.png", _png(), "image/png")})
    assert a.status_code == 200 and a.json()["available"] is False      # no Grok key in tests


def test_round3_compare_regions_neutral_and_beds(monkeypatch):
    from backend.services import photo_quality as pq
    monkeypatch.setattr(pq, "grok_available", lambda: True)
    monkeypatch.setattr(pq, "_grok", lambda prompt, images: {"missing": [], "changed": [
        {"where": "center porch", "from": "large multi-pane window", "to": "blue door with sidelights"}], "added": []})
    oc = pq.compare_openings(_png(), _png())
    assert not oc["ok"] and oc["changed"][0]["from"] == "window" and oc["changed"][0]["to"] == "door"
    monkeypatch.setattr(pq, "_grok", lambda prompt, images: {"missing": [], "changed": [], "added": []})
    assert pq.compare_openings(_png(), _png())["ok"]
    reg = pq.clean_regions({"siding": [[[0, 0.3], [1, 0.3], [1, 0.7], [0, 0.7]], [[0, 0]]], "beds": [[[0, 0.7], [1, 0.7], [1, 0.9], [0, 0.9]]]})
    assert len(reg["siding"]) == 1 and len(reg["beds"]) == 1 and reg["roof"] == []
    # near-neutral paint: gray siding moved onto the greige swatch, measured in Lab
    im = Image.new("RGB", (400, 300), (150, 150, 150))
    buf = io.BytesIO(); im.save(buf, "JPEG", quality=95)
    new, info = pq.neutral_paint_pass(buf.getvalue(), [{"area": "Siding / body", "name": "greige", "hex": "#BDB5A8"}], reg)
    assert info["applied"] and info["de_after"] < 2 < info["de_before"]
    assert pq.is_neutral("#BDB5A8") and pq.is_neutral("#D3D3D0") and not pq.is_neutral("#1F2F4F")
    m = pq.beds_mask((400, 300), reg)
    assert m is not None and m.getpixel((200, 250)) > 200
    red = io.BytesIO(); Image.new("RGB", (400, 300), (200, 30, 30)).save(red, "JPEG")
    out = Image.open(io.BytesIO(pq.composite_beds(buf.getvalue(), red.getvalue(), m)))
    assert out.getpixel((200, 250))[0] > 150 and out.getpixel((200, 20))[0] < 170   # beds from the 2nd pass, top unchanged


def test_round4_zoom_confirm_missing(monkeypatch):
    from backend.services import photo_quality as pq
    monkeypatch.setattr(pq, "grok_available", lambda: True)
    lost = [{"type": "door", "where": "left side"}]

    def fake(still):
        def g(prompt, images):
            if "box" in prompt:
                return {"results": [{"where": "left side", "box": [0.05, 0.4, 0.2, 0.65]}]}
            assert len(images) == 2
            return {"still_there": still, "what": "x"}
        return g
    monkeypatch.setattr(pq, "_grok", fake(True))
    assert pq.zoom_confirm_missing(_png(), _png(), lost) == []          # close-up says still there -> false alarm dropped
    monkeypatch.setattr(pq, "_grok", fake(False))
    assert pq.zoom_confirm_missing(_png(), _png(), lost) == lost        # both checks agree -> warn
    monkeypatch.setattr(pq, "_grok", lambda prompt, images: {"results": []})
    assert pq.zoom_confirm_missing(_png(), _png(), lost) is None        # can't re-check -> fall back


def test_round5_door_keeps_windows_and_light_cap():
    from backend.services import photo_mode as pm, photo_quality as pq
    cols = [{"area": "Siding / body", "name": "greige", "hex": "#BDB5A8"}, {"area": "Front door", "name": "navy", "hex": "#1F2F4F"}]
    p = pm.build_prompt("exterior", "Repaint the siding", cols)
    assert "do not turn any window into a door" in p and "last try replaced" not in p
    assert "last try replaced a window with a door" in pm.build_prompt("exterior", "Repaint the siding", cols, door_retry=True)
    assert "do not turn any window into a door" not in pm.build_prompt(
        "exterior", "Repaint the siding", [{"area": "Siding / body", "name": "off-white", "hex": "#EDEAE0"}])
    reg = pq.clean_regions({"siding": [[[0, 0.3], [1, 0.3], [1, 0.7], [0, 0.7]]]})
    buf = io.BytesIO(); Image.new("RGB", (400, 300), (95, 100, 92)).save(buf, "JPEG", quality=95)
    new, info = pq.neutral_paint_pass(buf.getvalue(), [{"area": "Siding / body", "name": "off-white", "hex": "#EDEAE0"}], reg)
    assert info["applied"] and info["shift"][0] > 30 and info["de_after"] < 8


def test_round6_restore_openings_and_shrub_mask():
    from backend.services import photo_quality as pq
    a = io.BytesIO(); Image.new("RGB", (400, 300), (200, 180, 120)).save(a, "JPEG", quality=95)
    b = io.BytesIO(); Image.new("RGB", (400, 300), (40, 60, 120)).save(b, "JPEG", quality=95)
    out = Image.open(io.BytesIO(pq.restore_openings(a.getvalue(), b.getvalue(), [[0.4, 0.4, 0.6, 0.7]]))).convert("RGB")
    assert out.getpixel((200, 165))[2] > 90 and out.getpixel((200, 165))[0] < 100   # round 7: pasted back, then its old yellow wall moved to the new paint around it
    assert out.getpixel((20, 20))[2] > 90 and out.getpixel((20, 20))[0] < 80   # outside unchanged
    m = pq.shrub_mask((400, 300), [[0.1, 0.7, 0.2, 0.8]])
    assert m.getpixel((60, 225)) > 200 and m.getpixel((350, 30)) == 0


def test_round7_recolor_restored_patch_keeps_glass():
    from PIL import ImageDraw
    from backend.services import photo_quality as pq
    A = Image.new("RGB", (400, 300), (205, 180, 110))      # old yellow wall
    ImageDraw.Draw(A).rectangle((170, 130, 230, 200), fill=(40, 60, 90))   # bluish glass
    B = Image.new("RGB", (400, 300), (150, 148, 138))      # new greige
    ImageDraw.Draw(B).rectangle((156, 116, 244, 214), fill=(205, 180, 110))
    ab, bb = io.BytesIO(), io.BytesIO()
    A.save(ab, "JPEG", quality=95); B.save(bb, "JPEG", quality=95)
    out = Image.open(io.BytesIO(pq.restore_openings(ab.getvalue(), bb.getvalue(), [[0.4, 0.4, 0.6, 0.7]]))).convert("RGB")
    wall = out.getpixel((160, 165))
    assert abs(wall[0] - wall[2]) < 40 and wall[2] > 118        # old yellow wall in the patch moved toward greige (round 8 seam blend re-warms the edge a little)
    glass = out.getpixel((200, 165))
    assert glass[2] > glass[0] + 20 and glass[2] < 130     # glass kept from the source


def test_round7_pipeline_status():
    from backend.services import photo_mode as pmod
    class R:
        checks = {"landscape_pass": "done", "shrub_pass": "done", "shrub_pass_2": "none found",
                  "neutral_paint": {"applied": True, "name": "greige", "de_before": 12.0, "de_after": 3.0},
                  "openings_restored": "restored 1 opening", "openings": {"ok": True}}
        attempts, stage, cost_usd, full_method = 2, "draft", 0.08, None
    ps = pmod.pipeline_status(R())
    names = [x["step"] for x in ps["steps"]]
    assert "landscaping pass" in names and "opening restore" in names and "paint pass" in names
    assert ps["note"].startswith("What we fixed automatically") and "put back a window" in ps["note"]


def test_round8_start_is_idempotent(client):
    c, calls = client
    jid = _job(c)
    data = {"job_id": str(jid), "mode": "stage", "instructions": "gray sofa", "seed": "7", "request_id": "abc-123"}
    r1 = c.post("/v1/photo-mode/edits", data=data, files={"photo": ("r.png", _png(800, 600), "image/png")})
    assert r1.status_code == 201, r1.text
    n1 = calls["n"]
    # the reply to the first start was lost and the client sent it again with the same request id
    r2 = c.post("/v1/photo-mode/edits", data=data, files={"photo": ("r.png", _png(800, 600), "image/png")})
    assert r2.status_code == 201 and r2.json()["id"] == r1.json()["id"] and r2.json()["duplicate_of"] == r1.json()["id"]
    # same photo and settings again without a request id (double click) -> same edit too
    r3 = c.post("/v1/photo-mode/edits", data={k: v for k, v in data.items() if k != "request_id"},
                files={"photo": ("r.png", _png(800, 600), "image/png")})
    assert r3.json()["id"] == r1.json()["id"]
    assert calls["n"] == n1                                   # no second paid model call
    # a different request is a new edit
    r4 = c.post("/v1/photo-mode/edits", data=dict(data, instructions="blue sofa", request_id="zzz-9"),
                files={"photo": ("r.png", _png(800, 600), "image/png")})
    assert r4.json()["id"] != r1.json()["id"]


def test_round8_second_shrub_pass_off_by_default(monkeypatch):
    from backend.services import photo_mode as pmod
    monkeypatch.delenv("PHOTO_SHRUB_PASS_2", raising=False)
    assert pmod.shrub_pass_2_enabled() is False
    monkeypatch.setenv("PHOTO_SHRUB_PASS_2", "1")
    assert pmod.shrub_pass_2_enabled() is True


def test_round8_blend_restored_seam_keeps_glass():
    from PIL import ImageDraw
    from backend.services import photo_quality as pq
    A = Image.new("RGB", (400, 300), (205, 180, 110))
    ImageDraw.Draw(A).rectangle((170, 130, 230, 200), fill=(40, 60, 90))
    B = Image.new("RGB", (400, 300), (150, 148, 138))
    ImageDraw.Draw(B).rectangle((156, 116, 244, 214), fill=(205, 180, 110))
    ab, bb = io.BytesIO(), io.BytesIO()
    A.save(ab, "JPEG", quality=95); B.save(bb, "JPEG", quality=95)
    out = Image.open(io.BytesIO(pq.restore_openings(ab.getvalue(), bb.getvalue(), [[0.4, 0.4, 0.6, 0.7]]))).convert("RGB")
    glass = out.getpixel((200, 165))
    assert glass[2] > glass[0] + 20 and glass[2] < 130
    assert out.getpixel((20, 20))[2] > 110                     # outside the patch unchanged


def test_round9_edit29_restore_check_uses_pixels():
    """Edit 29: the porch window became double doors, yet the Grok re-check said passed. The pixel check must tell them apart."""
    from pathlib import Path
    from backend.services import photo_quality as pq
    fx = Path(__file__).parent / "fixtures" / "photo_mode"
    before = (fx / "edit29-before.jpg").read_bytes()
    doors = (fx / "edit29-after-doors.jpg").read_bytes()
    restored = (fx / "edit29-restored.jpg").read_bytes()
    box = [0.415, 0.465, 0.585, 0.685]
    m_doors = pq.opening_match(before, doors, box)
    m_fixed = pq.opening_match(before, restored, box)
    assert m_doors is not None and m_doors < pq.OPENING_MATCH_MIN          # doors: does not match the photo
    assert m_fixed is not None and m_fixed >= pq.OPENING_MATCH_MIN         # restored window: matches
    assert m_fixed > m_doors + 0.3


def test_round10_retry_uses_opening_located_in_photo_and_finds_new_openings():
    from backend.services import photo_quality as pq
    fx = Path(__file__).parent / "fixtures" / "photo_mode"
    before = (fx / "edit29-before.jpg").read_bytes()
    doors = (fx / "edit29-after-doors.jpg").read_bytes()
    # the opening located in the original photo, starting from Grok boxes shifted up, down or sideways
    for g in ([0.43, 0.36, 0.57, 0.52], [0.42, 0.50, 0.58, 0.80], [0.30, 0.46, 0.50, 0.69], [0.50, 0.46, 0.70, 0.69]):
        cands = pq.candidate_boxes(g, before)
        assert cands and all("Grok box" != name for name, _ in cands)
        loc = cands[0][1]
        assert 0.33 < loc[0] < 0.43 and 0.55 < loc[2] < 0.63 and 0.39 < loc[1] < 0.45, (g, loc)
        fixed = pq.restore_openings(before, doors, [loc])
        assert pq.opening_match(before, fixed, loc) >= pq.OPENING_MATCH_MIN
    assert pq.find_new_openings(before, before) == []
    new = pq.find_new_openings(before, doors)
    assert any(b[0] > 0.6 and b[2] < 0.8 for b in new), new


def test_round11_edit31_sidelight_not_a_new_opening():
    from types import SimpleNamespace
    from backend.services import photo_mode as pm
    from backend.services import photo_quality as pq
    fx = Path(__file__).parent / "fixtures" / "photo_mode"
    before = (fx / "edit29-before.jpg").read_bytes()
    # the sidelight beside the new porch door overlaps the porch opening located in the photo
    loc = pq.locate_original_opening(before, [0.415, 0.465, 0.585, 0.685])
    side = [0.5281, 0.4575, 0.6, 0.5519]
    assert pq._overlap(side, loc) > 0.3
    right = [0.6219, 0.467, 0.7781, 0.5472]
    assert pq._overlap(right, loc) <= 0.3


def test_round13_final_check_windows_pass_doors_fail_on_both_boxes():
    from backend.services import photo_quality as pq
    fx = Path(__file__).parent / "fixtures" / "photo_mode"
    before = (fx / "edit29-before.jpg").read_bytes()
    grok = {"32": [0.375, 0.455, 0.575, 0.665], "33": [0.415, 0.465, 0.585, 0.655], "34": [0.385, 0.415, 0.615, 0.655],
            "35": [0.375, 0.435, 0.625, 0.665], "36": [0.395, 0.455, 0.605, 0.665]}
    default = [0.395, 0.455, 0.605, 0.665]
    loc = pq.locate_original_opening(before, default)
    cases = [("edit29-after-doors.jpg", "29", False), ("edit29-restored.jpg", "29", True), ("edit30-after.jpg", "30", True),
             ("edit31-after.jpg", "31", False), ("edit32-after.jpg", "32", True), ("edit33-after.jpg", "33", True),
             ("edit34-after.jpg", "34", True), ("edit35-after.jpg", "35", True), ("edit36-after.jpg", "36", True)]
    for name, n, want in cases:
        a = (fx / name).read_bytes()
        assert pq.opening_ok_final(before, a, grok.get(n, default))[0] is want, (name, "grok box")
        assert pq.opening_ok_final(before, a, loc)[0] is want, (name, "located opening")


def test_round13_new_opening_needs_framed_pane_that_was_not_in_photo():
    from backend.services import photo_quality as pq
    fx = Path(__file__).parent / "fixtures" / "photo_mode"
    before = (fx / "edit29-before.jpg").read_bytes()
    loc = pq.locate_original_opening(before, [0.395, 0.455, 0.605, 0.665])
    right = lambda boxes: [b for b in boxes if b[0] > 0.6]
    # real new windows/doors on the right porch stay flagged
    assert right(pq.find_new_openings(before, (fx / "edit29-after-doors.jpg").read_bytes(), [loc]))
    assert right(pq.find_new_openings(before, (fx / "edit33-after.jpg").read_bytes(), [loc]))
    # open right porch / sidelight false alarms are cleared
    for name in ("edit31-after.jpg", "edit36-after.jpg", "edit32-after.jpg", "edit34-after.jpg", "edit35-after.jpg"):
        assert pq.find_new_openings(before, (fx / name).read_bytes(), [loc]) == [], name



def test_round14_new_opening_check_is_warn_only_and_never_changes_picture():
    from types import SimpleNamespace
    from backend.services import photo_mode as pmod
    from backend.services import photo_quality as pq
    fx = Path(__file__).parent / "fixtures" / "photo_mode"
    before = (fx / "edit29-before.jpg").read_bytes()
    # edit 33 has real new doors on the right porch; edit 36 is the open-porch false alarm
    for name in ("edit33-after.jpg", "edit36-after.jpg", "edit29-after-doors.jpg"):
        after = (fx / name).read_bytes()
        row = SimpleNamespace(id=999, stage="draft", parent_id=None, input_bytes=before, image_bytes=after)
        checks = {"restore_boxes": [[0.395, 0.455, 0.605, 0.665]]}
        pmod._remove_new_openings(row, checks)
        assert row.image_bytes == after, name
        if isinstance(checks.get("new_openings"), dict):
            assert checks["new_openings"]["restored"] == [], name
            assert checks["new_openings"].get("mode") == "warn only", name
            assert any("may have appeared" in i for i in checks.get("issues") or []), name
    # at least one saved edit is flagged, so the warn path really ran
    assert pq.find_new_openings(before, (fx / "edit33-after.jpg").read_bytes(),
                                pq.locate_original_opening(before, [0.395, 0.455, 0.605, 0.665]) and
                                [[0.395, 0.455, 0.605, 0.665], pq.locate_original_opening(before, [0.395, 0.455, 0.605, 0.665])])
