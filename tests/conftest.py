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
    from backend import auth
    auth._FAILS.clear()
    from backend.database import init_engine
    init_engine()
    return tmp_path


@pytest.fixture()
def seeded(env):
    from backend.seed import load_sample_data
    return load_sample_data()


@pytest.fixture()
def client(seeded):
    from fastapi.testclient import TestClient

    from backend.api.main import app
    with TestClient(app) as c:
        yield c


def division(costing: dict, code: str) -> dict:
    return next(d for d in costing["divisions"] if d["csi_code"] == code)
