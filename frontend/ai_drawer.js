/* Contractor Ops - Ask AI drawer (Grok / Claude; ChatGPT hidden from picker). Vanilla JS; uses app.js helpers ($, $$, esc, api, S, toast).
   The server decides what each role can do (backend/services/ai_assistant.py); this file only shows what the server allows. */
"use strict";
(function () {
  const KEY_HELP = {
    grok: { label: "Grok (xAI)", env: "XAI_API_KEY", model: "XAI_MODEL" },
    claude: { label: "Claude (Anthropic)", env: "ANTHROPIC_API_KEY", model: "ANTHROPIC_MODEL" },
    chatgpt: { label: "ChatGPT (OpenAI)", env: "OPENAI_API_KEY", model: "OPENAI_MODEL" },
  };
  const CHIPS = {
    owner: ["Summarize job costing", "What's waiting for approval?", "MS tax on a $25k commercial CO", "Which divisions are over 85% of budget?", "Who is clocked in right now?"],
    bookkeeper: ["What's waiting for approval?", "Summarize job costing", "Which sub draws are ready to pay?", "Who is clocked in right now?"],
    superintendent: ["Show budget vs actual by division", "Which divisions are over 85% of budget?", "Who is on the crew?", "Who is clocked in right now?"],
    field: ["Show my recent receipts", "Show my hours this week", "Which CSI division for lumber?", "What jobs can I log hours to?"],
  };
  CHIPS.pm = CHIPS.owner;

  const A = { info: null, provider: localStorage.getItem("co.ai.provider") || "", history: [], busy: false, open: false };
  const drawer = $("#aiDrawer"), log = $("#aiLog"), input = $("#aiInput"), sendBtn = $("#aiSend");
  if (!drawer) return;

  const providerLabel = id => (KEY_HELP[id] || {}).label || id;
  const cur = () => (A.info ? A.info.providers.find(p => p.id === A.provider) : null);

  function md(text) {                       // tiny, safe formatter: escape first, then **bold**, `code`, bullets, line breaks
    const lines = esc(text).split("\n"), out = [];
    let list = false;
    for (const ln of lines) {
      const b = ln.match(/^\s*[-*•]\s+(.*)$/);
      if (b) { if (!list) { out.push("<ul>"); list = true; } out.push("<li>" + inline(b[1]) + "</li>"); continue; }
      if (list) { out.push("</ul>"); list = false; }
      out.push(ln.trim() ? "<p>" + inline(ln) + "</p>" : "");
    }
    if (list) out.push("</ul>");
    return out.join("");
  }
  const inline = s => s.replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").replace(/`([^`]+)`/g, "<code>$1</code>");

  function scroll() { log.scrollTop = log.scrollHeight; }
  function addBubble(role, html, cls = "") {
    const el = document.createElement("div");
    el.className = "aimsg " + role + " " + cls; el.innerHTML = html; log.appendChild(el); scroll(); return el;
  }

  /* ---------- header: provider select, role pill, setup banner, chips, offline notice ---------- */
  function renderHeader() {
    const info = A.info; if (!info) return;
    // ChatGPT (OpenAI) is hidden from the picker; a saved "chatgpt" choice falls back to Grok or Claude.
    const shown = info.providers.filter(p => p.id !== "chatgpt");
    if (!shown.find(p => p.id === A.provider)) {
      A.provider = (shown.find(p => p.configured) || shown[0]).id;
    }
    $("#aiProvider").innerHTML = shown.map(p =>
      '<option value="' + p.id + '"' + (p.id === A.provider ? " selected" : "") + ">" + esc(providerLabel(p.id)) +
      " " + (p.configured ? "(Ready)" : "(Add key in Railway)") + "</option>").join("");
    const pill = $("#aiRole"); pill.textContent = info.role_summary; pill.dataset.role = info.role;
    const p = cur(), none = !shown.some(x => x.configured);
    const banner = $("#aiSetup");
    if (p && !p.configured) {
      const h = KEY_HELP[p.id];
      banner.hidden = false;
      banner.innerHTML = "<b>" + esc(h.label) + " isn't set up yet.</b> In Railway open <b>contractor-ops-app → Variables</b> and add <code>" +
        esc(h.env) + "</code> with your API key (optional: <code>" + esc(h.model) + "</code> to pick a model). Railway redeploys in about a minute." +
        (none ? "<br><small>Any one is enough: <code>XAI_API_KEY</code> (Grok), <code>ANTHROPIC_API_KEY</code> (Claude).</small>"
              : "<br><small>Or pick a provider marked (Ready) above.</small>");
    } else banner.hidden = true;
    $("#aiChips").innerHTML = (CHIPS[info.role] || CHIPS.field).map(c => '<button type="button" class="aichip" data-q="' + esc(c) + '">' + esc(c) + "</button>").join("");
    updateState();
  }
  function updateState() {
    const off = navigator.onLine === false, p = cur();
    $("#aiOffline").hidden = !off;
    const disabled = A.busy || off || !p || !p.configured;
    sendBtn.disabled = disabled; input.disabled = off || !p || !p.configured;
    input.placeholder = off ? "You're offline" : (p && !p.configured) ? "Add the key in Railway to chat" : "Ask a question…";
    $$(".aichip", drawer).forEach(b => (b.disabled = disabled));
  }

  function welcome() {
    log.innerHTML = "";
    addBubble("bot", "<p>Hi" + (S.me ? " " + esc((S.me.display_name || "").split(" ")[0]) : "") + "! I can help with what your role allows: <b>" +
      esc(A.info ? A.info.role_summary : "") + "</b>. Tap a suggestion or type below.</p>", "welcome");
  }

  /* ---------- open / close ---------- */
  async function load() {
    try { A.info = await api("/v1/ai/providers"); renderHeader(); }
    catch (e) {
      if (e.message === "401") return;
      $("#aiSetup").hidden = false;
      $("#aiSetup").innerHTML = e.offline ? "You're offline. Ask AI needs a connection." : "Couldn't load Ask AI: " + esc(e.message);
    }
  }
  async function openDrawer() {
    if (!S.me) return;
    A.open = true; drawer.classList.add("open"); drawer.setAttribute("aria-hidden", "false"); $("#aiBackdrop").classList.add("show");
    document.body.classList.add("ai-open");
    if (!A.info) { welcome(); }
    await load();
    if (log.children.length === 1 && log.firstChild.classList.contains("welcome")) welcome();
    updateState(); setTimeout(() => (input.disabled ? $("#aiClose") : input).focus(), 60);
  }
  function closeDrawer() {
    A.open = false; drawer.classList.remove("open"); drawer.setAttribute("aria-hidden", "true"); $("#aiBackdrop").classList.remove("show");
    document.body.classList.remove("ai-open"); $("#askAiBtn").focus();
  }
  function reset() { A.history = []; A.info = null; log.innerHTML = ""; if (A.open) closeDrawer(); }

  /* ---------- chat ---------- */
  function renderPending(pa) {
    const el = addBubble("bot", "", "pending");
    el.innerHTML = '<div class="aipend-h">Waiting for your OK</div><div class="aipend-s">' + esc(pa.summary) + "</div>" +
      '<div class="aipend-a"><button type="button" class="ok" data-act="yes">Confirm</button><button type="button" class="flag" data-act="no">Cancel</button></div>';
    el.querySelectorAll("button").forEach(b => b.addEventListener("click", () => resolvePending(pa, el, b.dataset.act === "yes")));
  }
  async function resolvePending(pa, el, yes) {
    el.querySelectorAll("button").forEach(b => (b.disabled = true));
    try {
      const r = await api("/v1/ai/confirm", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action_id: pa.action_id, approve: yes }) });
      el.className = "aimsg bot done";
      el.innerHTML = yes ? '<div class="aipend-h ok">Done</div><div class="aipend-s">' + esc(r.summary) + "</div>"
                         : '<div class="aipend-h">Cancelled</div><div class="aipend-s">' + esc(r.summary) + " - nothing was changed.</div>";
      A.history.push({ role: "assistant", content: (yes ? "[Confirmed by user] " : "[Cancelled by user] ") + r.summary });
      if (yes && typeof refreshAll === "function") refreshAll();
    } catch (e) {
      if (e.offline) { el.querySelectorAll("button").forEach(b => (b.disabled = false)); toast("You're offline - try again when you have signal.", true); return; }
      el.className = "aimsg bot err"; el.innerHTML = '<div class="aipend-h">Not done</div><div class="aipend-s">' + esc(e.message) + "</div>";
    }
  }
  async function send(text) {
    text = (text || "").trim();
    if (!text || A.busy) return;
    if (navigator.onLine === false) { updateState(); return; }
    const p = cur(); if (!p || !p.configured) { updateState(); return; }
    A.busy = true; updateState(); input.value = ""; autosize();
    addBubble("me", "<p>" + esc(text) + "</p>");
    A.history.push({ role: "user", content: text });
    const wait = addBubble("bot", '<span class="aidots"><i></i><i></i><i></i></span> ' + esc(providerLabel(A.provider)) + " is thinking…", "wait");
    try {
      const body = { provider: A.provider, messages: A.history.slice(-20) };
      if (S.jobId) body.job_id = Number(S.jobId);
      const r = await api("/v1/ai/chat", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      wait.remove();
      const used = (r.tools_used || []).map(t => '<span class="aitool">Used: ' + esc(t) + "</span>").join("") +
        (r.blocked_tools || []).map(t => '<span class="aitool blocked">Not allowed for your role: ' + esc(t) + "</span>").join("");
      addBubble("bot", md(r.reply) + (used ? '<div class="aitools">' + used + "</div>" : ""));
      A.history.push({ role: "assistant", content: r.reply });
      (r.pending_actions || []).forEach(renderPending);
    } catch (e) {
      wait.remove(); A.history.pop();
      if (e.message === "401") return;
      const msg = e.offline ? "You're offline - Ask AI needs a connection." : e.message;
      addBubble("bot", "<p>" + esc(msg) + "</p>", "err");
      if (/not set up yet/i.test(msg)) load();
    } finally { A.busy = false; updateState(); if (!input.disabled) input.focus(); }
  }
  function autosize() { input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight, 120) + "px"; }

  /* ---------- wiring ---------- */
  $("#askAiBtn").addEventListener("click", () => (A.open ? closeDrawer() : openDrawer()));
  $("#aiClose").addEventListener("click", closeDrawer);
  $("#aiBackdrop").addEventListener("click", closeDrawer);
  document.addEventListener("keydown", e => { if (e.key === "Escape" && A.open) closeDrawer(); });
  $("#aiProvider").addEventListener("change", e => { A.provider = e.target.value; localStorage.setItem("co.ai.provider", A.provider); renderHeader(); });
  $("#aiClear").addEventListener("click", () => { A.history = []; welcome(); });
  $("#aiForm").addEventListener("submit", e => { e.preventDefault(); send(input.value); });
  input.addEventListener("input", autosize);
  input.addEventListener("keydown", e => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(input.value); } });
  drawer.addEventListener("click", e => { const c = e.target.closest(".aichip"); if (c && !c.disabled) send(c.dataset.q); });
  window.addEventListener("online", updateState); window.addEventListener("offline", updateState);
  window.addEventListener("co:signed-in", () => { $("#askAiBtn").hidden = !!(S.me && S.me.role === "subcontractor"); });
  window.addEventListener("co:signed-out", () => { $("#askAiBtn").hidden = true; reset(); });
  $("#askAiBtn").hidden = !S.me;
  window.CoAskAI = { open: openDrawer, close: closeDrawer };
})();
