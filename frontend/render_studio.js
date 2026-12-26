/* Plan2Photo™ Render Studio. Page 1: start and drop. Page 2: big picture, options, Tap-to-Fix and the two-way voice Assistant.
   Voice uses only what is built into the browser (speech recognition and speech synthesis). Nothing here is a paid service. */
(function () {
  "use strict";
  var API = "/v1/p2p/render-studio", $ = function (i) { return document.getElementById(i); };
  var MIC = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg>';
  var LIB = null, P = null, space = "", wishes = [], pend = [], focus = null, moving = null, queue = { plan: [], picture: [] }, last = null, timer = null, talkLog = [], qi = 0, building = false;
  function es() { return window.i18n && window.i18n.lang() === "es"; }
  function tr(s) { return window.i18n ? window.i18n.tr(s) : s; }
  function el(t, c, x) { var e = document.createElement(t); if (c) e.className = c; if (x != null) e.textContent = x; if (t === "button") e.type = "button"; return e; }
  function toast(t) { var b = $("toast"); b.textContent = tr(t); b.hidden = false; clearTimeout(toast.t); toast.t = setTimeout(function () { b.hidden = true; }, 4200); }
  function call(m, u, b, h) {
    var o = { method: m, credentials: "same-origin", headers: Object.assign({}, h) };
    if (b instanceof FormData) o.body = b; else if (b !== undefined) { o.headers["Content-Type"] = "application/json"; o.body = JSON.stringify(b); }
    return fetch(API + u, o).then(function (r) { return r.json().catch(function () { return {}; }).then(function (j) {
      if (r.status === 401 || (r.status === 403 && j.private_beta)) { location.href = "/try"; throw new Error("Please sign in again."); }
      if (!r.ok) throw new Error(typeof j.detail === "string" ? j.detail : "Something went wrong. Please try again."); return j; }); });
  }
  document.querySelectorAll("[data-mic]").forEach(function (b) { b.insertAdjacentHTML("afterbegin", MIC); }); $("nameMic").innerHTML = MIC;

  /* ---------------------------------------------------------------- voice */
  var SR = window.SpeechRecognition || window.webkitSpeechRecognition, rec = null, hands = false, muted = false;
  try { muted = localStorage.getItem("p2p-voice-off") === "1"; } catch (e) {}
  function listen(done, btn) {
    if (!SR) { toast("Your browser cannot listen. You can type instead."); return false; }
    stopListen(); if (window.speechSynthesis) speechSynthesis.cancel();
    var r = rec = new SR(), got = ""; r.lang = es() ? "es-US" : "en-US"; r.interimResults = true; r.maxAlternatives = 1;
    r.onresult = function (e) { got = ""; for (var i = 0; i < e.results.length; i++) got += e.results[i][0].transcript; if (btn === $("micB")) $("say").value = got; };
    r.onerror = function (e) { if (e.error === "not-allowed" || e.error === "service-not-allowed") { hands = false; toast("Please allow the microphone, or type instead."); } if (e.error === "no-speech") hands = false; };
    r.onend = function () { if (rec === r) rec = null; if (btn) btn.classList.remove("on"); paintMic(); if (got.trim()) done(got.trim()); };
    if (btn) btn.classList.add("on");
    try { r.start(); } catch (e) { rec = null; if (btn) btn.classList.remove("on"); return false; }
    paintMic(); return true;
  }
  function stopListen() { if (rec) { var r = rec; rec = null; try { r.stop(); } catch (e) {} } }
  function paintMic() { var on = !!rec; $("micB").lastChild.nodeValue = tr(on ? "Listening. Tap to stop" : "Tap and talk"); $("micB").classList.toggle("on", on); }
  function speak(t, then) {
    if (muted || !window.speechSynthesis) { if (then) then(); return; }
    speechSynthesis.cancel(); var u = new SpeechSynthesisUtterance(t); u.lang = es() ? "es-US" : "en-US"; u.rate = 0.96;
    if (window.P2PVoicePick) window.P2PVoicePick.apply(u);
    if (then) u.onend = then; speechSynthesis.speak(u);
  }
  function paintMute() { $("mute").textContent = tr(muted ? "Voice off" : "Voice on"); $("mute").setAttribute("aria-pressed", muted ? "true" : "false"); }
  $("mute").onclick = function () { muted = !muted; try { localStorage.setItem("p2p-voice-off", muted ? "1" : "0"); } catch (e) {} if (muted && window.speechSynthesis) speechSynthesis.cancel(); paintMute(); };
  if (window.P2PVoicePick) window.P2PVoicePick.bind($("voicePick"), $("voicePreview"));

  /* ---------------------------------------------------------------- assistant */
  function say(who, text, chips) {
    var d = el("div", who === "me" ? "me" : "", text); $("log").appendChild(d); talkLog.push({ who: who === "me" ? "customer" : "assistant", text: text });
    if (chips && chips.length) { var c = el("div", "chips"); chips.forEach(function (x) { var b = el("button", "chip", tr(x[0])); b.onclick = function () { c.remove(); x[1](); }; c.appendChild(b); }); $("log").appendChild(c); }
    $("log").scrollTop = 1e6;
  }
  function bot(text, chips) { text = tr(text); say("bot", text, chips); speak(text, function () { if (hands && !$("bot").hidden) listen(heard, $("micB")); }); }
  function openBot(greet) { $("bot").hidden = false; $("fab").hidden = true; if (greet) bot(greet); }
  function closeBot() { hands = false; stopListen(); if (window.speechSynthesis) speechSynthesis.cancel(); $("bot").hidden = true; $("fab").hidden = !P; focus = null; }
  addEventListener("keydown", function (e) { if (e.key === "Escape" && !$("bot").hidden) { closeBot(); var back = $("fab").hidden ? $("talk") : $("fab"); try { back.focus({ preventScroll: true }); } catch (x) {} } });   /* PPD-125: Escape closes the assistant */
  $("botX").onclick = closeBot; $("fab").onclick = function () { openBot(); restoreTalk(); if (!talkLog.length) bot("Hi, I am here to help. Ask a question or tell me what you would like to change."); };
  $("talk").onclick = function () { openBot(); hands = true; if (!listen(heard, $("micB"))) { hands = false; bot("What would you like to change? You can type it here."); } };
  $("micB").onclick = function () { if (rec) { hands = false; stopListen(); return; } hands = true; if (!listen(heard, $("micB"))) hands = false; };
  $("talkF").onsubmit = function (e) { e.preventDefault(); var t = $("say").value.trim(); if (t) { hands = false; heard(t); } };
  function heard(t) {
    $("say").value = ""; say("me", t);
    if (!P) return page1Heard(t);
    /* Guided mode is optional. A yes/next shortcut only runs while Walk Me Through It is on. */
    if (P.guided && guideWait && /^(yes|yep|yeah|good|looks? (good|right|great)|perfect|keep|i (like|love)|next|s[ií]|perfecto|me gusta|bien)\b/i.test(t) && t.length < 40) return nextQ();
    var ctx = focus;
    call("POST", "/projects/" + P.id + "/assistant", { message: t, history: talkLog.slice(-16, -1), focus: ctx, lang: es() ? "es" : "en" }).then(function (r) {
      focus = null; bot(r.reply);
      if (r.command === "undo") return undo(); if (r.command === "save") return save();
      if (r.command === "guided_on" || r.command === "guided_off") setGuided(r.command === "guided_on");
      if (r.command === "open" && r.category) pickCat(r.category, r.subcategory);
      if (r.changes && r.changes.length) { r.changes.forEach(add); update(); } else if (r.command === "update") update();
    }).catch(function (e) { bot(e.message); });
  }
  /* guided interview: one simple question at a time */
  var ASK = {
    all: [["Do you like the wall color?", ["Make it warmer", "Make it lighter"]], ["Is the furniture spaced the way you like?", ["More room to walk", "Bring it closer together"]], ["Would you like to swap any furniture?", ["Use leather armchairs", "Use a lighter sofa"]], ["Is the lighting warm enough?", ["Make it warmer", "Make it brighter"]]],
    kitchen: [["Do you like the cabinet color?", ["Make them white", "Make them natural wood"]], ["How about the counters?", ["White marble", "Dark granite"]], ["Do you like the backsplash?", ["White subway tile", "Patterned tile"]], ["Is the lighting over the island right?", ["Bigger pendants", "Simpler pendants"]]],
    bath: [["Do you like the tile?", ["White subway tile", "Stone tile"]], ["Is the tub the style you want?", ["Claw-foot tub", "Modern soaking tub"]], ["How about the faucets?", ["Brass", "Polished chrome"]]],
    exterior: [["Do you like the outside walls?", ["Red brick", "White siding"]], ["How about the roof?", ["Slate roof", "Metal roof"]], ["Do you want more plants or trees?", ["Add hydrangeas", "Add a big shade tree"]], ["Do you like the front door?", ["Stained wood door", "Blue door"]]],
    pool: [["Do you like the pool shape?", ["Softer curves", "Clean straight lines"]], ["Would you like rocks or a waterfall?", ["Add a rock waterfall", "Keep it simple"]], ["Is there enough seating?", ["Add lounge chairs", "Add a shaded table"]]]
  }, guideWait = false;
  function qs() { return ASK[P && P.space] || ASK.all; }
  function nextQ() {
    if (qi >= qs().length) { guideWait = false; return bot("That is everything I wanted to ask. Tap Save when you love it, or keep changing anything you like."); }
    var q = qs()[qi++]; guideWait = true;
    bot(q[0], [["Yes, keep it", nextQ]].concat(q[1].map(function (c) { return [c, function () { say("me", tr(c)); guideWait = false; add({ action: "change", text: q[0].replace(/^(Do you like|How about|Is|Would you like)\s*/, "").replace(/\?$/, "") + ": " + c }); update(); }]; })));
  }
  function afterRender() { if (!P.guided) return; openBot(); bot("How does this look? Tap anything you want to change or just tell me out loud."); setTimeout(function () { if (P.guided && !building && !rec) { var q = qs()[qi]; if (q) { qi++; guideWait = true; say("bot", tr(q[0]), [["Yes, keep it", nextQ]].concat(q[1].map(function (c) { return [c, function () { say("me", tr(c)); guideWait = false; add({ action: "change", text: q[0] + " " + c }); update(); }]; }))); } } }, 600); }
  function setGuided(on) { P.guided = on; paintGuided(); call("PUT", "/projects/" + P.id + "/guided", { on: on }).catch(function () {}); if (!on) { guideWait = false; closeBot(); } else if (P.frame) nextQ(); }
  function paintGuided() { $("guided").setAttribute("aria-checked", P.guided ? "true" : "false"); $("guidedL").textContent = tr(P.guided ? "Walk Me Through It" : "I'll Do It Myself"); }
  $("guided").onclick = function () { setGuided(!P.guided); };

  /* ---------------------------------------------------------------- page 1 */
  function note(t) { $("note").textContent = t ? tr(t) : ""; }
  function pickSpace(id) { space = id; document.querySelectorAll(".space").forEach(function (b) { b.setAttribute("aria-pressed", b.dataset.id === id ? "true" : "false"); }); }
  function mode(open) {
    $("cNew").setAttribute("aria-pressed", open ? "false" : "true"); $("cOpen").setAttribute("aria-pressed", open ? "true" : "false"); $("newBox").hidden = open; $("openBox").hidden = !open;
    if (open) call("GET", "/projects").then(function (j) {
      var L = $("plist"); L.textContent = ""; $("onote").textContent = j.projects.length ? "" : tr("You have no projects yet. Tap Start a New Project.");
      j.projects.forEach(function (p) { var b = el("button"); var i = p.thumb ? el("img") : el("i"); if (p.thumb) { i.src = p.thumb; i.alt = ""; i.loading = "lazy"; } b.appendChild(i); var s = el("span", "", p.name); s.translate = false; s.appendChild(el("small", "", p.space ? tr(p.space) : p.earlier_id ? tr("From the earlier app") : "")); b.appendChild(s);
        b.onclick = function () { b.disabled = true; (p.earlier_id ? call("POST", "/projects/earlier/" + p.earlier_id) : call("GET", "/projects/" + p.id)).then(function (x) { enter(x, true); if (!x.frame && !x.working) start([]); }).catch(function (e) { b.disabled = false; $("onote").textContent = tr(e.message); }); }; L.appendChild(b); });
    }).catch(function (e) { $("onote").textContent = tr(e.message); });
  }
  $("cNew").onclick = function () { mode(false); }; $("cOpen").onclick = function () { mode(true); };
  $("nameMic").onclick = function () { if (rec) return stopListen(); listen(function (t) { $("pname").value = t.replace(/\.$/, "").replace(/\b\w/g, function (c) { return c.toUpperCase(); }); }, $("nameMic")); };
  /* B35: one unified drop zone. Each file is routed to the existing plan or picture pipeline:
     PDFs and files named like a plan, blueprint, sketch or drawing go in as plans; other images go in as pictures.
     The list under the box lets the customer switch any file between "Plan or sketch" and "Room photo". */
  var PLAN_NAME = /plan|blueprint|floor|sketch|drawing|elevation|layout|croquis|bosquejo|plano/i;
  function isPlanFile(f) { return /pdf/i.test(f.type || "") || /\.pdf$/i.test(f.name || "") || PLAN_NAME.test(f.name || ""); }
  function allFiles() { return queue.plan.map(function (f) { return { f: f, k: "plan" }; }).concat(queue.picture.map(function (f) { return { f: f, k: "picture" }; })); }
  function okFile(f) { return /^image\/|pdf$/i.test(f.type || "") || /\.(pdf|jpe?g|png|webp|heic|heif)$/i.test(f.name || ""); }
  (function () {
    var d = $("dropAll"), inp = d.querySelector("input");
    /* Kid safety (B42): the box must be checked, and a file named like a person or carrying a face tag is refused before anything is sent. */
    function take(fs) {
      var L = [].slice.call(fs), kid = window.P2PKidGuard; $("kidStop").textContent = "";
      if (!L.length) return;
      if (!$("kidOk").checked) { $("kidStop").textContent = tr(kid.REASON.unconfirmed); $("kidOk").focus(); return; }
      Promise.all(L.map(function (f) { return kid.nameFlagged(f.name) ? "name" : kid.metaFlagged(f).then(function (m) { return m ? "metadata" : ""; }, function () { return ""; }); })).then(function (why) {
        var bad = why.filter(Boolean)[0]; if (bad) $("kidStop").textContent = tr(kid.REASON[bad]);
        add(L.filter(function (f, i) { return !why[i]; }));
      });
    }
    function add(fs) {
      if (!fs.length) return;
      fs.forEach(function (f) {
        if (!okFile(f)) return note("Please use a PDF, JPG, PNG, WEBP or HEIC file.");
        var k = isPlanFile(f) ? "plan" : "picture";
        if (queue[k].length >= 6) return note(k === "plan" ? "You can add up to 6 plans or sketches here" : "You can add up to 6 photos here");
        queue[k].push(f);
      });
      showFiles(); if (queue.plan.length || queue.picture.length) note(""); setTimeout(saveP1Soon, 0);
    }
    inp.onchange = function () { take(inp.files); inp.value = ""; };
    ["dragenter", "dragover"].forEach(function (t) { d.addEventListener(t, function (e) { e.preventDefault(); d.classList.add("over"); }); });
    d.addEventListener("dragleave", function () { d.classList.remove("over"); });
    d.addEventListener("drop", function (e) { e.preventDefault(); d.classList.remove("over"); take(e.dataTransfer.files); });
  })();
  addEventListener("dragover", function (e) { e.preventDefault(); }); addEventListener("drop", function (e) { e.preventDefault(); });
  var FIND = [["pool", /pool|yard|garden|piscina|patio|jard/i], ["exterior", /exterior|outside|facade|front of|fachada/i], ["kitchen", /kitchen|cocina/i], ["bath", /bath|baño/i], ["bedroom", /bed ?room|dormitorio|habitaci/i], ["dining", /dining|comedor/i], ["study", /study|office|library|oficina|estudio/i], ["living", /living|family room|den\b|sala/i], ["house", /whole house|entire|house|home|casa/i]];
  function rememberTalk() {
    try { sessionStorage.setItem("p2p-rs-talk", JSON.stringify(talkLog.slice(-40))); } catch (e) {}
  }
  function restoreTalk() {
    try {
      var raw = sessionStorage.getItem("p2p-rs-talk");
      var rows = raw ? JSON.parse(raw) : [];
      if (!Array.isArray(rows) || !rows.length || talkLog.length) return;
      rows.forEach(function (m) {
        if (!m || !m.text) return;
        /* Drop the old looping room question so a stuck conversation can continue. */
        if (m.who !== "customer" && /which space are you working on/i.test(m.text)) return;
        say(m.who === "customer" ? "me" : "bot", m.text);
      });
    } catch (e) {}
  }
  var sayWas = say;
  say = function (who, text, chips) { sayWas(who, text, chips); rememberTalk(); };
  function localAnswer(t) {
    var low = String(t || "").toLowerCase();
    if (/\b(build|start the render|go ahead|construir|empez)/i.test(t) && t.split(" ").length < 8) return { reply: "Building your picture now.", command: "build" };
    if (/\b(draft|final|how do|what is|what's|whats|explain|help|price|pricing|catalog|plan room|upload|photo|render)\b/i.test(low) || /\?$/.test(t.trim())) {
      if (/photo/.test(low)) return { reply: "Yes. You can start from a photo, a sketch, or a plan. Drop the file in the upload box when you want a picture. You do not need to pick a room first." };
      if (/plan room/.test(low)) return { reply: "The Plan Room is where Plan2Photo house and pool plan sets are browsed. I can help from there or from a plan or photo you upload here." };
      if (/catalog|price|pricing/.test(low)) return { reply: "The Verified Partner Catalog is opening as partner feeds go live. Plan2Photo does not show guessed prices or placeholder products." };
      return { reply: "Plan2Photo turns a plan, sketch, or photo into a rendering. You can ask me anything about that, or tell me what to do on this page. A room choice is optional. If you want a picture, drop a plan or photo in the upload box and say build when you are ready." };
    }
    if (!queue.plan.length && !queue.picture.length) return { reply: "I can answer that, and I can also help you start. Drop a plan, sketch, or photo in the upload box when you want a picture. You do not have to pick a room first." };
    return { reply: "Got it. I kept that with this conversation. Tell me anything else, ask a question, or say build when you are ready." };
  }
  function page1Heard(t) {
    var hit = !space && FIND.filter(function (f) { return f[1].test(t); })[0];
    if (hit) pickSpace(hit[0]);
    if (!$("pname").value.trim() && t.split(" ").length <= 7 && !/\?|how|what|why|who|where/i.test(t)) $("pname").value = t.replace(/\.$/, "").slice(0, 160);
    else wishes.push(t);
    setTimeout(saveP1Soon, 0);
    return call("POST", "/assistant", {
      message: t,
      history: talkLog.slice(-16, -1),
      lang: es() ? "es" : "en",
      space: space,
      has_files: !!(queue.plan.length || queue.picture.length),
      project_name: $("pname").value.trim()
    }).then(function (r) {
      if (r && r.space) pickSpace(r.space);
      if (r && r.reply) {
        bot(r.reply);
        if (r.command === "build") build();
        return;
      }
      page1Talk(t);
    }, function () { page1Talk(t); });
  }
  function page1Talk(t) {
    var ans = localAnswer(t);
    bot(ans.reply);
    if (ans.command === "build") build();
  }
  $("step1").onclick = function () { openBot(); restoreTalk(); if (!talkLog.length) bot("Hi, I am your Plan2Photo assistant. Ask me a question, or tell me what you want to do. You do not need to pick a room first."); hands = !!SR && muted === false; if (!muted) { hands = true; if (!listen(heard, $("micB"))) hands = false; } };
  function build() {
    if (building) return; if (!queue.plan.length && !queue.picture.length) return note("Please drop a plan or a picture first, so we know what to build.");
    if (!space) return note("Please tap what you are working on."); if (!$("kidOk").checked) { $("kidStop").textContent = tr(window.P2PKidGuard.REASON.unconfirmed); $("kidOk").focus(); return; } building = true; $("build").disabled = true; note("Uploading your files...");
    var nm = $("pname").value.trim() || ("My " + LIB.spaces.filter(function (s) { return s.id === space; })[0].label), np;
    call("POST", "/projects", { name: nm, space: space }).then(function (p) { np = p; var c = Promise.resolve();
      ["plan", "picture"].forEach(function (k) { queue[k].forEach(function (f) { c = c.then(function () { var fd = new FormData(); fd.append("kind", k); fd.append("file", f, f.name); return call("POST", "/projects/" + p.id + "/files", fd, { "X-P2P-Kid-Subject": "room", "X-P2P-Kid-Confirmed": "1", "X-P2P-Kid-Name": encodeURIComponent(f.name.slice(0, 200)) }); }); }); }); return c;
    }).then(function () { building = false; built = true; enter(np, true); start(wishes.map(function (w) { return { action: "change", text: w }; })); })
      .catch(function (e) { building = false; $("build").disabled = false; note(e.message); });
  }
  $("build").onclick = build;

  /* ---------------------------------------------------------------- page 2 */
  function enter(p, push) {
    P = p; $("page1").hidden = true; $("page2").hidden = false; document.body.classList.add("p2"); $("fab").hidden = !$("bot").hidden; if (push) history.pushState({}, "", "/try/" + p.id); scrollTo(0, 0);
    $("tName").textContent = p.name; $("tSpace").textContent = tr(p.space_label || ""); paintGuided(); fillCats(); paint(); if (p.working) { busy(p.working); watch(p.working.id); }
  }
  function paint() {
    var f = P.frame; $("pic").hidden = !f; if (f && $("pic").getAttribute("src") !== f.image) $("pic").src = f.image;
    $("undo").disabled = !(f && f.can_undo) || building; $("save").disabled = !f || building; $("update").disabled = !pend.length || !f || building;
    var seen = false; try { seen = localStorage.getItem("p2p-tip-seen") === "1"; } catch (e) {} $("tip").hidden = !f || !P.first_render || seen;
    var L = $("checkL"), c = (f && f.things_to_check) || []; L.textContent = ""; $("check").hidden = !c.length;
    c.forEach(function (t) { var li = el("li"); li.appendChild(el("div", "", t.text)); var ch = el("div", "chips"); t.chips.forEach(function (x) { var b = el("button", "chip", tr(x)); b.onclick = function () { if (x === "Looks right") return li.remove(); if (x === "Change it") { $("other").value = ""; $("other").focus(); $("other").placeholder = tr("Tell us what to use instead"); return; } add({ action: "change", text: x }); li.remove(); toast("Added. Tap Update Render when you are ready."); }; ch.appendChild(b); }); li.appendChild(ch); L.appendChild(li); });
    var n = $("update").querySelector(".n"); if (n) n.remove(); if (pend.length) $("update").appendChild(el("span", "n", pend.length));
    var U = $("pendL"); U.textContent = ""; $("pend").hidden = !pend.length;
    pend.forEach(function (d, i) { var li = el("li", "", words(d)), b = el("button", "x", "×"); b.setAttribute("aria-label", tr("Take this off the list")); b.onclick = function () { pend.splice(i, 1); paint(); opts(); }; li.appendChild(b); U.appendChild(li); });
  }
  function words(d) { var o = d.option_id && LIB.items.filter(function (i) { return i.id === d.option_id; })[0], it = d.item ? " (" + d.item + ")" : ""; if (d.action === "remove") return tr("Remove this") + it; if (d.action === "move") return tr("Move it") + it; return (o ? tr(o.label) : d.text) + it; }
  function add(d) { if (d.option_id && d.x == null) { var me = LIB.items.filter(function (i) { return i.id === d.option_id; })[0]; pend = pend.filter(function (q) { var o = q.option_id && q.x == null && LIB.items.filter(function (i) { return i.id === q.option_id; })[0]; return !(o && me && o.category === me.category && o.subcategory === me.subcategory && me.category !== "decor" && me.category !== "exterior"); }); } pend.push(d); paint(); }
  var STEPS = { reading: "Reading your plans and pictures", measuring: "Measuring your room first", finishing: "Finishing your picture", checking: "Checking every detail", improving: "Making it look even better", saving: "Making your high-resolution picture" };
  function busy(f) { building = true; $("busy").hidden = false; $("busyT").textContent = tr(STEPS[f.step] || STEPS.finishing); $("busyS").textContent = tr("This can take a minute or two. You can stay right here."); $("alert").hidden = true; closeFix(); paint(); }
  function idle() { building = false; $("busy").hidden = true; }
  function start(ch) { last = ch; closeFix(); busy({ step: "reading" }); return call("POST", "/projects/" + P.id + "/render", { changes: ch }).then(function (f) { pend = []; swapOff(); watch(f.id); }).catch(function (e) { idle(); paint(); fail(e.message); }); }
  function update() { if (building) { toast("Your last picture is still being made. It will be ready in a moment."); return; } if (pend.length) start(pend.slice()); }
  function fail(m) { $("alertT").textContent = tr(m); $("alert").hidden = false; if (!$("bot").hidden) say("bot", tr(m)); }
  $("again").onclick = function () { $("alert").hidden = true; start(last || []); }; $("update").onclick = update;
  function watch(id) { clearTimeout(timer); timer = setTimeout(function () { call("GET", "/frames/" + id).then(function (f) {
    if (f.status === "working") { busy(f); return watch(id); }
    if (f.kind === "final") { idle(); if (f.status === "ready") { toast("Saved. Your high-resolution picture is downloading."); var a = el("a"); a.href = f.image + "?download=1"; a.download = ""; document.body.appendChild(a); a.click(); a.remove(); } else fail(f.message); return paint(); }
    return call("GET", "/projects/" + P.id).then(function (p) { P = p; idle(); paint(); opts(); if (f.status === "ready") afterRender(); else fail(f.message); });
  }).catch(function () { watch(id); }); }, 2000); }
  function undo() { if (building) return; call("POST", "/projects/" + P.id + "/undo").then(function (p) { P = p; paint(); toast("Went back to your last picture."); }).catch(function (e) { toast(e.message); }); }
  function save() { if (building || !P.frame) return; busy({ step: "saving" }); call("POST", "/projects/" + P.id + "/save").then(function (f) { watch(f.id); }).catch(function (e) { idle(); paint(); toast(e.message); }); }
  $("undo").onclick = undo; $("save").onclick = save; $("tipX").onclick = function () { $("tip").hidden = true; try { localStorage.setItem("p2p-tip-seen", "1"); } catch (e) {} };

  /* options: search, then category, then type. Never one giant list. */
  function fillCats() {
    var c = $("cat"), core = (LIB.spaces.filter(function (s) { return s.id === P.space; })[0] || { core: ["furniture", "walls", "surfaces", "lighting"] }).core, more; c.textContent = "";
    function opt(par, x) { var o = el("option", "", tr(x.label)); o.value = x.id; par.appendChild(o); }
    core.forEach(function (id) { opt(c, LIB.categories.filter(function (x) { return x.id === id; })[0]); }); more = el("optgroup"); more.label = tr("More");
    LIB.categories.forEach(function (x) { if (core.indexOf(x.id) < 0) opt(more, x); }); c.appendChild(more); fillSubs();
  }
  function fillSubs(want) { var s = $("sub"), c = LIB.categories.filter(function (x) { return x.id === $("cat").value; })[0]; s.textContent = ""; c.subcategories.forEach(function (n) { var o = el("option", "", tr(n)); o.value = n; s.appendChild(o); }); if (want) s.value = want; opts(); }
  function pickCat(c, s) { $("q").value = ""; $("cat").value = c; fillSubs(s || undefined); if (innerWidth < 961) $("drops").scrollIntoView({ behavior: "smooth", block: "start" }); }
  $("cat").onchange = function () { $("q").value = ""; fillSubs(); }; $("sub").onchange = function () { $("q").value = ""; opts(); }; $("q").oninput = opts;
  function opts() {
    var q = $("q").value.trim().toLowerCase(), L = $("opts"), list; $("drops").hidden = !!q; L.textContent = "";
    if (q) { var w = q.split(/\s+/); list = LIB.items.filter(function (i) { var h = (i.label + " " + tr(i.label) + " " + i.subcategory + " " + (i.tags || "")).toLowerCase(); return w.every(function (x) { return h.indexOf(x) > -1 || (x.length > 3 && h.indexOf(x.replace(/s$/, "")) > -1); }); }).slice(0, 24); }
    else list = LIB.items.filter(function (i) { return i.category === $("cat").value && i.subcategory === $("sub").value; });
    $("none").hidden = !!list.length; var used = P.used_decor || {};
    list.forEach(function (i) { var b = el("button", "opt" + (pend.some(function (p) { return p.option_id === i.id; }) ? " sel" : "")); b.draggable = true; b.dataset.id = i.id; var m; if (i.thumb) { m = el("img"); m.src = i.thumb; m.alt = ""; m.loading = "lazy"; } else { m = el("i"); m.style.background = i.hex; } b.appendChild(m); b.appendChild(el("span", "", tr(i.label)));
      if (used[i.id]) { b.className += " used"; b.draggable = false; b.setAttribute("aria-disabled", "true"); b.lastChild.appendChild(el("small", "", tr("Already in") + ": " + tr(used[i.id]))); b.onclick = function () { toast("Another room in this house already has this piece. Please pick a different one."); }; L.appendChild(b); return; }
      b.onclick = function () { choose({ option_id: i.id }); }; b.addEventListener("dragstart", function (e) { e.dataTransfer.setData("text/plain", i.id); e.dataTransfer.effectAllowed = "copy"; }); L.appendChild(b); });
  }
  function choose(d) { if (swap) { d.action = "swap"; d.x = swap.x; d.y = swap.y; if (swap.item) d.item = swap.item; swapOff(); } else d.action = "change"; add(d); opts(); toast("Added. Tap Update Render when you are ready."); }
  $("otherB").onclick = function () { var t = $("other").value.trim(); if (!t) return $("other").focus(); $("other").value = ""; var s = $("sub").value; choose({ text: swap ? t : t + (/ /.test(t) ? "" : " " + s) }); };
  $("other").onkeydown = function (e) { if (e.key === "Enter") $("otherB").click(); };
  var swap = null; function swapOff() { swap = null; $("swapbar").hidden = true; } $("swapX").onclick = swapOff;

  /* Tap-to-Fix, right on the picture */
  var fix = null, spot = null, tapN = 0;
  function closeFix() { fixAt = null; if (fix) fix.remove(); if (spot) spot.remove(); fix = spot = null; $("shot").classList.remove("moving"); }
  function at(e) { var r = $("pic").getBoundingClientRect(); return { x: Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), y: Math.min(1, Math.max(0, (e.clientY - r.top) / r.height)) }; }
  /* Viewport collision detection: try below, above, right, then left of the tap; keep the menu inside the visible
     screen (clear of the header and the sticky thumb bar) so it never clips off a phone edge or corner. */
  var fixAt = null;
  function placeFix(p) {
    if (!fix) return; fixAt = p || fixAt; if (!fixAt) return;
    var sr = $("shot").getBoundingClientRect(), fw = fix.offsetWidth, fh = fix.offsetHeight, pad = 8, gap = 26;
    var vw = document.documentElement.clientWidth, vh = window.innerHeight;
    var top = pad, hd = document.querySelector("header.site");
    if (hd && getComputedStyle(hd).position !== "static") top = Math.max(top, hd.getBoundingClientRect().bottom + 4);
    var nb = $("netbar"); if (nb && !nb.hidden) top = Math.max(top, nb.getBoundingClientRect().bottom + 4);
    var bottom = vh - pad, bar = P ? document.querySelector(".acts") : null;
    if (bar && getComputedStyle(bar).position === "fixed") bottom = Math.min(bottom, bar.getBoundingClientRect().top - 6);
    if (document.body.classList.contains("libopen")) { var lp = $("libPanel").getBoundingClientRect(); if (lp.top < vh) bottom = Math.min(bottom, lp.top - 6); }
    var cx = sr.left + fixAt.x * sr.width, cy = sr.top + fixAt.y * sr.height;
    var cands = [{ l: cx - fw / 2, t: cy + gap }, { l: cx - fw / 2, t: cy - gap - fh }, { l: cx + gap, t: cy - fh / 2 }, { l: cx - gap - fw, t: cy - fh / 2 }];
    var maxL = Math.max(pad, vw - fw - pad), maxT = Math.max(top, bottom - fh), pick = null;
    for (var i = 0; i < cands.length && !pick; i++) { var c = cands[i]; if (c.l >= pad - 0.5 && c.l <= maxL + 0.5 && c.t >= top - 0.5 && c.t <= maxT + 0.5) pick = c; }
    if (!pick) { pick = { l: cands[0].l, t: cands[0].t }; }
    pick.l = Math.min(Math.max(pick.l, pad), maxL); pick.t = Math.min(Math.max(pick.t, top), maxT);
    fix.style.left = Math.round(pick.l - sr.left) + "px"; fix.style.top = Math.round(pick.t - sr.top) + "px";
    fix.dataset.placed = "1";
  }
  addEventListener("resize", function () { placeFix(); }); addEventListener("scroll", function () { placeFix(); }, { passive: true });
  if (window.visualViewport) visualViewport.addEventListener("resize", function () { placeFix(); });
  function mark(p) { spot = el("div", "spot"); spot.style.left = p.x * 100 + "%"; spot.style.top = p.y * 100 + "%"; $("shot").appendChild(spot); }
  $("shot").addEventListener("click", function (e) {
    if (e.target !== $("pic") || building || !P.frame) return; var p = at(e);
    if (moving) { var m = moving; moving = null; closeFix(); add({ action: "move", item: m.item, x: m.x, y: m.y, to_x: p.x, to_y: p.y }); return toast("Added. Tap Update Render when you are ready."); }
    closeFix(); mark(p); var t = { x: p.x, y: p.y, item: "" }, my = ++tapN; fix = el("div", "fix"); fix.setAttribute("role", "dialog"); fix.setAttribute("aria-label", tr("Change this"));
    var h = el("div", "hd"), nm = el("span", "", tr("Change this")), x = el("button", "x", "×"); x.setAttribute("aria-label", tr("Close")); x.onclick = closeFix; h.appendChild(nm); h.appendChild(x); fix.appendChild(h); var g = el("div", "g"); fix.appendChild(g); var cat = null;
    function b(l, f) { var k = el("button", "", tr(l)); k.onclick = f; g.appendChild(k); }
    b("Swap this", function () { closeFix(); swap = t; $("swapbar").hidden = false; $("swapT").textContent = tr("Pick what to put here instead") + (t.item ? " (" + t.item + ")" : ""); if (cat) pickCat(cat.category, cat.subcategory); else if (innerWidth < 961) $("swapbar").scrollIntoView({ behavior: "smooth" }); });
    b("Remove this", function () { closeFix(); add({ action: "remove", x: t.x, y: t.y, item: t.item }); toast("Added. Tap Update Render when you are ready."); });
    b("Move it", function () { moving = t; fix.remove(); fix = null; $("shot").classList.add("moving"); toast("Now tap where it should go."); });
    b("Talk about it", function () { closeFix(); focus = t; openBot(); hands = true; bot(t.item ? (es() ? "Hablemos de esto: " + t.item + ". ¿Qué le gustaría?" : "Let us talk about the " + t.item + ". What would you like?") : "What would you like to do with this one?"); });
    $("shot").appendChild(fix); var W = $("shot").clientWidth, H = $("shot").clientHeight, fw = fix.offsetWidth, fh = fix.offsetHeight, px = p.x * W, py = p.y * H;
    placeFix(p);
    call("POST", "/frames/" + P.frame.id + "/identify", { x: p.x, y: p.y }).then(function (r) { if (my !== tapN || !r.item) return; t.item = r.item; if (r.category) cat = r; nm.textContent = r.item.charAt(0).toUpperCase() + r.item.slice(1); placeFix(); if (swap === t && cat) { pickCat(cat.category, cat.subcategory); $("swapT").textContent = tr("Pick what to put here instead") + " (" + t.item + ")"; } }).catch(function () {});
  });
  $("shot").addEventListener("dragover", function (e) { e.preventDefault(); $("shot").classList.add("over"); }); $("shot").addEventListener("dragleave", function () { $("shot").classList.remove("over"); });
  $("shot").addEventListener("drop", function (e) { e.preventDefault(); $("shot").classList.remove("over"); var id = e.dataTransfer.getData("text/plain"); if (!P.frame || !LIB.items.some(function (i) { return i.id === id; }) || (P.used_decor || {})[id]) return; var p = at(e); swapOff(); add({ action: "change", option_id: id, x: p.x, y: p.y }); opts(); toast("Added. Tap Update Render when you are ready."); });
  addEventListener("keydown", function (e) { if (e.key === "Escape") { moving = null; closeFix(); } });


  /* ---------------------------------------------------------------- PPD-76 B09: library sheet on phones and tablets */
  function small() { return innerWidth <= 1024; }
  function libOpen(on) {
    on = !!on && small() && !!P; document.body.classList.toggle("libopen", on); $("libScrim").hidden = !on;
    $("libBtn").setAttribute("aria-expanded", on ? "true" : "false");
    if (on) { closeFix(); setTimeout(function () { try { $("libX").focus({ preventScroll: true }); } catch (e) {} }, 60); }
  }
  $("libBtn").onclick = function () { libOpen(!document.body.classList.contains("libopen")); };
  $("libX").onclick = function () { libOpen(false); $("libBtn").focus({ preventScroll: true }); };
  $("libScrim").onclick = function () { libOpen(false); };
  addEventListener("keydown", function (e) { if (e.key === "Escape") libOpen(false); });
  addEventListener("resize", function () { if (!small()) libOpen(false); });
  $("opts").addEventListener("click", function (e) { if (small() && e.target.closest && e.target.closest(".opt") && !swap) setTimeout(function () { libOpen(false); }, 250); });
  var pickCatWas = pickCat; pickCat = function (c, s2) { if (small()) libOpen(true); pickCatWas(c, s2); };

  /* ---------------------------------------------------------------- PPD-76 B10: offline / slow-network notice + local auto-save */
  var netHideT = null, netClosed = false;
  function netShow(text, back) {
    var b = $("netbar"); if (netClosed && !back) return;
    $("netT").textContent = tr(text); b.classList.toggle("back", !!back); b.hidden = false; clearTimeout(netHideT);
    if (back) netHideT = setTimeout(function () { b.hidden = true; }, 5000); placeFix();
  }
  function netHide() { clearTimeout(netHideT); $("netbar").hidden = true; placeFix(); }
  $("netX").onclick = function () { netClosed = navigator.onLine === false; netHide(); };
  var OFFLINE = "You're offline — your work is saved on this device and ready when signal returns.";
  var SLOW = "Your connection seems slow right now. Your work is saved on this device. Please wait a moment, then try again.";
  addEventListener("offline", function () { netClosed = false; netShow(OFFLINE); });
  addEventListener("online", function () { netClosed = false; netShow("You're back online. Your saved work is right here.", true); });
  if (navigator.onLine === false) netShow(OFFLINE);

  function netError(msg) { var e = new Error(msg); e.network = true; return e; }
  call = function (m, u, b, h) {
    var o = { method: m, credentials: "same-origin", headers: Object.assign({}, h) }, ctl = typeof AbortController !== "undefined" ? new AbortController() : null, slowT = null, cut = false;
    if (ctl) o.signal = ctl.signal;
    if (b instanceof FormData) o.body = b; else if (b !== undefined) { o.headers["Content-Type"] = "application/json"; o.body = JSON.stringify(b); }
    var limit = b instanceof FormData ? 120000 : 45000;
    slowT = setTimeout(function () { if (navigator.onLine === false) return; netShow(SLOW); }, 9000);
    var killT = ctl ? setTimeout(function () { cut = true; ctl.abort(); }, limit) : null;
    return fetch(API + u, o).then(function (r) {
      clearTimeout(slowT); clearTimeout(killT);
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (r.status === 401 || (r.status === 403 && j.private_beta)) { location.href = "/try"; throw new Error("Please sign in again."); }
        if (r.status >= 502 && r.status <= 504 && typeof j.detail !== "string") { netShow(navigator.onLine === false ? OFFLINE : SLOW); throw netError(navigator.onLine === false ? OFFLINE : SLOW); }
        if (!r.ok) throw new Error(typeof j.detail === "string" ? j.detail : "Something went wrong. Please try again.");
        if (!$("netbar").hidden && $("netbar").classList.contains("back") === false && navigator.onLine !== false) netHide();
        return j;
      });
    }, function () {
      clearTimeout(slowT); clearTimeout(killT);
      var msg = navigator.onLine === false ? OFFLINE : (cut ? SLOW : "We could not reach Plan2Photo™ just now. Your work is saved on this device. Please check your signal and try again.");
      netClosed = false; netShow(msg); throw netError(msg);
    });
  };

  /* local storage: small state in localStorage, uploaded files in IndexedDB. Stays in this browser only. */
  var built = false, LS1 = "p2p-rs-draft-p1", lsp2 = function (id) { return "p2p-rs-draft-p2-" + id; }, saveT = null, p2T = null, restoring = false;
  function lsGet(k) { try { var v = localStorage.getItem(k); return v ? JSON.parse(v) : null; } catch (e) { return null; } }
  function lsSet(k, v) { try { if (v == null) localStorage.removeItem(k); else localStorage.setItem(k, JSON.stringify(v)); } catch (e) {} }
  function idb() {
    return new Promise(function (res, rej) {
      if (!window.indexedDB) return rej(new Error("no idb"));
      var q = indexedDB.open("p2p-rs-drafts", 1); q.onupgradeneeded = function () { q.result.createObjectStore("files"); };
      q.onsuccess = function () { res(q.result); }; q.onerror = function () { rej(q.error); };
    });
  }
  function idbDo(mode, fn) {
    return idb().then(function (db) { return new Promise(function (res, rej) { var tx = db.transaction("files", mode), rq = fn(tx.objectStore("files")); tx.oncomplete = function () { res(rq && rq.result); db.close(); }; tx.onerror = function () { rej(tx.error); }; }); }).catch(function () { return null; });
  }
  function idbPut(k, v) { return idbDo("readwrite", function (s) { return s.put(v, k); }); }
  function idbGet(k) { return idbDo("readonly", function (s) { return s.get(k); }); }
  function idbDel(k) { return idbDo("readwrite", function (s) { return s.delete(k); }); }

  function p1State() {
    return { v: 1, at: Date.now(), name: $("pname").value, space: space, wishes: wishes.slice(), open: $("cOpen").getAttribute("aria-pressed") === "true",
      files: { plan: queue.plan.map(function (f) { return f.name; }), picture: queue.picture.map(function (f) { return f.name; }) } };
  }
  function p1Empty(d) { return !d || !(d.name || d.space || (d.wishes && d.wishes.length) || (d.files && (d.files.plan.length || d.files.picture.length))); }
  function saveP1() {
    if (restoring || P || building) return; var d = p1State();
    if (p1Empty(d)) { lsSet(LS1, null); idbDel("p1"); return; }
    lsSet(LS1, d); idbPut("p1", { plan: queue.plan.slice(), picture: queue.picture.slice() });
  }
  function saveP1Soon() { clearTimeout(saveT); saveT = setTimeout(saveP1, 250); }
  function clearP1() { lsSet(LS1, null); idbDel("p1"); queue.plan = []; queue.picture = []; showFiles(); }
  function showFiles() {
    var L = $("fileList"); if (!L) return; L.textContent = "";
    allFiles().forEach(function (x) {
      var row = el("div", "frow"), nm = el("span", "fname", x.f.name); nm.translate = false; row.appendChild(nm);
      var sw = el("button", "fkind", x.k === "plan" ? "Plan or sketch" : "Room photo"); sw.type = "button";
      sw.setAttribute("aria-label", tr(x.k === "plan" ? "Plan or sketch" : "Room photo") + ": " + x.f.name + ". " + tr("Tap to change"));
      sw.onclick = function () {
        var to = x.k === "plan" ? "picture" : "plan";
        if (queue[to].length >= 6) return note(to === "plan" ? "You can add up to 6 plans or sketches here" : "You can add up to 6 photos here");
        queue[x.k].splice(queue[x.k].indexOf(x.f), 1); queue[to].push(x.f); showFiles(); saveP1Soon();
      };
      var rm = el("button", "frm", "\u00d7"); rm.type = "button"; rm.setAttribute("aria-label", tr("Remove") + " " + x.f.name);
      rm.onclick = function () { queue[x.k].splice(queue[x.k].indexOf(x.f), 1); showFiles(); saveP1Soon(); };
      row.appendChild(sw); row.appendChild(rm); L.appendChild(row);
    });
  }
  function offerDraft() {
    var d = lsGet(LS1); if (p1Empty(d) || P) return;
    var bits = []; if (d.name) bits.push("\"" + d.name + "\""); if (d.space && LIB) { var sp = LIB.spaces.filter(function (s) { return s.id === d.space; })[0]; if (sp) bits.push(tr(sp.label)); }
    var nf = d.files ? d.files.plan.length + d.files.picture.length : 0; if (nf) bits.push(nf + (nf === 1 ? " file" : " files"));
    $("draftT").textContent = tr("You have a saved draft on this device") + (bits.length ? ": " + bits.join(", ") : "") + ". " + tr("Would you like to pick up where you left off?");
    $("draftbar").hidden = false;
  }
  $("draftResume").onclick = function () {
    var d = lsGet(LS1); $("draftbar").hidden = true; if (!d) return; restoring = true;
    mode(false); $("pname").value = d.name || ""; if (d.space) pickSpace(d.space); wishes = (d.wishes || []).slice();
    idbGet("p1").then(function (f) {
      if (f) { queue.plan = (f.plan || []).slice(); queue.picture = (f.picture || []).slice(); }
      showFiles(); restoring = false;
      var lost = d.files && ((!queue.plan.length && d.files.plan.length) || (!queue.picture.length && d.files.picture.length));
      note(lost ? "Your draft is back. Please add your files again." : "Your saved draft is back. Pick up right where you left off.");
    });
  };
  $("draftClear").onclick = function () { clearP1(); $("draftbar").hidden = true; note("Draft cleared."); };

  $("pname").addEventListener("input", saveP1Soon);
  $("spaces").addEventListener("click", saveP1Soon);
  document.querySelectorAll(".drop input").forEach(function (i) { i.addEventListener("change", function () { setTimeout(saveP1Soon, 0); }); });
  document.querySelectorAll(".drop").forEach(function (d) { d.addEventListener("drop", function () { setTimeout(saveP1Soon, 0); }); });
  $("nameMic").addEventListener("click", function () { setTimeout(saveP1Soon, 1500); });

  function p2State() {
    return { v: 1, at: Date.now(), frame: P.frame ? { id: P.frame.id, status: P.frame.status } : null, pend: pend.slice(), other: $("other").value, q: $("q").value,
      cat: $("cat").value, sub: $("sub").value, guided: !!P.guided, talk: talkLog.slice(-20) };
  }
  function saveP2() { if (!P || restoring) return; lsSet(lsp2(P.id), p2State()); }
  function saveP2Soon() { clearTimeout(p2T); p2T = setTimeout(saveP2, 250); }
  function restoreP2() {
    var d = lsGet(lsp2(P.id)); if (!d) return false;
    restoring = true;
    if (d.cat && [].some.call($("cat").options, function (o) { return o.value === d.cat; })) { $("cat").value = d.cat; fillSubs(d.sub || undefined); }
    $("q").value = d.q || ""; $("other").value = d.other || "";
    pend = (d.pend || []).filter(function (x) { return x && typeof x === "object"; });
    talkLog = (d.talk || []).slice();
    restoring = false; paint(); opts();
    if (pend.length) toast("Your unsaved changes are back. Tap Update Render when you are ready.");
    return true;
  }
  ["input", "change"].forEach(function (ev) { $("other").addEventListener(ev, saveP2Soon); $("q").addEventListener(ev, saveP2Soon); $("cat").addEventListener(ev, saveP2Soon); $("sub").addEventListener(ev, saveP2Soon); });
  $("pend").addEventListener("click", saveP2Soon);
  document.addEventListener("click", function (e) { if (P && e.target.closest && e.target.closest(".opt, .fix, .chip, #shot, .pend, #undo, #update, #guided")) saveP2Soon(); });
  function saveAll() { clearTimeout(p2T); clearTimeout(saveT); if (P) saveP2(); else saveP1(); }
  addEventListener("pagehide", saveAll); addEventListener("beforeunload", saveAll);
  document.addEventListener("visibilitychange", function () { if (document.visibilityState === "hidden") saveAll(); });

  /* wrap the page flows so drafts are cleared or restored at the right moments */
  var buildWas = build;
  build = function () { saveP1(); return buildWas.apply(this, arguments); };
  $("build").onclick = build;
  var enterWas = enter;
  enter = function (p, push) {
    var fresh = !P || P.id !== p.id; enterWas(p, push); libOpen(false); restoring = false;
    if (built) { built = false; clearP1(); }
    if (fresh) restoreP2();
  };
  var paintWas = paint; paint = function () { paintWas(); if (P) { saveP2Soon(); if (navigator.onLine !== false) lsSet("p2p-rs-project-" + P.id, P); } };
  var addWas = add; add = function (d) { addWas(d); saveP2Soon(); };

  /* library load: if the network is down, fall back to the copy saved on this device */
  var libWasOk = false;

  /* ---------------------------------------------------------------- go */
  addEventListener("popstate", function () { location.reload(); });
  addEventListener("p2p:lang", function () { paintMute(); paintMic(); if (P) { paintGuided(); fillCats(); paint(); } });
  paintMute(); paintMic();
  call("GET", "/library").catch(function (e) { var c = lsGet("p2p-rs-library"); if (c && c.spaces) return c; throw e; }).then(function (l) {
    LIB = l; lsSet("p2p-rs-library", l); LIB = l; var S = $("spaces"); l.spaces.forEach(function (s) { var b = el("button", "space"); b.dataset.id = s.id; b.setAttribute("aria-pressed", "false"); b.style.backgroundImage = "url(/photo-library/space-" + s.id + ".webp)"; b.appendChild(el("span", "", s.label)); b.onclick = function () { pickSpace(s.id); note(""); }; S.appendChild(b); });
    var m = location.pathname.match(/^\/try\/(\d+)/); if (!m) { $("page1").hidden = false; offerDraft(); return; }
    var pid = m[1];
    return call("GET", "/projects/" + pid).then(function (p) { lsSet("p2p-rs-project-" + pid, p); enter(p, false); if (!p.frame && !p.working) { var w = null; try { w = sessionStorage.getItem("p2p-ks-wish-" + pid); sessionStorage.removeItem("p2p-ks-wish-" + pid); } catch (e) {} if (w) { toast("Your room is ready. Making your first picture now."); start([{ action: "change", text: w }]); } else fail("Your first picture is not finished yet."); } }, function (e) {
      var c = e.network && lsGet("p2p-rs-project-" + pid);
      if (!c) throw e;
      c.working = null; enter(c, false); netShow(navigator.onLine === false ? OFFLINE : SLOW);
    });
  }).catch(function (e) { $("page1").hidden = false; note(e.network ? e.message : e.message); offerDraft(); });
})();
