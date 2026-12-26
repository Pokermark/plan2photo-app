/* Plan2Photo(TM) AI Design Assistant - design co-pilot & app help (APP_MODE=plan2photo) */
(function () {
  if (window.P2PAssistant) return;

  var state = {
    open: false,
    busy: false,
    status: null,
    history: [],
    recognition: null,
    listening: false,
  };
  try {
    var saved = JSON.parse(sessionStorage.getItem("p2p-ai-history") || "[]");
    if (Array.isArray(saved)) state.history = saved.filter(function (m) { return m && (m.role === "user" || m.role === "assistant") && m.content; }).slice(-20);
  } catch (_) {}
  function keepHistory() {
    try { sessionStorage.setItem("p2p-ai-history", JSON.stringify(state.history.slice(-20))); } catch (_) {}
  }

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function qs(sel, root) { return (root || document).querySelector(sel); }

  function reqJSON(url, opts) {
    opts = opts || {};
    return fetch(url, {
      method: opts.method || "GET",
      credentials: "same-origin",
      headers: opts.body ? { "Content-Type": "application/json" } : undefined,
      body: opts.body ? JSON.stringify(opts.body) : undefined,
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok) {
          var err = new Error(j.detail || ("Request failed (" + r.status + ")"));
          err.status = r.status;
          err.data = j;
          throw err;
        }
        return j;
      });
    });
  }

  function getRenderContext() {
    if (window.CoRendering && typeof window.CoRendering.getState === "function") {
      try { return window.CoRendering.getState(); } catch (_) {}
    }
    var sc = document.getElementById("rnScene");
    var jb = document.getElementById("rnJob");
    return {
      scene_type: sc ? sc.value : "",
      options: {},
      job_id: jb && jb.value ? +jb.value : null,
      active_render_id: null,
      active_render_status: "",
      active_render_scene_label: "",
    };
  }

  function buildUI() {
    if (document.getElementById("p2pAiDrawer")) return;

    var fab = document.createElement("button");
    fab.type = "button";
    fab.id = "p2pAiFab";
    fab.setAttribute("aria-haspopup", "dialog");
    fab.setAttribute("aria-controls", "p2pAiDrawer");
    fab.innerHTML = '<span class="p2p-ai-spark" aria-hidden="true">&#10022;</span><span>Design Assistant</span>';
    fab.addEventListener("click", openDrawer);
    document.body.appendChild(fab);

    var drawer = document.createElement("aside");
    drawer.id = "p2pAiDrawer";
    drawer.setAttribute("role", "dialog");
    drawer.setAttribute("aria-modal", "false");
    drawer.setAttribute("aria-label", "Plan2Photo Design Assistant");
    drawer.setAttribute("aria-hidden", "true");
    drawer.innerHTML =
      '<div class="p2p-ai-head">' +
        '<div class="p2p-ai-head-title">' +
          '<h2><span aria-hidden="true">&#10022;</span> Plan2Photo&#8482; Design Assistant</h2>' +
          '<span>Design co-pilot &amp; app help</span>' +
        '</div>' +
        '<button type="button" class="p2p-ai-close" id="p2pAiClose" aria-label="Close assistant">&times;</button>' +
      '</div>' +
      '<div class="p2p-ai-bar">' +
        '<span id="p2pAiModeText">Ask anything or describe finishes to update</span>' +
        '<span class="p2p-ai-pill" id="p2pAiQuota">Ready</span>' +
      '</div>' +
      '<div class="p2p-ai-voice"><label>Voice <select id="p2pAiVoice" aria-label="Choose a voice"></select></label>' +
        '<button type="button" class="p2p-ai-btn" id="p2pAiVoicePreview">Preview</button></div>' +
      '<div class="p2p-ai-log" id="p2pAiLog" aria-live="polite">' +
        '<div class="p2p-ai-welcome" id="p2pAiWelcome">' +
          '<p><b>Hi! I\'m your Plan2Photo&#8482; Design Assistant.</b> Tell me the look you want in plain English, ask for color or material ideas, or ask how any feature works. I can update your render controls and run quick Draft previews, and I\'ll always ask before using a Final credit.</p>' +
          '<div class="p2p-ai-chips">' +
            '<button type="button" class="p2p-ai-chip" data-prompt="Try sage green cabinets with brushed brass pulls and warm oak floors">Try sage green cabinets &amp; brass pulls</button>' +
            '<button type="button" class="p2p-ai-chip" data-prompt="Switch to a coastal exterior with board and batten siding, bronze roof, and golden hour lighting and run a draft">Coastal exterior + Draft preview</button>' +
            '<button type="button" class="p2p-ai-chip" data-prompt="How do Drafts and Finals work?">How do Drafts vs Finals work?</button>' +
          '</div>' +
        '</div>' +
      '</div>' +
      '<form class="p2p-ai-form" id="p2pAiForm" autocomplete="off">' +
        '<div class="p2p-ai-row">' +
          '<textarea id="p2pAiInput" class="p2p-ai-input" rows="2" maxlength="1500" placeholder="Describe a look or ask a question..."></textarea>' +
          '<button type="button" id="p2pAiMic" class="p2p-ai-mic" title="Tap, speak, then tap again to stop" aria-label="Speak your request">' +
            '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><rect x="9" y="2" width="6" height="12" rx="3" fill="currentColor"/><path d="M5 11a7 7 0 0 0 14 0M12 18v4M8 22h8"/></svg>' +
            '<span>Talk</span>' +
          '</button>' +
          '<button type="submit" id="p2pAiSend" class="p2p-ai-send">Send</button>' +
        '</div>' +
        '<div class="p2p-ai-foot">' +
          '<span>Drafts run right away &middot; Finals always ask first</span>' +
          '<span id="p2pAiMicHint"></span>' +
        '</div>' +
      '</form>';
    document.body.appendChild(drawer);

    qs("#p2pAiClose", drawer).addEventListener("click", closeDrawer);
    qs("#p2pAiForm", drawer).addEventListener("submit", function (ev) {
      ev.preventDefault();
      sendMessage(qs("#p2pAiInput", drawer).value);
    });
    qs("#p2pAiInput", drawer).addEventListener("keydown", function (ev) {
      if (ev.key === "Enter" && !ev.shiftKey) {
        ev.preventDefault();
        sendMessage(ev.target.value);
      }
    });
    drawer.addEventListener("click", function (ev) {
      var chip = ev.target.closest(".p2p-ai-chip");
      if (chip && chip.dataset.prompt) {
        sendMessage(chip.dataset.prompt);
      }
    });

    setupVoice(qs("#p2pAiMic", drawer), qs("#p2pAiInput", drawer), qs("#p2pAiMicHint", drawer));
    if (window.P2PVoicePick) window.P2PVoicePick.bind(qs("#p2pAiVoice", drawer), qs("#p2pAiVoicePreview", drawer));
    if (state.history.length) {
      var welcome = document.getElementById("p2pAiWelcome");
      if (welcome) welcome.hidden = true;
      state.history.forEach(function (m) {
        if (m.role === "assistant" && /which space are you working on/i.test(m.content)) return;
        addMessage(m.role, m.content);
      });
    }

    // Also unhide & wire the inline "Ask the AI assistant" button in the Rendering tab
    var inlineBtn = document.getElementById("rnAskAi");
    if (inlineBtn) inlineBtn.hidden = false;
  }

  function setupVoice(micBtn, inputEl, hintEl) {
    var SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) {
      micBtn.title = "Voice input isn't supported in this browser - type your request instead.";
      micBtn.addEventListener("click", function () {
        if (hintEl) hintEl.textContent = "Voice input needs a browser with speech support.";
        inputEl.focus();
      });
      return;
    }
    micBtn.addEventListener("click", function () {
      if (state.listening && state.recognition) {
        state.recognition.stop();
        return;
      }
      var rec = new SR();
      rec.lang = (window.i18n && window.i18n.lang && window.i18n.lang() === "es") ? "es-US" : "en-US";
      rec.interimResults = true;
      rec.continuous = false;
      state.recognition = rec;
      state.listening = true;
      micBtn.classList.add("listening");
      micBtn.querySelector("span").textContent = "Stop";
      if (hintEl) hintEl.textContent = "Listening... speak now";

      var baseText = inputEl.value.trim();
      rec.onresult = function (ev) {
        var spoken = "";
        for (var i = 0; i < ev.results.length; i++) {
          spoken += ev.results[i][0].transcript;
        }
        inputEl.value = (baseText ? baseText + " " : "") + spoken.trim();
      };
      rec.onerror = function () {
        if (hintEl) hintEl.textContent = "Couldn't hear voice input - try again or type.";
      };
      rec.onend = function () {
        state.listening = false;
        micBtn.classList.remove("listening");
        micBtn.querySelector("span").textContent = "Talk";
        if (hintEl && hintEl.textContent.indexOf("Listening") === 0) hintEl.textContent = "";
        inputEl.focus();
      };
      try { rec.start(); } catch (_) {
        state.listening = false;
        micBtn.classList.remove("listening");
      }
    });
  }

  function updateQuotaUI(usage) {
    if (!usage) return;
    state.status = Object.assign({}, state.status || {}, usage);
    var pill = document.getElementById("p2pAiQuota");
    var mode = document.getElementById("p2pAiModeText");
    if (!pill) return;
    var rem = typeof usage.remaining === "number" ? usage.remaining : null;
    var lim = typeof usage.limit === "number" ? usage.limit : null;
    if (rem != null && lim != null) {
      pill.textContent = usage.free_try
        ? (rem + " of " + lim + " free messages left")
        : (rem + " of " + lim + " left today");
      pill.classList.toggle("warn", rem > 0 && rem <= 2);
      pill.classList.toggle("full", rem <= 0);
    }
    if (mode && usage.free_try) {
      mode.textContent = "Free preview assistant (24h cap)";
    }
  }

  function refreshStatus() {
    return reqJSON("/v1/p2p/assistant/status").then(function (st) {
      updateQuotaUI(st);
      return st;
    }).catch(function () { return null; });
  }

  function scrollLog() {
    var log = document.getElementById("p2pAiLog");
    if (log) log.scrollTop = log.scrollHeight;
  }

  function addMessage(role, text) {
    var log = document.getElementById("p2pAiLog");
    if (!log) return null;
    var div = document.createElement("div");
    div.className = "p2p-ai-msg " + role;
    div.textContent = text;
    log.appendChild(div);
    scrollLog();
    return div;
  }

  function renderSummaryTags(items) {
    if (!items || !items.length) return "";
    return '<div class="p2p-ai-tags">' + items.map(function (it) {
      return '<span class="p2p-ai-tag"><b>' + esc(it.field) + ':</b> ' + esc(it.value) + '</span>';
    }).join("") + '</div>';
  }

  function handleAction(act) {
    var log = document.getElementById("p2pAiLog");
    if (!log || !act || !act.type) return;

    if (act.type === "apply_settings" || act.type === "queue_draft") {
      var appliedPromise = (window.CoRendering && window.CoRendering.applySettings)
        ? window.CoRendering.applySettings(act.scene_type, act.options || {}, act.paint_picks || {}, act.note || "")
        : Promise.resolve();

      appliedPromise.then(function () {
        var card = document.createElement("div");
        card.className = "p2p-ai-card";
        if (act.type === "queue_draft") {
          card.innerHTML =
            '<div class="p2p-ai-card-h">&#10003; Settings applied &amp; Draft preview started</div>' +
            renderSummaryTags(act.summary_items) +
            '<p class="p2p-ai-draft-status">Starting your quick Draft preview now...</p>';
          log.appendChild(card);
          scrollLog();
          if (window.CoRendering && window.CoRendering.makeDraft) {
            window.CoRendering.makeDraft().then(function (res) {
              var st = qs(".p2p-ai-draft-status", card);
              if (st) st.textContent = res && res.ok ? "Draft preview queued. Watch progress in the Rendering panel." : (res && res.reason ? res.reason : "Tap Make Draft to start.");
            });
          }
        } else {
          card.innerHTML =
            '<div class="p2p-ai-card-h">&#10003; Applied to render controls</div>' +
            renderSummaryTags(act.summary_items) +
            '<div class="p2p-ai-card-acts">' +
              '<button type="button" class="p2p-ai-btn primary" data-p2p-act="run-draft">Run Draft preview</button>' +
            '</div>';
          qs('[data-p2p-act="run-draft"]', card).addEventListener("click", function (ev) {
            var btn = ev.currentTarget;
            btn.disabled = true;
            btn.textContent = "Starting Draft...";
            if (window.CoRendering && window.CoRendering.makeDraft) {
              window.CoRendering.makeDraft().then(function (res) {
                btn.textContent = res && res.ok ? "Draft started" : "Pick a project first";
                if (!res || !res.ok) btn.disabled = false;
              });
            }
          });
          log.appendChild(card);
          scrollLog();
        }
      });
      return;
    }

    if (act.type === "confirm_final") {
      var fcard = document.createElement("div");
      fcard.className = "p2p-ai-card final-guard";
      var rid = act.render_id;
      var hasDraft = rid != null && rid !== "";
      fcard.innerHTML =
        '<div class="p2p-ai-card-h">&#9888; Confirm Full HD Final (1920&times;1080)</div>' +
        '<p>' + esc(act.summary || "Make a Full HD Final (1920x1080) from your current finished draft.") +
        ' This spends <b>1 Final render credit</b> and takes a few minutes. Draft previews never use Final credits.</p>' +
        '<div class="p2p-ai-card-acts">' +
          (hasDraft
            ? '<button type="button" class="p2p-ai-btn amber" data-p2p-act="confirm-final">Confirm &amp; spend 1 Final credit</button>'
            : '<span style="font-size:12px;color:#92400e">Run and finish a Draft first so you can approve it as a Final.</span>') +
          '<button type="button" class="p2p-ai-btn" data-p2p-act="cancel-final">Cancel</button>' +
        '</div>';

      var okBtn = qs('[data-p2p-act="confirm-final"]', fcard);
      var cancelBtn = qs('[data-p2p-act="cancel-final"]', fcard);
      if (cancelBtn) {
        cancelBtn.addEventListener("click", function () {
          fcard.innerHTML = '<div class="p2p-ai-card-h">Final render cancelled</div><p>No Final render credit was used.</p>';
        });
      }
      if (okBtn) {
        okBtn.addEventListener("click", function () {
          okBtn.disabled = true;
          if (cancelBtn) cancelBtn.disabled = true;
          okBtn.textContent = "Starting Final...";
          var p = (window.CoRendering && window.CoRendering.approveFinal)
            ? window.CoRendering.approveFinal(rid)
            : reqJSON("/v1/renders/" + encodeURIComponent(rid) + "/approve", { method: "POST" });
          p.then(function () {
            fcard.className = "p2p-ai-card";
            fcard.innerHTML = '<div class="p2p-ai-card-h">&#10003; Full HD Final started</div><p>Your 1920&times;1080 Final render is running from Draft #' + esc(rid) + '.</p>';
          }).catch(function (err) {
            okBtn.disabled = false;
            if (cancelBtn) cancelBtn.disabled = false;
            okBtn.textContent = "Confirm & spend 1 Final credit";
            addMessage("error", err.message || "Could not start the Final render.");
          });
        });
      }
      log.appendChild(fcard);
      scrollLog();
      return;
    }

    if (act.type === "free_try_final_notice") {
      var ncard = document.createElement("div");
      ncard.className = "p2p-ai-card free-notice";
      ncard.innerHTML =
        '<div class="p2p-ai-card-h">Full HD Finals are in the full version</div>' +
        '<p>' + esc(act.message || "Free previews are 960x540, watermarked, and can't be saved. Join the waiting list for 1920x1080 unwatermarked finals.") + '</p>' +
        '<div class="p2p-ai-card-acts">' +
          '<button type="button" class="p2p-ai-btn primary" data-p2p-act="free-draft">Make a free Draft preview instead</button>' +
          (act.waitlist_url ? '<a class="p2p-ai-btn" href="' + esc(act.waitlist_url) + '" target="_blank" rel="noopener">Join waiting list</a>' : '') +
        '</div>';
      qs('[data-p2p-act="free-draft"]', ncard).addEventListener("click", function (ev) {
        var b = ev.currentTarget;
        b.disabled = true;
        b.textContent = "Starting free preview...";
        if (window.CoRendering && window.CoRendering.makeDraft) {
          window.CoRendering.makeDraft().then(function (res) {
            b.textContent = res && res.ok ? "Free Draft preview started" : "Pick a project first";
            if (!res || !res.ok) b.disabled = false;
          });
        }
      });
      log.appendChild(ncard);
      scrollLog();
    }
  }

  function sendMessage(rawText) {
    var text = String(rawText || "").trim();
    if (!text || state.busy) return;
    var input = document.getElementById("p2pAiInput");
    var sendBtn = document.getElementById("p2pAiSend");
    if (input) input.value = "";
    state.busy = true;
    if (sendBtn) { sendBtn.disabled = true; sendBtn.textContent = "..."; }

    addMessage("user", text);
    var thinking = addMessage("assistant", "Thinking...");

    reqJSON("/v1/p2p/assistant/chat", {
      method: "POST",
      body: {
        message: text,
        history: state.history.slice(-10),
        context: getRenderContext(),
      },
    }).then(function (res) {
      if (thinking) thinking.textContent = res.reply || "Done.";
      state.history.push({ role: "user", content: text });
      state.history.push({ role: "assistant", content: res.reply || "" });
      keepHistory();
      if (window.speechSynthesis && res.reply) {
        var u = new SpeechSynthesisUtterance(res.reply);
        if (window.P2PVoicePick) window.P2PVoicePick.apply(u);
        speechSynthesis.cancel();
        speechSynthesis.speak(u);
      }
      if (res.usage) updateQuotaUI(res.usage);
      (res.actions || []).forEach(handleAction);
    }).catch(function (err) {
      if (thinking) thinking.remove();
      var box = addMessage("error", err.message || "Something went wrong. Please try again.");
      if (err.status === 429 && err.data && err.data.free_try && err.data.waitlist_url && box) {
        var a = document.createElement("a");
        a.href = err.data.waitlist_url;
        a.target = "_blank";
        a.rel = "noopener";
        a.className = "p2p-ai-btn primary";
        a.style.marginTop = "8px";
        a.textContent = "Join the waiting list";
        box.appendChild(document.createElement("br"));
        box.appendChild(a);
        updateQuotaUI({ remaining: 0, limit: (state.status && state.status.limit) || 8, free_try: true });
      }
    }).finally(function () {
      state.busy = false;
      if (sendBtn) { sendBtn.disabled = false; sendBtn.textContent = "Send"; }
      scrollLog();
    });
  }

  function openDrawer() {
    buildUI();
    var drawer = document.getElementById("p2pAiDrawer");
    var fab = document.getElementById("p2pAiFab");
    if (!drawer) return;
    state.open = true;
    drawer.classList.add("open");
    drawer.setAttribute("aria-hidden", "false");
    if (fab) fab.hidden = true;
    refreshStatus();
    var inp = document.getElementById("p2pAiInput");
    if (inp) setTimeout(function () { inp.focus(); }, 180);
  }

  function closeDrawer() {
    var drawer = document.getElementById("p2pAiDrawer");
    var fab = document.getElementById("p2pAiFab");
    state.open = false;
    if (drawer) {
      drawer.classList.remove("open");
      drawer.setAttribute("aria-hidden", "true");
    }
    if (fab) fab.hidden = false;
  }

  window.P2PAssistant = {
    open: openDrawer,
    close: closeDrawer,
    send: sendMessage,
    refresh: refreshStatus,
  };

  function init() {
    buildUI();
    refreshStatus();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
