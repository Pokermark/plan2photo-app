import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


@pytest.fixture(autouse=True)
def _no_real_ai_keys(monkeypatch):
    """Tests are deterministic and offline: a real XAI/ANTHROPIC/OPENAI key in the shell must never be used."""
    for k in ("XAI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "JOBTREAD_GRANT_KEY", "JOBTREAD_API_KEY",
              "JOBTREAD_ORG_ID", "JOBTREAD_API_URL"):
        monkeypatch.delenv(k, raising=False)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CONTRACTOR_OPS_DATABASE_URL", f"sqlite:///{tmp_path / 'test.db'}")
    for k in ("CONTRACTOR_OPS_API_KEY", "CONTRACTOR_OPS_COMPANY_ID", "JOBTREAD_API_KEY", "CONTRACTOR_OPS_COOKIE_SECURE"):
        monkeypatch.delenv(k, raising=False)
    # Phase 1/2 tests exercise business logic as the local-dev owner; Phase 3 tests turn auth back on.
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "false")
    # v8.23.0: the one-time temporary-login rollout would reset the seeded demo passwords when TestClient starts the app
    # AFTER the seed. Off by default here; tests/test_temp_login.py turns it on explicitly.
    monkeypatch.setenv("CONTRACTOR_OPS_TEMP_LOGIN_ROLLOUT", "false")
    from backend import auth
    auth._FAILS.clear()
    from backend.database import init_engine
    init_engine()
    return tmp_path


# Phase 10 (v7.2.0): clock-in / clock-out need a 4-digit PIN (when you clock yourself) and a photo. These values are
# TEST-ONLY: every demo login gets TEST_CLOCK_PIN in the 'seeded' fixture, and older timeclock tests get the PIN + a tiny
# PNG added to their JSON clock requests automatically (tests/test_clock_pin_photo.py checks the rules without it).
TEST_CLOCK_PIN = "2468"
TINY_PNG_B64 = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFBQIAX8jx0gAAAABJRU5ErkJggg==")
NO_AUTO_CLOCK_MODULES = ("test_clock_pin_photo", "test_phase28_field_app")


@pytest.fixture()
def seeded(env):
    from backend.seed import load_sample_data
    out = load_sample_data()
    from backend import auth
    from backend import models as m
    from backend.database import SessionLocal
    auth._PIN_FAILS.clear()
    with SessionLocal() as s:
        for u in s.query(m.UserAccount).all():
            if u.role != "subcontractor":
                u.clock_pin_hash = auth.hash_pin(TEST_CLOCK_PIN)
            if u.role == "field":
                # v8.12.0: Field Crew logins are Field App Only by default. The older suites exercise what the field ROLE may do on the
                # full app's endpoints, so the demo field login keeps the full app here; tests/test_phase28_field_app.py covers field-only.
                u.field_app_only = False
        s.commit()
    return out


@pytest.fixture(autouse=True)
def _auto_clock_pin_photo(request, monkeypatch):
    """Older tests post JSON clock-ins without PIN / photo: fill them in (only if the test didn't send its own)."""
    if request.module.__name__.rsplit(".", 1)[-1] in NO_AUTO_CLOCK_MODULES:
        return
    from fastapi.testclient import TestClient
    orig = TestClient.post

    def post(self, url, *args, **kwargs):
        path = str(url)
        if path.endswith(("/v1/timeclock/clock-in", "/v1/timeclock/clock-out")) and "files" not in kwargs:
            body = kwargs.get("json")
            if body is None and not args and "data" not in kwargs and "content" not in kwargs:
                body = {}
            if isinstance(body, dict):
                kwargs["json"] = {"pin": TEST_CLOCK_PIN, "photo_base64": TINY_PNG_B64, **body}
        return orig(self, url, *args, **kwargs)
    monkeypatch.setattr(TestClient, "post", post)


@pytest.fixture()
def client(seeded):
    from fastapi.testclient import TestClient

    from backend.api.main import app
    with TestClient(app) as c:
        yield c


def division(costing: dict, code: str) -> dict:
    return next(d for d in costing["divisions"] if d["csi_code"] == code)
