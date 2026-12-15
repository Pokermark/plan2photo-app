/* v8.23.1: show / hide "eye" button on the password (and masked PIN) boxes of the sign-in screens -
   office app sign-in, Calhoun Field sign-in, the invite / reset-link "set password" screen, and the forced
   "Set your own password and PIN" screen in both apps. Default is hidden. The button is type="button" so it never
   submits the form; it does not take focus away from the box, so Enter still signs in and browser autofill is untouched.
   Labels follow the English | Español switch: "Show password" / "Hide password", "Mostrar contraseña" / "Ocultar contraseña". */
(function () {
  "use strict";
  var ROOTS = "#loginView, #inviteView, #firstLoginView";
  var EYE = '<svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true" focusable="false" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M1.5 12S5.5 5 12 5s10.5 7 10.5 7-4 7-10.5 7S1.5 12 1.5 12z"/><circle cx="12" cy="12" r="3"/></svg>';
  var EYE_OFF = '<svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true" focusable="false" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M17.94 17.94A10.6 10.6 0 0 1 12 19c-6.5 0-10.5-7-10.5-7a19.3 19.3 0 0 1 5.06-5.94"/><path d="M9.9 4.24A10.4 10.4 0 0 1 12 4c6.5 0 10.5 8 10.5 8a19.4 19.4 0 0 1-2.16 3.19"/><path d="M14.12 14.12A3 3 0 1 1 9.88 9.88"/><path d="M1.5 1.5l21 21"/></svg>';

  function lang() {
    try {
      if (window.i18n && typeof window.i18n.lang === "function") return window.i18n.lang() === "es" ? "es" : "en";
      return localStorage.getItem("co.lang") === "es" ? "es" : "en";
    } catch (_) { return "en"; }
  }
  function label(shown) {
    if (lang() === "es") return shown ? "Ocultar contrase\u00f1a" : "Mostrar contrase\u00f1a";
    return shown ? "Hide password" : "Show password";
  }

  var CSS = [
    ".pweye-wrap{position:relative;display:block;width:100%}",
    ".pweye-wrap>input.pweye-input{padding-right:52px!important;width:100%;box-sizing:border-box}",
    "button.pweye-btn{position:absolute;right:3px;top:50%;transform:translateY(-50%);width:44px;height:44px;min-width:44px;min-height:44px;padding:0;margin:0;border:0;border-radius:8px;background:transparent;color:inherit;opacity:.8;display:flex;align-items:center;justify-content:center;cursor:pointer;box-shadow:none;-webkit-tap-highlight-color:transparent;touch-action:manipulation}",
    "button.pweye-btn:hover{opacity:1;background:rgba(127,127,127,.14)}",
    "button.pweye-btn:focus-visible{opacity:1;outline:3px solid #ffb400;outline-offset:-2px}",
    "button.pweye-btn[aria-pressed=true]{opacity:1}",
    ".pweye-wrap>input.pweye-input::-ms-reveal,.pweye-wrap>input.pweye-input::-ms-clear{display:none}"
  ].join("\n");

  function addCss() {
    if (document.getElementById("pweyeCss")) return;
    var s = document.createElement("style"); s.id = "pweyeCss"; s.textContent = CSS;
    (document.head || document.documentElement).appendChild(s);
  }

  function paint(btn, input) {
    var shown = input.type === "text";
    btn.innerHTML = shown ? EYE_OFF : EYE;
    btn.setAttribute("aria-pressed", shown ? "true" : "false");
    var l = label(shown);
    btn.setAttribute("aria-label", l);
    btn.setAttribute("title", l);
  }

  function enhance(input) {
    if (input.dataset.pweye === "1") return;
    if (!input.closest(ROOTS)) return;
    input.dataset.pweye = "1";
    var wrap = document.createElement("span");
    wrap.className = "pweye-wrap";
    input.parentNode.insertBefore(wrap, input);
    wrap.appendChild(input);
    input.classList.add("pweye-input");
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "pweye-btn";
    btn.tabIndex = 0;
    var id = input.id || input.name || "pw";
    if (!input.id) input.id = "pweye_" + id + "_" + Math.random().toString(36).slice(2, 7);
    btn.setAttribute("aria-controls", input.id);
    paint(btn, input);
    /* keep focus (and the phone keyboard) in the box when the eye is tapped */
    btn.addEventListener("mousedown", function (e) { e.preventDefault(); });
    btn.addEventListener("click", function (e) {
      e.preventDefault(); e.stopPropagation();
      var start = null, end = null;
      try { start = input.selectionStart; end = input.selectionEnd; } catch (_) {}
      input.type = input.type === "password" ? "text" : "password";
      paint(btn, input);
      try { input.focus({ preventScroll: true }); if (start !== null) input.setSelectionRange(start, end); } catch (_) {}
    });
    wrap.appendChild(btn);
    var form = input.form;
    if (form && !form.dataset.pweyeReset) {
      form.dataset.pweyeReset = "1";
      form.addEventListener("reset", function () {
        setTimeout(function () {
          form.querySelectorAll("input.pweye-input").forEach(function (i) {
            i.type = "password";
            var b = i.parentNode.querySelector(".pweye-btn"); if (b) paint(b, i);
          });
        }, 0);
      });
    }
  }

  function scan() {
    addCss();
    document.querySelectorAll('#loginView input[type="password"], #inviteView input[type="password"], #firstLoginView input[type="password"]').forEach(enhance);
  }
  function relabel() {
    document.querySelectorAll("input.pweye-input").forEach(function (i) {
      var b = i.parentNode.querySelector(".pweye-btn"); if (b) paint(b, i);
    });
  }

  function start() {
    scan();
    new MutationObserver(function () { scan(); }).observe(document.body, { childList: true, subtree: true });
    window.addEventListener("co:lang", function () { setTimeout(relabel, 0); });
    document.addEventListener("click", function (e) {
      if (e.target.closest && e.target.closest("[data-lang]")) setTimeout(relabel, 0);
    });
    new MutationObserver(relabel).observe(document.documentElement, { attributes: true, attributeFilter: ["lang"] });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start); else start();
})();
