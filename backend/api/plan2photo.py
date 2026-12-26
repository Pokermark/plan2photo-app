"""v8.54.0: Plan2Photo(TM) as its own app - the same code base run as a separate Railway service with APP_MODE=plan2photo.

In that mode the service serves ONLY Rendering, Photo mode and Plan from photos, with its own sign-in, sign-up and password
reset pages, its own database (the service's own DATABASE_URL) and no Contractor Ops screens, Field app, company names or
logos. Accounts are tester or customer logins only; both use the tester rights (rendering endpoints and their own private
projects - see TESTER_ALLOWED in main.py). A customer is a tester login whose profile notes say "plan2photo:customer".

When APP_MODE is not "plan2photo" (the Contractor Ops service) nothing here changes any response: the middleware passes
every request straight through and the /signin, /signup, /reset, /terms and /v1/p2p routes answer 404.
"""
from __future__ import annotations

import logging
import os
import re
import secrets
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

log = logging.getLogger("plan2photo")
BRAND = "Plan2Photo\u2122"
FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"
ACCOUNT_ROLE = "tester"
KINDS = ("tester", "customer")
PUBLIC_PATHS = ("/signin", "/signup", "/reset", "/terms", "/privacy", "/health", "/favicon.ico", "/try")
ASSET_PREFIXES = ("/icons/", "/p2p-icons/", "/p2p-catalog/")
TEXT_TYPES = (".js", ".css", ".webmanifest", ".html")
BLOCKED_PREFIXES = ("/field", "/eula", "/docs", "/redoc", "/openapi.json", "/mcp", "/calhoun", "/launch")


def enabled() -> bool:
    return (os.environ.get("APP_MODE") or "").strip().lower() == "plan2photo"


def signup_cap() -> int:
    try:
        return max(0, int(os.environ.get("PLAN2PHOTO_SIGNUP_CAP", "3")))
    except ValueError:
        return 3


def signup_open() -> bool:
    # Closed (invite-only) unless PLAN2PHOTO_SIGNUP is set to "open". Until Mark decides, public sign-ups stay closed.
    return (os.environ.get("PLAN2PHOTO_SIGNUP", "") or "").strip().lower() == "open"


# ----------------------------------------------------------------------------- pages
CSS = """body{margin:0;font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#f6f2ea;color:#1b2333}
header{background:#002366;color:#fff;padding:14px 20px;font-weight:700;font-size:20px}
main{max-width:420px;margin:40px auto;padding:0 16px}
.card{background:#fff;border-radius:12px;padding:24px;box-shadow:0 2px 10px rgba(0,0,0,.08)}
h1{font-size:22px;margin:0 0 6px}p.sub{margin:0 0 18px;color:#555;font-size:14px}
label{display:block;font-size:14px;margin:12px 0 4px}input,select{width:100%;box-sizing:border-box;padding:10px;border:1px solid #ccc;border-radius:8px;font-size:16px}
button{margin-top:18px;width:100%;padding:12px;border:0;border-radius:8px;background:#002366;color:#fff;font-size:16px;font-weight:600;cursor:pointer}
.msg{margin-top:12px;font-size:14px;color:#a12}.ok{color:#176b2c}.links{margin-top:16px;font-size:14px;display:flex;justify-content:space-between}
a{color:#002366}footer{text-align:center;font-size:12px;color:#777;margin:28px 0}
.draft{background:#fff3cd;border:1px solid #e0c36a;padding:10px;border-radius:8px;margin-bottom:16px;font-weight:600}
.doc{max-width:760px;margin:30px auto;padding:0 16px;line-height:1.5}"""


def _page(title: str, body: str, script: str = "", wide: bool = False) -> str:
    return ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            f"<title>{escape(title)} - Plan2Photo</title><link rel=\"icon\" href=\"/p2p-icons/icon-192.png\"><link rel=\"apple-touch-icon\" href=\"/p2p-icons/apple-touch-180.png\"><link rel=\"manifest\" href=\"/p2p.webmanifest\"><meta name=\"theme-color\" content=\"#002366\"><script>if('serviceWorker' in navigator){{window.addEventListener('load',function(){{navigator.serviceWorker.register('/sw.js',{{scope:'/'}}).catch(function(){{}})}})}}</script><style>{CSS}</style></head><body>"
            f"<header>{BRAND}</header>{body}"
            "<footer>&copy; Plan2Photo &middot; <a href=\"/terms\">Terms (draft)</a> &middot; <a href=\"/privacy\">Privacy (draft)</a></footer>"
            f"<script>{script}</script></body></html>")


_JS_POST = """async function post(u,b){const r=await fetch(u,{method:"POST",credentials:"same-origin",headers:{"Content-Type":"application/json"},body:JSON.stringify(b)});const j=await r.json().catch(()=>({}));if(!r.ok)throw new Error(j.detail&&j.detail.message||j.detail||r.statusText);return j}
const $=s=>document.querySelector(s);function say(t,ok){const m=$("#msg");m.textContent=t;m.className="msg"+(ok?" ok":"")}"""

SIGNIN = _page("Sign in", """<main><div class="card"><h1>Sign in</h1><p class="sub">Turn plans and photos into finished pictures.</p>
<form id="f"><label>Email<input name="username" type="email" autocomplete="username" required></label>
<label>Password<input name="password" type="password" autocomplete="current-password" required></label>
<button type="submit">Sign in</button><div id="msg" class="msg" role="alert"></div></form>
<div class="links"><a href="/signup">Create an account</a><a href="/reset">Forgot password?</a></div><p class="sub" style="margin-top:14px">New here? <a href="/try">Try it free</a> - no account needed.</p></div></main>""",
               _JS_POST + """$("#f").addEventListener("submit",async e=>{e.preventDefault();const f=e.target;try{await post("/v1/auth/login",{username:f.username.value,password:f.password.value});location.href="/"}catch(x){say(x.message)}});""")

SIGNUP = _page("Create account", """<main><div class="card"><h1>Create your account</h1><p class="sub">Free to start. New accounts get a small number of renders each month.</p>
<form id="f"><label>Name<input name="name" autocomplete="name"></label><label>Email<input name="email" type="email" autocomplete="email" required></label>
<label>Password <small>(at least 8 characters)</small><input name="password" type="password" minlength="8" autocomplete="new-password" required></label>
<label><input name="agree" type="checkbox" required style="width:auto"> I agree to the <a href="/terms" target="_blank">Terms</a> and <a href="/privacy" target="_blank">Privacy Policy</a></label>
<button type="submit">Create account</button><div id="msg" class="msg" role="alert"></div></form>
<div class="links"><a href="/signin">I already have an account</a></div></div></main>""",
               _JS_POST + """$("#f").addEventListener("submit",async e=>{e.preventDefault();const f=e.target;try{await post("/v1/p2p/signup",{name:f.name.value,email:f.email.value,password:f.password.value});await post("/v1/auth/login",{username:f.email.value,password:f.password.value});location.href="/"}catch(x){say(x.message)}});""")

RESET = _page("Reset password", """<main><div class="card"><h1 id="t">Reset your password</h1>
<form id="ask"><p class="sub">Enter your email and we'll send you a link to set a new password.</p><label>Email<input name="email" type="email" required></label><button type="submit">Send reset link</button></form>
<form id="set" hidden><p class="sub" id="who"></p><label>New password<input name="password" type="password" minlength="8" autocomplete="new-password" required></label>
<label>Confirm password<input name="confirm" type="password" minlength="8" autocomplete="new-password" required></label><button type="submit">Set password &amp; sign in</button></form>
<div id="msg" class="msg" role="alert"></div><div class="links"><a href="/signin">Back to sign in</a></div></div></main>""",
              _JS_POST + """const tok=new URLSearchParams(location.search).get("token");
if(tok){$("#ask").hidden=true;$("#set").hidden=false;$("#t").textContent="Set a new password";fetch("/v1/auth/invite-info?token="+encodeURIComponent(tok)).then(r=>r.json()).then(j=>{if(j.valid===false){say("This link has expired or was already used.");$("#set").hidden=true}else $("#who").textContent=j.email||""}).catch(()=>{})}
$("#ask").addEventListener("submit",async e=>{e.preventDefault();try{const j=await post("/v1/p2p/reset-request",{email:e.target.email.value});say(j.message,true)}catch(x){say(x.message)}});
$("#set").addEventListener("submit",async e=>{e.preventDefault();const f=e.target;if(f.password.value!==f.confirm.value){say("The passwords don't match.");return}try{await post("/v1/auth/accept-invite",{token:tok,password:f.password.value});location.href="/welcome"}catch(x){say(x.message)}});""")

# v8.61.0: Welcome, install Plan2Photo screen shown after the one-time set-password link.
INSTALL_JS = r'''
window.__p2pInstall = null;
window.addEventListener('beforeinstallprompt', function (e) { e.preventDefault(); window.__p2pInstall = e; show(); });
window.addEventListener('appinstalled', function () { window.__p2pInstall = null; done(); });
function $(id) { return document.getElementById(id); }
function standalone() { return (window.matchMedia && window.matchMedia('(display-mode: standalone)').matches) || window.navigator.standalone === true; }
function done() { $('state').textContent = 'Plan2Photo is installed. Open it from your home screen or app list.'; $('install').hidden = true; $('steps').hidden = true; $('open').hidden = false; $('open').style.display = 'block'; }
function show() {
  var ua = navigator.userAgent || '';
  var ios = /iPhone|iPad|iPod/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1);
  var android = /Android/.test(ua);
  $('install').hidden = true; $('steps').hidden = true; $('open').hidden = true;
  if (standalone()) { done(); return; }
  if (window.__p2pInstall) { $('install').hidden = false; $('state').textContent = 'Tap Install to add Plan2Photo to this device.'; return; }
  $('steps').hidden = false;
  if (ios) { $('state').textContent = 'Add Plan2Photo to your Home Screen:'; $('steps').innerHTML = '<ol><li>Tap the <b>Share</b> button in Safari.</li><li>Tap <b>Add to Home Screen</b>.</li><li>Tap <b>Add</b>.</li></ol>'; }
  else if (android) { $('state').textContent = 'Install Plan2Photo from Chrome:'; $('steps').innerHTML = '<ol><li>Tap the <b>&#8942;</b> menu in Chrome.</li><li>Tap <b>Install app</b> or <b>Add to Home screen</b>.</li></ol>'; }
  else { $('state').textContent = 'Install Plan2Photo on this computer:'; $('steps').innerHTML = '<ol><li>In Chrome or Edge, click the <b>install icon</b> at the right end of the address bar.</li><li>Or open the browser menu and choose <b>Install Plan2Photo</b>.</li></ol>'; }
}
$('install').addEventListener('click', async function () {
  var p = window.__p2pInstall; if (!p) { show(); return; }
  p.prompt();
  try { var r = await p.userChoice; if (r && r.outcome === 'accepted') done(); else show(); } catch (e) {}
  window.__p2pInstall = null;
});
show(); setTimeout(show, 1500);
'''

INSTALL = _page('Welcome', '''<main><div class="card" id="installCard"><img src="/p2p-icons/icon-192.png" alt="" width="84" height="84" style="display:block;margin:0 auto 10px">
<h1>Welcome, install Plan2Photo&#8482;</h1><p class="sub" id="state">You're signed in. Install the app so it opens from your home screen or desktop.</p>
<button id="install" hidden style="font-size:1.2rem;padding:14px 18px;width:100%">Install Plan2Photo</button>
<div id="steps" hidden></div>
<a id="open" href="/" hidden style="text-align:center;padding:12px;background:#002366;color:#fff;border-radius:8px;text-decoration:none">Open app</a>
<div class="links"><a href="/" id="continueBrowser">Continue in browser</a></div></div></main>''', INSTALL_JS)

LOCKED = _page("No access", """<main><div class="card"><h1>This sign-in can't use Plan2Photo</h1><p class="sub">Only Plan2Photo accounts can sign in here.</p>
<button id="out">Sign out</button></div></main>""",
               """document.getElementById("out").onclick=function(){fetch("/v1/auth/logout",{method:"POST",credentials:"same-origin"}).then(function(){location.href="/signin"})};""")

DRAFT_NOTE = ("<div class=\"draft\">DRAFT for Mark's review - not legal advice and not yet in effect. "
              "Names, contact details, governing law and dates must be confirmed before launch.</div>")

TERMS_BODY = """<h1>Plan2Photo&#8482; Terms of Service</h1><p><em>Draft - effective date to be set.</em></p>
<h2>1. The service</h2><p>Plan2Photo turns floor plans, sketches and photos you upload into rendered or edited pictures ("Outputs"). It uses AI image models; Outputs are illustrations, not construction documents, surveys or appraisals.</p>
<h2>2. Your account</h2><p>You must give a working email address and keep your password private. You are responsible for activity on your account. One person per account. We may suspend accounts that break these terms.</p>
<h2>3. Your uploads</h2><p>You keep all rights to what you upload. You confirm you have the right to upload it (for example, you own the photo or the owner allows it). You give us a limited license to store and process your uploads only to provide the service to you.</p>
<h2>4. Outputs</h2><p>You may use Outputs for your own personal or business purposes, including listings and client presentations. If you use an edited photo of a real property in a listing, follow your local listing rules (many require a "virtually staged" label). Outputs may contain errors in windows, doors, sizes or materials - check them before relying on them.</p>
<h2>5. Acceptable use</h2><p>Do not upload unlawful content, content you have no right to use, or images of people without their consent. Do not try to break, overload or reverse-engineer the service, or share your account.</p>
<h2>6. Plans, limits and payment</h2><p>Accounts have a monthly render allowance shown in the app. Paid plans, if offered, will be described before you buy. [Pricing and refund terms to be decided.]</p>
<h2>7. Availability</h2><p>The service is provided "as is" and may change or be unavailable at times. We are not liable for indirect or consequential losses; our total liability is limited to the amount you paid in the last 12 months. [Liability wording to be reviewed.]</p>
<h2>8. Ending your account</h2><p>You can stop using the service at any time and ask us to delete your account. We may end the service with notice.</p>
<h2>9. Changes</h2><p>We may update these terms; we will show the new effective date and tell you of material changes.</p>
<h2>10. Contact and governing law</h2><p>[Contact email, business name and governing law to be decided.]</p>"""

PRIVACY_BODY = """<h1>Plan2Photo&#8482; Privacy Policy</h1><p><em>Draft - effective date to be set.</em></p>
<h2>What we collect</h2><ul><li>Account details: your name, email address and a protected (hashed) password.</li><li>What you upload: plans, sketches, photos and instructions, and the pictures we make from them.</li><li>Usage: renders made, monthly allowance used, sign-in times and basic technical logs (browser type, IP address) for security.</li></ul>
<h2>How we use it</h2><p>To run your account, make your pictures, keep the service secure, count your monthly allowance and answer support requests. We do not sell your personal information.</p>
<h2>Who processes it</h2><p>Your uploads are sent to AI processing providers only to make your pictures (currently an image-model host and an AI vision provider that checks results). The service is hosted with a cloud hosting provider. [Provider names to be listed before launch.]</p>
<h2>Who can see your projects</h2><p>Your projects and pictures are private to your account. Other users cannot see them.</p>
<h2>How long we keep it</h2><p>While your account is open. When you delete your account or ask us to, we delete your uploads and pictures within [30] days, except where the law requires us to keep records.</p>
<h2>Your choices</h2><p>You can view and download your pictures in the app, and ask us to correct or delete your information.</p>
<h2>Security</h2><p>Passwords are stored hashed, connections use HTTPS, and access to stored data is limited.</p>
<h2>Children</h2><p>The service is not for children under 13.</p>
<h2>Changes and contact</h2><p>We will post changes here with a new effective date. [Contact email to be decided.]</p>"""


def legal_page(which: str) -> str:
    body = TERMS_BODY if which == "terms" else PRIVACY_BODY
    return _page("Terms" if which == "terms" else "Privacy", f"<div class=\"doc\">{DRAFT_NOTE}{body}</div>")


# ----------------------------------------------------------------------------- main app page
_BRAND_RE = re.compile(r"Contractor\s+Ops", re.I)


def main_page() -> str:
    from . import main as _main
    html = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
    html = _main._outside_index(html)
    html = _BRAND_RE.sub("Plan2Photo\u2122", html)
    html = html.replace('href="/manifest.webmanifest"', 'href="/p2p.webmanifest"')
    html = html.replace('href="/icons/icon-192.png"', 'href="/p2p-icons/apple-touch-180.png"')
    html = html.replace('href="/icons/icon-512.png"', 'href="/p2p-icons/icon-512.png"')
    # Plan2Photo accounts all have the "tester" role; customer accounts are labelled "Customer" on the chip.
    polish = BADGE_JS + '<script src="/p2p_polish.js"></script>' + '<link rel="stylesheet" href="/p2p_catalog.css"><script src="/p2p_catalog.js"></script><link rel="stylesheet" href="/p2p_assistant.css"><link rel="stylesheet" href="/p2p_voice_pick.css"><script src="/p2p_voice_pick.js"></script><script src="/p2p_assistant.js"></script>' + '<link rel="stylesheet" href="/p2p_voice.css"><script src="/p2p_voice.js"></script>'   # v8.61.0: tester polish (Plan2Photo only); Push-to-Talk on prompt fields
    html = html.replace("</body>", polish + "</body>", 1) if "</body>" in html else html + polish
    return html


BADGE_JS = """<script>(function(){function fix(){var c=document.getElementById("userChip");if(!c)return;var s=c.querySelector("small");
if(!s||s.textContent.trim()!=="tester")return;fetch("/v1/p2p/me",{credentials:"same-origin"}).then(function(r){return r.ok?r.json():null;}).then(function(j){
if(j&&j.kind){s.textContent=j.kind==="customer"?"Customer":"Tester";}}).catch(function(){});}
document.addEventListener("DOMContentLoaded",function(){var c=document.getElementById("userChip");if(c&&window.MutationObserver){new MutationObserver(fix).observe(c,{childList:true,subtree:true,characterData:true});}fix();setTimeout(fix,1500);});})();</script>"""


def neutral_asset(path: str) -> Optional[str]:
    from . import main as _main
    f = (FRONTEND_DIR / path.lstrip("/")).resolve()
    if FRONTEND_DIR.resolve() not in f.parents or not f.is_file():
        return None
    return _BRAND_RE.sub("Plan2Photo", _main._neutral_text(f.read_text(encoding="utf-8")))


SIGNUP_CLOSED = _page("Sign-up by invitation", """<main><div class="card"><h1>Plan2Photo&#8482; is invite-only right now</h1>
<p class="sub">New accounts are created by invitation. If you were invited, use the link in your invitation to set your password.</p>
<div class="links"><a href="/signin">I already have an account</a></div></div></main>""")


MANIFEST = '{"id":"/","name":"Plan2Photo","short_name":"Plan2Photo","description":"Turn plans, sketches and photos into finished pictures.","start_url":"/?source=pwa","scope":"/","display":"standalone","orientation":"any","background_color":"#F6F2EA","theme_color":"#002366","lang":"en","icons":[{"src":"/p2p-icons/icon-192.png","sizes":"192x192","type":"image/png","purpose":"any"},{"src":"/p2p-icons/icon-512.png","sizes":"512x512","type":"image/png","purpose":"any"},{"src":"/p2p-icons/maskable-512.png","sizes":"512x512","type":"image/png","purpose":"maskable"}]}'


def _principal(request: Request):
    from .. import auth
    from ..database import SessionLocal
    token = request.cookies.get(auth.SESSION_COOKIE)
    if not token:
        h = request.headers.get("authorization") or ""
        token = h[7:].strip() if h.lower().startswith("bearer ") else None
    if not token:
        return None
    db = SessionLocal()
    try:
        return auth.principal_from_token(db, token)
    except Exception:
        return None
    finally:
        db.close()


def _html(body: str, status: int = 200) -> Response:
    return HTMLResponse(body, status_code=status, headers={"Cache-Control": "no-store"})


async def middleware(request: Request, call_next):
    if not enabled():
        return await call_next(request)
    path = request.url.path
    if path.startswith("/v1/"):
        if path.startswith(("/v1/auth/", "/v1/p2p/")):
            return await call_next(request)
        from . import try_guest as _tg   # v8.71.0: free-try guest safeguards
        guarded = await _tg.guard(request, call_next)
        if guarded is not None:
            return guarded
        pr = _principal(request)
        if pr is None or getattr(pr, "role", "") != ACCOUNT_ROLE:
            return Response('{"detail":"Plan2Photo accounts only"}', status_code=403 if pr else 401, media_type="application/json")
        return await call_next(request)
    if request.method not in ("GET", "HEAD"):
        return Response(status_code=405)
    if path in ("/signin", "/signin/"):
        if signup_open():
            return _html(SIGNIN)
        # Sign-ups closed (invite-only): no "Create an account" link.
        return _html(SIGNIN.replace('<a href="/signup">Create an account</a>', "", 1))
    if path in ("/signup", "/signup/"):
        return _html(SIGNUP if signup_open() else SIGNUP_CLOSED)
    if path in ("/reset", "/reset/"):
        return _html(RESET)
    if path in ("/terms", "/privacy"):
        return _html(legal_page(path.strip("/")))
    if path == "/health":
        return await call_next(request)
    if path in ("/try", "/try/"):
        # v8.71.0: "Try it free" opens the FULL Plan2Photo app for a hidden guest login, in preview mode (see api/try_guest.py).
        from . import try_guest as _tg
        return _tg.open_try(request)
    if path in ("/try/simple", "/try/simple/"):
        from . import try_free as _try
        _dk, _ik, cookie = _try.visitor(request)
        return _try.set_cookie(_html(_try.page()), cookie)
    if path in ("/p2p_voice.js", "/p2p_voice.css"):
        # Public so the /try/simple photo prompt can load Push-to-Talk without an account.
        f = FRONTEND_DIR / path.lstrip("/")
        if not f.is_file():
            return Response(status_code=404)
        body = f.read_text(encoding="utf-8")
        mt = "text/css" if path.endswith(".css") else "application/javascript"
        return Response(body, media_type=mt, headers={"Cache-Control": "no-cache"})
    if path.startswith("/v1/") or request.method in ("GET", "HEAD", "POST", "PATCH", "PUT", "DELETE"):
        from . import try_guest as _tg
        guarded = await _tg.guard(request, call_next)
        if guarded is not None:
            return guarded
    if path == "/p2p.webmanifest":
        return Response(MANIFEST, media_type="application/manifest+json")
    if path == "/sw.js":
        # v8.61.0: Plan2Photo's own service worker (installable PWA). Never the Contractor Ops worker.
        return Response(SERVICE_WORKER, media_type="application/javascript",
                        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})
    if path.startswith(BLOCKED_PREFIXES) or path in ("/field-sw.js", "/manifest.webmanifest"):
        return Response("Not found", status_code=404, media_type="text/plain")
    if path.startswith(ASSET_PREFIXES):
        return await call_next(request)
    pr = _principal(request)
    if pr is None:
        if path in ("/", "/index.html"):
            return RedirectResponse("/signin", status_code=302)
        if path in ("/welcome", "/welcome/"):
            return RedirectResponse("/signin", status_code=302)
        if path.endswith(TEXT_TYPES):
            return Response("Sign in first", status_code=401, media_type="text/plain")
        return Response(status_code=404)
    if getattr(pr, "role", "") != ACCOUNT_ROLE:
        return _html(LOCKED, 403)
    if path in ("/welcome", "/welcome/"):
        return _html(INSTALL)
    if path in ("/", "/index.html"):
        return _html(main_page())
    if path.endswith(TEXT_TYPES):
        body = neutral_asset(path)
        if body is None:
            return Response(status_code=404)
        mt = "text/css" if path.endswith(".css") else ("text/html" if path.endswith(".html") else "application/javascript")
        return Response(body, media_type=mt, headers={"Cache-Control": "no-cache"})
    return await call_next(request)


# ----------------------------------------------------------------------------- API
def _p2p_only() -> None:
    """The /v1/p2p routes exist only on the Plan2Photo service; Contractor Ops refuses them."""
    if not enabled():
        raise HTTPException(403, "Not available in this app")


router = APIRouter(prefix="/v1/p2p", tags=["plan2photo"], include_in_schema=False, dependencies=[Depends(_p2p_only)])


@router.get("/catalog")
def get_visual_catalog(category: Optional[str] = None, subcategory: Optional[str] = None, scene: Optional[str] = None, q: Optional[str] = None):
    """Visual Asset Catalog metadata and thumbnail paths (available on Plan2Photo and /try)."""
    from ..services import p2p_catalog as _cat
    return _cat.get_catalog(category=category, subcategory=subcategory, scene=scene, q=q)


class CurationCollectionBody(BaseModel):
    id: str = ""
    name: str = ""
    builtin: bool = False
    item_ids: list[str] = Field(default_factory=list)


class CurationBody(BaseModel):
    favorites: list[str] = Field(default_factory=list)
    collections: list[CurationCollectionBody] = Field(default_factory=list)


def _curation_user(request: Request):
    """Signed-in Plan2Photo account. 401 with no session, 403 for any other login. Guests count."""
    p = _principal(request)
    if p is None or getattr(p, "kind", "") != "user" or not getattr(p, "user_id", None):
        raise HTTPException(401, "Sign in")
    if getattr(p, "role", "") != ACCOUNT_ROLE:
        raise HTTPException(403, "Plan2Photo accounts only")
    return p


@router.get("/curation")
def get_curation(request: Request):
    """Favorites and room boards for the signed-in account. 401 when there is no session (use localStorage)."""
    p = _curation_user(request)
    from ..database import SessionLocal
    from ..services import p2p_curation as cur
    db = SessionLocal()
    try:
        return cur.public_view(p.user_id, cur.load(db, p.user_id))
    finally:
        db.close()


@router.put("/curation")
def put_curation(body: CurationBody, request: Request):
    """Replace the signed-in account's favorites and room boards. 401 when signed out."""
    p = _curation_user(request)
    from ..database import SessionLocal
    from ..services import p2p_curation as cur
    db = SessionLocal()
    try:
        saved = cur.save(db, p.user_id, p.company_id, body.model_dump())
        db.commit()
        return cur.public_view(p.user_id, saved)
    finally:
        db.close()


class SignupBody(BaseModel):
    email: str = Field(min_length=5, max_length=200)
    password: str = Field(min_length=8, max_length=200)
    name: str = Field(default="", max_length=120)


class ResetBody(BaseModel):
    email: str = Field(min_length=3, max_length=200)


def _need_mode():
    if not enabled():
        raise HTTPException(404, "Not found")


def account_company(db):
    """The Plan2Photo service has its own database; its accounts belong to one 'Plan2Photo' company row."""
    from .. import models as m
    c = db.scalar(select(m.Company).where(m.Company.name == "Plan2Photo"))
    if c is None:
        c = db.scalar(select(m.Company).order_by(m.Company.id))
    if c is None:
        c = m.Company(name="Plan2Photo", state="MS", settings={})
        db.add(c)
        db.flush()
    return c


def create_account(db, *, email: str, password: Optional[str], name: str = "", kind: str = "customer",
                   monthly_cap: Optional[int] = None, password_hash: Optional[str] = None, actor: str = "plan2photo signup"):
    """One tester or customer login (tester rights). password_hash is for the migration (keeps the same password)."""
    from .. import auth
    from .. import models as m
    if kind not in KINDS:
        raise ValueError("kind must be tester or customer")
    c = account_company(db)
    uname = (email or "").strip().lower()
    if db.scalar(select(m.UserAccount).where(m.UserAccount.username == uname)) is not None:
        raise ValueError("An account with that email already exists")
    u = auth.create_user(db, c.id, username=uname, password=password or secrets.token_urlsafe(18), role=ACCOUNT_ROLE,
                         display_name=name or "", actor=actor, channel="web")
    if password_hash:
        u.password_hash = password_hash
    u.must_change_credentials = False
    cap = signup_cap() if monthly_cap is None else int(monthly_cap)
    db.add(m.TesterProfile(user_id=u.id, company_id=c.id, monthly_cap=cap, notes="plan2photo:" + kind, created_by=actor[:120]))
    db.flush()
    return u


@router.post("/signup", status_code=201, summary="Plan2Photo: create a customer account (APP_MODE=plan2photo only)")
def signup(body: SignupBody):
    _need_mode()
    if not signup_open():
        raise HTTPException(403, "Sign-ups are closed right now")
    from ..database import SessionLocal
    db = SessionLocal()
    try:
        try:
            u = create_account(db, email=body.email, password=body.password, name=body.name, kind="customer")
        except ValueError as exc:
            raise HTTPException(409 if "exists" in str(exc) else 422, str(exc))
        except Exception as exc:                     # password policy and email checks raise their own errors
            raise HTTPException(422, str(exc))
        db.commit()
        return {"ok": True, "email": u.username, "kind": "customer", "monthly_cap": signup_cap()}
    finally:
        db.close()


@router.get("/me", summary="Plan2Photo: the signed-in account's kind (customer or tester)")
def p2p_me(request: Request):
    p = _principal(request)
    if p is None:
        raise HTTPException(401, "Sign in")
    if getattr(p, "role", "") != ACCOUNT_ROLE:
        raise HTTPException(403, "Plan2Photo accounts only")
    from ..database import SessionLocal
    from .. import models as m
    db = SessionLocal()
    try:
        uid = getattr(p, "user_id", None) or getattr(p, "id", None)
        prof = db.query(m.TesterProfile).filter(m.TesterProfile.user_id == uid).first() if uid is not None else None
        notes = (getattr(prof, "notes", "") or "") if prof is not None else ""
        return {"kind": "customer" if notes.startswith("plan2photo:customer") else "tester"}
    finally:
        db.close()


@router.post("/reset-request", summary="Plan2Photo: ask for a password reset link (same answer whether or not the email exists)")
def reset_request(body: ResetBody):
    _need_mode()
    from .. import models as m
    from ..database import SessionLocal
    from ..services import invites as inv_svc
    msg = "If that email has an account, a reset link is on its way."
    db = SessionLocal()
    try:
        u = db.scalar(select(m.UserAccount).where(m.UserAccount.username == body.email.strip().lower()))
        if u is not None and u.role == ACCOUNT_ROLE and u.active:
            token = secrets.token_urlsafe(32)
            db.add(m.UserInvite(company_id=u.company_id, user_id=u.id, email=u.username, display_name=u.display_name or "",
                                role=u.role, kind="reset", token_hash=inv_svc.hash_token(token), assigned_job_ids_json="[]",
                                vendor_name="", created_by_user_id=None,
                                expires_at=datetime.now(timezone.utc) + inv_svc.invite_ttl()))
            db.commit()
            # Email delivery is not set up yet (Mark decides the sender). The link is never logged or returned.
            log.info("plan2photo reset link created for an account; email delivery not configured")
        return {"ok": True, "message": msg, "email_delivery": "not configured"}
    finally:
        db.close()

# ----------------------------------------------------------------------------- v8.59.0: staff invites (server-to-server from Contractor Ops)
import hmac as _hmac


def _internal_secret() -> str:
    return (os.environ.get("PLAN2PHOTO_INTERNAL_SECRET") or "").strip()


def _check_internal(request: Request) -> None:
    """Only the Contractor Ops server, holding the shared PLAN2PHOTO_INTERNAL_SECRET, may call the internal routes."""
    _need_mode()
    want = _internal_secret()
    got = (request.headers.get("x-plan2photo-internal") or "").strip()
    if not want or not got or not _hmac.compare_digest(want.encode(), got.encode()):
        raise HTTPException(403, "Not allowed")


def _kind_of(prof) -> str:
    notes = (getattr(prof, "notes", "") or "") if prof is not None else ""
    return "customer" if notes.startswith("plan2photo:customer") else "tester"


def _account_rows(db) -> list[dict]:
    from .. import models as m
    out = []
    for prof in db.scalars(select(m.TesterProfile)).all():
        if not (prof.notes or "").startswith("plan2photo:") or (prof.notes or "").startswith("plan2photo:tryguest"):
            continue   # v8.71.0: hidden free-try guest logins are not accounts
        u = db.get(m.UserAccount, prof.user_id)
        if u is None:
            continue
        pending = db.scalar(select(m.UserInvite).where(m.UserInvite.user_id == u.id, m.UserInvite.used_at.is_(None))
                            .order_by(m.UserInvite.id.desc()))
        out.append({"id": u.id, "email": u.username, "name": u.display_name or "", "kind": _kind_of(prof),
                    "active": bool(u.active), "monthly_cap": prof.monthly_cap,
                    "password_set": pending is None, "created_at": str(prof.created_at or "")[:19]})
    return sorted(out, key=lambda r: r["email"])


def _new_set_password_link(db, u, actor: str) -> str:
    from .. import models as m
    from ..services import invites as inv_svc
    for old in db.scalars(select(m.UserInvite).where(m.UserInvite.user_id == u.id, m.UserInvite.used_at.is_(None))).all():
        old.used_at = datetime.now(timezone.utc)          # older links stop working; only the newest one is valid
    token = secrets.token_urlsafe(32)
    db.add(m.UserInvite(company_id=u.company_id, user_id=u.id, email=u.username, display_name=u.display_name or "",
                        role=u.role, kind="reset", token_hash=inv_svc.hash_token(token), assigned_job_ids_json="[]",
                        vendor_name="", created_by_user_id=None,
                        expires_at=datetime.now(timezone.utc) + inv_svc.invite_ttl()))
    return "/reset?token=" + token


class InternalInviteBody(BaseModel):
    email: str = Field(min_length=5, max_length=200)
    kind: str = Field(default="customer", max_length=20)
    monthly_cap: int = Field(default=3, ge=0, le=10000)
    name: str = Field(default="", max_length=120)
    actor: str = Field(default="", max_length=120)


class InternalActiveBody(BaseModel):
    active: bool


@router.post("/internal/invite", status_code=201, include_in_schema=False)
def internal_invite(body: InternalInviteBody, request: Request):
    _check_internal(request)
    from ..database import SessionLocal
    db = SessionLocal()
    try:
        try:
            u = create_account(db, email=body.email, password=None, name=body.name, kind=body.kind,
                               monthly_cap=body.monthly_cap, actor=("invite by " + (body.actor or "staff"))[:120])
        except ValueError as exc:
            raise HTTPException(409 if "exists" in str(exc) else 422, str(exc))
        except Exception as exc:
            raise HTTPException(422, str(exc))
        path = _new_set_password_link(db, u, body.actor)
        db.commit()
        return {"ok": True, "id": u.id, "email": u.username, "kind": body.kind, "monthly_cap": body.monthly_cap,
                "set_password_path": path}
    finally:
        db.close()


@router.post("/internal/accounts/{user_id}/link", include_in_schema=False)
def internal_new_link(user_id: int, request: Request):
    _check_internal(request)
    from .. import models as m
    from ..database import SessionLocal
    db = SessionLocal()
    try:
        u = db.get(m.UserAccount, user_id)
        if u is None or u.role != ACCOUNT_ROLE:
            raise HTTPException(404, "No such Plan2Photo account")
        path = _new_set_password_link(db, u, "")
        db.commit()
        return {"ok": True, "email": u.username, "set_password_path": path}
    finally:
        db.close()


@router.get("/internal/accounts", include_in_schema=False)
def internal_accounts(request: Request):
    _check_internal(request)
    from ..database import SessionLocal
    db = SessionLocal()
    try:
        return {"accounts": _account_rows(db)}
    finally:
        db.close()


@router.post("/internal/accounts/{user_id}/active", include_in_schema=False)
def internal_set_active(user_id: int, body: InternalActiveBody, request: Request):
    _check_internal(request)
    from .. import models as m
    from ..database import SessionLocal
    db = SessionLocal()
    try:
        u = db.get(m.UserAccount, user_id)
        if u is None or u.role != ACCOUNT_ROLE:
            raise HTTPException(404, "No such Plan2Photo account")
        u.active = bool(body.active)
        db.commit()
        return {"ok": True, "id": u.id, "email": u.username, "active": bool(u.active)}
    finally:
        db.close()


# ---- Contractor Ops side: staff-only screens call these; they call the Plan2Photo service server-to-server.
STAFF_ROLES = ("owner", "pm", "bookkeeper", "superintendent")
staff_router = APIRouter(prefix="/v1/plan2photo-admin", tags=["plan2photo"], include_in_schema=False)


def _staff_only(request: Request):
    from .main import principal_dep
    if enabled():
        raise HTTPException(404, "Not found")
    p = _principal(request)
    if p is None:
        raise HTTPException(401, "Sign in")
    if getattr(p, "role", "") not in STAFF_ROLES or getattr(p, "field_only", False):
        raise HTTPException(403, "Only Contractor Ops staff can manage Plan2Photo accounts")
    return p


def _p2p_call(method: str, path: str, payload: Optional[dict] = None) -> dict:
    import json
    import urllib.error
    import urllib.request
    base = (os.environ.get("PLAN2PHOTO_SERVICE_URL") or "").strip().rstrip("/")
    secret = _internal_secret()
    if not base or not secret:
        raise HTTPException(503, "Plan2Photo invites are not set up on this server (PLAN2PHOTO_SERVICE_URL / PLAN2PHOTO_INTERNAL_SECRET)")
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers={"X-Plan2Photo-Internal": secret, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode()).get("detail")
        except Exception:
            detail = None
        raise HTTPException(exc.code if exc.code in (404, 409, 422) else 502, detail or "Plan2Photo service error")
    except Exception:
        raise HTTPException(502, "Could not reach the Plan2Photo service")


def _full_link(path: str) -> str:
    base = (os.environ.get("PLAN2PHOTO_SERVICE_URL") or "").strip().rstrip("/")
    return base + path


class StaffInviteBody(BaseModel):
    email: str = Field(min_length=5, max_length=200)
    kind: str = Field(default="customer", max_length=20)
    monthly_cap: int = Field(default=3, ge=0, le=10000)
    name: str = Field(default="", max_length=120)
    confirm: bool = False


class StaffConfirmBody(BaseModel):
    confirm: bool = False


class StaffActiveBody(BaseModel):
    active: bool
    confirm: bool = False


def _need_confirm(flag: bool) -> None:
    if not flag:
        raise HTTPException(400, "Please confirm this action first")


@staff_router.get("/accounts")
def staff_accounts(request: Request):
    _staff_only(request)
    return _p2p_call("GET", "/v1/p2p/internal/accounts")


@staff_router.post("/invite", status_code=201)
def staff_invite(body: StaffInviteBody, request: Request):
    p = _staff_only(request)
    _need_confirm(body.confirm)
    if body.kind not in KINDS:
        raise HTTPException(422, "Type must be tester or customer")
    actor = getattr(p, "username", "") or getattr(p, "display_name", "") or p.role
    d = _p2p_call("POST", "/v1/p2p/internal/invite", {"email": body.email, "kind": body.kind, "monthly_cap": body.monthly_cap,
                                                     "name": body.name, "actor": actor})
    d["set_password_url"] = _full_link(d.pop("set_password_path", ""))
    d["emailed"] = False
    return d


@staff_router.post("/accounts/{user_id}/link")
def staff_new_link(user_id: int, body: StaffConfirmBody, request: Request):
    _staff_only(request)
    _need_confirm(body.confirm)
    d = _p2p_call("POST", "/v1/p2p/internal/accounts/%d/link" % user_id, {})
    d["set_password_url"] = _full_link(d.pop("set_password_path", ""))
    return d


@staff_router.post("/accounts/{user_id}/active")
def staff_set_active(user_id: int, body: StaffActiveBody, request: Request):
    _staff_only(request)
    _need_confirm(body.confirm)
    return _p2p_call("POST", "/v1/p2p/internal/accounts/%d/active" % user_id, {"active": body.active})


# v8.61.0: Plan2Photo service worker - network first, small cache of the app's own static files for offline launch.
SERVICE_WORKER = """const CACHE = "plan2photo-v1";
const SHELL = ["/p2p.webmanifest", "/p2p-icons/icon-192.png", "/p2p-icons/icon-512.png"];
self.addEventListener("install", e => { e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).catch(() => {})); self.skipWaiting(); });
self.addEventListener("activate", e => { e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim())); });
self.addEventListener("fetch", e => {
  const req = e.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin || url.pathname.startsWith("/v1/")) return;
  e.respondWith(fetch(req).then(res => {
    if (res && res.ok && (SHELL.includes(url.pathname) || /\\.(js|css|png)$/.test(url.pathname))) {
      const copy = res.clone(); caches.open(CACHE).then(c => c.put(req, copy)).catch(() => {});
    }
    return res;
  }).catch(() => caches.match(req).then(hit => hit || (req.mode === "navigate" ? caches.match("/") : undefined)).then(hit => hit || Response.error())));
});
"""
