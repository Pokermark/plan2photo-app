import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CONTRACTOR_OPS_DATABASE_URL", f"sqlite:///{tmp_path / 'test.db'}")
    for k in ("CONTRACTOR_OPS_API_KEY", "CONTRACTOR_OPS_COMPANY_ID", "JOBTREAD_API_KEY"):
        monkeypatch.delenv(k, raising=False)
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
