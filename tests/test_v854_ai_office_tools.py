"""v8.54.0: Ask AI office-manager tools - schedule (list / add / update with confirm), compliance status (read only),
vendor setup (confirm, no tax id in chat), role limits and the task inventory."""
import pytest
from sqlalchemy import select

from backend import models as m
from backend.services import ai_assistant as ai
from backend.services import operations as ops


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    ai._RATE.clear()


def _s():
    from backend.database import SessionLocal
    return SessionLocal()


def _p(s, role):
    from backend import auth
    import backend.api.main  # noqa: F401  (registers every tool)
    u = s.scalar(select(m.UserAccount).where(m.UserAccount.role == role))
    return auth.principal_for_user(u)


def _job(s):
    return s.scalar(select(m.Job).order_by(m.Job.id))


def test_tools_registered_with_roles(seeded):
    s = _s()
    try:
        owner, books, field = _p(s, "owner"), _p(s, "bookkeeper"), _p(s, "field")
        for t in ("list_schedule", "add_schedule_task", "update_schedule_task", "compliance_status", "create_vendor"):
            assert t in ai.TOOLS
        for t in ("add_schedule_task", "update_schedule_task", "create_vendor"):
            assert t in ai.CONFIRM_TOOLS
        assert "create_vendor" in ai.tools_for(books) and "compliance_status" in ai.tools_for(books)
        assert "add_schedule_task" in ai.tools_for(owner)
        for t in ("create_vendor", "compliance_status", "add_schedule_task", "update_schedule_task"):
            assert t not in ai.tools_for(field)
    finally:
        s.close()


def test_schedule_add_needs_confirm_then_update(seeded):
    s = _s()
    try:
        p = _p(s, "owner")
        j = _job(s)
        before = len(ai.run_tool(s, p, "grok", "list_schedule", {"job_id": j.id})["result"]["tasks"])
        out = ai.run_tool(s, p, "grok", "add_schedule_task", {"job_id": j.id, "title": "TEST pour slab", "csi_division": "03",
                                                               "start_date": "2027-01-11", "end_date": "2027-01-13"})
        assert "pending" in out and "TEST pour slab" in (out["pending"]["summary"] + (out["pending"]["detail"] or ""))
        assert len(ai.run_tool(s, p, "grok", "list_schedule", {"job_id": j.id})["result"]["tasks"]) == before  # nothing yet
        res = ai.confirm_action(s, p, out["pending"]["action_id"], True)
        tasks = ai.run_tool(s, p, "grok", "list_schedule", {"job_id": j.id})["result"]["tasks"]
        assert len(tasks) == before + 1
        tid = [t for t in tasks if t["title"] == "TEST pour slab"][0]["id"]
        up = ai.run_tool(s, p, "grok", "update_schedule_task", {"task_id": tid, "percent_complete": 50, "status": "in_progress"})
        assert "pending" in up
        ai.confirm_action(s, p, up["pending"]["action_id"], True)
        t = [t for t in ai.run_tool(s, p, "grok", "list_schedule", {"job_id": j.id})["result"]["tasks"] if t["id"] == tid][0]
        assert t["percent_complete"] == 50 and t["status"] == "in_progress"
        assert res is not None
    finally:
        s.rollback()
        s.close()


def test_schedule_validation_errors_are_readable(seeded):
    s = _s()
    try:
        p = _p(s, "owner")
        j = _job(s)
        with pytest.raises(ops.ValidationError):
            ai.run_tool(s, p, "grok", "add_schedule_task", {"job_id": j.id, "title": "x", "start_date": "Jan 5"})
        with pytest.raises(ops.ValidationError):
            ai.run_tool(s, p, "grok", "update_schedule_task", {"task_id": "abc", "status": "completed"})
    finally:
        s.rollback()
        s.close()


def test_compliance_status_read_only(seeded):
    s = _s()
    try:
        p = _p(s, "bookkeeper")
        r = ai.run_tool(s, p, "grok", "compliance_status", {})["result"]
        assert set(r) >= {"kpis", "subs_needing_attention", "documents_expired_or_expiring", "pending_lien_waivers"}
        assert "total_subs" in r["kpis"]
    finally:
        s.rollback()
        s.close()


def test_create_vendor_confirm_and_duplicate(seeded):
    s = _s()
    try:
        p = _p(s, "bookkeeper")
        out = ai.run_tool(s, p, "grok", "create_vendor", {"name": "TEST Gulf Supply Co", "city": "Gulfport", "state": "MS",
                                                          "is_1099": True, "tin": "12-3456789"})
        assert "pending" in out
        assert "tin" not in out["pending"]["params"]          # tax ids never travel through chat
        assert s.scalar(select(m.Vendor).where(m.Vendor.name == "TEST Gulf Supply Co")) is None
        ai.confirm_action(s, p, out["pending"]["action_id"], True)
        v = s.scalar(select(m.Vendor).where(m.Vendor.name == "TEST Gulf Supply Co"))
        assert v is not None and v.city == "Gulfport" and not v.tin
        with pytest.raises(ops.ValidationError):
            ai.run_tool(s, p, "grok", "create_vendor", {"name": "test gulf supply co"})
    finally:
        s.rollback()
        s.close()


def test_task_inventory_updated(seeded):
    from backend.services import ai_ops
    tasks = {t["task"]: t for t in ai_ops.TASKS}
    assert tasks["Schedule tasks and milestones"]["coverage"] == "end to end"
    assert "Add a vendor" in tasks and "RFIs and submittals" in tasks
