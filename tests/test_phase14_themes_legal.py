"""Phase 14 (v7.6.0): Calhoun & Co brand theme + 5 more selectable themes, logo plaque, and the public /eula and /privacy
pages Intuit requires for a production app. No network; frontend assets are checked as files and through the static mount."""
import re
from pathlib import Path

import pytest

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
THEME_IDS = ["calhoun", "gulf-coast", "high-vis", "blueprint", "forest", "dark"]
THEME_NAMES = ["Calhoun & Co", "Gulf Coast", "Jobsite High-Vis", "Blueprint", "Forest", "Dark Mode"]


@pytest.fixture()
def anon(seeded, monkeypatch):
    """Unauthenticated client against a server that requires login."""
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    from fastapi.testclient import TestClient

    from backend.api.main import app
    with TestClient(app) as c:
        yield c


# ----------------------------------------------------------------------------- legal pages
@pytest.mark.parametrize("path,title", [("/eula", "End-User License Agreement"), ("/privacy", "Privacy Policy")])
def test_legal_pages_public_html(anon, path, title):
    r = anon.get(path)                                           # no cookie, no API key
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    html = r.text
    assert html.lstrip().lower().startswith("<!doctype html>") and "<style>" in html
    assert title in html and "Calhoun &amp; Co" in html or "Calhoun & Co" in html
    for frag in ("QuickBooks Online", "Calhoun &amp; Co Ops", "Contractor Ops", "OAuth"):
        assert frag in html, frag
    assert 'href="/eula"' in html and 'href="/privacy"' in html      # footer cross-links
    assert "<svg" in html and "CALHOUN" in html                      # logo plaque inlined (standalone page)
    assert "Intuit" in html


def test_privacy_covers_qbo_data_handling(anon):
    t = re.sub(r"<[^>]+>", " ", anon.get("/privacy").text).replace("&rsquo;", "'")
    t = re.sub(r"\s+", " ", t).lower()
    assert "stored encrypted" in t
    assert "do not sell" in t and "do not share" in t
    assert "solely between" in t and "own quickbooks online company" in t
    assert "disconnect" in t and "revok" in t
    assert "access and refresh tokens" in t


def test_eula_covers_license_and_disconnect(anon):
    t = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", anon.get("/eula").text)).lower()
    assert "license" in t and "own quickbooks online company" in t and "disconnect" in t
    assert "mississippi" in t and "warrant" in t


def test_legal_routes_do_not_break_existing_routes(anon):
    assert anon.get("/health").json()["version"] == "8.71.0"
    assert anon.get("/").status_code == 200 and "Contractor Ops" in anon.get("/").text      # SPA static mount
    assert anon.get("/v1/jobs").status_code == 401                                          # API still protected
    assert anon.get("/sw.js").status_code == 200 and anon.get("/manifest.webmanifest").status_code == 200
    assert anon.get("/eula/").status_code in (200, 307, 404)                                 # no 500s on variants
    assert anon.post("/eula").status_code in (404, 405)
    assert anon.get("/openapi.json").status_code == 401                                       # v8.58.0: docs need a staff sign-in
    from backend.api.main import app
    spec = app.openapi()["paths"]
    assert "/eula" not in spec and "/privacy" not in spec                                    # not in the API docs


def test_legal_pages_open_even_with_api_key_set(anon, monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_API_KEY", "x" * 24)
    assert anon.get("/eula").status_code == 200 and anon.get("/privacy").status_code == 200


# ----------------------------------------------------------------------------- themes: assets
def test_theme_assets_served_by_static_mount(anon):
    css = anon.get("/themes.css")
    assert css.status_code == 200 and "text/css" in css.headers["content-type"]
    js = anon.get("/themes.js")
    assert js.status_code == 200 and "javascript" in js.headers["content-type"]
    svg = anon.get("/calhoun-logo.svg")
    assert svg.status_code == 200 and "svg" in svg.headers["content-type"]
    for frag in ("#002366", "#A6977F", "CALHOUN", "serif", "stroke"):
        assert frag in svg.text
    assert svg.text.count("<rect") >= 3                                  # plaque + double inner border


def test_index_wires_themes_and_logo():
    html = (FRONTEND / "index.html").read_text()
    assert '<html lang="en" data-theme="calhoun">' in html
    assert html.index("/styles.css") < html.index("/themes.css")
    assert html.index("/themes.js") < html.index("/app.js")
    assert 'id="themeBtn"' in html and 'id="themeMenu"' in html and 'id="setTheme"' in html
    assert html.count('src="/calhoun-logo.svg"') == 1                   # header only; sign-in + invite screens carry no logo (testers see them before sign-in)
    assert "co.theme" in html                                           # pre-paint inline script (no flash)
    assert 'content="#002366"' in html
    assert '<span class="logo">CO</span>' not in html


def test_themes_js_persists_and_applies():
    js = (FRONTEND / "themes.js").read_text()
    assert 'KEY = "co.theme"' in js and 'DEFAULT = "calhoun"' in js
    assert "localStorage.setItem(KEY" in js and 'setAttribute("data-theme"' in js
    for tid, name in zip(THEME_IDS, THEME_NAMES):
        assert f'id: "{tid}"' in js and f'name: "{name}"' in js


def test_service_worker_cache_v760():
    sw = (FRONTEND / "sw.js").read_text()
    assert 'const VERSION = "co-shell-v8.71.0"' in sw
    for asset in ("/themes.css", "/themes.js", "/calhoun-logo.svg"):
        assert f'"{asset}"' in sw
    assert "co-shell-v7.5" not in sw


def test_version_bumped(client):
    from backend import __version__
    assert __version__ == "8.71.0" and client.get("/health").json()["version"] == "8.71.0"
    assert 'version = "8.71.0"' in (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text()


# ----------------------------------------------------------------------------- themes: css integrity + legibility
def _blocks(css):
    out = {}
    for m_ in re.finditer(r'html\[data-theme="([a-z-]+)"\](?:,html:not\(\[data-theme\]\))?\{(.*?)\}', css, re.S):
        out.setdefault(m_.group(1), {}).update(dict(re.findall(r"(--[a-z0-9-]+):([^;}]+)", m_.group(2))))
    return out


def _root(css):
    body = re.search(r"^:root\{(.*?)\}", css, re.S | re.M).group(1)
    return dict(re.findall(r"(--[a-z0-9-]+):([^;}]+)", body))


def test_six_themes_define_every_variable():
    themes = _blocks((FRONTEND / "themes.css").read_text())
    root = _root((FRONTEND / "styles.css").read_text())
    assert list(themes) == THEME_IDS
    required = set(root) - {"--r"}
    for tid in THEME_IDS:
        missing = required - set(themes[tid])
        assert not missing, (tid, sorted(missing))
    cal = themes["calhoun"]
    assert cal["--bg"] == "#F6F2EA" and cal["--panel"] == "#FFFFFF" and cal["--line"] == "#E4DDD1"
    assert cal["--accent"] == "#002366" and cal["--hdr-bg"] == "#002366" and cal["--hdr-line"] == "#A6977F"


def test_every_css_variable_used_is_defined():
    css = (FRONTEND / "styles.css").read_text()
    root = _root(css)
    used = set(re.findall(r"var\((--[a-z0-9-]+)(?:,|\))", css))
    assert used - set(root) - {"--focus"} == set(), sorted(used - set(root))


def _lum(h):
    h = h.lstrip("#")
    h = "".join(ch * 2 for ch in h) if len(h) == 3 else h
    c = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def _ratio(a, b):
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


PAIRS = [("--text", "--bg"), ("--text", "--panel"), ("--text", "--panel2"), ("--muted", "--panel"), ("--muted", "--bg"),
         ("--on-accent", "--accent"), ("--on-accent", "--accent-hover"), ("--accent2", "--panel"), ("--blue", "--panel"),
         ("--hdr-text", "--hdr-bg"), ("--hdr-muted", "--hdr-bg"), ("--hdr-accent", "--hdr-bg"),
         ("--ok-fg", "--ok-bg"), ("--warn-fg", "--warn-bg"), ("--bad-fg", "--bad-bg"), ("--info-fg", "--info-bg"),
         ("--acc-fg", "--acc-bg"), ("--vio-fg", "--vio-bg"), ("--neu-fg", "--neu-bg"), ("--toast-fg", "--toast-bg"),
         ("--text", "--acc-bg"), ("--text", "--sunk")]


@pytest.mark.parametrize("tid", THEME_IDS)
def test_theme_text_contrast_is_readable(tid):
    t = _blocks((FRONTEND / "themes.css").read_text())[tid]
    bad = [(fg, bg, round(_ratio(t[fg].strip(), t[bg].strip()), 2)) for fg, bg in PAIRS
           if _ratio(t[fg].strip(), t[bg].strip()) < 4.5]
    assert not bad, (tid, bad)


def test_status_badges_use_theme_variables_not_fixed_dark_colors():
    css = (FRONTEND / "styles.css").read_text()
    for sel in (".tag.ok{", ".tag.paid{", ".net.on{", ".geo.out{", "table.edit tr.newline"):
        line = next(l for l in css.splitlines() if sel in l)
        assert "var(--" in line
    assert not re.search(r"\.tag\.[a-z_]+\{background:#[0-9a-f]{6}", css)       # no hard-coded dark tag backgrounds
