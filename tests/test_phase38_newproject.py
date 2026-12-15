"""Phase 38 (v8.26.0): start a render project from the Rendering tab (+ New project, 1-2-3 hint, drawing upload path)."""
import json
from pathlib import Path

import pytest

from backend.services import rendering
from tests.test_phase38_freeform_render import FakeService
from tests.test_phase38_layers23 import FakeVision, PNG, a_job, login  # noqa: F401

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k in ("XAI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "ARCH_RENDER_URL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("ARCH_RENDER_API_KEY", "test-key")
    monkeypatch.setenv("XAI_API_KEY", "test-xai")
    rendering.clear_cache()


def test_new_project_uses_the_jobs_api_and_rights_then_renders_and_reads_a_drawing(login, monkeypatch):
    FakeService(monkeypatch); FakeVision(monkeypatch)
    pm = login("pm")
    body = {"job_number": "RND-001", "name": "Smith metal shop", "project_type": "commercial", "client_name": "Smith", "city_state": "Biloxi, MS", "status": "bidding"}
    r = pm.post("/v1/jobs", json=body)
    assert r.status_code == 201, r.text
    job = r.json()
    assert pm.post("/v1/jobs", json=body).status_code == 409                    # the tab retries with the next number
    d = pm.post("/v1/renders/reference", data={"job_id": str(job["id"]), "instructions": "40 by 60 metal shop"},
                files=[("files", ("sketch.png", PNG, "image/png"))])
    assert d.status_code == 200 and d.json()["job_id"] == job["id"]
    assert pm.post("/v1/renders/draft", json={"job_id": job["id"], "scene_type": "exterior_commercial"}).status_code in (200, 201)


def test_people_without_the_jobs_right_cannot_create_a_project(login):
    for role in ("superintendent", "field"):
        c = login(role)
        r = c.post("/v1/jobs", json={"job_number": "RND-900", "name": "x", "project_type": "residential"})
        assert r.status_code == 403, role


def test_frontend_new_project_hint_and_drawing_path_and_spanish():
    html = (ROOT / "frontend" / "index.html").read_text()
    js = (ROOT / "frontend" / "rendering.js").read_text()
    ai = (ROOT / "frontend" / "ai_drawer.js").read_text()
    D = (ROOT / "frontend" / "i18n_dict.js").read_text()
    assert 'id="rnNewBtn"' in html and "+ New project" in html and 'id="rnNewForm"' in html and 'id="rnSteps"' in html
    assert 'value="residential"' in html and 'value="commercial"' in html
    assert "1.</b> Pick or create a project" in html and "Make Draft, then Approve for the final" in html
    assert '"/v1/jobs", { method: "POST"' in js and 'can("jobs.manage")' in js and "RND-" in js
    assert "openNew(" in js and "R.afterNew" in js                                    # drawing / instructions with no project -> create first
    assert "data-newproj" in ai
    for en in ("Pick or create a project", "Upload a drawing or sketch, or choose options", "Make Draft, then Approve for the final",
               "+ New project", "Project name", "Create project", "Project created",
               "There is no project yet. Create one on the Rendering tab, then attach the picture."):
        assert json.dumps(en, ensure_ascii=False) + ":" in D, en


def test_tab_shows_upload_instructions_and_assistant_right_on_the_tab():
    html = (ROOT / "frontend" / "index.html").read_text()
    tab = html[html.index('id="tab-rendering"'):html.index('id="tab-fieldops"')]
    ref = tab[tab.index('id="rnRef"'):tab.index('id="rnSceneDesc"')]
    assert "<details" not in ref and 'id="rnDrop"' in ref and 'id="rnRefText"' in ref and 'id="rnAskAi"' in ref
    assert 'accept="image/*,application/pdf"' in ref and "capture=" in ref
    assert tab.index('id="rnSteps"') < tab.index('id="rnNewBtn"') < tab.index('id="rnRef"')
    assert "$(\"#askAiBtn\")" in (ROOT / "frontend" / "rendering.js").read_text().replace("'", '"') or "askAiBtn" in (ROOT / "frontend" / "rendering.js").read_text()
    D = (ROOT / "frontend" / "i18n_dict.js").read_text()
    for en in ("💬 Ask the AI assistant", "What you want rendered - type your instructions (optional)"):
        assert json.dumps(en, ensure_ascii=False) + ":" in D, en
