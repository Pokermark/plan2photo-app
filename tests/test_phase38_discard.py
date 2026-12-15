"""Phase 38 (v8.26.1): Discard draft (and the explicit Delete for finals) on the Rendering tab."""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend import models as m
from backend.database import SessionLocal
from backend.services import rendering
from tests.test_phase38_freeform_render import FakeService  # noqa: F401
from tests.test_phase38_layers23 import PW, a_job, login  # noqa: F401  (login fixture)

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k in ("XAI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "ARCH_RENDER_URL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("ARCH_RENDER_API_KEY", "test-key")
    rendering.clear_cache()


def _draft(c, job_id):
    r = c.post("/v1/renders/draft", json={"job_id": job_id, "scene_type": "exterior_gulf_coast"})
    assert r.status_code in (200, 201), r.text
    return r.json()["id"]


def _ids(c, job_id):
    return [x["id"] for x in c.get(f"/v1/renders?job_id={job_id}").json()["renders"]]


def _make_final(draft_id, status="succeeded"):
    s = SessionLocal()
    d = s.get(m.RenderJob, draft_id)
    f = m.RenderJob(company_id=d.company_id, job_id=d.job_id, stage="final", draft_id=d.id, scene_type=d.scene_type, options={}, spec={},
                    status=status, created_by="t", image_bytes=b"x", image_mime="image/png", width=1920, height=1080)
    s.add(f); s.commit(); fid = f.id; s.close()
    return fid


def test_discard_removes_the_draft_from_the_list_and_logs_it(login, monkeypatch):
    FakeService(monkeypatch)
    pm = login("pm"); jid = a_job(pm)["id"]
    keep, gone = _draft(pm, jid), _draft(pm, jid)
    assert pm.delete(f"/v1/renders/{gone}").status_code == 200
    assert _ids(pm, jid) == [keep]
    assert pm.get(f"/v1/renders/{gone}").status_code == 404
    assert pm.delete(f"/v1/renders/{gone}").status_code == 404
    acts = [a["action"] for a in pm.get(f"/v1/renders/activity?job_id={jid}").json()]
    assert "render.discarded" in acts
    d = _draft(pm, jid)                                       # a fresh one can be started right away
    assert d in _ids(pm, jid) and len(_ids(pm, jid)) == 2


def test_roles_follow_rendering_rights(login, monkeypatch):
    FakeService(monkeypatch)
    pm, sup, field = login("pm"), login("superintendent"), login("field")
    jid = a_job(pm)["id"]
    d = _draft(pm, jid)
    assert sup.delete(f"/v1/renders/{d}").status_code == 403
    assert field.delete(f"/v1/renders/{d}").status_code == 403
    assert d in _ids(pm, jid)
    assert login("owner").delete(f"/v1/renders/{d}").status_code == 200


def test_a_final_is_not_deleted_without_explicit_confirmation_and_its_draft_is_protected(login, monkeypatch):
    FakeService(monkeypatch)
    pm = login("pm"); jid = a_job(pm)["id"]
    d = _draft(pm, jid)
    fid = _make_final(d)
    r = pm.delete(f"/v1/renders/{d}")
    assert r.status_code == 409 and "final" in r.text                         # draft with a final stays
    r = pm.delete(f"/v1/renders/{fid}")
    assert r.status_code == 409 and "confirm_final" in r.text and fid in _ids(pm, jid)
    assert pm.delete(f"/v1/renders/{fid}?confirm_final=true").status_code == 200
    assert fid not in _ids(pm, jid) and d in _ids(pm, jid)
    acts = [a["action"] for a in pm.get(f"/v1/renders/activity?job_id={jid}").json()]
    assert "render.deleted" in acts
    assert pm.delete(f"/v1/renders/{d}").status_code == 200


def test_a_failed_final_does_not_block_discarding_its_draft(login, monkeypatch):
    FakeService(monkeypatch)
    pm = login("pm"); jid = a_job(pm)["id"]
    d = _draft(pm, jid)
    fid = _make_final(d, "failed")
    assert pm.delete(f"/v1/renders/{d}").status_code == 200
    assert _ids(pm, jid) == [] and fid not in _ids(pm, jid)


def test_other_companys_render_is_not_found(seeded, monkeypatch):
    FakeService(monkeypatch)
    from backend.auth import Principal
    s = SessionLocal()
    job = s.scalar(select(m.Job))
    r = m.RenderJob(company_id=job.company_id, job_id=job.id, stage="draft", scene_type="x", options={}, spec={}, status="succeeded", created_by="t")
    s.add(r); s.commit()
    p = Principal(kind="user", role="owner", company_id=job.company_id + 999, user_id=None, display_name="x", permissions=frozenset())
    with pytest.raises(Exception) as e:
        rendering.discard(s, p, "x", r.id)
    assert "not found" in str(e.value).lower()
    s.close()


def test_frontend_has_discard_on_current_draft_gallery_and_spanish():
    js = (ROOT / "frontend" / "rendering.js").read_text()
    D = (ROOT / "frontend" / "i18n_dict.js").read_text()
    assert 'data-rn="discard"' in js and "Discard this draft?" in js and 'method: "DELETE"' in js and "confirm_final=true" in js
    assert "R.cleared = true" in js and 'data-rn="delfinal"' in js
    cur = js[js.index("function renderCurrent"):js.index("function renderGallery")]
    assert "Discard draft" in cur                              # on the Current draft panel
    gal = js[js.index("function renderGallery"):js.index("async function loadLog")]
    assert "Discard draft" in gal
    for en in ("Discard this draft?", "Discard draft", "Delete this final? Its copy in Job Photos stays.", "Draft discarded"):
        assert json.dumps(en, ensure_ascii=False) + ":" in D, en


def test_cant_do_list_is_truthful_for_8_26_0_and_translated():
    D = (ROOT / "frontend" / "i18n_dict.js").read_text()
    assert len(rendering.NOT_SUPPORTED) == 4
    joined = " ".join(rendering.NOT_SUPPORTED)
    assert "Plan / drawing upload" not in joined and "Commercial buildings (" not in joined      # both are supported now
    for item in rendering.NOT_SUPPORTED:
        assert json.dumps(item, ensure_ascii=False) + ":" in D, item
    assert "Plan / drawing upload (the service" not in D and "Commercial buildings (the service has" not in D
