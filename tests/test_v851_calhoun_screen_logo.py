"""v8.58.0: Calhoun staff see the Calhoun & Co logo on the Rendering (Plan from photos) and Photo mode screens;
testers never get it (they keep only Plan2Photo). Runs headless Chrome against a local server when Chrome is installed."""
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CHROME = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")

DRIVER = r"""
const [,, who, cookie, base, port] = process.argv;
const { spawn } = require("node:child_process");
(async () => {
  const prof = require("node:fs").mkdtempSync(require("node:path").join(require("node:os").tmpdir(), "co-logo-chrome-"));
  const chrome = spawn(process.env.CHROME_BIN, ["--headless=new", "--no-sandbox", "--disable-gpu", "--user-data-dir=" + prof, "--remote-debugging-port=" + port, "about:blank"]);
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  let targets;
  for (let i = 0; i < 240; i++) { try { targets = await (await fetch("http://127.0.0.1:" + port + "/json")).json(); break; } catch { await sleep(500); } }
  if (!targets) { console.error("chrome debugging port never came up"); chrome.kill(); process.exit(3); }
  const page = targets.find(t => t.type === "page");
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise(r => ws.onopen = r);
  let id = 0; const pending = {};
  ws.onmessage = e => { const m = JSON.parse(e.data); if (m.id && pending[m.id]) { pending[m.id](m); delete pending[m.id]; } };
  const send = (method, params = {}) => new Promise(r => { const i = ++id; pending[i] = r; ws.send(JSON.stringify({ id: i, method, params })); });
  const ev = async expr => (await send("Runtime.evaluate", { expression: expr, awaitPromise: true, returnByValue: true })).result?.result?.value;
  await send("Network.enable"); await send("Page.enable");
  await send("Network.setCookie", { name: "co_session", value: cookie, domain: "127.0.0.1", path: "/" });
  // v8.58.0: wait for conditions (up to a limit) instead of fixed sleeps, so a busy machine doesn't flake
  const until = async (expr, ms) => { const t0 = Date.now(); let v; while (Date.now() - t0 < ms) { try { v = await ev(expr); if (v) return v; } catch (e) {} await sleep(250); } return v; };
  await send("Page.navigate", { url: base + "/" });
  await until("document.readyState === 'complete' && !!document.body.dataset.role", 60000);
  // v8.61.0: confirm the signed-in identity from /v1/auth/me and give the page one reload if the role never landed
  const meRole = await ev("fetch('/v1/auth/me', {credentials: 'same-origin'}).then(r => r.ok ? r.json() : null).then(j => j ? (j.role || '') : 'http-error').catch(() => 'fetch-error')");
  if (!(await ev("document.body.dataset.role || ''"))) {
    await send("Page.reload", {});
    await until("document.readyState === 'complete' && !!document.body.dataset.role", 60000);
  }
  await sleep(1000);
  await until("(() => { const b = document.querySelector('[data-tab=rendering]'); if (b) b.click(); return !!b; })()", 30000);
  await sleep(1500);
  const vis = sel => "[...document.querySelectorAll('" + sel + " img.calhoun-screen-logo')].some(i => i.offsetWidth > 0)";
  const out = {};
  if (who !== "tester") await until(vis("#tab-rendering"), 30000);
  out.rendering = await ev(vis("#tab-rendering"));
  await ev("(() => { const b=[...document.querySelectorAll('button, label')].find(x => /photo mode/i.test(x.textContent)); if (b) b.click(); return !!b; })()");
  await sleep(1000);
  if (who !== "tester") await until(vis("#pmCard"), 30000);
  out.photo = await ev(vis("#pmCard"));
  await ev("(() => { const b=[...document.querySelectorAll('button, label')].find(x => /plan from photos/i.test(x.textContent)); if (b) b.click(); return !!b; })()");
  await sleep(1000);
  if (who !== "tester") await until(vis("#ppCard"), 30000);
  out.plan = await ev(vis("#ppCard"));
  out.anyLogoImg = await ev("[...document.images].some(i => /calhoun/i.test(i.getAttribute('src') || '') && i.offsetWidth > 0)");
  out.calhounText = await ev("/calhoun/i.test(document.body.innerText) || [...document.images].some(i => /calhoun/i.test(i.alt || '') && i.offsetWidth > 0)");
  out.role = await ev("document.body.dataset.role || ''");
  out.locked = await ev("/does not have access to this app/.test(document.body.innerText)");
  out.meRole = meRole;
  out.path = await ev("location.pathname");
  out.loginShown = await ev("(() => { const l = document.querySelector('#loginView'); return !!l && !l.hidden; })()");
  console.log(JSON.stringify(out));
  ws.close(); chrome.kill();
  try { require("node:fs").rmSync(prof, { recursive: true, force: true }); } catch (e) {}
})().catch(e => { console.error(e); process.exit(1); });
"""


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _views(tmp_path, who, username, password):
    port = _free_port()
    env = dict(os.environ, CONTRACTOR_OPS_DATA_DIR=str(tmp_path), CONTRACTOR_OPS_DATABASE_URL=f"sqlite:///{tmp_path / 'logo.db'}",
               CONTRACTOR_OPS_AUTH_REQUIRED="true", CONTRACTOR_OPS_TEMP_LOGIN_ROLLOUT="false", CHROME_BIN=CHROME)
    env.pop("CONTRACTOR_OPS_API_KEY", None)
    subprocess.run([sys.executable, "-m", "backend.seed"], cwd=ROOT, env=env, check=True, capture_output=True)
    srv = subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.api.main:app", "--port", str(port)], cwd=ROOT, env=env,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(60):
            try:
                urllib.request.urlopen(base + "/health", timeout=2)
                break
            except Exception:
                time.sleep(0.5)
        import http.cookiejar
        jar = http.cookiejar.CookieJar()
        op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

        def post(path, body):
            req = urllib.request.Request(base + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
            return json.loads(op.open(req, timeout=20).read())

        post("/v1/auth/login", {"username": "owner@demo.local", "password": "Demo-Owner-2026"})
        if who == "tester":
            post("/v1/render-feedback/testers", {"email": username, "name": "Logo tester", "password": password})
            jar.clear()
            post("/v1/auth/login", {"username": username, "password": password})
        cookie = next(c.value for c in jar if c.name == "co_session")
        drv = tmp_path / "driver.cjs"
        drv.write_text(DRIVER)
        cport = str(_free_port())
        # v8.58.0: one retry if Chrome itself failed to start or timed out (never hides a wrong logo result)
        last = None
        for attempt in range(2):
            try:
                r = subprocess.run(["node", str(drv), who, cookie, base, cport], env=env, capture_output=True, text=True, timeout=300)
            except subprocess.TimeoutExpired as e:
                last = f"driver timed out: {e}"
                cport = str(_free_port())
                continue
            if r.returncode == 0:
                v = json.loads(r.stdout.strip().splitlines()[-1])
                # v8.61.0: an empty role means the page never finished signing in (busy machine); retry Chrome once.
                # The role and logo assertions themselves are unchanged.
                if v.get("role") or attempt == 1:
                    return v
                last = f"page never set the role (retrying once): {v}"
                cport = str(_free_port())
                continue
            last = r.stderr
            cport = str(_free_port())
        raise AssertionError(last)
    finally:
        srv.terminate()
        srv.wait(timeout=10)


def test_logo_script_is_loaded_and_excludes_testers():
    html = (ROOT / "frontend" / "index.html").read_text()
    assert "/calhoun_screen_logo.js" in html
    js = (ROOT / "frontend" / "calhoun_screen_logo.js").read_text()
    assert 'role === "tester"' in js and "calhoun-logo.svg" in js


@pytest.mark.skipif(not CHROME or not shutil.which("node"), reason="needs Chrome and node")
def test_staff_sees_calhoun_logo_on_rendering_and_photo_mode(tmp_path):
    v = _views(tmp_path, "owner", "owner@demo.local", "Demo-Owner-2026")
    assert v["role"] == "owner"
    assert v["rendering"] and v["photo"] and v["plan"], v


@pytest.mark.skipif(not CHROME or not shutil.which("node"), reason="needs Chrome and node")
def test_tester_sees_no_calhoun_logo_or_name(tmp_path):
    v = _views(tmp_path, "tester", "tester-logo-test@example.com", "Tester-Pass-1")
    # v8.58.0 (Mark): testers are locked out of Contractor Ops pages entirely; they see a neutral Plan2Photo notice
    assert v.get("locked") and not v["anyLogoImg"] and not v["calhounText"], v
