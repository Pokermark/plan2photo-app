"""v8.58.0: edit 38 - the opening restore runs after the landscaping and shrub passes, and is re-run at the end when the
final check fails. Uses the saved live edit 38 pictures (porch window turned into doors, restore said 'restored')."""
from pathlib import Path
from types import SimpleNamespace

FX = Path(__file__).parent / "fixtures" / "photo_mode"
GROK_BOX = [0.395, 0.475, 0.615, 0.705]


def _row(before, pic):
    return SimpleNamespace(id=38000, stage="draft", parent_id=None, input_bytes=before, image_bytes=pic,
                           mode="exterior", colors=[], width=1280, height=848)


def test_edit38_saved_picture_fails_final_check_and_restore_fixes_it(monkeypatch):
    from backend.services import photo_mode as pm
    from backend.services import photo_quality as pq
    before = (FX / "edit38-before.jpg").read_bytes()
    doors = (FX / "edit38-after-doors.jpg").read_bytes()
    assert pq.opening_ok_final(before, doors, GROK_BOX)[0] is False
    monkeypatch.setattr(pq, "locate_changed", lambda o, r, items: [GROK_BOX])
    monkeypatch.setattr(pq, "compare_openings", lambda o, r: {"ok": True, "lost": [], "changed": [], "new": [], "method": "compare"})
    row = _row(before, doors)
    checks = {"openings": {"ok": False, "method": "compare", "lost": [], "new": [],
                           "changed": [{"from": "window", "to": "door", "where": "center porch under gable"}]}}
    pm._restore_at_end(row, checks, "test")
    assert pq.opening_ok_final(before, row.image_bytes, GROK_BOX)[0] is True, checks.get("opening_final")
    assert not checks.get("opening_warning")


def test_edit38_restore_lost_after_later_pass_is_redone_at_end(monkeypatch):
    """Simulate edit 38: the restore succeeded, then a later pass put the doors back, and the restore flag stopped it
    running again. The end retry must put the window back."""
    from backend.services import photo_mode as pm
    from backend.services import photo_quality as pq
    before = (FX / "edit38-before.jpg").read_bytes()
    doors = (FX / "edit38-after-doors.jpg").read_bytes()
    monkeypatch.setattr(pq, "locate_changed", lambda o, r, items: [GROK_BOX])
    monkeypatch.setattr(pq, "compare_openings", lambda o, r: {"ok": True, "lost": [], "changed": [], "new": [], "method": "compare"})
    row = _row(before, doors)
    checks = {"openings": {"ok": False, "method": "compare", "lost": [], "new": [],
                           "changed": [{"from": "window", "to": "door", "where": "center porch under gable"}]}}
    pm._restore_openings(row, checks)
    assert pq.opening_ok_final(before, row.image_bytes, GROK_BOX)[0] is True
    row.image_bytes = doors                      # a later pass put the doors back
    pm._restore_openings(row, checks)            # old behaviour: skipped because openings_restored is set
    assert pq.opening_ok_final(before, row.image_bytes, GROK_BOX)[0] is False
    pm._verify_openings_final(row, checks)
    assert checks.get("opening_warning")
    # end retry only
    # call the end part by running _restore_at_end: its first restore is skipped (flag set), then the retry runs
    pm._restore_at_end(row, checks, "test")
    assert pq.opening_ok_final(before, row.image_bytes, GROK_BOX)[0] is True, (checks.get("opening_final"), checks.get("restore_end_retry"))
    assert not checks.get("opening_warning")


def test_edit38_draft_restore_waits_for_landscaping_pass():
    import inspect
    from backend.services import photo_mode as pm
    src = inspect.getsource(pm._finish)
    i_post = src.index("if _post(row, pic, checks):")
    i_restore = src.index("_restore_at_end(row, checks, \"draft\")")
    assert i_post < i_restore
