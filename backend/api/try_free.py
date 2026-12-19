"""v8.69.0 Plan2Photo(TM) "Try it free" routes and the public /try page (APP_MODE=plan2photo only; see services/try_free.py).

Public (no account): GET /try (page), /v1/p2p/try/options, POST /v1/p2p/try/3d, POST /v1/p2p/try/photo,
GET /v1/p2p/try/previews/{token} and .../image (watermarked JPEG only, the visitor's own device cookie only).
Mark only: GET /v1/p2p/internal/try-stats (shared PLAN2PHOTO_INTERNAL_SECRET) and, on Contractor Ops,
GET /v1/plan2photo-admin/try-stats (staff) which asks the Plan2Photo service for the same counts.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from ..database import SessionLocal
from ..services import try_free as svc
from . import plan2photo as p2p

COOKIE = "p2p_try_id"
COOKIE_MAX_AGE = 365 * 24 * 3600

router = APIRouter(prefix="/v1/p2p/try", tags=["plan2photo"], include_in_schema=False, dependencies=[Depends(p2p._p2p_only)])


def client_ip(request: Request) -> str:
    fwd = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    return fwd or (request.headers.get("x-real-ip") or "").strip() or (request.client.host if request.client else "") or "unknown"


def visitor(request: Request) -> tuple[str, str, Optional[str]]:
    """(device_key, ip_key, new_cookie_value_or_None). Keys are salted hashes; the raw IP is never stored."""
    dev = (request.cookies.get(COOKIE) or "").strip()
    new = None
    if not dev or len(dev) > 64:
        dev = new = svc.new_device_id()
    return svc.hash_key("dev", dev), svc.hash_key("ip", client_ip(request)), new


def set_cookie(resp: Response, value: Optional[str]) -> Response:
    if value:
        resp.set_cookie(COOKIE, value, max_age=COOKIE_MAX_AGE, httponly=True, samesite="lax", path="/")
    return resp


def _json(data: dict, cookie: Optional[str], status: int = 200) -> Response:
    return set_cookie(JSONResponse(data, status_code=status, headers={"Cache-Control": "no-store"}), cookie)


def _limit(e: svc.LimitReached, cookie: Optional[str]) -> Response:
    return _json({"detail": str(e), "reason": e.reason, "waitlist_url": svc.waitlist_url(), "cta": svc.CTA_TEXT}, cookie, 429)


def _honeypot(v: str) -> None:
    if (v or "").strip():
        raise HTTPException(400, "Something went wrong - please reload the page and try again")


class Try3DBody(BaseModel):
    scene_type: str = Field(min_length=1, max_length=80)
    scheme: str = Field(default="", max_length=80)
    website: str = Field(default="", max_length=200)      # honeypot: people never see or fill it


@router.get("/options")
def try_options(request: Request):
    dk, ik, cookie = visitor(request)
    db = SessionLocal()
    try:
        return _json({**svc.options(), "remaining_today": svc.remaining(db, dk, ik)}, cookie)
    finally:
        db.close()


@router.post("/3d", status_code=201)
def try_3d(body: Try3DBody, request: Request):
    _honeypot(body.website)
    dk, ik, cookie = visitor(request)
    db = SessionLocal()
    try:
        return _json(svc.start_3d(db, dk, ik, body.scene_type, body.scheme), cookie, 201)
    except svc.LimitReached as e:
        return _limit(e, cookie)
    finally:
        db.close()


@router.post("/photo", status_code=201)
async def try_photo(request: Request, photo: UploadFile = File(...), mode: str = Form("stage"), instructions: str = Form(""),
                    website: str = Form("")):
    _honeypot(website)
    ctype = (photo.content_type or "").lower()
    if ctype and ctype not in ("image/jpeg", "image/jpg", "image/png", "image/webp", "application/octet-stream"):
        raise HTTPException(415, "Use a JPG, PNG or WEBP photo")
    data = await photo.read(svc.MAX_UPLOAD + 1)
    dk, ik, cookie = visitor(request)
    db = SessionLocal()
    try:
        return _json(svc.start_photo(db, dk, ik, data, mode, instructions), cookie, 201)
    except svc.LimitReached as e:
        return _limit(e, cookie)
    finally:
        db.close()


@router.get("/previews/{token}")
def try_get(token: str, request: Request):
    dk, ik, cookie = visitor(request)
    db = SessionLocal()
    try:
        return _json(svc.get(db, token[:64], dk, ik), cookie)
    finally:
        db.close()


@router.get("/previews/{token}/image")
def try_image(token: str, request: Request):
    dk, _ik, _cookie = visitor(request)
    db = SessionLocal()
    try:
        data = svc.image(db, token[:64], dk)
    finally:
        db.close()
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "no-store, private", "Content-Disposition": "inline",
                                                            "X-Plan2Photo-Watermarked": "1", "X-Robots-Tag": "noindex"})


internal_router = APIRouter(prefix="/v1/p2p/internal", tags=["plan2photo"], include_in_schema=False,
                            dependencies=[Depends(p2p._p2p_only)])


@internal_router.get("/try-stats")
def internal_try_stats(request: Request):
    p2p._check_internal(request)
    db = SessionLocal()
    try:
        return svc.stats(db)
    finally:
        db.close()


staff_router = APIRouter(prefix="/v1/plan2photo-admin", tags=["plan2photo"], include_in_schema=False)


@staff_router.get("/try-stats")
def staff_try_stats(request: Request):
    p2p._staff_only(request)
    return p2p._p2p_call("GET", "/v1/p2p/internal/try-stats")


# ----------------------------------------------------------------------------- the /try page
def page() -> str:
    from html import escape
    wl = escape(svc.waitlist_url(), quote=True)
    return TRY_PAGE.replace("__WAITLIST__", wl).replace("__CTA__", escape(svc.CTA_TEXT)).replace("__PER__", str(svc.per_visitor()))


TRY_PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Try Plan2Photo&trade; free</title><meta name="description" content="See your plan or photo as a photoreal picture - free preview, no account needed.">
<link rel="icon" href="/p2p-icons/icon-192.png">
<link rel="stylesheet" href="/p2p_voice.css">
<style>
*{box-sizing:border-box}body{margin:0;font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#f6f2ea;color:#1b2333}
header{background:#002366;color:#fff;padding:14px 22px;display:flex;align-items:center;justify-content:space-between;gap:12px}
header b{font-size:20px}header a{color:#fff;font-size:14px;opacity:.9}
main{max-width:1040px;margin:26px auto;padding:0 16px}
.hero h1{font-size:28px;margin:0 0 6px}.hero p{margin:0 0 18px;color:#4a5160;font-size:16px}
.grid{display:grid;grid-template-columns:minmax(280px,360px) 1fr;gap:20px;align-items:start}
@media(max-width:820px){.grid{grid-template-columns:1fr}}
.card{background:#fff;border-radius:14px;padding:20px;box-shadow:0 2px 12px rgba(0,0,0,.07)}
.tabs{display:flex;gap:6px;margin-bottom:14px}.tabs button{flex:1;padding:10px;border-radius:10px;border:1px solid #c9cfdb;background:#fff;color:#002366;font-weight:600;cursor:pointer;font-size:15px}
.tabs button[aria-selected=true]{background:#002366;color:#fff;border-color:#002366}
label{display:block;font-size:14px;margin:12px 0 4px;font-weight:600}select,input[type=text],input[type=file],textarea{width:100%;padding:10px;border:1px solid #c9cfdb;border-radius:8px;font-size:15px;background:#fff;font-family:inherit}
textarea{min-height:64px;resize:vertical}
.go{margin-top:16px;width:100%;padding:13px;border:0;border-radius:10px;background:#c8102e;color:#fff;font-size:17px;font-weight:700;cursor:pointer}
.go[disabled]{opacity:.55;cursor:wait}.hp{position:absolute;left:-9999px;width:1px;height:1px;overflow:hidden}
.small{font-size:13px;color:#5b6270;margin-top:10px}.msg{margin-top:12px;font-size:14px;padding:10px 12px;border-radius:8px;display:none}
.msg.err{display:block;background:#fdecec;color:#8a1020}.msg.info{display:block;background:#eef3fb;color:#002366}
.stage{position:relative;background:#e9e4d8;border-radius:12px;min-height:300px;display:flex;align-items:center;justify-content:center;overflow:hidden;user-select:none;-webkit-user-select:none;-webkit-touch-callout:none}
.stage img{display:block;width:100%;height:auto;pointer-events:none;-webkit-user-drag:none}
.stage .shield{position:absolute;inset:0;background:transparent}
.stage .ph{color:#6c6455;text-align:center;padding:30px;font-size:15px}
.spinner{width:42px;height:42px;border:4px solid #c9cfdb;border-top-color:#002366;border-radius:50%;animation:s 1s linear infinite;margin:0 auto 12px}@keyframes s{to{transform:rotate(360deg)}}
.cta{display:none;margin-top:16px;background:#002366;color:#fff;border-radius:12px;padding:18px;align-items:center;justify-content:space-between;gap:14px;flex-wrap:wrap}
.cta p{margin:0;font-size:17px;font-weight:600;max-width:560px}.cta a{background:#fff;color:#002366;text-decoration:none;font-weight:700;padding:11px 18px;border-radius:10px;white-space:nowrap}
.limit{display:none;margin-top:16px;background:#fff3cd;border:1px solid #e0c36a;border-radius:12px;padding:16px}.limit a{color:#002366;font-weight:700}
.freeinfo{background:#fff;border:1px solid #c9d3e6;border-left:5px solid #002366;border-radius:10px;padding:12px 16px;margin:0 0 18px;font-size:15px;line-height:1.5;color:#1b2333}.freeinfo.small2{font-size:13px;margin:12px 0 0;padding:10px 12px}
.note{font-size:12px;color:#6b7280;margin-top:8px}footer{text-align:center;font-size:12px;color:#777;margin:30px 0}footer a{color:#555}
</style></head><body oncontextmenu="if(event.target.closest&&event.target.closest('.stage'))return false">
<header><b>Plan2Photo&trade;</b><a href="__WAITLIST__">Join the waiting list</a></header>
<main>
<section class="hero"><h1>Try Plan2Photo&trade; free</h1>
<p>Pick a 3D scene or upload a photo of a room or house and get a free preview. No account needed.</p></section>
<p class="freeinfo" id="freeNotice"><strong>Free preview:</strong> try every feature of the full Plan2Photo&trade; app with no account. Free previews are lower resolution (960&times;540 for 3D renderings, up to 960 pixels on the long side for photo edits), while full-resolution 3D finals in the app are 1920&times;1080. They are watermarked, have no download or save button, and are deleted after 24 hours. Full-resolution finals and custom render requests handled by our team aren't part of the free preview. To get full-quality, unwatermarked renderings you can keep, <a href="__WAITLIST__">join the waiting list for release</a>.</p>
<div class="grid">
<div class="card">
<div class="tabs" role="tablist"><button type="button" role="tab" id="t3d" aria-selected="true">3D scene</button><button type="button" role="tab" id="tph" aria-selected="false">Your photo</button></div>
<form id="f3d" autocomplete="off">
<label for="scene">Scene</label><select id="scene" name="scene_type"><option value="">Loading scenes...</option></select>
<label for="scheme">Color scheme</label><select id="scheme" name="scheme"><option value="">Designer's pick</option></select>
<div class="hp" aria-hidden="true"><label>Website<input type="text" name="website" tabindex="-1" autocomplete="off"></label></div>
<button class="go" type="submit">Make my free preview</button>
<p class="freeinfo small2"><strong>Free preview:</strong> try every feature of the full Plan2Photo&trade; app with no account. Free previews are lower resolution (960&times;540 for 3D renderings, up to 960 pixels on the long side for photo edits), while full-resolution 3D finals in the app are 1920&times;1080. They are watermarked, have no download or save button, and are deleted after 24 hours. Full-resolution finals and custom render requests handled by our team aren't part of the free preview. To get full-quality, unwatermarked renderings you can keep, <a href="__WAITLIST__">join the waiting list for release</a>.</p>
</form>
<form id="fph" autocomplete="off" hidden>
<label for="photo">Photo of a room or house (JPG, PNG or WEBP, up to 10 MB)</label><input id="photo" type="file" name="photo" accept="image/jpeg,image/png,image/webp">
<label for="mode">What should we do?</label><select id="mode" name="mode"></select>
<label for="instr">Describe it (optional)</label><textarea id="instr" name="instructions" maxlength="400" placeholder="e.g. modern furniture, gray sofa, warm light" data-p2p-voice></textarea>
<div class="hp" aria-hidden="true"><label>Website<input type="text" name="website" tabindex="-1" autocomplete="off"></label></div>
<button class="go" type="submit">Make my free preview</button>
<p class="freeinfo small2"><strong>Free preview:</strong> try every feature of the full Plan2Photo&trade; app with no account. Free previews are lower resolution (960&times;540 for 3D renderings, up to 960 pixels on the long side for photo edits), while full-resolution 3D finals in the app are 1920&times;1080. They are watermarked, have no download or save button, and are deleted after 24 hours. Full-resolution finals and custom render requests handled by our team aren't part of the free preview. To get full-quality, unwatermarked renderings you can keep, <a href="__WAITLIST__">join the waiting list for release</a>.</p>
</form>
<div class="small" id="left">Up to __PER__ free previews a day.</div>
<div class="msg" id="msg"></div>
</div>
<div>
<div class="stage" id="stage"><div class="ph">Your preview shows up here.</div></div>
<div class="note">Free previews are lower resolution and watermarked, with no download or save button. They are deleted after 24 hours.</div>
<div class="cta" id="cta"><p>__CTA__</p><a href="__WAITLIST__" id="ctaLink">Join the waiting list</a></div>
<div class="limit" id="limit"><div id="limitText"></div><div style="margin-top:8px"><a href="__WAITLIST__">Join the waiting list for release &rarr;</a></div></div>
</div></div>
</main>
<footer>Plan2Photo&trade; &middot; <a href="/terms">Terms</a> &middot; <a href="/privacy">Privacy</a> &middot; <a href="/signin">Have an invite? Sign in</a></footer>
<script src="/p2p_voice.js"></script>
<script>
(function(){
const $=id=>document.getElementById(id);let scenes=[],polling=null;
function msg(t,kind){const m=$("msg");m.className="msg"+(t?" "+(kind||"err"):"");m.textContent=t||"";}
function busy(on){document.querySelectorAll(".go").forEach(b=>{b.disabled=on;b.textContent=on?"Rendering your preview...":"Make my free preview";});}
function left(n){if(typeof n==="number")$("left").textContent=n+" free preview"+(n===1?"":"s")+" left today.";}
function tab(which){const p=which==="ph";$("t3d").setAttribute("aria-selected",!p);$("tph").setAttribute("aria-selected",p);$("f3d").hidden=p;$("fph").hidden=!p;msg("");}
$("t3d").onclick=()=>tab("3d");$("tph").onclick=()=>tab("ph");
function fillSchemes(){const sc=scenes.find(s=>s.key===$("scene").value);const sel=$("scheme");sel.innerHTML='<option value="">Designer\'s pick</option>';
 ((sc&&sc.schemes)||[]).forEach(s=>{const o=document.createElement("option");o.value=s.key;o.textContent=s.label;sel.appendChild(o);});}
$("scene").onchange=fillSchemes;
function showLimit(d){$("limitText").textContent=d.detail||"Free previews are paused right now.";$("limit").style.display="block";}
function waiting(t){$("stage").innerHTML='<div class="ph"><div class="spinner"></div>'+t+'</div>';}
async function load(){
 try{const r=await fetch("/v1/p2p/try/options",{credentials:"same-origin"});const d=await r.json();
  scenes=(d.three_d&&d.three_d.scenes)||[];const s=$("scene");s.innerHTML="";
  if(!d.three_d||!d.three_d.available){s.innerHTML='<option value="">3D scenes are resting - try your photo</option>';}
  scenes.forEach(x=>{const o=document.createElement("option");o.value=x.key;o.textContent=x.label;s.appendChild(o);});
  if(scenes.some(x=>x.key==="exterior_gulf_coast"))s.value="exterior_gulf_coast";fillSchemes();
  const m=$("mode");m.innerHTML="";((d.photo&&d.photo.modes)||[]).forEach(x=>{const o=document.createElement("option");o.value=x.key;o.textContent=x.label;m.appendChild(o);});
  if(d.photo&&!d.photo.available){$("tph").disabled=true;$("tph").title="Photo previews are resting right now";}
  if(!d.enabled){showLimit({detail:"Free previews are paused right now. Join the waiting list and we'll let you know when they're back."});}
  left(d.remaining_today);
 }catch(e){msg("Couldn't load the options - please reload the page.");}
}
async function started(r){const d=await r.json().catch(()=>({}));
 if(r.status===429){busy(false);if(d.reason==="busy"||d.reason==="rate"){msg(d.detail,"info");}else{showLimit(d);msg("");}return;}
 if(!r.ok){busy(false);msg(d.detail||"Something went wrong - please try again.");return;}
 left(d.remaining_today);poll(d.token,Date.now());}
function poll(token,t0){clearTimeout(polling);
 const tick=async()=>{try{const r=await fetch("/v1/p2p/try/previews/"+encodeURIComponent(token),{credentials:"same-origin",cache:"no-store"});const d=await r.json();
  if(d.status==="succeeded"){busy(false);const secs=Math.round((Date.now()-t0)/1000);
   $("stage").innerHTML='<img alt="Your Plan2Photo preview (watermarked)" draggable="false" src="'+d.image_url+'?t='+Date.now()+'"><div class="shield"></div>';
   $("cta").style.display="flex";msg("Done in about "+secs+" seconds.","info");return;}
  if(d.status==="failed"||!r.ok){busy(false);$("stage").innerHTML='<div class="ph">No preview this time.</div>';msg(d.error||d.detail||"The preview didn't work - try again.");return;}
  waiting(d.status==="running"?"Rendering your preview...":"Waiting for a free render slot...");polling=setTimeout(tick,3000);
 }catch(e){polling=setTimeout(tick,5000);}};tick();}
$("f3d").onsubmit=async ev=>{ev.preventDefault();msg("");if(!$("scene").value){msg("Pick a scene first");return;}busy(true);waiting("Starting your preview...");
 const f=new FormData(ev.target);const r=await fetch("/v1/p2p/try/3d",{method:"POST",credentials:"same-origin",headers:{"Content-Type":"application/json"},
  body:JSON.stringify({scene_type:f.get("scene_type"),scheme:f.get("scheme")||"",website:f.get("website")||""})});started(r);};
$("fph").onsubmit=async ev=>{ev.preventDefault();msg("");const file=$("photo").files[0];if(!file){msg("Choose a photo first");return;}
 if(file.size>10*1024*1024){msg("That photo is too big - the free preview takes up to 10 MB");return;}busy(true);waiting("Uploading your photo...");
 const r=await fetch("/v1/p2p/try/photo",{method:"POST",credentials:"same-origin",body:new FormData(ev.target)});started(r);};
document.addEventListener("dragstart",e=>{if(e.target.closest&&e.target.closest(".stage"))e.preventDefault();});
load();
})();
</script></body></html>"""
