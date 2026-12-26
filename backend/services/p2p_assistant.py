"""Plan2Photo(TM) Design Co-Pilot & App Help AI assistant (APP_MODE=plan2photo).

Provider policy:
- Production uses xAI (Grok) ONLY via XAI_API_KEY and a fast low-cost Grok model (default: grok-3-mini).
- Never falls back to Anthropic or OpenAI in production.
- Deterministic local mock mode runs ONLY when P2P_AI_MOCK=1 (for local tests and preview screenshots).

Hard guardrails:
- The assistant can suggest and apply render settings (apply_settings) and queue Draft previews (queue_draft).
- The assistant NEVER spends a Final render credit automatically. There is no approve_final call here:
  any request for a Final / Full HD render is returned as a confirm_final action card requiring an explicit
  button click from the user (or, for free-try guests, a transparent free_try_final_notice with waitlist link).
- Rate limits (rolling 24-hour window):
  * Free try (/try): 8 messages/visitor/24h (device + IP) and 200 global free-try messages/24h.
  * Testers & paid accounts: 60 messages/user/24h.
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..p2p_assistant_models import P2PAssistantUsage
from . import paint_colors
from . import rendering
from . import try_free as tf

WINDOW_HOURS = 24
XAI_URL = "https://api.x.ai/v1/chat/completions"
DEFAULT_XAI_MODEL = "grok-3-mini"
HTTP_TIMEOUT = 45
MAX_MESSAGE_CHARS = 1500
MAX_HISTORY = 12
FENCE = chr(96) * 3

FREE_TRY_FINAL_MSG = (
    "Full-resolution 1920x1080 unwatermarked finals aren't part of the free preview. "
    "Free previews are 960x540, watermarked, can't be saved, and are deleted after 24 hours. "
    "You can run a free Draft preview right now, or join the waiting list for full-quality finals."
)


class AssistantError(Exception):
    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


class AssistantLimitReached(AssistantError):
    def __init__(self, message: str, reason: str, free_try: bool):
        super().__init__(message, status_code=429)
        self.reason = reason
        self.free_try = free_try


def _int_env(name: str, default: int, lo: int = 1, hi: int = 100000) -> int:
    try:
        v = int(os.environ.get(name, str(default)))
        return max(lo, min(hi, v))
    except (TypeError, ValueError):
        return default


def try_visitor_limit() -> int:
    return _int_env("P2P_AI_TRY_VISITOR_DAY", 8, 1, 500)


def try_global_limit() -> int:
    return _int_env("P2P_AI_TRY_GLOBAL_DAY", 200, 1, 50000)


def account_daily_limit() -> int:
    return _int_env("P2P_AI_USER_DAILY_CAP", 60, 1, 2000)


def xai_api_key() -> str:
    return (os.environ.get("XAI_API_KEY") or "").strip()


def xai_model() -> str:
    return (
        (os.environ.get("P2P_AI_XAI_MODEL") or "").strip()
        or (os.environ.get("P2P_AI_MODEL") or "").strip()
        or DEFAULT_XAI_MODEL
    )


def mock_enabled() -> bool:
    return (os.environ.get("P2P_AI_MOCK") or "").strip().lower() in ("1", "true", "yes")


def provider_info() -> dict[str, Any]:
    if mock_enabled():
        return {"provider": "mock", "model": "local-mock", "configured": True}
    key = xai_api_key()
    return {"provider": "xai", "model": xai_model(), "configured": bool(key)}


# ----------------------------------------------------------------------------- rate limits
def _cutoff() -> datetime:
    return datetime.now(timezone.utc) - timedelta(hours=WINDOW_HOURS)


def usage_status(db: Session, is_guest: bool, actor_key: str, ip_key: str = "") -> dict[str, Any]:
    since = _cutoff()
    if is_guest:
        lim = try_visitor_limit()
        glim = try_global_limit()
        conds = [P2PAssistantUsage.actor_key == actor_key]
        if ip_key:
            conds.append(P2PAssistantUsage.ip_key == ip_key)
        used = int(
            db.scalar(
                select(func.count(P2PAssistantUsage.id)).where(
                    P2PAssistantUsage.kind == "try_guest",
                    P2PAssistantUsage.created_at >= since,
                    or_(*conds),
                )
            )
            or 0
        )
        gused = int(
            db.scalar(
                select(func.count(P2PAssistantUsage.id)).where(
                    P2PAssistantUsage.kind == "try_guest",
                    P2PAssistantUsage.created_at >= since,
                )
            )
            or 0
        )
        rem = max(0, min(lim - used, glim - gused))
        return {
            "free_try": True,
            "used": used,
            "limit": lim,
            "remaining": rem,
            "global_used": gused,
            "global_limit": glim,
            "window_hours": WINDOW_HOURS,
            "waitlist_url": tf.waitlist_url(),
        }

    lim = account_daily_limit()
    used = int(
        db.scalar(
            select(func.count(P2PAssistantUsage.id)).where(
                P2PAssistantUsage.kind == "account",
                P2PAssistantUsage.actor_key == actor_key,
                P2PAssistantUsage.created_at >= since,
            )
        )
        or 0
    )
    return {
        "free_try": False,
        "used": used,
        "limit": lim,
        "remaining": max(0, lim - used),
        "window_hours": WINDOW_HOURS,
        "waitlist_url": tf.waitlist_url(),
    }


def check_and_record(db: Session, is_guest: bool, actor_key: str, ip_key: str = "") -> dict[str, Any]:
    st = usage_status(db, is_guest, actor_key, ip_key)
    if is_guest:
        if st["global_used"] >= st["global_limit"]:
            raise AssistantLimitReached(
                "Today's free-preview assistant limit is full. Please try again tomorrow, or join the waiting list for full access.",
                reason="global_daily_cap",
                free_try=True,
            )
        if st["used"] >= st["limit"]:
            raise AssistantLimitReached(
                f"You've used all {st['limit']} free assistant messages for today. Join the waiting list for full access, or check back in 24 hours.",
                reason="visitor_daily_cap",
                free_try=True,
            )
    else:
        if st["used"] >= st["limit"]:
            raise AssistantLimitReached(
                f"You've reached the daily safety limit of {st['limit']} assistant messages in 24 hours. Please check back soon.",
                reason="account_daily_cap",
                free_try=False,
            )

    db.add(
        P2PAssistantUsage(
            kind="try_guest" if is_guest else "account",
            actor_key=actor_key,
            ip_key=ip_key if is_guest else "",
        )
    )
    db.commit()
    return usage_status(db, is_guest, actor_key, ip_key)


# ----------------------------------------------------------------------------- schema & validation
def _load_scenes() -> list[dict[str, Any]]:
    try:
        opts = rendering.options()
        if opts.get("ok") and isinstance(opts.get("scenes"), list):
            return opts["scenes"]
    except Exception:
        pass
    return []


def _scene_map(scenes: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {s["key"]: s for s in scenes if isinstance(s, dict) and s.get("key")}


def _schema_prompt(scenes: list[dict[str, Any]], active_scene: str) -> str:
    if not scenes:
        return "Render option catalog is temporarily offline; answer app-help questions and give design advice without inventing field keys."
    lines = ["Available scenes:"]
    for s in scenes:
        lines.append(f"- {s['key']}: {s.get('label', s['key'])} ({s.get('kind', '')})")
    target = _scene_map(scenes).get(active_scene) or scenes[0]
    lines.append(f"\nActive scene fields for {target['key']} ({target.get('label', target['key'])}):")
    for f in (target.get("fields") or [])[:28]:
        name = f.get("name", "")
        kind = f.get("kind") or f.get("type") or "text"
        opts = [o.get("value") for o in (f.get("options") or []) if o.get("value") is not None]
        if opts:
            sample = ", ".join(str(x) for x in opts[:14])
            extra = f" (+{len(opts) - 14} more)" if len(opts) > 14 else ""
            lines.append(f"  * {name} ({kind}): [{sample}{extra}]")
        else:
            lines.append(f"  * {name} ({kind})")
    return "\n".join(lines)


def _match_field_value(field: dict[str, Any], raw_val: Any) -> tuple[Any, Optional[dict[str, str]]]:
    """Validate and normalize one option value against a field definition; returns (value, paint_pick)."""
    if raw_val in (None, ""):
        return None, None
    kind = field.get("kind") or field.get("type") or ""
    options = field.get("options") or []
    vals = [o.get("value") for o in options]

    sval = str(raw_val).strip()
    low = sval.lower()
    for o in options:
        ov = o.get("value")
        ol = str(o.get("label") or "").strip().lower()
        if isinstance(ov, bool):
            if low in ("true", "yes", "on", "1") and ov is True:
                return True, None
            if low in ("false", "no", "off", "0") and ov is False:
                return False, None
        elif ov is not None and (str(ov).lower() == low or ol == low):
            return ov, None

    tok = re.sub(r"[^a-z0-9]+", "_", low).strip("_")
    for o in options:
        ov = o.get("value")
        if isinstance(ov, str):
            ov_tok = ov.lower()
            if tok == ov_tok or (len(ov_tok) >= 3 and (ov_tok in tok or tok in ov_tok)):
                return ov, None

    if kind == "color":
        if re.match(r"^#[0-9A-Fa-f]{6}$", sval):
            return sval.upper(), None
        try:
            res = paint_colors.search(sval, limit=1)
            hits = res.get("results") or []
            if hits:
                c = hits[0]
                return c["hex"].upper(), {"hex": c["hex"].upper(), "label": c["label"]}
        except Exception:
            pass

    if kind == "number" or field.get("type") in ("integer", "number"):
        try:
            num = float(sval)
            lo = field.get("min")
            hi = field.get("max")
            if lo is not None and num < lo:
                num = float(lo)
            if hi is not None and num > hi:
                num = float(hi)
            return (int(round(num)) if field.get("step") == 1 or field.get("type") == "integer" else num), None
        except ValueError:
            return None, None

    return (sval if not vals else None), None


def _clean_actions(
    raw_actions: Any,
    scenes: list[dict[str, Any]],
    context: dict[str, Any],
    is_guest: bool,
) -> tuple[list[dict[str, Any]], bool]:
    """Validate LLM actions and enforce the hard Final-credit guardrail."""
    if not isinstance(raw_actions, list):
        return [], False
    smap = _scene_map(scenes)
    active_scene = str(context.get("scene_type") or "")
    cleaned: list[dict[str, Any]] = []
    blocked_guest_final = False

    for act in raw_actions[:4]:
        if not isinstance(act, dict):
            continue
        atype = str(act.get("type") or "").strip().lower()

        # HARD GUARDRAIL: any final / approve action NEVER executes; it becomes confirm_final (or guest notice)
        if atype in ("confirm_final", "approve_final", "make_final", "queue_final", "final"):
            if is_guest:
                blocked_guest_final = True
                cleaned.append({
                    "type": "free_try_final_notice",
                    "waitlist_url": tf.waitlist_url(),
                    "message": FREE_TRY_FINAL_MSG,
                })
                continue
            rid = act.get("render_id") or context.get("active_render_id")
            try:
                rid = int(rid) if rid is not None else None
            except (TypeError, ValueError):
                rid = None
            cleaned.append({
                "type": "confirm_final",
                "render_id": rid,
                "scene_label": str(act.get("scene_label") or context.get("active_render_scene_label") or ""),
                "summary": str(act.get("summary") or "Make a Full HD Final (1920x1080) from your current finished draft.")[:240],
                "requires_confirmation": True,
            })
            continue

        if atype in ("apply_settings", "queue_draft"):
            target_scene = str(act.get("scene_type") or active_scene or "")
            if target_scene and smap and target_scene not in smap:
                target_scene = active_scene if active_scene in smap else ""
            sc_def = smap.get(target_scene)
            fmap = {f["name"]: f for f in (sc_def.get("fields") or [])} if sc_def else {}
            raw_opts = act.get("options") if isinstance(act.get("options"), dict) else {}
            valid_opts: dict[str, Any] = {}
            paint_picks: dict[str, dict[str, str]] = {}
            labels: list[dict[str, str]] = []

            if target_scene and target_scene != active_scene and sc_def:
                labels.append({"field": "Scene", "value": sc_def.get("label") or target_scene})

            for k, v in raw_opts.items():
                if not fmap:
                    if isinstance(v, (str, int, float, bool)) and len(str(k)) <= 60:
                        valid_opts[str(k)] = v
                    continue
                fdef = fmap.get(k)
                if not fdef:
                    continue
                val, pp = _match_field_value(fdef, v)
                if val is None:
                    continue
                valid_opts[k] = val
                if pp:
                    paint_picks[k] = pp
                disp = pp["label"] if pp else str(val)
                if not pp:
                    for o in (fdef.get("options") or []):
                        if o.get("value") == val and o.get("label"):
                            disp = str(o["label"])
                            break
                labels.append({"field": fdef.get("label") or k.replace("_", " ").title(), "value": disp})

            note = str(act.get("note") or "").strip()[:300]
            if atype == "apply_settings" and not valid_opts and not (target_scene and target_scene != active_scene) and not note:
                continue
            item: dict[str, Any] = {
                "type": atype,
                "scene_type": target_scene or None,
                "options": valid_opts,
                "paint_picks": paint_picks,
                "summary_items": labels,
            }
            if note:
                item["note"] = note
            cleaned.append(item)

    return cleaned, blocked_guest_final


# ----------------------------------------------------------------------------- HTTP & xAI call
def _http_post(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int = HTTP_TIMEOUT) -> dict[str, Any]:
    """POST JSON using stdlib urllib. Tests monkeypatch this function."""
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", **headers},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read().decode("utf-8"))
            err = body.get("error") or {}
            detail = err.get("message") if isinstance(err, dict) else str(err)
        except Exception:
            detail = exc.reason
        raise AssistantError(f"The AI assistant had a temporary error ({exc.code}): {str(detail)[:240]}", 502) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise AssistantError(f"Could not reach the AI assistant right now: {getattr(exc, 'reason', exc)}", 502) from None
    except ValueError:
        raise AssistantError("The AI assistant returned an unreadable reply.", 502) from None


def _system_prompt(scenes: list[dict[str, Any]], context: dict[str, Any], is_guest: bool) -> str:
    active_scene = str(context.get("scene_type") or "")
    current_opts = context.get("options") if isinstance(context.get("options"), dict) else {}
    active_rid = context.get("active_render_id")
    active_status = context.get("active_render_status") or ""

    mode_note = (
        "This visitor is on the FREE PREVIEW (/try). Be 100% transparent: free previews let them try every feature, "
        "but previews are 960x540 (up to 960px on the long side for Photo mode), watermarked, cannot be saved or downloaded, "
        "and are deleted after 24 hours. Full-resolution 1920x1080 unwatermarked finals require a full account / waiting list."
        if is_guest
        else "This user has a signed-in Plan2Photo account. Drafts are quick previews and do NOT use Final render credits. "
        "Full HD Finals (1920x1080) use 1 Final credit and MUST ALWAYS be confirmed by the user first via confirm_final."
    )

    return (
        "You are the Plan2Photo(TM) assistant - a full conversational helper inside the Plan2Photo site and app.\n\n"
        "Rules:\n"
        "- Answer the user's question directly. Do not reply with another question unless one missing fact is truly required to do a requested task.\n"
        "- Never require the user to pick a room, space, or project before you answer. Room choice is optional.\n"
        "- Remember the conversation and use earlier turns for follow-up questions.\n"
        "- Carry out requested in-site tasks with the actions below when the user asks. Do not search the internet.\n"
        "- Use only Plan2Photo's own content, the current app state, and the Verified Partner Catalog. Never invent products, prices, or live partner feeds.\n"
        "- Be customer-first, clear, warm, and completely transparent. Never exaggerate or mislead.\n"
        "- Help users with:\n"
        "  1. Direct answers about design, the app, plans, photos, and the catalog.\n"
        "  2. Style, color, material, lighting, and finish suggestions (kitchens, bathrooms, living rooms, coastal exteriors, pools, commercial spaces).\n"
        "  3. Applying render settings in plain English using exact field keys and values from the active scene catalog below.\n"
        "  4. Queueing a quick Draft preview when the user asks to render, preview, try it, or make a draft.\n"
        "  5. Answering how Plan2Photo works: Draft vs Final, uploading sketches/photos/PDF plans, Photo mode, Compare colors, Plan from photos, and real paint brand colors (Sherwin-Williams, Benjamin Moore, Behr).\n"
        "- Do not start a render unless the current plan or picture is complete enough to build. Renders must match locked plan dimensions.\n"
        "- HARD GUARDRAIL: NEVER claim you started a Final render. If the user asks for a Final / Full HD / 1080p render, emit a \"confirm_final\" action so the app asks them to confirm before spending 1 Final credit.\n"
        f"- {mode_note}\n\n"
        "Current app state:\n"
        f"- Active scene: {active_scene or '(none selected)'}\n"
        f"- Current options: {json.dumps(current_opts)[:900]}\n"
        f"- Current draft render ID: {active_rid if active_rid is not None else 'none'} (status: {active_status or 'none'})\n\n"
        f"{_schema_prompt(scenes, active_scene)}\n\n"
        "Respond ONLY with valid JSON matching this exact shape (no markdown fences):\n"
        '{\n'
        '  "reply": "Friendly plain-English message to the user.",\n'
        '  "actions": [\n'
        '    {\n'
        '      "type": "apply_settings" | "queue_draft" | "confirm_final",\n'
        '      "scene_type": "optional scene key when switching or applying",\n'
        '      "options": { "field_name": "valid_value_or_hex_or_paint_code" },\n'
        '      "note": "optional short note",\n'
        '      "render_id": 123,\n'
        '      "summary": "optional confirmation summary for confirm_final"\n'
        '    }\n'
        '  ]\n'
        '}\n'
        "Use an empty \"actions\": [] array when just answering a question or offering ideas without changing settings yet.\n"
        "When the user asks to change finishes/colors/lighting AND run a preview/draft, use \"queue_draft\" with the updated options (it applies settings and starts the Draft). When they only ask to set/try options without asking to render yet, use \"apply_settings\"."
    )


def _parse_json_reply(text: str) -> dict[str, Any]:
    s = (text or "").strip()
    if s.startswith(FENCE):
        s = re.sub(r"^" + re.escape(FENCE) + r"(?:json)?\s*", "", s)
        s = re.sub(r"\s*" + re.escape(FENCE) + r"$", "", s)
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
    except ValueError:
        pass
    m = re.search(r"\{.*\}", s, re.S)
    if m:
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
    return {"reply": s or "I'm ready to help with your Plan2Photo design.", "actions": []}


def _call_xai(
    message: str,
    history: list[dict[str, str]],
    scenes: list[dict[str, Any]],
    context: dict[str, Any],
    is_guest: bool,
) -> dict[str, Any]:
    key = xai_api_key()
    if not key:
        raise AssistantError("The Plan2Photo AI assistant is not configured yet (XAI_API_KEY is missing).", 503)

    msgs: list[dict[str, str]] = [{"role": "system", "content": _system_prompt(scenes, context, is_guest)}]
    for h in history[-MAX_HISTORY:]:
        role = h.get("role")
        content = str(h.get("content") or "").strip()[:MAX_MESSAGE_CHARS]
        if role in ("user", "assistant") and content:
            msgs.append({"role": role, "content": content})
    msgs.append({"role": "user", "content": message})

    payload = {
        "model": xai_model(),
        "messages": msgs,
        "temperature": 0.4,
        "max_tokens": 700,
        "response_format": {"type": "json_object"},
    }
    raw = _http_post(XAI_URL, {"Authorization": f"Bearer {key}"}, payload)
    choices = raw.get("choices") or []
    content = ""
    if choices and isinstance(choices[0], dict):
        content = str((choices[0].get("message") or {}).get("content") or "")
    return _parse_json_reply(content)


# ----------------------------------------------------------------------------- deterministic local mock (tests & screenshots only)
def _mock_reply(
    message: str,
    scenes: list[dict[str, Any]],
    context: dict[str, Any],
    is_guest: bool,
) -> dict[str, Any]:
    low = message.lower()
    active_scene = str(context.get("scene_type") or "interior_kitchen")
    smap = _scene_map(scenes)

    if re.search(r"\b(final|full\s*hd|1920|1080|approve)\b", low) and not re.search(r"\b(how|what|difference|vs|versus)\b", low):
        if is_guest:
            return {
                "reply": FREE_TRY_FINAL_MSG,
                "actions": [{"type": "confirm_final"}],
            }
        rid = context.get("active_render_id")
        if rid:
            return {
                "reply": "Before I start a Full HD Final (1920x1080), please confirm below - Finals use 1 Final render credit and take a few minutes. Draft previews are quick and never use Final credits.",
                "actions": [{
                    "type": "confirm_final",
                    "render_id": rid,
                    "scene_label": context.get("active_render_scene_label") or "",
                    "summary": f"Spend 1 Final credit to render Full HD (1920x1080) from Draft #{rid}",
                }],
            }
        return {
            "reply": "Finals always start from an approved Draft so you never waste a Final credit. Once you have a finished Draft you like, ask me to make the Final and I'll pop up a confirmation button first.",
            "actions": [],
        }

    if re.search(r"\b(how|draft.*final|final.*draft|free\s*try|free\s*preview|watermark|upload|pdf|sketch)\b", low):
        extra = (
            " On the free preview, every feature is unlocked, and previews are 960x540, watermarked, can't be saved, and clear out after 24 hours."
            if is_guest
            else " Drafts are quick previews so you can dial in colors and layout first, then Approve & make Final runs a 1920x1080 Full HD render using 1 Final credit."
        )
        return {
            "reply": (
                "Here's the quick flow in Plan2Photo: pick a project and scene (or drop in a sketch, photo, or PDF plan page), "
                "adjust options or ask me to update them, and run a fast Draft preview." + extra
            ),
            "actions": [],
        }

    target_scene = active_scene
    opts: dict[str, Any] = {}
    wants_draft = bool(re.search(r"\b(draft|render|preview|run\s+it|make\s+it|show\s+me)\b", low))

    if any(w in low for w in ("cabinet", "kitchen", "island", "countertop", "pulls", "hardware")):
        if "interior_kitchen" in smap:
            target_scene = "interior_kitchen"
    elif any(w in low for w in ("siding", "exterior", "porch", "roof", "coastal", "house")):
        if "exterior_gulf_coast" in smap:
            target_scene = "exterior_gulf_coast"
    elif any(w in low for w in ("bath", "vanity", "shower")):
        if "interior_bathroom" in smap:
            target_scene = "interior_bathroom"
    elif any(w in low for w in ("living room", "sofa", "fireplace", "shiplap")):
        if "interior_living_room" in smap:
            target_scene = "interior_living_room"

    if target_scene == "interior_kitchen":
        if "sage" in low:
            opts["cabinet_color"] = "sage"
        elif "navy" in low:
            opts["cabinet_color"] = "navy"
        elif "white" in low or "alabaster" in low:
            opts["cabinet_color"] = "coastal_white"
        elif "charcoal" in low:
            opts["cabinet_color"] = "charcoal"
        if "brass" in low or "gold" in low:
            opts["hardware_finish"] = "brushed_brass"
        elif "black" in low and ("pull" in low or "hardware" in low):
            opts["hardware_finish"] = "matte_black"
        elif "nickel" in low:
            opts["hardware_finish"] = "polished_nickel"
        if "oak" in low:
            opts["flooring"] = "white_oak"
        elif "pine" in low:
            opts["flooring"] = "heart_pine"
        elif "tile" in low:
            opts["flooring"] = "tile"
        if "warm" in low or "evening" in low:
            opts["lighting_mood"] = "warm_evening"
        elif "bright" in low or "coastal" in low:
            opts["lighting_mood"] = "bright_coastal"
        if "marble" in low:
            opts["countertop"] = "marble"
        elif "quartz" in low:
            opts["countertop"] = "quartz"
        elif "butcher" in low:
            opts["countertop"] = "butcher_block"
    elif target_scene == "exterior_gulf_coast":
        if "sage" in low:
            opts["siding_color"] = "sage"
        elif "navy" in low:
            opts["siding_color"] = "navy"
        elif "white" in low or "coastal" in low:
            opts["siding_color"] = "coastal_white"
        if "bronze" in low:
            opts["roof_metal"] = "bronze"
        elif "charcoal" in low or "dark" in low:
            opts["roof_metal"] = "standing_seam_charcoal"
        elif "galvalume" in low or "silver" in low:
            opts["roof_metal"] = "galvalume"
        if "board" in low and "batten" in low:
            opts["siding_style"] = "board_and_batten"
        elif "lap" in low:
            opts["siding_style"] = "lap_siding"
        if "golden" in low or "sunset" in low or "evening" in low:
            opts["time_of_day"] = "golden_hour"
        elif "morning" in low:
            opts["time_of_day"] = "morning"

    if opts:
        atype = "queue_draft" if wants_draft else "apply_settings"
        verb = "Applied those updates and started a quick Draft preview" if wants_draft else "I've updated your render controls with those selections"
        return {
            "reply": f"{verb}. You can tweak any field on the left or tell me what to adjust next - and when you love a Draft, just say the word and I'll ask to confirm before using a Final credit.",
            "actions": [{"type": atype, "scene_type": target_scene, "options": opts}],
        }

    return {
        "reply": (
            "I can answer questions about Plan2Photo and help with the work on this page. "
            "You do not need to pick a room first. Ask me anything, or tell me what you want to change."
        ),
        "actions": [],
    }


# ----------------------------------------------------------------------------- public entry point
def chat(
    db: Session,
    *,
    message: str,
    history: list[dict[str, str]],
    context: dict[str, Any],
    is_guest: bool,
    actor_key: str,
    ip_key: str = "",
) -> dict[str, Any]:
    text = (message or "").strip()
    if not text:
        raise AssistantError("Please type or speak a message first.", 400)
    if len(text) > MAX_MESSAGE_CHARS:
        raise AssistantError(f"Message is too long (up to {MAX_MESSAGE_CHARS} characters).", 400)

    info = provider_info()
    if not info["configured"]:
        raise AssistantError("The Plan2Photo AI assistant is not configured yet (XAI_API_KEY is missing).", 503)

    usage = check_and_record(db, is_guest, actor_key, ip_key)

    scenes = _load_scenes()
    if mock_enabled():
        raw = _mock_reply(text, scenes, context or {}, is_guest)
    else:
        raw = _call_xai(text, history or [], scenes, context or {}, is_guest)

    reply = str(raw.get("reply") or "").strip() or "I've reviewed your request."
    actions, blocked_guest_final = _clean_actions(raw.get("actions"), scenes, context or {}, is_guest)
    if blocked_guest_final and "waiting list" not in reply.lower():
        reply = reply.rstrip() + " " + FREE_TRY_FINAL_MSG

    return {
        "reply": reply,
        "actions": actions,
        "usage": usage,
        "provider": info["provider"],
        "model": info["model"],
    }
