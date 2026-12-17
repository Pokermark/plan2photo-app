"""Phase 33 (v8.17.0): Calhoun Field install - separate installable PWA (own manifest id / scope), one big
"Add to Home Screen" button (Android install prompt, iPhone Safari picture steps), and a field icon in the main
icon's style with a small clock, including a maskable icon and an apple-touch icon. The main app icon is unchanged."""
import hashlib
import json
import re
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

FRONTEND = Path(__file__).resolve().parents[1] / "frontend"
ICONS = FRONTEND / "icons"


def test_field_manifest_is_its_own_app(client):
    r = client.get("/field/manifest.webmanifest")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/manifest+json")
    f = r.json()
    assert f["name"] == "Calhoun Field" and f["short_name"] == "Time Clock"
    assert f["id"] == "/field" and f["start_url"] == "/field" and f["scope"] == "/field" and f["display"] == "standalone"
    main = client.get("/manifest.webmanifest").json()
    # the main app keeps its identity (no id = its start_url) and its own manifest
    assert "id" not in main and main["start_url"] == "/launch?source=pwa" and main["name"] == "Contractor Ops"
    assert f["id"] != main["start_url"]
    page = client.get("/field").text
    assert 'rel="manifest" href="/field/manifest.webmanifest"' in page and "/manifest.webmanifest\"" not in page.replace("/field/manifest.webmanifest\"", "")
    assert 'rel="apple-touch-icon" sizes="180x180" href="/icons/field-apple-touch.png"' in page
    assert 'register("/field-sw.js", { scope: "/field"' in (FRONTEND / "field.js").read_text()
    # the main service worker leaves /field pages to the field worker
    assert 'url.pathname === "/field" || url.pathname.startsWith("/field/")' in (FRONTEND / "sw.js").read_text()
    assert 'href="/manifest.webmanifest"' in client.get("/").text


def _png(name):
    return Image.open(ICONS / name)


def test_field_icons_match_main_style_and_main_icon_unchanged():
    # main icon files are exactly the 8.16.0 files (md5 of the committed icons)
    assert hashlib.md5((ICONS / "icon-192.png").read_bytes()).hexdigest() == "a3fa11de001fb3e42c6ef45c4cd9b95d"
    assert hashlib.md5((ICONS / "icon-512.png").read_bytes()).hexdigest() == "5378c47a42b2927958ac8c7a102097a9"
    main = _png("icon-512.png")
    for name, size in (("field-192.png", 192), ("field-512.png", 512), ("field-maskable-512.png", 512), ("field-apple-touch.png", 180)):
        im = _png(name)
        assert im.size == (size, size), name
        cols = {c for _n, c in im.convert("RGB").getcolors(1 << 20)}
        assert (255, 138, 31) in cols and (17, 21, 28) in cols, name          # same orange rounded square on the same dark background
    # the "any" icon is the main icon plus the clock badge: the CO letters area (top-left part) is identical
    f = _png("field-512.png").convert("RGB")
    m = main.convert("RGB")
    diff = [(x, y) for y in range(0, 320) for x in range(0, 512) if f.getpixel((x, y)) != m.getpixel((x, y))]
    assert not diff, diff[:5]
    assert any(f.getpixel((x, y)) != m.getpixel((x, y)) for y in range(330, 450) for x in range(330, 450))   # clock badge added
    man = json.loads((FRONTEND / "field.webmanifest").read_text())
    purposes = {(i["src"], i["purpose"]) for i in man["icons"]}
    assert ("/icons/field-192.png", "any") in purposes and ("/icons/field-512.png", "any") in purposes
    assert ("/icons/field-maskable-512.png", "maskable") in purposes
    assert not any(i["src"] == "/icons/field-512.png" and "maskable" in i["purpose"] for i in man["icons"])


def test_maskable_icon_design_inside_safe_zone():
    im = _png("field-maskable-512.png").convert("RGB")
    cx = cy = 255.5
    far = 0.0
    for y in range(512):
        for x in range(512):
            p = im.getpixel((x, y))
            if not (p[0] < 60 and p[2] < 60):                  # anything that isn't the dark background
                far = max(far, ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5)
    assert far <= 0.4 * 512, far                                  # maskable safe zone: circle of radius 40%
    assert far > 0.25 * 512                                       # but not tiny


def test_icons_are_served(client):
    for src in ("/icons/field-192.png", "/icons/field-512.png", "/icons/field-maskable-512.png", "/icons/field-apple-touch.png",
                "/icons/icon-192.png", "/icons/icon-512.png"):
        r = client.get(src)
        assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content[:4] == b"\x89PNG", src
    sw = (FRONTEND / "field-sw.js").read_text()
    assert 'const VERSION = "co-field-v8.68.0"' in sw and "/icons/field-maskable-512.png" in sw


def test_big_add_to_home_screen_button_and_iphone_steps():
    h = (FRONTEND / "field.html").read_text()
    assert h.count('class="biginstall installBtn"') == 2                    # sign-in screen and home screen
    assert 'id="installRowHome"' in h and 'id="installRowLogin"' in h
    assert 'id="sheetInstall"' in h and h.count('class="inpic"') == 3
    for s in ("Tap the <b>Share</b> button", "tap <b>Add to Home Screen</b>", "Tap <b>Add</b>", 'id="inSafari"', "open this page in <b>Safari</b>"):
        assert s in h, s
    js = (FRONTEND / "field.js").read_text()
    for s in ("beforeinstallprompt", "dp.prompt()", "appinstalled", "isIOSOtherBrowser", "CriOS|FxiOS|EdgiOS", "navigator.standalone",
              'sheetInstall', ".installBtn"):
        assert s in js, s
    css = (FRONTEND / "field.css").read_text()
    assert ".biginstall{" in css and "min-height:96px" in css
    src = (FRONTEND / "field_i18n.js").read_text()
    for s in ('"Add to Home Screen": "Agregar a inicio"', '"Share": "Compartir"'):
        assert s in src, s


def test_version_is_8_17_0(client):
    from backend import __version__
    assert __version__ == "8.68.0"
    assert client.get("/health").json()["version"] == "8.68.0"
    assert 'co-shell-v8.68.0' in (FRONTEND / "sw.js").read_text()
