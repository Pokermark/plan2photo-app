"""v8.58.0: Timesheets two-column layout shrinks on tablets; textarea placeholders translate to Spanish; crew map note."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FE = ROOT / "frontend"


def test_timesheets_grid_columns_can_shrink():
    css = (FE / "styles.css").read_text(encoding="utf-8")
    assert "#tab-timesheets.active{grid-template-columns:minmax(0,1fr) minmax(0,1fr)}" in css
    assert "#tab-timesheets.active>.panel{min-width:0" in css
    assert ".crewmap{height:380px;width:100%;max-width:100%;min-width:0" in css


def _dict():
    src = (FE / "i18n_dict.js").read_text(encoding="utf-8")
    pre = "window.I18N_DICT = "
    return json.loads(src[src.index(pre) + len(pre):].strip().rstrip(";"))


def test_textarea_placeholders_are_translated():
    js = (FE / "i18n.js").read_text(encoding="utf-8")
    assert "function skipAttrs(el)" in js
    assert "if (skipAttrs(el)) return;" in js
    f = (FE / "field_i18n.js").read_text(encoding="utf-8")
    for ph in ["Example: Set trusses on building B, started roof sheathing.",
               "Example: picking up materials at the supply house",
               "Example: Delivery came short 4 sheets of 5/8 drywall."]:
        assert '"' + ph + '"' in f, ph


def test_crew_map_note_spanish():
    d = _dict()["phrases"]
    pats = _dict()["patterns"]
    assert d["Showing your own punches."]
    assert d["outside a geofence"]
    assert any(p[0].startswith("^(.+) · (\d+) active jobs?") and "{t1}" in p[2] for p in pats)
