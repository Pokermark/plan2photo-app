"""v8.71.0 Plan2Photo free try with the full app: /try opens the real Plan2Photo app for a hidden guest login,
with the free safeguards (see services/try_guest.py)."""
from __future__ import annotations

import json
import re
from typing import Optional

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from ..database import SessionLocal
from ..services import try_free as tf
from ..services import try_guest as gs
from . import try_free as try_api

GUEST_COOKIE = "p2p_try_guest"

BANNER = """<div id="p2pFreeBar" style="position:sticky;top:0;z-index:9999;background:#fff;border-bottom:3px solid #002366;padding:10px 16px;font:15px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;color:#1b2333">
<strong>Free preview:</strong> try every feature of the full Plan2Photo&trade; app with no account. Free previews are lower resolution (960&times;540 for 3D renderings, up to 960 pixels on the long side for photo edits), while full-resolution 3D finals in the app are 1920&times;1080. They are watermarked, have no download or save button, and are deleted after 24 hours. Full-resolution finals and custom render requests handled by our team aren't part of the free preview. <a href="__WAITLIST__" style="color:#002366;font-weight:700">Join the waiting list for release</a> to get full-quality, unwatermarked renderings you can keep.
</div>
<script>(function(){
var WL=__WLJSON__;
function hide(){
  document.querySelectorAll('a[href*="download=1"], a.btnlink[href*="/image"], [data-rn="approve"], #pmFull, #pmSave, a[href*="export.json"]').forEach(function(e){e.style.display="none";});
  // v8.71.1: guests cannot make finals or download, so the on-screen help must not tell them to
  var FIX=[["If you like it, Approve & make Final.","Look at it as a free, watermarked preview."],
    [", with a Download button on each picture."," (free previews can't be downloaded or saved)."],
    ["look at it, then Approve & make Final (Full HD). A final only runs from an approved draft.","and look at the result as a free, watermarked preview. Free previews are lower resolution and watermarked; final, full-resolution pictures are not part of the free preview."],
    ["Make Draft, then Approve for the final","Make Draft, then look at it"]];
  var w=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT,null), n, nodes=[];
  while((n=w.nextNode())) nodes.push(n);
  nodes.forEach(function(t){ var v=t.nodeValue; FIX.forEach(function(f){ if(v.indexOf(f[0])>-1) v=v.split(f[0]).join(f[1]); }); if(v!==t.nodeValue) t.nodeValue=v; });
  document.querySelectorAll('a[href]').forEach(function(a){ if(/download/i.test(a.textContent||"") && /\\/(image|plan\\.|grid\\.png)/.test(a.getAttribute("href")||"")) a.style.display="none"; });
}
document.addEventListener("DOMContentLoaded",function(){ hide(); new MutationObserver(hide).observe(document.body,{childList:true,subtree:true}); });
document.addEventListener("contextmenu",function(e){ if(e.target && e.target.tagName==="IMG") e.preventDefault(); });
document.addEventListener("dragstart",function(e){ if(e.target && e.target.tagName==="IMG") e.preventDefault(); });
var of=window.fetch;
window.fetch=function(input, init){
  return of.apply(this, arguments).then(function(r){
    if(r.status===429 || r.status===403){ try{ r.clone().json().then(function(j){ if(j && j.free_try){ alert(j.detail); } }).catch(function(){}); }catch(e){} }
    return r; });
};
})();</script>"""


def _cookie_val(device_id: str) -> str:
    return device_id


async def _body(response) -> bytes:
    chunks = []
    async for c in response.body_iterator:
        chunks.append(c if isinstance(c, bytes) else c.encode())
    return b"".join(chunks)


def _limit_response(e: tf.LimitReached) -> Response:
    return JSONResponse({"detail": str(e), "reason": e.reason, "free_try": True, "waitlist_url": tf.waitlist_url()}, status_code=429)


def _deny(msg: str, code: int = 403) -> Response:
    return JSONResponse({"detail": msg, "free_try": True, "waitlist_url": tf.waitlist_url()}, status_code=code)


def _guest_user_for_request(request: Request) -> Optional[int]:
    """The guest user id if this request's session belongs to a free-try guest."""
    from .. import auth
    token = request.cookies.get(auth.SESSION_COOKIE)
    if not token or not request.cookies.get(GUEST_COOKIE):
        return None
    db = SessionLocal()
    try:
        p = auth.principal_from_token(db, token)
        if p is None or not gs.is_guest_user(db, getattr(p, "user_id", None)):
            return None
        return int(p.user_id)
    except Exception:
        return None
    finally:
        db.close()


def _device_keys(request: Request) -> tuple[str, str]:
    dev = (request.cookies.get(try_api.COOKIE) or "").strip()
    return tf.hash_key("dev", dev), tf.hash_key("ip", try_api.client_ip(request))


def _reserve(request: Request, user_id: int, n: int) -> Optional[Response]:
    dk, ik = _device_keys(request)
    db = SessionLocal()
    try:
        gs.reserve(db, dk, ik, user_id, n)
        return None
    except tf.LimitReached as e:
        return _limit_response(e)
    finally:
        db.close()


def _refund(request: Request, n: int) -> None:
    dk, ik = _device_keys(request)
    db = SessionLocal()
    try:
        gs.refund(db, dk, ik, n)
    finally:
        db.close()


def _compare_count(body: bytes) -> int:
    try:
        d = json.loads(body.decode() or "{}")
    except Exception:
        return 6
    cols = d.get("colors") if isinstance(d, dict) else None
    n = len(cols) if isinstance(cols, list) and cols else 3
    times = d.get("times") if isinstance(d, dict) else None
    t = len(times) if isinstance(times, list) and times else 3
    return max(1, n * t)


async def guard(request: Request, call_next):
    """Runs inside the Plan2Photo middleware for requests made by a free-try guest."""
    path = request.url.path
    method = request.method
    user_id = await run_in_threadpool(_guest_user_for_request, request)
    if user_id is None:
        return None
    msg = gs.blocked(method, path)
    if msg:
        return _deny(msg)
    if request.query_params.get("download") and gs.IMAGE_PATHS.match(path):
        # serve inline instead of as a download
        request.scope["query_string"] = b"&".join(q for q in request.scope.get("query_string", b"").split(b"&")
                                                  if not q.startswith(b"download="))
    if path.startswith("/v1/plan-photos/") and path.endswith("export.json"):
        return _deny(gs.NO_SAVE)
    n = 0
    if gs.counts(method, path):
        body = await request.body()
        n = _compare_count(body) if path.rstrip("/") == "/v1/paint-compare" else 1
        if gs.UPLOAD_PATHS.match(path):
            cl = request.headers.get("content-length")
            if cl and cl.isdigit() and int(cl) > gs.MAX_UPLOAD * 2:
                return _deny("That upload is too big for the free preview (up to 15 MB per file).", 413)
        lim = await run_in_threadpool(_reserve, request, user_id, n)
        if lim is not None:
            return lim
    if path in ("/", "/index.html") and method == "GET":
        from . import plan2photo as p2p
        from html import escape
        wl = tf.waitlist_url()
        bar = BANNER.replace("__WAITLIST__", escape(wl, quote=True)).replace("__WLJSON__", json.dumps(wl))
        html = p2p.main_page()
        html = html.replace("<body>", "<body>" + bar, 1) if "<body>" in html else bar + html
        return Response(html, media_type="text/html", headers={"Cache-Control": "no-store"})
    if not path.startswith("/v1/"):
        return None   # v8.71.1: pages and scripts are served by the Plan2Photo middleware itself
    token = gs.GUEST.set(True)
    try:
        response = await call_next(request)
    finally:
        gs.GUEST.reset(token)
    if n and response.status_code >= 400:
        await run_in_threadpool(_refund, request, n)
    if method in ("GET", "HEAD") and response.status_code == 200 and gs.IMAGE_PATHS.match(path):
        data = await _body(response)
        mime = response.headers.get("content-type", "")
        if data and (mime.startswith("image/") or "svg" in mime):
            try:
                data, mime = await run_in_threadpool(gs.watermark_any, data, mime)
            except Exception:
                return _deny("This preview couldn't be prepared - please try again.", 500)
        headers = {k: v for k, v in response.headers.items() if k.lower() not in ("content-length", "content-disposition", "etag")}
        headers["Cache-Control"] = "no-store, private"
        headers["Content-Disposition"] = "inline"
        headers["X-Plan2Photo-Watermarked"] = "1"
        return Response(data, status_code=200, headers=headers, media_type=mime or None)
    if path in ("/", "/index.html") and method == "GET" and response.status_code == 200 and "text/html" in response.headers.get("content-type", ""):
        html = (await _body(response)).decode("utf-8", "replace")
        wl = tf.waitlist_url()
        from html import escape
        bar = BANNER.replace("__WAITLIST__", escape(wl, quote=True)).replace("__WLJSON__", json.dumps(wl))
        html = html.replace("<body>", "<body>" + bar, 1) if "<body>" in html else bar + html
        headers = {k: v for k, v in response.headers.items() if k.lower() not in ("content-length", "etag")}
        headers["Cache-Control"] = "no-store"
        return Response(html, status_code=200, headers=headers, media_type="text/html")
    return response


def open_try(request: Request) -> Response:
    """GET /try: make or reuse this device's guest login, sign it in, and open the full app."""
    from . import plan2photo as p2p
    dk, ik, new_cookie = try_api.visitor(request)
    db = SessionLocal()
    try:
        row, _ = gs.guest_for_device(db, dk, ik)
        token = gs.session_for(db, row.user_id, request.headers.get("user-agent", ""))
        db.commit()
    finally:
        db.close()
    from .. import auth
    resp = Response(status_code=303, headers={"Location": "/", "Cache-Control": "no-store"})
    resp.set_cookie(auth.SESSION_COOKIE, token, httponly=True, samesite="lax", path="/", max_age=gs.EXPIRE_HOURS * 3600)
    resp.set_cookie(GUEST_COOKIE, "1", httponly=True, samesite="lax", path="/", max_age=gs.EXPIRE_HOURS * 3600)
    if new_cookie:
        resp.set_cookie(try_api.COOKIE, new_cookie, max_age=try_api.COOKIE_MAX_AGE, httponly=True, samesite="lax", path="/")
    elif not request.cookies.get(try_api.COOKIE):
        pass
    return resp
