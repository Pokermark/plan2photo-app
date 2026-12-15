"""Phase 38 (v8.24.0+): Ask AI renders beyond the dropdowns.

Layer 1 - structured, validated fields from the render service's own schema; free-text sizes, pitches and color words; nearest
preset + a list of what was substituted; a plain-language summary on the Confirm card (EN / ES); the service checks the spec
before Confirm. Drafts only - finals stay a person's tap on the Rendering tab.

The render service is MOCKED (rendering._call). Its presets are the real GET /v1/presets answer of the live arch-render-plugin
v0.10.0 service (metal_shop), saved Dec 14, 2026 in tests/fixtures/render_presets_v0_10_0.json."""
import copy
import json
from pathlib import Path

import pytest
from sqlalchemy import select

from backend.services import ai_assistant as ai
from backend.services import operations as ops
from backend.services import render_params as rp
from backend.services import rendering

ROOT = Path(__file__).resolve().parent.parent
PRESETS = json.loads((Path(__file__).parent / "fixtures" / "render_presets_v0_10_0.json").read_text())
SHOP = {"building_type": "metal shop", "width": "40'", "length": 60, "pitch": "6/12", "walls": "sage green", "trim": "dark bronze",
        "time": "noon"}


class FakeService:
    def __init__(self, monkeypatch, validate=True):
        self.calls, self.n, self.validate, self.reject = [], 0, validate, None
        monkeypatch.setattr(rendering, "_call", self)
        rendering.clear_cache()

    def __call__(self, method, path, payload=None, raw=False, timeout=30):
        self.calls.append((method, path, copy.deepcopy(payload)))
        if path == "/v1/presets":
            return copy.deepcopy(PRESETS)
        if path == "/v1/specs/validate":
            if not self.validate:
                raise ops.NotFoundError("Not Found")
            if self.reject:
                raise ops.ValidationError("The render service refused these options: " + self.reject)
            return {"ok": True}
        if method == "POST" and path == "/v1/renders":
            self.n += 1
            return {"job_id": f"svc{self.n}", "status": "queued"}
        return {"job_id": path.split("/")[3], "status": "queued"}

    def posts(self, path="/v1/renders"):
        return [c[2] for c in self.calls if c[0] == "POST" and c[1] == path]


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k in ("XAI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "ARCH_RENDER_URL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("ARCH_RENDER_API_KEY", "test-key")
    rendering.clear_cache()


@pytest.fixture()
def pm_session(seeded):
    from backend import models as m
    from backend.auth import Principal
    from backend.database import SessionLocal
    from backend.services import security
    s = SessionLocal()
    u = s.scalar(select(m.UserAccount).where(m.UserAccount.role == "pm"))
    p = Principal(kind="user", role="pm", company_id=u.company_id, user_id=u.id, display_name=u.display_name,
                  permissions=security.effective_permissions(s, u))
    job = s.scalar(select(m.Job).where(m.Job.company_id == u.company_id))
    yield s, p, job
    s.close()


# ----------------------------------------------------------------------------- normalize (no network)
def test_free_form_shop_maps_onto_exact_service_fields():
    n = rp.normalize(PRESETS, "exterior_commercial", SHOP)
    o = n["options"]
    assert o == {"building_type": "metal_shop", "shop_width_ft": 40.0, "shop_length_ft": 60.0, "roof_pitch": 6.0,
                 "facade_color": "#9AA88E", "trim_color": "dark_bronze", "time_of_day": "midday"}
    assert rendering.clean_options(PRESETS, "exterior_commercial", o) == o          # the service's own schema accepts it
    assert any("noon" in x and "midday" in x for x in n["notes"])                  # the substitution is listed


def test_units_pitches_counts_and_ranges():
    o = rp.normalize(PRESETS, "exterior_commercial", {"building_type": "metal_shop", "eave_height": "16 ft 6 in", "roof_pitch": "4:12",
                                                     "roll_up_doors": "three", "walk_doors": 1.6})
    assert o["options"]["eave_height_ft"] == 16.5 and o["options"]["roof_pitch"] == 4 and o["options"]["roll_up_doors"] == 3
    assert o["options"]["walk_doors"] == 2 and any("rounded" in x for x in o["notes"])
    hi = rp.normalize(PRESETS, "exterior_commercial", {"building_type": "metal_shop", "roof_pitch": "14/12", "shop_length_ft": 400})
    assert hi["options"]["roof_pitch"] == 12 and hi["options"]["shop_length_ft"] == 300
    assert any("above the service's maximum" in x for x in hi["notes"])
    c = rp.normalize(PRESETS, "exterior_commercial", {"building_type": "condo", "floors": 6, "units": 8, "piling height": "12'"})
    assert c["options"] == {"building_type": "condo_multifamily", "floors": 4, "units_per_floor": 8, "piling_height_ft": 12.0}
    assert any("floors" in x and "4" in x for x in c["notes"])


def test_colors_words_hex_named_and_unknown():
    named = PRESETS["named_colors"]
    assert rp.resolve_color("sage green", named)[0] == "#9AA88E"
    assert rp.resolve_color("Navy", named)[0] == "navy"                      # the service's own named color
    assert rp.resolve_color("#2f4a3a", named)[0] == "#2F4A3A"
    assert rp.resolve_color("hunter green", named)[0] == "hunter_green"
    v, note, _ = rp.resolve_color("charcol", named)
    assert v in ("charcoal", "#3A3D40") and "read as" in note
    v, note, _ = rp.resolve_color("light navy", named)
    assert v.startswith("#") and "shade" in note
    with pytest.raises(ops.ValidationError, match="hex"):
        rp.resolve_color("unicorn sparkle", named)


def test_preset_only_fields_get_the_nearest_choice_and_say_so():
    n = rp.normalize(PRESETS, "exterior_gulf_coast", {"roof": "dark bronze", "camera": "drone", "siding": "board & batten",
                                                       "width": 44, "floors": 2})
    o = n["options"]
    assert o["roof_metal"] == "bronze" and o["siding_style"] == "board_and_batten" and o["house_width_ft"] == 44 and o["stories"] == 2
    assert "camera_preset" in o and o["camera_preset"] in PRESETS["scene_types"]["exterior_gulf_coast"]["options"]["camera_preset"]
    assert any("roof" in x for x in n["notes"]) and any("camera" in x for x in n["notes"])
    m2 = rp.normalize(PRESETS, "exterior_gulf_coast", {"roof_metal": "matte black"})
    assert m2["options"]["roof_metal"] == "standing_seam_charcoal" and "nearest" in m2["notes"][0]
    with pytest.raises(ops.ValidationError, match="Choices"):
        rp.normalize(PRESETS, "exterior_gulf_coast", {"camera_preset": "zzzz qqqq"})


def test_fields_for_another_building_type_are_dropped_and_listed():
    n = rp.normalize(PRESETS, "exterior_commercial", {"building_type": "strip_mall", "roll_up_doors": 3, "bays": 6, "quality": "final"})
    assert n["options"] == {"building_type": "strip_mall", "bays": 6}
    assert any("roll up doors" in d and "metal shop" in d for d in n["dropped"]) and any("quality" in d for d in n["dropped"])


def test_field_catalog_is_structured():
    cat = rp.field_catalog(PRESETS, "exterior_commercial")
    f = {x["name"]: x for x in cat["fields"]}
    assert cat["type_field"] == "building_type" and "metal_shop" in f["building_type"]["choices"]
    assert f["roof_pitch"]["min"] == 0.5 and f["roof_pitch"]["max"] == 12 and f["roof_pitch"]["units"] == "rise per 12 in of run"
    assert f["shop_width_ft"]["units"] == "feet" and f["shop_width_ft"]["only_for"] == {"building_type": ["metal_shop"]}
    assert f["floors"]["only_for"] == {"building_type": ["condo_multifamily"]} and f["trim_color"]["kind"] == "color"
    assert f["dock_doors"]["kind"] == "integer" and "quality" not in f and "resolution_x" not in f
    for sc in PRESETS["scene_types"]:
        assert rp.field_catalog(PRESETS, sc)["fields"]


# ----------------------------------------------------------------------------- the Ask AI tools
def test_render_options_with_scene_gives_every_field(pm_session, monkeypatch):
    svc = FakeService(monkeypatch)
    s, p, job = pm_session
    out = ai.run_tool(s, p, "grok", "render_options", {"scene_type": "exterior_commercial"})["result"]
    names = {f["name"] for f in out["fields"]["fields"]}
    assert {"shop_width_ft", "roof_pitch", "floors", "units_per_floor", "dock_doors", "piling_height_ft", "facade_color", "trim_color",
            "time_of_day", "camera_preset"} <= names
    assert "metal_shop" in ai.run_tool(s, p, "grok", "render_options", {})["result"]["how_to"]
    assert svc.posts() == []


def test_free_form_draft_summary_then_confirm_runs_exact_spec(pm_session, monkeypatch):
    svc = FakeService(monkeypatch)
    s, p, job = pm_session
    res = ai.run_tool(s, p, "grok", "request_render_draft", {"job_id": job.id, "scene_type": "exterior_commercial", "options": SHOP,
                                                              "note": "Client wants a shop behind the house"})
    s.commit()
    pa = res["pending"]
    sm = pa["detail"]
    assert pa["summary"].startswith("Draft rendering (1280x720") and "\n" not in pa["summary"]
    for needle in ("Draft rendering (1280x720", "metal shop", "shop width: 40 ft", "shop length: 60 ft", "roof pitch: 6/12",
                   "sage green (#9AA88E)", "dark bronze (#3B3129)", "time of day: midday", "'noon' -> midday", "Approve & make Final",
                   job.job_number):
        assert needle in sm, needle
    assert svc.posts() == [] and len(svc.posts("/v1/specs/validate")) == 1      # checked by the service, nothing rendered
    v = svc.posts("/v1/specs/validate")[0]
    assert v["spec"]["roof_pitch"] == 6.0 and v["spec"]["resolution_x"] == 1280
    out = ai.confirm_action(s, p, pa["action_id"], True)
    s.commit()
    assert out["status"] == "executed" and out["result"]["stage"] == "draft" and out["result"]["channel"] == "ai"
    spec = svc.posts()[0]["spec"]
    assert spec["building_type"] == "metal_shop" and spec["facade_color"] == "#9AA88E" and spec["trim_color"] == "dark_bronze"
    assert spec["quality"] == "draft" and spec["resolution_x"] == 1280


def test_service_refusal_shows_before_confirm_and_old_services_still_work(pm_session, monkeypatch):
    svc = FakeService(monkeypatch)
    svc.reject = "the front wall is 24 ft but the doors and windows need about 44 ft"
    s, p, job = pm_session
    with pytest.raises(ops.ValidationError, match="front wall"):
        ai.run_tool(s, p, "grok", "request_render_draft", {"job_id": job.id, "scene_type": "exterior_commercial",
                                                           "options": {"building_type": "metal_shop", "width": 24, "roll_up_doors": 3}})
    s.rollback()
    FakeService(monkeypatch, validate=False)                                       # a service without /v1/specs/validate
    res = ai.run_tool(s, p, "grok", "request_render_draft", {"job_id": job.id, "scene_type": "exterior_commercial", "options": SHOP})
    assert "pending" in res


def test_spanish_summary(pm_session, monkeypatch):
    FakeService(monkeypatch)
    s, p, job = pm_session
    res = ai.run_tool(s, p, "grok", "request_render_draft", {"job_id": job.id, "scene_type": "exterior_commercial", "options": SHOP,
                                                              "lang": "es"})
    sm = res["pending"]["detail"]
    assert "Borrador de renderizado (1280x720" in sm and "pendiente del techo: 6/12" in sm and "Confirmar" in sm
    assert "Aprobar y hacer versión final" in sm


def test_no_ai_path_to_a_final_and_superintendent_is_look_only(pm_session):
    assert not [t for t in ai.TOOLS if "final" in t and t != "finalize_payroll_run"]   # v8.28.0: payroll finalize is not a render
    assert "request_render_draft" in ai.CONFIRM_TOOLS
    src = (ROOT / "backend" / "services" / "ai_render.py").read_text()
    assert "approve_final" not in src
    assert "metal_shop" in ai.system_prompt.__code__.co_consts.__repr__() or "metal_shop" in (ROOT / "backend" / "services" / "ai_assistant.py").read_text()


def test_chat_uses_the_selected_job_when_the_model_leaves_it_out(pm_session, monkeypatch):
    FakeService(monkeypatch)
    s, p, job = pm_session
    run = ai._Run(s, p, "grok")
    run.job_id = job.id
    res, err = run.call("request_render_draft", {"scene_type": "exterior_commercial", "options": SHOP})
    assert not err and res["status"] == "awaiting_user_confirmation" and job.job_number in res["summary"]
    run2 = ai._Run(s, p, "grok")
    res2, err2 = run2.call("request_render_draft", {"scene_type": "exterior_commercial", "options": SHOP})
    assert err2 and "Which job" in res2["error"]


def test_wall_color_hint_is_clear():
    f = {x["name"]: x for x in rp.field_catalog(PRESETS, "exterior_commercial")["fields"]}
    assert f["facade_color"]["help"].startswith("THE WALL COLOR") and "ROOF" in f["roof_color"]["help"]
