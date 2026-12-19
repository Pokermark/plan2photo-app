"""Plan2Photo™ Push-to-Talk microphone on prompt / request fields."""
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
JS = (FRONTEND / "p2p_voice.js").read_text(encoding="utf-8")
CSS = (FRONTEND / "p2p_voice.css").read_text(encoding="utf-8")
NODE = shutil.which("node")
CHROME = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")


@pytest.fixture
def client(seeded, monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    from backend.api.main import app
    with TestClient(app) as c:
        yield c


def _signup_login(client, monkeypatch, email="voice@example.com"):
    monkeypatch.setenv("APP_MODE", "plan2photo")
    monkeypatch.setenv("PLAN2PHOTO_SIGNUP", "open")
    assert client.post("/v1/p2p/signup", json={"email": email, "password": "Voice-Pass-123"}).status_code == 201
    assert client.post("/v1/auth/login", json={"username": email, "password": "Voice-Pass-123"}).status_code == 200


def test_voice_source_uses_approved_chrome_speech_engine():
    assert "window.SpeechRecognition || window.webkitSpeechRecognition" in JS
    assert 'rec.lang = "en-US"' in JS
    assert "rec.interimResults = true" in JS
    assert "Chrome's built-in voice recognition is the explicitly approved engine" in JS
    assert "Listening… tap to stop" in JS
    assert "Plan2Photo®" not in JS and "Plan2Photo®" not in CSS
    for bad in ("homedepot", "lowes", "wayfair", "amazon.com"):
        assert bad not in JS.lower()


def test_voice_assets_injected_on_plan2photo_and_try_simple(client, monkeypatch):
    _signup_login(client, monkeypatch)
    home = client.get("/").text
    assert 'href="/p2p_voice.css"' in home
    assert 'src="/p2p_voice.js"' in home
    js = client.get("/p2p_voice.js")
    css = client.get("/p2p_voice.css")
    assert js.status_code == 200 and "SpeechRecognition" in js.text
    assert css.status_code == 200 and ".p2p-voice-mic" in css.text
    client.post("/v1/auth/logout")
    simple = client.get("/try/simple")
    assert simple.status_code == 200
    assert 'id="instr"' in simple.text
    assert 'src="/p2p_voice.js"' in simple.text
    assert 'href="/p2p_voice.css"' in simple.text
    assert client.get("/p2p_voice.js").status_code == 200
    monkeypatch.delenv("APP_MODE")
    assert "p2p_voice.js" not in client.get("/").text


def test_prompt_fields_exist_for_voice_attach():
    html = (FRONTEND / "index.html").read_text(encoding="utf-8")
    photo = (FRONTEND / "photo_mode.js").read_text(encoding="utf-8")
    rendering = (FRONTEND / "rendering.js").read_text(encoding="utf-8")
    assert 'id="rnRefText"' in html
    assert 'id="pmText"' in photo
    assert 'id="rnRevText"' in rendering
    assert 'id="pmRev"' in photo
    for sel in ("#rnRefText", "#pmText", "#rnRevText", "#pmRev", "#instr"):
        assert sel in JS


NODE_HARNESS = r"""
const fs = require("fs");
const vm = require("vm");

function El(tag) {
  this.tagName = String(tag || "div").toUpperCase();
  this.nodeType = 1;
  this.children = [];
  this.parentNode = null;
  this.attrs = {};
  this.className = "";
  this.value = "";
  this.maxLength = -1;
  this.title = "";
  this._listeners = {};
  this.style = {};
  this._text = "";
  const self = this;
  this.classList = {
    _tokens() { return String(self.className || "").split(/\s+/).filter(Boolean); },
    contains(c) { return this._tokens().includes(c); },
    add(c) { if (!this.contains(c)) self.className = (self.className + " " + c).trim(); },
    remove(c) { self.className = this._tokens().filter(x => x !== c).join(" "); },
    toggle(c, on) { if (on === undefined) on = !this.contains(c); if (on) this.add(c); else this.remove(c); return !!on; }
  };
}
El.prototype.setAttribute = function (k, v) { this.attrs[k] = String(v); if (k === "class") this.className = String(v); };
El.prototype.getAttribute = function (k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; };
El.prototype.appendChild = function (c) { c.parentNode = this; this.children.push(c); return c; };
El.prototype.insertBefore = function (c, ref) {
  c.parentNode = this;
  const i = this.children.indexOf(ref);
  if (i < 0) this.children.push(c); else this.children.splice(i, 0, c);
  return c;
};
El.prototype.addEventListener = function (t, fn) { (this._listeners[t] = this._listeners[t] || []).push(fn); };
El.prototype.dispatchEvent = function (ev) {
  ev.target = ev.target || this;
  (this._listeners[ev.type] || []).forEach(fn => fn(ev));
  if (ev.bubbles && this.parentNode && this.parentNode.dispatchEvent) this.parentNode.dispatchEvent(ev);
  return true;
};
El.prototype.focus = function () { this._focused = true; };
El.prototype.matches = function (sel) { return matchSel(this, sel); };
El.prototype.closest = function (sel) {
  let n = this;
  while (n && n.nodeType === 1) { if (matchSel(n, sel)) return n; n = n.parentNode; }
  return null;
};
El.prototype.querySelector = function (sel) { return this.querySelectorAll(sel)[0] || null; };
El.prototype.querySelectorAll = function (sel) {
  const out = [];
  (function walk(n) {
    (n.children || []).forEach(ch => { if (matchSel(ch, sel)) out.push(ch); walk(ch); });
  })(this);
  return out;
};
Object.defineProperty(El.prototype, "innerHTML", {
  get() { return this._html || ""; },
  set(v) { this._html = String(v); }
});
Object.defineProperty(El.prototype, "textContent", {
  get() { return this._text || ""; },
  set(v) { this._text = String(v == null ? "" : v); }
});

function matchSel(el, sel) {
  if (!el || el.nodeType !== 1) return false;
  if (sel.includes(",")) return sel.split(",").some(s => matchSel(el, s.trim()));
  if (sel.startsWith("#")) return el.attrs.id === sel.slice(1);
  if (sel.startsWith(".")) return el.classList.contains(sel.slice(1));
  if (sel.startsWith("[")) {
    const m = /^\[([^=\]]+)(?:=["']?([^"'\]]+)["']?)?\]$/.exec(sel);
    if (!m) return false;
    return m[2] == null ? el.attrs[m[1]] != null : el.attrs[m[1]] === m[2];
  }
  if (sel === "textarea, input") return el.tagName === "TEXTAREA" || el.tagName === "INPUT";
  return el.tagName === sel.toUpperCase();
}

function makeDoc() {
  const documentElement = new El("html");
  const body = new El("body");
  documentElement.appendChild(body);
  const doc = {
    readyState: "complete",
    documentElement,
    body,
    _listeners: {},
    createElement: tag => new El(tag),
    addEventListener(t, fn) { (this._listeners[t] = this._listeners[t] || []).push(fn); },
    contains(node) {
      let n = node;
      while (n) { if (n === documentElement) return true; n = n.parentNode; }
      return false;
    },
    querySelector(sel) { return documentElement.querySelector(sel); },
    querySelectorAll(sel) { return documentElement.querySelectorAll(sel); }
  };
  return doc;
}

class FakeRecognition {
  constructor() {
    FakeRecognition.instances.push(this);
    this.started = false;
    this.stopped = false;
    this.aborted = false;
  }
  start() { this.started = true; if (this.onstart) this.onstart(); }
  stop() { this.stopped = true; if (this.onend) this.onend(); }
  abort() { this.aborted = true; if (this.onend) this.onend(); }
  emitResult(text, isFinal) {
    const item = [{ transcript: text }];
    item.isFinal = !!isFinal;
    this.onresult({ results: [item], resultIndex: 0 });
  }
  emitError(error) { if (this.onerror) this.onerror({ error }); }
}
FakeRecognition.instances = [];

const doc = makeDoc();
const field = doc.createElement("textarea");
field.setAttribute("id", "rnRefText");
field.maxLength = 2000;
field.value = "sage walls";
doc.body.appendChild(field);

const form = doc.createElement("form");
let submitted = 0;
form.addEventListener("submit", ev => { submitted += 1; ev.preventDefault && ev.preventDefault(); });
doc.body.appendChild(form);

const win = {
  SpeechRecognition: FakeRecognition,
  webkitSpeechRecognition: undefined,
  MutationObserver: function () { this.observe = function () {}; this.disconnect = function () {}; },
  addEventListener() {},
  P2PVoice: null
};
win.window = win;
const ctx = {
  window: win,
  document: doc,
  MutationObserver: win.MutationObserver,
  Event: function (type, init) { this.type = type; this.bubbles = !!(init && init.bubbles); this.preventDefault = function () {}; this.stopPropagation = function () {}; },
  console
};
ctx.window.document = doc;
vm.runInNewContext(fs.readFileSync(process.argv[2], "utf8"), ctx);

const Voice = ctx.window.P2PVoice;
const wrap = field.parentNode;
const btn = wrap.querySelector(".p2p-voice-mic");
const status = wrap.querySelector(".p2p-voice-status");

function clickMic() {
  btn.dispatchEvent({ type: "click", preventDefault() {}, stopPropagation() {}, currentTarget: btn });
}

const report = { attached: !!(wrap && wrap.classList.contains("p2p-voice-field") && btn && status) };
report.label = (btn.querySelector(".p2p-voice-label") || {})._html || "";
clickMic();
const rec = FakeRecognition.instances[0];
report.started = !!(rec && rec.started && rec.lang === "en-US" && rec.interimResults === true);
report.listening = btn.classList.contains("listening") && status.textContent === Voice.messages.listen;
rec.emitResult("with brass pulls", false);
report.interim = field.value;
rec.emitResult("with brass pulls", true);
if (rec.onend) rec.onend();
report.after = field.value;
report.stoppedUi = !btn.classList.contains("listening");
report.submitted = submitted;

clickMic();
const rec2 = FakeRecognition.instances[1];
clickMic();
report.tapStop = rec2.stopped && !btn.classList.contains("listening");

clickMic();
const rec3 = FakeRecognition.instances[2];
rec3.emitError("not-allowed");
report.denied = status.textContent;

clickMic();
const rec4 = FakeRecognition.instances[3];
rec4.emitError("no-speech");
report.nospeech = status.textContent;

ctx.window.SpeechRecognition = undefined;
ctx.window.webkitSpeechRecognition = undefined;
clickMic();
report.unsupported = status.textContent;

Voice.unmount();
report.unmounted = FakeRecognition.instances.every(r => r.stopped || r.aborted || !r.started);

console.log(JSON.stringify(report));
"""


@pytest.mark.skipif(not NODE, reason="node is not installed")
def test_voice_component_behavior_with_mock_speech_engine(tmp_path):
    harness = tmp_path / "harness.js"
    harness.write_text(NODE_HARNESS, encoding="utf-8")
    res = subprocess.run([NODE, str(harness), str(FRONTEND / "p2p_voice.js")], capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, res.stderr
    report = json.loads(res.stdout)
    assert report["attached"] is True
    assert "Mic" in JS
    assert report["started"] is True
    assert report["listening"] is True
    assert report["interim"] == "sage walls with brass pulls"
    assert report["after"] == "sage walls with brass pulls"
    assert report["stoppedUi"] is True
    assert report["submitted"] == 0
    assert report["tapStop"] is True
    assert "Microphone permission was denied" in report["denied"]
    assert "No speech was detected" in report["nospeech"]
    assert "isn't available in this browser" in report["unsupported"]
    assert report["unmounted"] is True


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.mark.skipif(not CHROME or not NODE, reason="Chrome and node are required")
def test_voice_button_renders_on_plan2photo_prompt_fields(seeded, tmp_path, monkeypatch):
    monkeypatch.setenv("APP_MODE", "plan2photo")
    monkeypatch.setenv("PLAN2PHOTO_SIGNUP", "open")
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    port = _free_port()
    env = os.environ.copy()
    env.update({
        "APP_MODE": "plan2photo",
        "PLAN2PHOTO_SIGNUP": "open",
        "CONTRACTOR_OPS_AUTH_REQUIRED": "true",
        "CONTRACTOR_OPS_DATA_DIR": str(tmp_path),
        "CONTRACTOR_OPS_DATABASE_URL": f"sqlite:///{tmp_path / 'voice.db'}",
        "CONTRACTOR_OPS_TEMP_LOGIN_ROLLOUT": "false",
    })
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.api.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        base = f"http://127.0.0.1:{port}"
        for _ in range(80):
            try:
                import urllib.request
                urllib.request.urlopen(base + "/health", timeout=1)
                break
            except Exception:
                time.sleep(0.25)
        else:
            raise AssertionError("Plan2Photo server did not start")

        driver = tmp_path / "voice_chrome.js"
        driver.write_text(r"""
const { spawn } = require("node:child_process");
(async () => {
  const [,, chromeBin, base] = process.argv;
  const prof = require("node:fs").mkdtempSync(require("node:path").join(require("node:os").tmpdir(), "p2p-voice-"));
  const port = 9222 + Math.floor(Math.random() * 200);
  const chrome = spawn(chromeBin, ["--headless=new", "--no-sandbox", "--disable-gpu", "--user-data-dir=" + prof, "--remote-debugging-port=" + port, "about:blank"]);
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  let targets;
  for (let i = 0; i < 80; i++) { try { targets = await (await fetch("http://127.0.0.1:" + port + "/json")).json(); break; } catch { await sleep(250); } }
  if (!targets) { chrome.kill(); process.exit(3); }
  const page = targets.find(t => t.type === "page");
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise(r => ws.onopen = r);
  let id = 0; const pending = {};
  ws.onmessage = e => { const m = JSON.parse(e.data); if (m.id && pending[m.id]) { pending[m.id](m); delete pending[m.id]; } };
  const send = (method, params = {}) => new Promise(r => { const i = ++id; pending[i] = r; ws.send(JSON.stringify({ id: i, method, params })); });
  const ev = async expr => (await send("Runtime.evaluate", { expression: expr, awaitPromise: true, returnByValue: true })).result?.result?.value;
  await send("Page.enable");
  await send("Page.navigate", { url: base + "/try/simple" });
  const until = async (expr, ms) => { const t0 = Date.now(); let v; while (Date.now() - t0 < ms) { try { v = await ev(expr); if (v) return v; } catch (e) {} await sleep(200); } return v; };
  await until("document.readyState === 'complete' && !!document.querySelector('#instr')", 20000);
  await ev("document.getElementById('tph').click()");
  const ready = await until("!!document.querySelector('#instr') && !!document.querySelector('.p2p-voice-mic')", 10000);
  const info = await ev(`({
    mic: !!document.querySelector('#instr') && !!document.querySelector('.p2p-voice-field .p2p-voice-mic'),
    label: (document.querySelector('.p2p-voice-label') || {}).textContent || '',
    statusRole: (document.querySelector('.p2p-voice-status') || {}).getAttribute ? document.querySelector('.p2p-voice-status').getAttribute('role') : ''
  })`);
  console.log(JSON.stringify({ ready: !!ready, ...info }));
  ws.close(); chrome.kill();
})().catch(err => { console.error(err); process.exit(1); });
""", encoding="utf-8")
        out = subprocess.run([NODE, str(driver), CHROME, base], capture_output=True, text=True, timeout=60)
        assert out.returncode == 0, out.stderr
        info = json.loads(out.stdout.strip().splitlines()[-1])
        assert info["ready"] is True
        assert info["mic"] is True
        assert info["label"] == "Mic"
        assert info["statusRole"] == "status"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
