/* Plan2Photo™ Push-to-Talk for prompt / request fields.
   Voice engine: the browser's native Web Speech API
   (window.SpeechRecognition || window.webkitSpeechRecognition).
   Chrome's built-in voice recognition is the explicitly approved engine.
   lang "en-US", interimResults true. Speech never auto-submits a form. */
(function () {
  "use strict";
  if (window.__p2pVoice) return;
  window.__p2pVoice = true;

  var SELECTORS = [
    "#rnRefText",
    "#rnNoteIn",
    "#rnRevText",
    "#rnCustTitle",
    "#rnCustView",
    "#rnCustCant",
    "#rnCustNotes",
    "#pmText",
    "#pmRev",
    "#ppMeas",
    "#instr",
    "[data-p2p-voice]"
  ];

  var MSG = {
    listen: "Listening… tap to stop",
    unsupported: "Voice input isn't available in this browser. Please type your request instead.",
    denied: "Microphone permission was denied. Allow the microphone, or type your request.",
    nospeech: "No speech was detected. Tap the microphone and try again, or type your request.",
    error: "Voice input didn't work. Please try again, or type your request."
  };

  var MIC_SVG = '<svg class="p2p-voice-icon" viewBox="0 0 24 24" width="18" height="18" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="2" width="6" height="12" rx="3" fill="currentColor" stroke="none"/><path d="M5 11a7 7 0 0 0 14 0"/><path d="M12 18v4"/><path d="M8 22h8"/></svg>';

  var active = null;

  function SpeechEngine() {
    return window.SpeechRecognition || window.webkitSpeechRecognition || null;
  }

  function supported() {
    return typeof SpeechEngine() === "function";
  }

  function joinSpeech(base, spoken) {
    var left = String(base == null ? "" : base);
    var right = String(spoken == null ? "" : spoken).replace(/\s+/g, " ").trim();
    if (!right) return left;
    if (!left) return right;
    if (/\s$/.test(left)) return left + right;
    return left + " " + right;
  }

  function clip(el, value) {
    var max = el && el.maxLength;
    if (typeof max === "number" && max > 0 && value.length > max) return value.slice(0, max);
    return value;
  }

  function setValue(el, value) {
    if (!el) return;
    el.value = clip(el, value);
    try { el.dispatchEvent(new Event("input", { bubbles: true })); } catch (_) {}
  }

  function statusEl(input) {
    var wrap = input && input.closest && input.closest(".p2p-voice-field");
    return wrap ? wrap.querySelector(".p2p-voice-status") : null;
  }

  function micEl(input) {
    var wrap = input && input.closest && input.closest(".p2p-voice-field");
    return wrap ? wrap.querySelector(".p2p-voice-mic") : null;
  }

  function setStatus(input, text, kind) {
    var st = statusEl(input);
    if (!st) return;
    st.textContent = text || "";
    st.classList.toggle("err", kind === "err");
    st.classList.toggle("live", kind === "live");
  }

  function setListeningUi(input, on) {
    var btn = micEl(input);
    if (!btn) return;
    btn.classList.toggle("listening", !!on);
    btn.setAttribute("aria-pressed", on ? "true" : "false");
    btn.setAttribute("aria-label", on ? "Stop listening" : "Speak your request");
    btn.title = on ? "Listening… tap to stop" : "Tap to speak your request";
    if (on) setStatus(input, MSG.listen, "live");
  }

  function cleanupRecognition(rec) {
    if (!rec) return;
    try { rec.onresult = null; rec.onerror = null; rec.onend = null; rec.onnomatch = null; rec.onspeechend = null; } catch (_) {}
    try { rec.abort(); } catch (_) {
      try { rec.stop(); } catch (__) {}
    }
  }

  function stopActive(opts) {
    opts = opts || {};
    if (!active) return;
    var session = active;
    active = null;
    session.stopping = true;
    if (session.rec) {
      try { session.rec.stop(); } catch (_) {
        cleanupRecognition(session.rec);
      }
    }
    setListeningUi(session.input, false);
    if (!opts.keepStatus) {
      var st = statusEl(session.input);
      if (st && st.classList.contains("live")) setStatus(session.input, "", "");
    }
  }

  function finishSession(session, message, kind) {
    if (!session) return;
    if (active === session) active = null;
    cleanupRecognition(session.rec);
    session.rec = null;
    setListeningUi(session.input, false);
    if (message) setStatus(session.input, message, kind || "err");
    else {
      var st = statusEl(session.input);
      if (st && st.classList.contains("live")) setStatus(session.input, "", "");
    }
    try { session.input.focus(); } catch (_) {}
  }

  function startListening(input) {
    var Engine = SpeechEngine();
    if (!Engine) {
      setStatus(input, MSG.unsupported, "err");
      try { input.focus(); } catch (_) {}
      return;
    }
    if (active && active.input === input) {
      stopActive();
      return;
    }
    if (active) stopActive();

    var rec;
    try { rec = new Engine(); } catch (_) {
      setStatus(input, MSG.unsupported, "err");
      return;
    }

    rec.lang = "en-US";
    rec.interimResults = true;
    rec.continuous = false;
    rec.maxAlternatives = 1;

    var session = {
      input: input,
      rec: rec,
      base: input.value || "",
      heard: false,
      stopping: false,
      lastError: ""
    };
    active = session;
    setListeningUi(input, true);

    rec.onresult = function (ev) {
      if (active !== session) return;
      var spoken = "";
      try {
        for (var i = 0; i < ev.results.length; i++) {
          spoken += ev.results[i][0].transcript || "";
        }
      } catch (_) { return; }
      spoken = spoken.replace(/\s+/g, " ").trim();
      if (spoken) session.heard = true;
      setValue(input, joinSpeech(session.base, spoken));
    };

    rec.onerror = function (ev) {
      if (active !== session && !session.stopping) return;
      var err = (ev && ev.error) || "";
      session.lastError = err;
      if (err === "aborted") return;
      if (err === "not-allowed" || err === "service-not-allowed") {
        finishSession(session, MSG.denied, "err");
        return;
      }
      if (err === "no-speech") {
        finishSession(session, MSG.nospeech, "err");
        return;
      }
      finishSession(session, MSG.error, "err");
    };

    rec.onend = function () {
      if (session.rec !== rec) return;
      if (session.lastError === "not-allowed" || session.lastError === "service-not-allowed" || session.lastError === "no-speech") {
        return;
      }
      if (!session.heard && !session.stopping) {
        finishSession(session, MSG.nospeech, "err");
        return;
      }
      finishSession(session, "", "");
    };

    try {
      rec.start();
    } catch (_) {
      finishSession(session, MSG.error, "err");
    }
  }

  function onMicClick(ev) {
    ev.preventDefault();
    ev.stopPropagation();
    var btn = ev.currentTarget;
    var wrap = btn.closest(".p2p-voice-field");
    var input = wrap && wrap.querySelector("textarea, input");
    if (!input) return;
    if (!supported()) {
      setStatus(input, MSG.unsupported, "err");
      try { input.focus(); } catch (_) {}
      return;
    }
    startListening(input);
  }

  function attach(input) {
    if (!input || input.nodeType !== 1) return null;
    if (input.closest && input.closest(".p2p-voice-field")) return input.closest(".p2p-voice-field");
    var parent = input.parentNode;
    if (!parent) return null;

    var wrap = document.createElement("div");
    wrap.className = "p2p-voice-field";
    parent.insertBefore(wrap, input);
    wrap.appendChild(input);

    var bar = document.createElement("div");
    bar.className = "p2p-voice-bar";

    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "p2p-voice-mic";
    btn.setAttribute("aria-pressed", "false");
    btn.setAttribute("aria-label", "Speak your request");
    btn.title = "Tap to speak your request";
    btn.innerHTML = MIC_SVG + '<span class="p2p-voice-label">Mic</span>';
    btn.addEventListener("click", onMicClick);

    var status = document.createElement("span");
    status.className = "p2p-voice-status";
    status.setAttribute("role", "status");
    status.setAttribute("aria-live", "polite");

    bar.appendChild(btn);
    bar.appendChild(status);
    wrap.appendChild(bar);

    if (!supported()) {
      btn.title = MSG.unsupported;
    }
    return wrap;
  }

  function attachAll(root) {
    var scope = root && root.querySelectorAll ? root : document;
    SELECTORS.forEach(function (sel) {
      var nodes;
      try { nodes = scope.querySelectorAll(sel); } catch (_) { return; }
      for (var i = 0; i < nodes.length; i++) attach(nodes[i]);
    });
    if (scope !== document && scope.matches) {
      SELECTORS.forEach(function (sel) {
        try { if (scope.matches(sel)) attach(scope); } catch (_) {}
      });
    }
  }

  function unmount() {
    stopActive({ keepStatus: true });
    if (active) finishSession(active, "", "");
    active = null;
  }

  function watch() {
    attachAll(document);
    var Obs = window.MutationObserver;
    if (Obs) {
      var obs = new Obs(function () {
        if (active && active.input && !document.contains(active.input)) {
          finishSession(active, "", "");
        }
        attachAll(document);
      });
      obs.observe(document.documentElement, { childList: true, subtree: true });
      window.__p2pVoiceObserver = obs;
    }
    window.addEventListener("pagehide", unmount);
    window.addEventListener("beforeunload", unmount);
  }

  window.P2PVoice = {
    supported: supported,
    attach: attach,
    attachAll: attachAll,
    joinSpeech: joinSpeech,
    stop: stopActive,
    unmount: unmount,
    messages: MSG,
    selectors: SELECTORS
  };

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", watch);
  else watch();
})();
