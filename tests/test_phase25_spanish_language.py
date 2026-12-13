"""Phase 25 (v8.9.1): English / Spanish language mode.

The UI layer lives in frontend/i18n.js (+ i18n_dict.js, i18n.css). These tests pin the dictionary contract
(every English key has a Spanish value and vice versa, placeholders match, patterns compile), the English | Español toggle
markup on every page (top bar, sign-in screen, invite screen), the script order, the service-worker cache list,
and run the real i18n.js engine under node (when node is installed) to prove the sign-in and time-clock text
switches to Spanish while user data is left alone."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
HTML = (FRONTEND / "index.html").read_text(encoding="utf-8")
SW = (FRONTEND / "sw.js").read_text(encoding="utf-8")


def _dict() -> dict:
    src = (FRONTEND / "i18n_dict.js").read_text(encoding="utf-8")
    prefix = "window.I18N_DICT = "
    body = src[src.index(prefix) + len(prefix):].strip()
    assert body.endswith(";")
    return json.loads(body[:-1])


D = _dict()
PARAM = re.compile(r"\{(\w+)\}")


# ----------------------------------------------------------------------------- dictionary contract
def test_every_english_key_exists_in_spanish_and_vice_versa():
    assert D["en"], "keyed English dictionary is empty"
    assert set(D["en"]) == set(D["es"])
    for k, v in D["es"].items():
        assert v.strip(), k
        assert D["en"][k].strip(), k


def test_keyed_strings_keep_the_same_placeholders():
    for k in D["en"]:
        assert sorted(PARAM.findall(D["en"][k])) == sorted(PARAM.findall(D["es"][k])), k


def test_phrase_dictionary_is_clean():
    ph = D["phrases"]
    assert len(ph) > 1000
    for k, v in ph.items():
        assert k == k.strip() and k, repr(k)
        assert isinstance(v, str) and v.strip(), k
        assert k != v, "identity entries are dropped: " + k


def test_patterns_compile_and_reference_real_groups():
    assert len(D["patterns"]) > 50
    for src, flags, tpl in D["patterns"]:
        rx = re.compile(src)
        for m in re.findall(r"\{t?(\d)\}", tpl):
            assert int(m) <= rx.groups, (src, tpl)
    for src, repl in D["subs"]:
        re.compile(src)
        assert repl


def test_tab_bar_has_a_short_spanish_label_for_every_tab():
    tabs = re.findall(r'<button data-tab="[a-z]+"[^>]*><span>[^<]*</span>([^<]+?)(?: <b|</button>)', HTML)
    assert len(tabs) >= 12
    for label in tabs:
        label = label.replace("&amp;", "&").strip()
        assert label in D["nav"], label
        assert len(D["nav"][label]) <= 16, "tab labels must fit a phone: " + label


def test_priority_screens_are_translated():
    ph = D["phrases"]
    must = [
        # sign-in / invite / PIN
        "Sign in to continue", "Email", "Password", "Sign In", "New password", "Confirm password", "Set Password & Sign In",
        "4-digit PIN", "Wrong clock PIN", "Wrong email or password",
        # time clock
        "Time Clock", "Off the clock", "Job", "What are you working on?", "Include GPS location", "Take Photo (Required)",
        "Clock In", "Clock Out & Submit Hours", "Break (minutes)", "A clock-in photo is required", "A clock-out photo is required",
        # photos / receipts
        "Job Photos", "Send Photo", "Submit Receipt", "Field Receipt Capture", "Vendor", "Paid with",
        # field ops
        "Daily Field Logs", "Save Daily Log", "Job Schedule", "Punch List", "Save Punch Item",
        # common buttons
        "Save", "Cancel", "Delete", "Search", "Refresh",
    ]
    missing = [m for m in must if m not in ph]
    assert not missing, missing
    assert ph["Clock In"] == "Marcar entrada" and ph["Clock Out"] == "Marcar salida"
    assert ph["Receipts"] == "Recibos"


def test_cost_codes_dollar_amounts_and_user_data_are_left_alone():
    ph = D["phrases"]
    assert not any(re.match(r"^\d\d (General|Concrete|Finishes|Electrical)", k) for k in ph), "CSI division names stay English"
    assert not any(k.startswith("SAMPLE-") for k in ph)


# ----------------------------------------------------------------------------- toggle markup + wiring
def test_toggle_is_in_the_top_bar_and_on_the_sign_in_and_invite_screens():
    top = HTML[HTML.index('<header class="topbar">'):HTML.index("</header>")]
    login = HTML[HTML.index('<div id="loginView"'):HTML.index('<div id="inviteView"')]
    invite = HTML[HTML.index('<div id="inviteView"'):HTML.index('<div id="aiBackdrop"')]
    for part in (top, login, invite):
        assert 'data-lang="en"' in part and 'data-lang="es"' in part
        assert ">English<" in part and ">Espa&ntilde;ol<" in part, "v8.9.1: full words, not EN / ES"
        assert ">EN<" not in part and ">ES<" not in part
        assert 'aria-label="Switch to English"' in part and 'aria-label="Cambiar a espa&ntilde;ol"' in part
    assert top.index('class="langtog"') < top.index('id="netPill"'), "toggle comes first so it never wraps off a phone"
    assert (FRONTEND / "i18n.css").exists() and '<link rel="stylesheet" href="/i18n.css">' in HTML


def test_scripts_load_dictionary_then_engine_before_the_app():
    order = re.findall(r'<script src="/([a-z0-9_]+\.js)"></script>', HTML)
    assert order.index("i18n_dict.js") < order.index("i18n.js") < order.index("app.js")
    assert order.index("i18n.js") < order.index("themes.js")


def test_service_worker_caches_the_language_files():
    for f in ('"/i18n.js"', '"/i18n_dict.js"', '"/i18n.css"'):
        assert f in SW, f


def test_engine_persists_choice_defaults_to_english_and_sets_html_lang():
    js = (FRONTEND / "i18n.js").read_text(encoding="utf-8")
    assert 'localStorage.getItem(KEY)' in js and 'var KEY = "co.lang"' in js
    assert 'var lang = "en"' in js, "English is the default"
    assert 'setAttribute("lang", l)' in js and "MutationObserver" in js
    assert "co:lang" in js


# ----------------------------------------------------------------------------- run the real engine under node
NODE = shutil.which("node")


def _run_engine(lang: str, calls: list[str]) -> list:
    harness = r"""
const fs = require('fs'); const vm = require('vm');
const ctx = { console, localStorage: { getItem: () => %s, setItem() {} },
  document: { body: null, documentElement: { setAttribute() {} }, addEventListener() {}, getElementById() { return null; }, querySelectorAll() { return []; } },
  CustomEvent: function () {}, Array, Object, RegExp, Date, String, Number, JSON, Math };
ctx.window = ctx; vm.createContext(ctx);
vm.runInContext(fs.readFileSync(%s, 'utf8'), ctx);
vm.runInContext(fs.readFileSync(%s, 'utf8'), ctx);
const out = [%s].map(f => f(ctx.i18n));
console.log(JSON.stringify(out));
""" % (json.dumps(lang), json.dumps(str(FRONTEND / "i18n_dict.js")), json.dumps(str(FRONTEND / "i18n.js")), ",".join(calls))
    res = subprocess.run([NODE, "-e", harness], capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


@pytest.mark.skipif(not NODE, reason="node is not installed")
def test_engine_translates_sign_in_and_time_clock_text_to_spanish():
    out = _run_engine("es", [
        'i => i.tr("Sign In")', 'i => i.tr("Clock In")', 'i => i.tr("Clock Out & Submit Hours")',
        'i => i.tr("  Take Photo (Required)  ")', 'i => i.tr("\\u{1F4F7} Take Photo (Required)")',
        'i => i.tr("Signed in as Dana Whitfield")', 'i => i.tr("Wrong clock PIN")',
        'i => i.t("clock.needPin")', 'i => i.t("receipt.submitted", {id: 7, amount: "$12.50"})',
        'i => i.tr("Biloxi Coastal Retail Build-Out")', 'i => i.tr("06 Wood, Plastics, and Composites")', 'i => i.tr("$1,234.56")',
        'i => i.lang()', 'i => i.locale()',
    ])
    assert out[0] == "Iniciar sesión"
    assert out[1] == "Marcar entrada" and out[2] == "Marcar salida y enviar horas"
    assert out[3] == "  Tomar foto (obligatoria)  "                     # whitespace kept
    assert out[4].endswith("Tomar foto (obligatoria)") and out[4].startswith("\U0001F4F7")
    assert out[5] == "Sesión iniciada como Dana Whitfield"
    assert out[6] == "PIN del reloj incorrecto"
    assert out[7] == "Ingrese su PIN de 4 dígitos"
    assert out[8] == "Recibo n.º 7 enviado: $12.50"
    assert out[9] == "Biloxi Coastal Retail Build-Out"                 # job names untouched
    assert out[10] == "06 Wood, Plastics, and Composites"              # CSI division text untouched
    assert out[11] == "$1,234.56"                                      # dollar amounts untouched
    assert out[12] == "es" and out[13] == "es-US"


@pytest.mark.skipif(not NODE, reason="node is not installed")
def test_engine_stays_english_by_default():
    out = _run_engine("null", ['i => i.tr("Clock In")', 'i => i.t("clock.needPin")', 'i => i.lang()', 'i => i.locale()'])
    assert out == ["Clock In", "Enter your 4-digit PIN", "en", "en-US"]


def test_toggle_spells_out_english_and_espanol_and_stacks_on_phones():
    """v8.9.1: the toggle reads English | Español; side by side on desktop and the sign-in corner,
    stacked (English over Español) in the phone top bar; tap targets at least 40px tall."""
    assert HTML.count(">English</button>") == 3 and HTML.count(">Espa&ntilde;ol</button>") == 3
    css = (FRONTEND / "i18n.css").read_text(encoding="utf-8")
    assert "min-height:40px" in css
    phone = css[css.index("@media (max-width:520px)"):]
    assert ".topctl .langtog{order:-1;flex-direction:column" in phone
    assert ".langtog.floating" not in phone, "the sign-in / invite corner toggle stays side by side"
