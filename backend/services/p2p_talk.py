"""Conversational Plan2Photo assistant turns that do not require a room or project.

Used by Render Studio page 1 and as a fallback when a page-specific assistant
would otherwise repeat a setup question. No internet search. Answers come from
Plan2Photo's own product facts.
"""
from __future__ import annotations

import re
from typing import Any

LOOP = re.compile(r"which space are you working on", re.I)
QUESTION = re.compile(
    r"\?|^\W*(how|what|why|who|where|when|which|can|could|do|does|is|are|explain|tell me|help)\b",
    re.I,
)
BUILD = re.compile(r"\b(build|start the render|go ahead|make (the |my )?picture)\b", re.I)

HELP = (
    "Plan2Photo turns a plan, sketch, or photo into a rendering. "
    "I can answer questions and help with the work on this page. "
    "You do not need to pick a room first. "
    "If you want a picture, drop a plan or photo in the upload box and say build when you are ready. "
    "A render needs a complete plan or picture, and it stays locked to the plan dimensions."
)


def _history_text(history: Any) -> str:
    if not isinstance(history, list):
        return ""
    bits = []
    for item in history[-12:]:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or item.get("content") or "").strip()
        if text and not LOOP.search(text):
            bits.append(text)
    return " ".join(bits)


def reply(message: str, history: Any = None, *, has_files: bool = False, space: str = "") -> dict[str, Any]:
    text = re.sub(r"\s+", " ", message or "").strip()
    prior = _history_text(history)
    if not text:
        return {"reply": "Ask me a question, or tell me what you would like to do.", "command": "none"}
    if BUILD.search(text) and len(text.split()) < 8:
        if not has_files:
            return {"reply": "I can build the picture as soon as a plan or photo is in the upload box.", "command": "none"}
        return {"reply": "Building your picture now.", "command": "build"}
    if QUESTION.search(text) or prior:
        low = text.lower()
        if re.search(r"\bphotos?\b", low):
            answer = "Yes. You can start from a photo of a room, house, or yard, or from a plan or sketch. Drop the file in the upload box when you want a picture."
        elif "plan room" in low:
            answer = "The Plan Room is where Plan2Photo house and pool plan sets are browsed. I can explain that from Plan2Photo's own pages. I do not search the internet."
        elif "catalog" in low or "price" in low or "pricing" in low:
            answer = "The Verified Partner Catalog is opening as partner feeds go live. Plan2Photo does not show guessed prices or placeholder products. I can walk you through what is on the site today."
        elif "render" in low or "plan2photo" in low or "how" in low:
            answer = HELP
        else:
            answer = "I can answer that from Plan2Photo's own pages and tools. " + HELP
        if prior and text.lower() not in prior.lower():
            answer = "Following on from what you just asked: " + answer
        if space:
            answer += " I have noted the space you mentioned."
        return {"reply": answer, "command": "none"}
    if not has_files:
        return {
            "reply": "I heard you. Ask me anything about Plan2Photo, or drop a plan or photo when you want a picture. A room choice is optional.",
            "command": "none",
        }
    return {"reply": "Got it. I kept that with this conversation. Ask a follow-up, or say build when you are ready.", "command": "none"}
