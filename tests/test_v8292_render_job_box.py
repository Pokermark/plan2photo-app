"""v8.30.0: Rendering tab Job box is typeable (pick a job or type a new job name), the job list refills when jobs
finish loading, and the phone render setup stays centered (no sideways body scroll after picking a color)."""
from pathlib import Path

from backend import __version__

ROOT = Path(__file__).resolve().parent.parent
HTML = (ROOT / "frontend" / "index.html").read_text()
JS = (ROOT / "frontend" / "rendering.js").read_text()
CSS = (ROOT / "frontend" / "styles.css").read_text()


def test_job_box_accepts_typing_and_keeps_the_job_select():
    assert 'id="rnJob"' in HTML                                   # hidden select still holds the chosen job id
    assert 'id="rnJobType"' in HTML and 'list="rnJobList"' in HTML and '<datalist id="rnJobList">' in HTML
    assert "#rnJob{display:none}" in CSS
    assert "function resolveTypedJob()" in JS and "createProject(text" in JS
    assert "async function createProject(name, extra)" in JS


def test_job_list_refills_after_jobs_load():
    assert 'window.addEventListener("co:refs"' in JS and 'location.hash === "#rendering") enter();' in JS
    assert "loadJobsWithRetry();" in JS and "rnJobsMsg" in JS


def test_phone_render_setup_stays_centered():
    assert "html,body{overflow-x:clip}" in CSS
    assert "#rnFields fieldset.rnset{min-width:0;max-width:100%}" in CSS
    assert "grid-template-columns:minmax(0,1fr)" in CSS
    assert 'cur.focus({ preventScroll: true }); cur.scrollIntoView({ block: "nearest", inline: "nearest" }); resetSideScroll();' in JS
    assert "preventScroll: false" not in JS
    assert "function resetSideScroll()" in JS and "document.body.scrollLeft = 0" in JS


def test_version_is_8_29_2(client):
    assert __version__ == "8.42.0"
    assert client.get("/health").json()["version"] == "8.42.0"
