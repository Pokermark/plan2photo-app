/* Contractor Ops - Ask AI drawer (Grok, the only AI provider since v8.26.1). Vanilla JS; uses app.js helpers ($, $$, esc, api, S, toast).
   The server decides what each role can do (backend/services/ai_assistant.py); this file only shows what the server allows. */
"use strict";
(function () {
  const KEY_HELP = {
    grok: { label: "Grok (xAI)", env: "XAI_API_KEY", model: "XAI_MODEL" },
  };
  const CHIPS = {
    owner: ["What can you do for me?", "Do month-end with me", "Budget alerts on all jobs", "What's waiting for approval?", "Check this job for miscoded costs", "MS tax on a $25k commercial CO", "Who is clocked in right now?"],
    bookkeeper: ["What can you do for me?", "Reconcile the bank statement", "Run payroll for last week", "941 worksheet for this quarter", "AP aging", "Which bills are due this week?", "Do month-end with me", "What's waiting for approval?"],
    superintendent: ["Budget alerts on this job", "Add to today's daily log", "Show budget vs actual by division", "Who is clocked in right now?"],
    field: ["Add to today's daily log", "Show my hours this week", "Which CSI division for lumber?", "Show my recent receipts"],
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
    // v8.26.1: Grok is the only AI provider (a saved "claude" / "chatgpt" choice falls back to Grok).
    const shown = info.providers.filter(p => p.id === "grok");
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
        (none ? "<br><small>Add <code>XAI_API_KEY</code> (Grok).</small>"
              : "<br><small>Or pick a provider marked (Ready) above.</small>");
    } else banner.hidden = true;
    const docsBtn = can("receipts.submit") && info.role !== "field" ? '<button type="button" class="aichip aidocs-chip" data-act="docs"><span aria-hidden="true">&#128206;</span> <span>Read receipts &amp; bills</span></button>' : "";
    $("#aiChips").innerHTML = docsBtn + (CHIPS[info.role] || CHIPS.field).map(c => '<button type="button" class="aichip" data-q="' + esc(c) + '">' + esc(c) + "</button>").join("");
    updateState();
  }
  function updateState() {
    const off = navigator.onLine === false, p = cur();
    $("#aiOffline").hidden = !off;
    const disabled = A.busy || off || !p || !p.configured;
    sendBtn.disabled = disabled; input.disabled = off || !p || !p.configured;
    input.placeholder = off ? "You're offline" : (p && !p.configured) ? "Add the key in Railway to chat" : "Ask a question…";
    $$(".aichip", drawer).forEach(b => (b.disabled = b.dataset.act === "docs" ? off : disabled));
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
    const el = addBubble("bot", "", "pending" + (pa.second ? " second" : pa.finish ? " finish" : ""));
    const head = pa.second ? "Second confirmation - this voids / reverses" : pa.double ? "Waiting for your OK (a void needs two confirmations)" :
      pa.finish ? "Closing step - check the totals, then confirm" : "Waiting for your OK";
    el.innerHTML = '<div class="aipend-h">' + esc(head) + '</div><div class="aipend-s' + (pa.detail ? " aipend-long" : "") + '">' + esc(pa.detail || pa.summary) + "</div>" +
      '<div class="aipend-a"><button type="button" class="ok" data-act="yes">' + esc(pa.second ? "Yes, void it" : "Confirm") + '</button><button type="button" class="flag" data-act="no">Cancel</button></div>';
    el.querySelectorAll("button").forEach(b => b.addEventListener("click", () => resolvePending(pa, el, b.dataset.act === "yes")));
  }
  async function resolvePending(pa, el, yes) {
    el.querySelectorAll("button").forEach(b => (b.disabled = true));
    try {
      const r = await api("/v1/ai/confirm", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action_id: pa.action_id, approve: yes, lang: (window.i18n && window.i18n.lang) ? window.i18n.lang() : undefined }) });
      if (r.status === "needs_second_confirmation" && r.pending) {
        el.className = "aimsg bot done"; el.innerHTML = '<div class="aipend-h">First confirmation given</div><div class="aipend-s">' + esc(r.summary) + "</div>";
        renderPending(r.pending); return;
      }
      el.className = "aimsg bot done";
      el.innerHTML = yes ? '<div class="aipend-h ok">Done</div><div class="aipend-s">' + esc(r.summary) + "</div>"
                         : '<div class="aipend-h">Cancelled</div><div class="aipend-s">' + esc(r.summary) + " - nothing was changed.</div>";
      A.history.push({ role: "assistant", content: (yes ? "[Confirmed by user] " : "[Cancelled by user] ") + r.summary });
      if (yes) { renderLinks(r.links || (r.result && r.result._links) || []); if (r.nav) goScreen(r.nav, false); }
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
      if (A.att) { body.attachment = A.att; A.att = null; drawAtt(); }
      if (S.jobId) body.job_id = Number(S.jobId);
      if (window.i18n && window.i18n.lang) body.lang = window.i18n.lang();         // v8.24.0: cards in the app's language
      const r = await api("/v1/ai/chat", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      wait.remove();
      const used = (r.tools_used || []).map(t => '<span class="aitool">Used: ' + esc(t) + "</span>").join("") +
        (r.blocked_tools || []).map(t => '<span class="aitool blocked">Not allowed for your role: ' + esc(t) + "</span>").join("");
      addBubble("bot", md(r.reply) + (used ? '<div class="aitools">' + used + "</div>" : ""));
      A.history.push({ role: "assistant", content: r.reply });
      (r.reports || []).forEach(renderReport);
      renderLinks(r.links || []);
      if (r.nav) goScreen(r.nav, true);
      (r.pending_actions || []).forEach(renderPending);
    } catch (e) {
      wait.remove(); A.history.pop();
      if (e.message === "401") return;
      const msg = e.offline ? "You're offline - Ask AI needs a connection." : e.message;
      addBubble("bot", "<p>" + esc(msg) + "</p>", "err");
      if (/not set up yet/i.test(msg)) load();
    } finally { A.busy = false; updateState(); if (!input.disabled) input.focus(); }
  }
  /* ---------- v8.28.0: downloads, opening screens, data files, full screen ---------- */
  function renderLinks(links) {
    if (!links || !links.length) return;
    const el = addBubble("bot", '<div class="ai-links">' + links.map((l, i) => '<button type="button" class="ghost sm" data-ln="' + i + '">&#11015; <span>' + esc(l.label) + "</span></button>").join("") + "</div>", "links");
    el.addEventListener("click", ev => { const b = ev.target.closest("[data-ln]"); if (!b) return; const l = links[+b.dataset.ln];
      const fn = /\.csv|format=csv|\/csv\b/.test(l.url) ? (l.label.replace(/[^\w.-]+/g, "-") + ".csv") : null; openBlob(l.url, fn); });
  }
  function goScreen(nav, offer) {
    const t = document.querySelector('#tabs [data-tab="' + nav.tab + '"]');
    const run = () => {
      if (nav.job_id && $("#jobSelect")) { $("#jobSelect").value = String(nav.job_id); $("#jobSelect").dispatchEvent(new Event("change")); }
      if (t) t.click();
      if (nav.sub) setTimeout(() => { const s = document.querySelector('[data-acct-sub="' + nav.sub + '"],[data-fo-sub="' + nav.sub + '"],[data-cl-sub="' + nav.sub + '"],[data-est-sub="' + nav.sub + '"],[data-sec-sub="' + nav.sub + '"]'); if (s) s.click(); }, 120);
    };
    run();
    if (offer) {
      const el = addBubble("bot", '<button type="button" class="ghost sm" data-goscreen>' + esc("Show me the screen") + "</button>", "links");
      el.querySelector("[data-goscreen]").addEventListener("click", () => { run(); if (drawer.classList.contains("full")) setFull(false); closeDrawer(); });
    }
  }
  function drawAtt() {
    const box = $("#aiAtt"); if (!box) return;
    if (!A.att) { box.hidden = true; box.innerHTML = ""; return; }
    box.hidden = false;
    box.innerHTML = "&#128196; <b translate='no'>" + esc(A.att.filename) + "</b> <span>" + esc("attached - it goes with your next message") + "</span> <button type='button' class='icon' data-attx aria-label='Remove the file'>&times;</button>";
    box.querySelector("[data-attx]").onclick = () => { A.att = null; drawAtt(); };
  }
  async function attachFile(file) {
    if (!file) return;
    const name = file.name || "file", low = name.toLowerCase();
    if (/\.(png|jpe?g|gif|webp|heic|pdf)$/.test(low) || /^image\//.test(file.type)) {
      addBubble("bot", "<p>" + esc("Photos and PDFs of receipts or bills are read with Read receipts & bills - it puts them on a review list and nothing posts until you approve.") + "</p>");
      if (can("receipts.submit")) openDocs();
      return;
    }
    if (file.size > 2000000) { toast("The file is too large (2 MB max).", true); return; }
    const text = await file.text();
    const kind = /\.(ofx|qfx|qbo)$/.test(low) || /(date|posted).*(amount|debit|credit)/i.test(text.slice(0, 600)) ? "bank_statement" :
      /\.(json|dxf)$/.test(low) || /(csi|division|quantity|unit cost|description)/i.test(text.slice(0, 400)) ? "estimate" : "other";
    A.att = { filename: name, text, kind };
    drawAtt();
    if (!input.value.trim()) input.value = (window.i18n && window.i18n.tr ? window.i18n.tr : x => x)(kind === "bank_statement" ? "Reconcile this bank statement" : kind === "estimate" ? "Import this estimate" : "");
    autosize(); input.focus();
  }
  function setFull(on) {
    drawer.classList.toggle("full", on); document.body.classList.toggle("ai-full", on);
    const b = $("#aiFull"); if (b) { b.setAttribute("aria-pressed", on ? "true" : "false"); b.textContent = on ? "Exit full screen" : "Full screen"; }
    localStorage.setItem("co.ai.full", on ? "1" : "");
  }

  function autosize() { input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight, 120) + "px"; }

  /* ---------- v8.18.0: report cards (run_report) ---------- */
  const RNUM = { money: 1, num: 1, pct: 1 };
  function fmtCell(v, kind) {
    if (v === null || v === undefined || v === "") return "";
    if (kind === "money") return Number(v).toLocaleString("en-US", { style: "currency", currency: "USD" });
    if (kind === "pct") return Number(v).toFixed(1) + "%";
    if (kind === "num") return Number(v).toLocaleString("en-US");
    return String(v);
  }
  function qsOf(o) {
    return new URLSearchParams(Object.entries(o || {}).filter(([, v]) => v !== null && v !== undefined && v !== "").map(([k, v]) => [k, String(v)])).toString();
  }
  async function openBlob(path, download) {
    const w = download ? null : window.open("", "_blank");
    try {
      const res = await api(path), url = URL.createObjectURL(await res.blob());
      if (download) { const a = document.createElement("a"); a.href = url; a.download = download; document.body.appendChild(a); a.click(); a.remove(); }
      else if (w) w.location = url; else window.location = url;
    } catch (e) { if (w) w.close(); toast(e.message, true); }
  }
  function renderReport(c) {
    const el = addBubble("bot", "", "aireport");
    const cols = c.columns || [], rows = (c.rows || []).slice(0, 25);
    let h = '<div class="airp-h"><span class="airp-n">' + esc(c.number) + "</span> <b>" + esc(c.title) + "</b><div class='airp-sub'>" + esc(c.subtitle || "") + "</div></div>";
    if ((c.summary || []).length) h += '<div class="airp-sum">' + c.summary.map(s => '<div><span>' + esc(s.label) + "</span><b>" + esc(fmtCell(s.value, s.kind)) + "</b></div>").join("") + "</div>";
    h += '<div class="airp-tw"><table class="airp-t"><thead><tr>' + cols.map(x => "<th class='" + (RNUM[x.kind] ? "num" : "") + "'>" + esc(x.label) + "</th>").join("") + "</tr></thead><tbody>";
    rows.forEach(r => {
      const cells = r.c || {};
      h += "<tr class='airp-" + esc(r.t || "row") + "'>" + cols.map((x, i) => {
        const v = i === 0 && r.label && !cells[x.key] ? r.label : fmtCell(cells[x.key], x.kind);
        return "<td class='" + (RNUM[x.kind] ? "num" : "") + "'>" + esc(v) + "</td>";
      }).join("") + "</tr>";
    });
    h += "</tbody></table></div>";
    if ((c.row_count || 0) > rows.length) h += '<div class="airp-more">' + esc(String(c.row_count - rows.length)) + " more rows - open it in Reports to see them all.</div>";
    h += '<div class="airp-a"><button type="button" class="ghost sm" data-rp="open">Open in Reports</button>';
    if (c.can_print) h += '<button type="button" class="ghost sm" data-rp="print">Print</button><button type="button" class="ghost sm" data-rp="pdf">PDF</button><button type="button" class="ghost sm" data-rp="csv">CSV</button>';
    else h += '<span class="airp-np">No Print right - ask the office for Print / PDF / CSV.</span>';
    el.innerHTML = h + "</div>";
    el.addEventListener("click", ev => {
      const b = ev.target.closest("[data-rp]"); if (!b) return;
      const q = qsOf(c.params), act = b.dataset.rp;
      if (act === "pdf") return openBlob("/v1/reports/" + c.key + "/pdf?" + q);
      if (act === "csv") return openBlob("/v1/reports/" + c.key + "/csv?" + q, "report-" + c.key + ".csv");
      if (window.Reports) { closeDrawer(); window.Reports.open(c.key, c.params || {}).then(() => { if (act === "print") setTimeout(() => window.print(), 400); }); }
    });
  }

  /* ---------- v8.18.0: Read receipts & bills -> review list -> Approve & post ---------- */
  const D = { docs: [], opt: null, files: [] };
  function docsModal() {
    let m = $("#aiDocs");
    if (m) return m;
    m = document.createElement("div");
    m.id = "aiDocs"; m.className = "aidocs"; m.hidden = true;
    m.setAttribute("role", "dialog"); m.setAttribute("aria-modal", "true"); m.setAttribute("aria-labelledby", "aiDocsTitle");
    m.innerHTML = '<div class="aidocs-box"><header class="aidocs-head"><h2 id="aiDocsTitle">Read receipts &amp; bills</h2>' +
      '<button type="button" class="icon" data-dx aria-label="Close">&times;</button></header>' +
      '<div class="aidocs-up"><label class="aidocs-drop"><input type="file" id="aiDocsFiles" multiple accept="image/*,application/pdf,.pdf,.eml,message/rfc822">' +
      '<b>Add photos, PDFs or saved emails (.eml)</b><small>Up to 10 at a time. The AI fills in a review list - nothing posts until you approve it.</small>' +
      '<span id="aiDocsPicked" class="aidocs-picked"></span></label>' +
      '<button type="button" class="primary" id="aiDocsRead">Read with AI</button></div>' +
      '<div id="aiDocsNote" class="ai-note setup" role="status" hidden></div>' +
      '<div id="aiDocsList" class="aidocs-list" aria-live="polite"></div>' +
      '<footer class="aidocs-foot"><label class="aidocs-all"><input type="checkbox" id="aiDocsAll"> <span>Select all</span></label>' +
      '<button type="button" class="primary" id="aiDocsPost" disabled>Approve &amp; post selected</button></footer></div>';
    document.body.appendChild(m);
    m.addEventListener("click", ev => { if (ev.target === m || ev.target.closest("[data-dx]")) closeDocs(); });
    $("#aiDocsFiles").addEventListener("change", ev => { D.files = Array.from(ev.target.files || []); $("#aiDocsPicked").textContent = D.files.map(f => f.name).join(", "); });
    $("#aiDocsRead").addEventListener("click", readDocs);
    $("#aiDocsPost").addEventListener("click", postDocs);
    $("#aiDocsAll").addEventListener("change", ev => { $$(".aidoc-pick", m).forEach(c => (c.checked = ev.target.checked)); updatePost(); });
    m.addEventListener("change", onDocChange);
    m.addEventListener("click", onDocClick);
    document.addEventListener("keydown", e => { if (e.key === "Escape" && !m.hidden) closeDocs(); });
    return m;
  }
  async function openDocs() {
    const m = docsModal(); m.hidden = false; document.body.classList.add("aidocs-open");
    await loadDocs();
  }
  function closeDocs() { const m = $("#aiDocs"); if (m) m.hidden = true; document.body.classList.remove("aidocs-open"); }
  async function loadDocs() {
    try {
      const r = await api("/v1/ai/documents");
      D.docs = r.documents; D.opt = r.options;
      const note = $("#aiDocsNote");
      if (!D.opt.reader_ready) { note.hidden = false; note.textContent = "The receipt reader needs the Grok AI key. In Railway open contractor-ops-app > Variables and add XAI_API_KEY (Grok)."; }
      else note.hidden = true;
      renderDocs();
    } catch (e) { if (e.message !== "401") toast(e.message, true); }
  }
  async function readDocs() {
    if (!D.files.length) { toast("Pick at least one photo, PDF or saved email (.eml)", true); return; }
    const btn = $("#aiDocsRead"); btn.disabled = true; btn.textContent = "Reading…";
    const fd = new FormData();
    D.files.forEach(f => fd.append("files", f, f.name));
    const p = cur(); if (p && p.configured) fd.append("provider", A.provider);
    try {
      const r = await api("/v1/ai/documents", { method: "POST", body: fd });
      const errs = (r.errors || []).map(e => (e.file ? e.file + ": " : "") + e.error);
      toast(r.documents.length + " read by " + r.provider_label + (errs.length ? " - " + errs.join("; ") : ""), !!errs.length);
      D.files = []; $("#aiDocsFiles").value = ""; $("#aiDocsPicked").textContent = "";
      await loadDocs();
    } catch (e) {
      const note = $("#aiDocsNote"); note.hidden = false; note.textContent = e.message;
    } finally { btn.disabled = false; btn.textContent = "Read with AI"; }
  }
  const opt = (v, label, sel) => '<option value="' + esc(v) + '"' + (String(sel) === String(v) ? " selected" : "") + ">" + esc(label) + "</option>";
  const PM = { company_card: "Company card", cash: "Cash", check: "Check", vendor_account: "On account (AP bill)", personal_reimbursable: "Personal - reimburse", other: "Other" };
  function docCard(d) {
    const f = d.fields || {}, o = D.opt, need = new Set(d.needs_review || []);
    const fld = (k, label, input) => '<label class="aidoc-f' + (need.has(k) ? " need" : "") + '"><span>' + esc(label) + "</span>" + input + "</label>";
    const inp = (k, type, extra) => '<input data-k="' + k + '" type="' + type + '" value="' + esc(f[k] === null || f[k] === undefined ? "" : f[k]) + '"' + (extra || "") + ">";
    const bill = f.kind === "bill";
    const flags = (d.flags || []).map(x => '<li class="aiflag ' + esc(x.level) + '">' + esc(x.message) + "</li>").join("");
    let h = '<article class="aidoc' + (d.has_duplicate ? " dup" : "") + '" data-id="' + d.id + '">' +
      '<div class="aidoc-h"><label class="aidoc-sel"><input type="checkbox" class="aidoc-pick"> <b>#' + d.id + "</b></label>" +
      '<button type="button" class="linkish" data-view="' + d.id + '">' + esc(d.file_name || "document") + "</button>" +
      (d.source === "email" ? ' <span class="aidoc-src">from email: ' + esc(d.email_subject) + "</span>" : "") +
      '<span class="aidoc-by">' + esc(d.provider) + " · " + esc(d.uploaded_by) + '</span><button type="button" class="ghost sm" data-discard="' + d.id + '">Discard</button></div>' +
      (flags ? '<ul class="aiflags">' + flags + "</ul>" : "") + '<div class="aidoc-g">' +
      fld("kind", "Type", '<select data-k="kind">' + opt("receipt", "Receipt (paid)", f.kind) + opt("bill", "AP bill (pay later)", f.kind) + "</select>") +
      fld("vendor", "Vendor", inp("vendor", "text")) +
      fld("date", "Date", inp("date", "date")) +
      fld("invoice_number", "Invoice #", inp("invoice_number", "text")) +
      (bill ? fld("due_date", "Due date", inp("due_date", "date")) :
        fld("payment_method", "Paid with", '<select data-k="payment_method">' + Object.keys(PM).filter(k => k !== "vendor_account").map(k => opt(k, PM[k], f.payment_method)).join("") + "</select>")) +
      fld("job_id", "Job", '<select data-k="job_id"><option value="">Pick a job</option>' + o.jobs.map(j => opt(j.id, j.label + (j.status !== "active" ? " (" + j.status + ")" : ""), f.job_id)).join("") + "</select>") +
      fld("csi_code", "Cost code (CSI)", '<select data-k="csi_code">' + o.csi.map(c => opt(c.code, c.code + " " + c.title, f.csi_code)).join("") + "</select>") +
      fld("gl_account", "GL account", '<select data-k="gl_account">' + o.gl.map(g => opt(g.account, g.label, f.gl_account)).join("") + "</select>") +
      fld("subtotal", "Subtotal", inp("subtotal", "number", ' step="0.01" inputmode="decimal"')) +
      fld("tax", "Tax", inp("tax", "number", ' step="0.01" inputmode="decimal"')) +
      fld("total", "Total", inp("total", "number", ' step="0.01" inputmode="decimal"')) +
      '<label class="aidoc-f wide"><span>Description</span>' + inp("description", "text") + "</label></div>";
    const why = [f.job_reason ? "Job: " + f.job_reason : "", f.csi_reason ? "Cost code: " + f.csi_reason : ""].filter(Boolean).join(" · ");
    if (why) h += '<div class="aidoc-why">' + esc(why) + "</div>";
    if ((f.line_items || []).length) h += '<details class="aidoc-items"><summary>' + f.line_items.length + " line items</summary><ul>" +
      f.line_items.map(i => "<li>" + esc(i.description) + (i.amount !== null && i.amount !== undefined ? " - " + esc(fmtCell(i.amount, "money")) : "") + "</li>").join("") + "</ul></details>";
    if (d.has_duplicate) h += '<label class="aidoc-dupok"><input type="checkbox" data-k="allow_duplicate"' + (f.allow_duplicate ? " checked" : "") + "> Post anyway (I checked - it is not a duplicate)</label>";
    if (bill && !o.can_post_bills) h += '<div class="aidoc-why warn">Your login can\'t enter AP bills - change Type to Receipt or ask the office.</div>';
    return h + "</article>";
  }
  function renderDocs() {
    const list = $("#aiDocsList");
    list.innerHTML = D.docs.length ? D.docs.map(docCard).join("") :
      '<div class="aidocs-empty">Nothing on the review list. Add photos, PDFs or saved emails above, then tap Read with AI.</div>';
    $("#aiDocsAll").checked = false; updatePost();
  }
  function selected() { return $$(".aidoc-pick:checked", $("#aiDocs")).map(c => Number(c.closest(".aidoc").dataset.id)); }
  function updatePost() {
    const n = selected().length, b = $("#aiDocsPost");
    b.disabled = !n; b.innerHTML = "<span>Approve &amp; post selected</span>" + (n ? " <b>(" + n + ")</b>" : "");
  }
  async function onDocChange(ev) {
    const t = ev.target;
    if (t.classList.contains("aidoc-pick")) return updatePost();
    const k = t.dataset.k, card = t.closest(".aidoc"); if (!k || !card) return;
    const id = Number(card.dataset.id), val = t.type === "checkbox" ? t.checked : t.value;
    try {
      const d = await api("/v1/ai/documents/" + id, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ [k]: val }) });
      const i = D.docs.findIndex(x => x.id === id); D.docs[i] = d;
      const wasPicked = card.querySelector(".aidoc-pick").checked;
      card.outerHTML = docCard(d);
      if (wasPicked) $('.aidoc[data-id="' + id + '"] .aidoc-pick').checked = true;
      updatePost();
    } catch (e) { toast(e.message, true); }
  }
  async function onDocClick(ev) {
    const v = ev.target.closest("[data-view]");
    if (v) return openBlob("/v1/ai/documents/" + v.dataset.view + "/file");
    const x = ev.target.closest("[data-discard]");
    if (x) {
      try { await api("/v1/ai/documents/" + x.dataset.discard + "/discard", { method: "POST" }); await loadDocs(); }
      catch (e) { toast(e.message, true); }
    }
  }
  async function postDocs() {
    const ids = selected(); if (!ids.length) return;
    const b = $("#aiDocsPost"); b.disabled = true;
    try {
      const r = await api("/v1/ai/documents/post", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ids }) });
      const bad = r.results.filter(x => !x.ok);
      const pend = r.results.filter(x => x.ok && x.status === "pending").length;
      toast(r.posted + " posted" + (pend ? " (" + pend + " waiting for approval)" : "") + (bad.length ? " - " + bad.map(x => x.error).join("; ") : ""), !!bad.length);
      await loadDocs();
      if (r.posted && typeof refreshAll === "function") refreshAll();
    } catch (e) { toast(e.message, true); } finally { updatePost(); }
  }
  window.CoAIDocs = { open: openDocs, close: closeDocs };

  /* ---------- wiring ---------- */

  /* v8.25.0 (Layer 2): attach a sketch, photo or PDF plan page in the chat. The app reads it (POST /v1/renders/reference,
     saved to the job's photos), shows what was read and guessed, then hands the values to the assistant, which proposes the
     draft card - nothing renders until Confirm. */
  async function attachRef(files) {
    files = Array.from(files || []).slice(0, 4);
    if (!files.length || A.busy) return;
    if (!S.jobId) {
      const el = addBubble("bot", "<p>" + esc("There is no project yet. Create one on the Rendering tab, then attach the picture.") + '</p><button type="button" class="primary" data-newproj>' + esc("+ New project") + "</button>");
      el.querySelector("[data-newproj]").addEventListener("click", () => { closeDrawer(); const t = document.querySelector('#tabs [data-tab="rendering"]'); if (t) t.click(); setTimeout(() => { const b = $("#rnNewBtn"); if (b) b.click(); }, 400); });
      return;
    }
    const p = cur(); if (!p || !p.configured) { updateState(); return; }
    A.busy = true; updateState();
    const text = input.value.trim(); input.value = ""; autosize();
    addBubble("me", "<p>&#128206; " + esc(files.map(f => f.name).join(", ")) + (text ? "<br>" + esc(text) : "") + "</p>");
    const wait = addBubble("bot", '<span class="aidots"><i></i><i></i><i></i></span> ' + esc("Reading the picture...") , "wait");
    let res = null;
    try {
      const fd = new FormData();
      fd.append("job_id", String(S.jobId)); fd.append("instructions", text); fd.append("provider", A.provider);
      if (window.i18n && window.i18n.lang) fd.append("lang", window.i18n.lang());
      if (/palette|colou?r scheme|suggest\w* (some )?colou?rs|what colou?rs/i.test(text)) fd.append("suggest_colors", "1");     // "suggest a palette for this house"
      files.forEach(f => fd.append("files", f, f.name));
      res = await api("/v1/renders/reference", { method: "POST", body: fd });
      wait.remove();
      const li = (t, a) => a && a.length ? "<b>" + esc(t) + "</b><ul>" + a.map(x => "<li>" + esc(x) + "</li>").join("") + "</ul>" : "";
      addBubble("bot", '<div class="aipend-s aipend-long">' + esc(res.summary) + "</div>" + li("Read from the picture", res.read) +
        li("Guessed - check these", res.guessed) + li("Could not read", res.unclear) + li("The render service can't build", res.cannot_build));
    } catch (e) {
      wait.remove(); A.busy = false; updateState();
      if (e.message !== "401") addBubble("bot", "<p>" + esc(e.offline ? "You're offline - Ask AI needs a connection." : e.message) + "</p>", "err");
      return;
    }
    A.busy = false; updateState();
    const ids = (res.references || []).map(r => r.photo_id);
    const msg = "I attached " + (ids.length ? "a reference picture (job photo #" + ids.join(", #") + ")" : "written instructions") + " for this job. The app read it as:\n" +
      "scene_type: " + res.scene_type + "\noptions: " + JSON.stringify(res.options) +
      (res.read && res.read.length ? "\nread from the picture: " + res.read.join("; ") : "") +
      (res.guessed && res.guessed.length ? "\nguessed: " + res.guessed.join("; ") : "") +
      (res.unclear && res.unclear.length ? "\ncould not read: " + res.unclear.join("; ") : "") +
      (res.cannot_build && res.cannot_build.length ? "\nthe render service can't build: " + res.cannot_build.join("; ") : "") +
      (text ? "\nmy instructions: " + text : "") +
      "\nPropose the draft from these values" + (ids.length ? " with reference_photo_id " + ids[0] : "") + ", read_from_picture and guessed filled in.";
    send(msg);
  }
  const attachIn = $("#aiAttachIn");
  if (attachIn) {
    $("#aiAttach").addEventListener("click", () => attachIn.click());
    attachIn.addEventListener("change", e => { attachRef(e.target.files); e.target.value = ""; });
    drawer.addEventListener("dragover", e => { if (e.dataTransfer && [...e.dataTransfer.types].includes("Files")) e.preventDefault(); });
    drawer.addEventListener("drop", e => { if (e.dataTransfer && e.dataTransfer.files.length) { e.preventDefault(); attachRef(e.dataTransfer.files); } });
  }

  const fileIn = $("#aiFileIn");
  if (fileIn) {
    $("#aiFile").addEventListener("click", () => fileIn.click());
    fileIn.addEventListener("change", e => { attachFile(e.target.files[0]).catch(err => toast(err.message, true)); e.target.value = ""; });
  }
  if ($("#aiFull")) { $("#aiFull").addEventListener("click", () => setFull(!drawer.classList.contains("full"))); if (localStorage.getItem("co.ai.full")) setFull(true); }
  $("#askAiBtn").addEventListener("click", () => (A.open ? closeDrawer() : openDrawer()));
  $("#aiClose").addEventListener("click", closeDrawer);
  $("#aiBackdrop").addEventListener("click", closeDrawer);
  document.addEventListener("keydown", e => { if (e.key === "Escape" && A.open) closeDrawer(); });
  $("#aiProvider").addEventListener("change", e => { A.provider = e.target.value; localStorage.setItem("co.ai.provider", A.provider); renderHeader(); });
  $("#aiClear").addEventListener("click", () => { A.history = []; welcome(); });
  $("#aiForm").addEventListener("submit", e => { e.preventDefault(); send(input.value); });
  input.addEventListener("input", autosize);
  input.addEventListener("keydown", e => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(input.value); } });
  drawer.addEventListener("click", e => { const c = e.target.closest(".aichip"); if (!c || c.disabled) return; if (c.dataset.act === "docs") openDocs(); else send(c.dataset.q); });
  window.addEventListener("online", updateState); window.addEventListener("offline", updateState);
  window.addEventListener("co:signed-in", () => { $("#askAiBtn").hidden = !!(S.me && (S.me.role === "subcontractor" || S.me.role === "tester")); });
  window.addEventListener("co:signed-out", () => { $("#askAiBtn").hidden = true; closeDocs(); reset(); });
  $("#askAiBtn").hidden = !S.me;
  window.CoAskAI = { open: openDrawer, close: closeDrawer };
})();
