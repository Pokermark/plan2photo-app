/* Contractor Ops - Team Chat (Phase 6). Vanilla JS; uses app.js helpers ($, $$, esc, api, S, toast, ROLE_LABEL).
   Channels: Company (everyone), Jobs (one per active job), Direct Messages (private 1:1). The server enforces who may
   read what (backend/services/chat.py); this file only shows what the server returns. */
"use strict";
(function () {
  const root = $("#chatRoot");
  if (!root) return;
  const POLL_MS = 5000, BADGE_MS = 18000;
  const C = { channels: [], users: [], current: null, msgs: [], lastId: 0, pollT: null, badgeT: null, file: null,
    sending: false, loading: false, tr: {}, active: false };
  const log = $("#chatLog"), input = $("#chatInput"), form = $("#chatForm"), sendBtn = $("#chatSend");
  const fileIn = $("#chatFile"), chip = $("#chatChip"), badge = $("#chatBadge");

  /* ---------- small helpers ---------- */
  const isMe = m => S.me && S.me.user_id === m.sender_user_id;
  function fmtTime(iso) {
    const d = new Date(iso), now = new Date();
    const t = d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    if (d.toDateString() === now.toDateString()) return t;
    return d.toLocaleDateString([], { month: "short", day: "numeric" }) + ", " + t;
  }
  function dayLabel(iso) {
    const d = new Date(iso), now = new Date(), y = new Date(); y.setDate(now.getDate() - 1);
    if (d.toDateString() === now.toDateString()) return "Today";
    if (d.toDateString() === y.toDateString()) return "Yesterday";
    return d.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" });
  }
  const ES_WORDS = /\b(el|la|los|las|un|una|de|del|que|y|en|para|por|con|no|es|est\u00e1|hay|necesito|necesitamos|ocupamos|tenemos|ma\u00f1ana|hoy|trabajo|favor|gracias|donde|d\u00f3nde|cuando|ya|pero|como|c\u00f3mo|muy|m\u00e1s|con|sin|se|lo|al|mi|su)\b/gi;
  const EN_WORDS = /\b(the|and|is|are|we|you|need|needs|to|on|in|of|for|with|have|has|this|that|it|at|will|can|please|thanks|today|tomorrow|what|where|when|not|be|on)\b/gi;
  function targetLang(text) {                     // button translates to the OTHER language than the one it looks like
    const es = (text.match(ES_WORDS) || []).length + (/[\u00bf\u00a1\u00f1\u00e1\u00e9\u00ed\u00f3\u00fa]/i.test(text) ? 2 : 0);
    const en = (text.match(EN_WORDS) || []).length;
    return es > en ? "en" : "es";
  }
  const setBadge = n => { badge.textContent = n > 0 ? (n > 99 ? "99+" : String(n)) : ""; badge.setAttribute("aria-label", n + " unread"); };

  /* ---------- channel list ---------- */
  function chRow(c) {
    const icon = c.kind === "company" ? "&#127970;" : c.kind === "job" ? "&#128119;" : "&#128100;";
    const sub = c.kind === "dm" && c.other_user ? (ROLE_LABEL[c.other_user.role] || c.other_user.role) : "";
    return `<button type="button" class="chrow${C.current && C.current.id === c.id ? " on" : ""}" data-id="${c.id}">
      <span class="chic" aria-hidden="true">${icon}</span>
      <span class="chtx"><b>${esc(c.name)}</b><small>${esc(c.last_message_preview || sub || "No messages yet")}</small></span>
      <span class="chmeta">${c.last_message_at ? "<small>" + esc(fmtTime(c.last_message_at)) + "</small>" : ""}${c.unread_count ? '<b class="pill">' + (c.unread_count > 99 ? "99+" : c.unread_count) + "</b>" : ""}</span></button>`;
  }
  function renderList() {
    const grp = (title, kind) => {
      const rows = C.channels.filter(c => c.kind === kind);
      return rows.length || kind === "dm" ? `<h3 class="chgrp">${title}</h3>` + (rows.map(chRow).join("") ||
        '<p class="fine chempty">No direct messages yet. Tap + New DM.</p>') : "";
    };
    $("#chatList").innerHTML = grp("Company", "company") + grp("Jobs", "job") + grp("Direct Messages", "dm");
    const sel = $("#chatUserSel"), keep = sel.value;
    sel.innerHTML = '<option value="">Choose a person...</option>' + C.users.map(u =>
      `<option value="${u.id}">${esc(u.name)} (${esc(ROLE_LABEL[u.role] || u.role)})</option>`).join("");
    sel.value = keep;
  }
  async function loadChannels() {
    const d = await api("/v1/chat/channels");
    C.channels = d.channels; C.users = d.users; setBadge(d.unread_total || 0);
    if (C.current) { const f = C.channels.find(c => c.id === C.current.id); if (f) C.current = f; }
    renderList();
    return d;
  }
  $("#chatList").addEventListener("click", e => {
    const b = e.target.closest(".chrow"); if (b) openChannel(Number(b.dataset.id)).catch(fail);
  });
  $("#chatNewDm").addEventListener("click", () => { const p = $("#chatDmPick"); p.hidden = !p.hidden; if (!p.hidden) $("#chatUserSel").focus(); });
  $("#chatDmGo").addEventListener("click", async () => {
    const id = Number($("#chatUserSel").value); if (!id) return toast("Pick a person first", true);
    try {
      const ch = await api("/v1/chat/dm", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ target_user_id: id }) });
      $("#chatDmPick").hidden = true; $("#chatUserSel").value = "";
      await loadChannels(); await openChannel(ch.id);
    } catch (e) { fail(e); }
  });
  $("#chatBack").addEventListener("click", () => { root.dataset.view = "list"; });

  /* ---------- thread ---------- */
  function msgHtml(m) {
    const t = C.tr[m.id] || {};
    const shown = t.shown && t.text;
    const lang = targetLang(m.body || "");
    const trBtn = m.body ? `<button type="button" class="chtr" data-id="${m.id}" title="Translate English / Espa\u00f1ol">&#127760; ${shown ? "Show original" : "Translate &rarr; " + lang.toUpperCase()}</button>` : "";
    const img = m.has_attachment ? `<a href="${esc(m.attachment_url)}" target="_blank" rel="noopener" class="chimg"><img loading="lazy" src="${esc(m.attachment_url)}" alt="${esc(m.attachment_name || "photo")}"></a>` : "";
    return `<div class="chmsg${isMe(m) ? " me" : ""}" data-mid="${m.id}">
      <div class="chwho"><b>${esc(m.sender_name)}</b><span class="tag role-${esc(m.sender_role)}">${esc(ROLE_LABEL[m.sender_role] || m.sender_role || "")}</span><time datetime="${esc(m.created_at)}">${esc(fmtTime(m.created_at))}</time></div>
      ${img}${m.body ? `<div class="chbody">${esc(m.body)}</div>` : ""}
      ${shown ? `<div class="chtrans" lang="${t.lang}"><small>${t.lang === "es" ? "Espa\u00f1ol" : "English"}</small> ${esc(t.text)}</div>` : ""}
      ${trBtn}</div>`;
  }
  function renderThread(stick) {
    const near = log.scrollHeight - log.scrollTop - log.clientHeight < 120;
    let html = "", day = "";
    for (const m of C.msgs) {
      const d = dayLabel(m.created_at);
      if (d !== day) { day = d; html += `<div class="chday"><span>${esc(d)}</span></div>`; }
      html += msgHtml(m);
    }
    log.innerHTML = html || '<p class="fine chempty">No messages yet. Say hello &#128075;</p>';
    if (stick || near) log.scrollTop = log.scrollHeight;
  }
  async function openChannel(id) {
    const ch = C.channels.find(c => c.id === id); if (!ch) return;
    C.current = ch; C.msgs = []; C.lastId = 0; C.tr = {};
    root.dataset.view = "thread";
    $("#chatTitle").textContent = ch.name;
    $("#chatSub").textContent = ch.kind === "company" ? "Everyone in the company" : ch.kind === "job" ? "Everyone can see this job's chat" : "Private - only you two";
    log.innerHTML = '<p class="fine chempty">Loading&hellip;</p>';
    renderList();
    const d = await api(`/v1/chat/channels/${id}/messages?limit=100`);
    if (!C.current || C.current.id !== id) return;
    C.msgs = d.messages; C.lastId = C.msgs.length ? C.msgs[C.msgs.length - 1].id : 0;
    renderThread(true);
    ch.unread_count = 0; renderList(); refreshBadgeFromList();
    if (window.innerWidth > 760) input.focus({ preventScroll: true });
  }
  const refreshBadgeFromList = () => setBadge(C.channels.reduce((n, c) => n + (c.unread_count || 0), 0));

  async function pollThread() {
    if (!C.active || document.hidden || !S.me) return;
    try {
      await loadChannels();
      if (!C.current) return;
      const id = C.current.id;
      const d = await api(`/v1/chat/channels/${id}/messages?after_id=${C.lastId}`);
      if (!C.current || C.current.id !== id || !d.messages.length) return;
      const have = new Set(C.msgs.map(m => m.id));
      const fresh = d.messages.filter(m => !have.has(m.id));
      if (!fresh.length) return;
      C.msgs.push(...fresh); C.lastId = C.msgs[C.msgs.length - 1].id;
      renderThread(false);
      if (fresh.some(m => !isMe(m)) && C.current) { C.current.unread_count = 0; renderList(); refreshBadgeFromList(); }
    } catch (e) { if (!e.offline) fail(e); }
  }

  /* ---------- translate ---------- */
  log.addEventListener("click", async e => {
    const b = e.target.closest(".chtr"); if (!b) return;
    const id = Number(b.dataset.id), m = C.msgs.find(x => x.id === id); if (!m) return;
    const t = C.tr[id] || (C.tr[id] = {});
    if (t.shown) { t.shown = false; return renderThread(false); }
    const lang = targetLang(m.body);
    const saved = m["translated_" + lang];
    if (saved) { Object.assign(t, { lang, text: saved, shown: true }); return renderThread(false); }
    b.disabled = true; b.textContent = "Translating...";
    try {
      const r = await api(`/v1/chat/messages/${id}/translate`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ target_lang: lang }) });
      m["translated_" + lang] = r.translation;
      Object.assign(t, { lang, text: r.translation, shown: true });
    } catch (err) { fail(err); }
    renderThread(false);
  });

  /* ---------- composer ---------- */
  function setFile(f) {
    C.file = f || null; fileIn.value = f ? fileIn.value : "";
    chip.hidden = !C.file;
    $("#chatChipName").textContent = C.file ? "\u{1F4F7} " + (C.file.name || "photo") + " (" + Math.max(1, Math.round(C.file.size / 1024)) + " KB)" : "";
  }
  fileIn.addEventListener("change", () => {
    const f = fileIn.files && fileIn.files[0]; if (!f) return setFile(null);
    if (!/^image\/(jpeg|png|webp|gif)$/i.test(f.type)) { toast("Only JPEG, PNG, WebP or GIF photos", true); fileIn.value = ""; return setFile(null); }
    if (f.size > 5 * 1024 * 1024) { toast("Photo is over 5 MB - choose a smaller one", true); fileIn.value = ""; return setFile(null); }
    setFile(f);
  });
  $("#chatChipX").addEventListener("click", () => setFile(null));
  const autosize = () => { input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight, 120) + "px"; };
  input.addEventListener("input", autosize);
  input.addEventListener("keydown", e => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing && window.innerWidth > 760) { e.preventDefault(); form.requestSubmit(); } });
  form.addEventListener("submit", async e => {
    e.preventDefault();
    if (!C.current || C.sending) return;
    const body = input.value.trim();
    if (!body && !C.file) return;
    C.sending = true; sendBtn.disabled = true;
    try {
      let opts;
      if (C.file) { const fd = new FormData(); fd.append("body", body); fd.append("file", C.file, C.file.name || "photo.jpg"); opts = { method: "POST", body: fd }; }
      else opts = { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ body }) };
      const m = await api(`/v1/chat/channels/${C.current.id}/messages`, opts);
      input.value = ""; autosize(); setFile(null);
      if (!C.msgs.some(x => x.id === m.id)) { C.msgs.push(m); C.lastId = Math.max(C.lastId, m.id); }
      renderThread(true); loadChannels().catch(() => {});
    } catch (err) {
      if (err.offline) toast("You're offline - message not sent (it's still in the box)", true); else fail(err);
    } finally { C.sending = false; sendBtn.disabled = false; }
  });

  /* ---------- polling: 5 s while the chat tab is open, unread badge every ~18 s while signed in ---------- */
  function startPoll() { stopPoll(); C.pollT = setInterval(pollThread, POLL_MS); }
  function stopPoll() { if (C.pollT) clearInterval(C.pollT); C.pollT = null; }
  async function refreshBadge() {
    if (document.hidden || !S.me || S.me.kind !== "user" || C.active) return;
    try { const d = await api("/v1/chat/unread"); setBadge(d.unread_total || 0); } catch (_) {}
  }
  function startBadge() { stopBadge(); refreshBadge(); C.badgeT = setInterval(refreshBadge, BADGE_MS); }
  function stopBadge() { if (C.badgeT) clearInterval(C.badgeT); C.badgeT = null; }

  async function enter() {
    C.active = true; startPoll();
    try {
      await loadChannels();
      if (!C.current && window.innerWidth > 760 && C.channels.length) await openChannel(C.channels[0].id);
      else if (C.current) await pollThread();
    } catch (e) { if (!e.offline) fail(e); else log.innerHTML = '<p class="fine chempty">You\'re offline - chat needs a connection.</p>'; }
  }
  function leave() { C.active = false; stopPoll(); }
  window.addEventListener("co:tab", ev => { if (ev.detail === "chat") enter(); else if (C.active) leave(); });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) return;
    if (C.active) pollThread(); else refreshBadge();
  });
  window.addEventListener("co:signed-in", () => {
    if (!S.me || S.me.kind !== "user") return stopBadge();
    startBadge();
    if ($("#tab-chat").classList.contains("active")) enter();
  });
  window.addEventListener("co:signed-out", () => {
    leave(); stopBadge(); Object.assign(C, { channels: [], users: [], current: null, msgs: [], lastId: 0, file: null, tr: {} });
    setBadge(0); log.innerHTML = ""; $("#chatList").innerHTML = ""; root.dataset.view = "list";
  });
})();
