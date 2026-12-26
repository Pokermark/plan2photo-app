"""Assistants answer directly, remember the conversation, and never loop on a room question."""
from pathlib import Path

from backend.services import p2p_assistant as svc
from backend.services import p2p_talk

ROOT = Path(__file__).resolve().parents[1]
STUDIO = (ROOT / "frontend" / "render_studio.js").read_text()
DRAWER = (ROOT / "frontend" / "p2p_assistant.js").read_text()
VOICE = (ROOT / "frontend" / "p2p_voice_pick.js").read_text()


def test_studio_no_longer_requires_a_space_before_answering():
    assert "Which space are you working on?" not in STUDIO
    assert 'call("POST", "/assistant"' in STUDIO
    assert "which space are you working on" in STUDIO  # stuck-history cleanup only
    assert "Walk Me Through It" in STUDIO
    assert "P.guided && guideWait" in STUDIO


def test_voice_dropdown_is_present_and_remembered():
    html = (ROOT / "frontend" / "render_studio.html").read_text()
    assert 'id="voicePick"' in html
    assert 'id="voicePreview"' in html
    assert "p2p-voice-name" in VOICE
    assert "p2pAiVoice" in DRAWER
    assert "speechSynthesis" in DRAWER


def test_general_question_without_a_room_gets_a_direct_answer():
    first = p2p_talk.reply("What is a rendering?", history=[])
    assert "which space" not in first["reply"].lower()
    assert "Plan2Photo" in first["reply"]
    follow = p2p_talk.reply("Can you do that from a photo?", history=[
        {"who": "customer", "text": "What is a rendering?"},
        {"who": "assistant", "text": first["reply"]},
    ])
    assert "which space" not in follow["reply"].lower()
    task = p2p_talk.reply("Please build the picture", history=[], has_files=False)
    assert task["command"] == "none"
    ready = p2p_talk.reply("build", history=[], has_files=True)
    assert ready["command"] == "build"


def test_stuck_loop_history_does_not_block_the_next_answer():
    stuck = [
        {"who": "assistant", "text": "Which space are you working on? For example, the kitchen, the living room, or the outside of the house."},
        {"who": "customer", "text": "How does Plan2Photo work?"},
        {"who": "assistant", "text": "Which space are you working on? For example, the kitchen, the living room, or the outside of the house."},
    ]
    out = p2p_talk.reply("How does Plan2Photo work?", history=stuck)
    assert "which space" not in out["reply"].lower()
    assert "plan2photo" in out["reply"].lower()
    assert "which space" not in out["reply"].lower()


def test_design_assistant_prompt_answers_without_a_room():
    prompt = svc._system_prompt([], {}, False)
    assert "Never require the user to pick a room" in prompt
    assert "Do not search the internet" in prompt
    mock = svc._mock_reply("What can you help me with?", [], {}, False)
    assert "pick a room first" in mock["reply"]
    assert mock["actions"] == []
