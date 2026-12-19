(function () {
  "use strict";
  if (window.__p2pPolish) return; window.__p2pPolish = true;
  var MAX_MB = 20;
  function $(s, r) { return (r || document).querySelector(s); }
  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); }
  function getJSON(u) { return fetch(u, { credentials: "same-origin" }).then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; }); }
  var CSS = [
  "#p2pWelcome,#p2pMeter,#p2pGallery,#p2pFoot{font-family:inherit;box-sizing:border-box}",
  "#p2pWelcome{margin:10px 0 14px;padding:14px 16px;border:1px solid #c9b98f;border-radius:12px;background:#fffaf0}",
  "#p2pWelcome h2{margin:0 0 6px;font-size:1.15rem}",
  "#p2pWelcome ol{margin:6px 0 10px 1.2rem;padding:0}",
  "#p2pWelcome li{margin:3px 0}",
  "#p2pWelcome .p2pacts{display:flex;gap:8px;flex-wrap:wrap}",
  "#p2pMeter{margin:8px 0 12px;padding:10px 12px;border:1px solid #d8d2c4;border-radius:10px;background:#fff}",
  "#p2pMeter .p2pmrow{display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap;font-size:.95rem}",
  "#p2pMeter .p2pbar{height:10px;border-radius:6px;background:#ece7dc;overflow:hidden;margin-top:6px}",
  "#p2pMeter .p2pfill{height:100%;background:#1f6f4a;transition:width .3s}",
  "#p2pMeter.full .p2pfill{background:#b23a2e}",
  "#p2pMeter .p2pcap{margin-top:6px;color:#8a2a20;font-weight:600}",
  "#p2pGallery{margin:18px 0;padding:12px;border:1px solid #d8d2c4;border-radius:12px;background:#fff}",
  "#p2pGallery h2{margin:0 0 8px;font-size:1.1rem;display:flex;justify-content:space-between;align-items:center;gap:8px}",
  "#p2pGrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:12px}",
  ".p2pcard{border:1px solid #e3ddcf;border-radius:10px;overflow:hidden;background:#faf8f3;display:flex;flex-direction:column}",
  ".p2pcard img{width:100%;aspect-ratio:4/3;object-fit:cover;background:#eee;display:block}",
  ".p2pcard .p2pmeta{padding:6px 8px;font-size:.82rem;flex:1}",
  ".p2pcard a.p2pdl{display:block;text-align:center;padding:7px;background:#0b2545;color:#fff;text-decoration:none;font-size:.88rem}",
  ".p2p-card-tools{display:flex;gap:6px;padding:0 8px 8px}",
  "#p2pFoot{margin:24px 0 10px;padding:10px;text-align:center;font-size:.85rem;color:#555}",
  "#p2pFoot a{color:#0b2545}",
  ".p2pfilemsg{margin:6px 0;padding:6px 10px;border-radius:8px;background:#fdecea;color:#8a2a20;font-size:.9rem}",
  ".p2pfileok{background:#e8f5ee;color:#1f6f4a}",
  "@media (max-width:640px){",
  "#tab-rendering .rnacts,#tab-rendering .pmacts{flex-wrap:wrap}",
  "#tab-rendering input,#tab-rendering select,#tab-rendering textarea{max-width:100%;box-sizing:border-box}",
  "#tab-rendering label{max-width:100%}",
  "#p2pGrid{grid-template-columns:repeat(2,1fr);gap:8px}",
  "#p2pWelcome,#p2pMeter,#p2pGallery{padding:10px}",
  ".topctl{flex-wrap:wrap}",
  "body{overflow-x:hidden}",
  "}",
  "@media (max-width:380px){#p2pGrid{grid-template-columns:1fr}}"
  ].join("\n");
  function addCSS() { var s = document.createElement("style"); s.id = "p2pPolishCSS"; s.textContent = CSS; document.head.appendChild(s); }

  function welcome(root) {
    var seen = false; try { seen = localStorage.getItem("p2p_welcome_done") === "1"; } catch (_) {}
    var box = document.createElement("section");
    box.id = "p2pWelcome";
    box.innerHTML = '<h2>Welcome to Plan2Photo&#8482;</h2>' +
      '<p>Turn plans, sketches and photos into finished pictures. Here is how to start:</p>' +
      '<ol><li><b>3D render:</b> name a project, drop in a sketch, photo or PDF plan page, pick what to render, then make a Draft. If you like it, Approve &amp; make Final.</li>' +
      '<li><b>Photo mode:</b> upload a photo of a room or house, say what you want changed, and get the same space back edited. Walls, windows and the camera angle stay put.</li>' +
      '<li><b>Plan from photos:</b> take photos of a room or sketch and get a measured plan.</li>' +
      '<li>Find everything you made under <b>My renders</b> below, with a Download button on each picture.</li></ol>' +
      '<p class="fine" id="p2pInstallTip"><b>Install this app:</b> on an Android phone, open Chrome\'s menu (<svg aria-hidden="true" width="6" height="16" viewBox="0 0 6 16" style="vertical-align:-3px"><circle cx="3" cy="3" r="1.6" fill="currentColor"/><circle cx="3" cy="8" r="1.6" fill="currentColor"/><circle cx="3" cy="13" r="1.6" fill="currentColor"/></svg>) and tap <b>Install app</b> or <b>Add to Home screen</b>. On a computer, click the <b>install icon</b> at the right end of the address bar in Chrome or Edge. On an iPhone, tap <b>Share</b>, then <b>Add to Home Screen</b>.</p>' +
      '<div class="p2pacts"><button type="button" class="primary" id="p2pWelcomeOk">Got it, let\'s start</button>' +
      '<button type="button" class="ghost" id="p2pWelcomeLater">Hide for now</button></div>';
    if (seen) box.hidden = true;
    root.insertBefore(box, root.firstChild);
    $("#p2pWelcomeOk").onclick = function () { box.hidden = true; try { localStorage.setItem("p2p_welcome_done", "1"); } catch (_) {} };
    $("#p2pWelcomeLater").onclick = function () { box.hidden = true; };
    var again = document.createElement("button");
    again.type = "button"; again.className = "ghost sm"; again.id = "p2pShowWelcome"; again.textContent = "How it works";
    again.onclick = function () { box.hidden = !box.hidden; if (!box.hidden) box.scrollIntoView({ behavior: "smooth", block: "start" }); };
    return again;
  }

  function meter(root) {
    var m = document.createElement("div"); m.id = "p2pMeter"; m.setAttribute("role", "status");
    m.innerHTML = '<div class="p2pmrow"><span id="p2pMeterText">Loading your renders this month&hellip;</span><span id="p2pMeterReset" class="fine"></span></div>' +
      '<div class="p2pbar" aria-hidden="true"><div class="p2pfill" style="width:0"></div></div><div class="p2pcap" id="p2pCapMsg" hidden></div>';
    var w = $("#p2pWelcome", root);
    root.insertBefore(m, w ? w.nextSibling : root.firstChild);
  }
  function fmtDate(iso) { try { return new Date(iso + "T12:00:00").toLocaleDateString([], { month: "long", day: "numeric", year: "numeric" }); } catch (_) { return iso; } }
  function refreshMeter() {
    return getJSON("/v1/tester/me").then(function (u) {
      if (!u || !$("#p2pMeter")) return;
      var fc = u.window_final_cap == null ? 6 : u.window_final_cap, dc = u.window_draft_cap == null ? 30 : u.window_draft_cap, hrs = u.window_hours || 5;
      var fu = u.finals_in_window || 0, du = u.drafts_in_window || 0;
      $("#p2pMeterText").innerHTML = "<b>" + fu + " of " + fc + "</b> finals used in the last " + hrs + " hours &middot; <b>" + du + " of " + dc + "</b> drafts in the last " + hrs + " hours";
      $("#p2pMeterReset").textContent = "Rolling " + hrs + "-hour window";
      var pct = Math.max(fc ? fu * 100 / fc : 100, dc ? du * 100 / dc : 100);
      $(".p2pfill").style.width = Math.min(100, Math.round(pct)) + "%";
      var hitF = fu >= fc, hitD = du >= dc, full = hitF || hitD;
      $("#p2pMeter").classList.toggle("full", full);
      var msg = $("#p2pCapMsg");
      msg.hidden = !full;
      var old = $("#p2pNeedMore"); if (old) old.remove();
      var oldOk = $("#p2pNeedMoreOk"); if (oldOk && !full) oldOk.remove();
      if (full) {
        var kind = hitF ? "final" : "draft";
        var at = hitF ? u.next_final_ct : u.next_draft_ct;
        var what = hitF ? "final" : "draft";
        var t = "Thanks for putting Plan2Photo through its paces!";
        if (at) t += " Your next " + what + " frees up at " + at;
        if (u.bonus_available !== false) t += (at ? ", or tap" : " Tap") + " 'Need more?' for 3 bonus finals and 10 bonus drafts now.";
        else t += "." + (u.bonus_again_ct ? " You can pick up bonus renders again after " + u.bonus_again_ct + "." : "");
        msg.textContent = t;
        if (!$("#p2pNeedMoreOk")) {
          var b = document.createElement("button");
          b.type = "button"; b.className = "ghost sm"; b.id = "p2pNeedMore"; b.textContent = "Need more?";
          b.onclick = function () {
            b.disabled = true;
            fetch("/v1/tester/need-more", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ limit_kind: kind }) }).then(function (r) { return r.json(); }).then(function (d) {
              var ok = document.createElement("div"); ok.id = "p2pNeedMoreOk"; ok.className = "fine";
              ok.textContent = (d && d.message) || "Thanks! Your request for more renders today was sent to the team.";
              b.replaceWith(ok);
              if (d && d.granted) setTimeout(refreshMeter, 2500);
            }).catch(function () { b.disabled = false; });
          };
          msg.parentNode.appendChild(b);
        }
      }
      var tu = $("#testerUsage"); if (tu) tu.hidden = true;
    });
  }

  function gallery(root) {
    var g = document.createElement("section"); g.id = "p2pGallery";
    g.innerHTML = '<h2><span>My renders</span><button type="button" class="ghost sm" id="p2pGalRefresh">Refresh</button></h2><div id="p2pGrid"></div>';
    root.appendChild(g);
    $("#p2pGalRefresh").onclick = refreshGallery;
  }
  function when(iso) { try { return new Date(iso).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }); } catch (_) { return ""; } }
  function refreshGallery() {
    var grid = $("#p2pGrid"); if (!grid) return Promise.resolve();
    return Promise.all([getJSON("/v1/renders"), getJSON("/v1/photo-mode/edits")]).then(function (res) {
      var r = res[0], p = res[1], items = [];
      ((r && r.renders) || []).forEach(function (x) {
        if (x.status === "succeeded" && x.image_url) items.push({ t: x.created_at, img: x.image_url, dl: x.download_url || x.image_url + "?download=1",
          label: (x.stage === "final" ? "Final render" : "Draft render") + (x.job_name ? " - " + x.job_name : "") });
        if (x.final && x.final.status === "succeeded" && x.final.image_url) items.push({ t: x.final.created_at, img: x.final.image_url,
          dl: x.final.download_url || x.final.image_url + "?download=1", label: "Final render" + (x.job_name ? " - " + x.job_name : "") });
      });
      ((p && p.edits) || []).forEach(function (x) {
        if (x.status === "succeeded" && x.image_url) items.push({ t: x.created_at, img: x.image_url, dl: x.image_url + (x.image_url.indexOf("?") >= 0 ? "&" : "?") + "download=1",
          label: "Photo mode" + (x.mode_label ? " - " + x.mode_label : "") });
      });
      var seen = {}; var list = items.filter(function (i) { if (seen[i.img]) return false; seen[i.img] = 1; return true; })
        .sort(function (a, b) { return String(b.t || "").localeCompare(String(a.t || "")); });
      grid.innerHTML = list.length ? list.map(function (i) {
        var tools = (window.P2PShare && window.P2PShare.buttonHtml) ? '<div class="p2p-card-tools">' + window.P2PShare.buttonHtml({ title: i.label, url: i.img, media: i.img }) + "</div>" : "";
        return '<figure class="p2pcard" style="margin:0"><a href="' + esc(i.img) + '" target="_blank" rel="noopener"><img loading="lazy" src="' +
        esc(i.img) + '" alt="' + esc(i.label) + '"></a><figcaption class="p2pmeta">' + esc(i.label) + '<br><span class="fine">' + esc(when(i.t)) +
        "</span></figcaption>" + tools + '<a class="p2pdl" href="' + esc(i.dl) + '" download>Download</a></figure>'; }).join("")
        : '<p class="fine">Nothing here yet. Your finished drafts, finals and Photo mode pictures will show up here.</p>';
    });
  }

  var OK_EXT = /\.(jpe?g|png|webp|gif|heic|heif|pdf)$/i;
  function checkFiles(input) {
    var files = Array.prototype.slice.call(input.files || []); if (!files.length) return;
    var photoMode = /^pm/.test(input.id || "");
    var bad = [];
    files.forEach(function (f) {
      var isImg = /^image\//.test(f.type);
      var isPdf = f.type === "application/pdf" || /\.pdf$/i.test(f.name);
      if (!((isImg && !isPdf) || (isPdf && !photoMode) || (!f.type && OK_EXT.test(f.name)))) bad.push('"' + f.name + '" is not a supported file. Use ' + (photoMode ? "a JPG, PNG or WEBP photo." : "a JPG, PNG or WEBP picture, or a PDF plan page."));
      else if (f.size > MAX_MB * 1048576) bad.push('"' + f.name + '" is ' + (f.size / 1048576).toFixed(1) + ' MB. The limit is ' + MAX_MB + ' MB - try a smaller photo.');
      else if (f.size === 0) bad.push('"' + f.name + '" is empty.');
    });
    var host = input.closest("label") ? input.closest("label").parentElement : input.parentElement;
    if (!host) return;
    var msg = host.querySelector(":scope > .p2pfilemsg");
    if (!msg) { msg = document.createElement("div"); msg.className = "p2pfilemsg"; msg.setAttribute("role", "alert"); host.appendChild(msg); }
    if (bad.length) { msg.hidden = false; msg.classList.remove("p2pfileok"); msg.textContent = bad.join(" "); input.value = ""; }
    else { msg.hidden = false; msg.classList.add("p2pfileok"); msg.textContent = files.length + (files.length > 1 ? " files" : " file") + " ready: " + files.map(function (f) { return f.name; }).join(", "); }
  }
  document.addEventListener("change", function (ev) { var t = ev.target; if (t && t.matches && t.matches('#tab-rendering input[type=file]')) checkFiles(t); }, true);
  document.addEventListener("drop", function (ev) {
    var dt = ev.dataTransfer; if (!dt || !dt.files || !dt.files.length || !ev.target.closest || !ev.target.closest("#tab-rendering")) return;
    var files = Array.prototype.slice.call(dt.files);
    var bad = files.filter(function (f) { return !(/^image\//.test(f.type) || f.type === "application/pdf" || OK_EXT.test(f.name)) || f.size > MAX_MB * 1048576; });
    if (bad.length) {
      ev.preventDefault(); ev.stopPropagation();
      var msg = $("#p2pDropMsg");
      if (!msg) { msg = document.createElement("div"); msg.id = "p2pDropMsg"; msg.className = "p2pfilemsg"; msg.setAttribute("role", "alert"); (ev.target.closest("#rnDrop") || ev.target.parentElement).appendChild(msg); }
      msg.textContent = bad.map(function (f) { return '"' + f.name + '" can\'t be used. Use a JPG, PNG or WEBP picture, or a PDF plan page, up to ' + MAX_MB + " MB."; }).join(" ");
    }
  }, true);

  function footer() {
    if ($("#p2pFoot")) return;
    var f = document.createElement("footer"); f.id = "p2pFoot";
    f.innerHTML = 'Plan2Photo&#8482; &middot; <a href="/terms" target="_blank" rel="noopener">Terms (Draft)</a> &middot; <a href="/privacy" target="_blank" rel="noopener">Privacy (Draft)</a>';
    (document.querySelector("main") || document.body).appendChild(f);
  }


  // Friendly wording instead of internal setup notes / "Chief of Staff" (Plan2Photo only; text only, no behaviour change).
  var REWRITE = [
    [/The render service is not connected\.[^.]*\.[^.]*\./i, "Rendering is not available right now. Please try again later."],
    [/El servicio de render[^]*?ARCH_RENDER_API_KEY[^]*?\./i, "El renderizado no est\u00e1 disponible en este momento. Int\u00e9ntelo m\u00e1s tarde."],
    [/Ask Chief of Staff for a custom rendering/g, "Ask for a custom rendering"],
    [/Send to Chief of Staff/g, "Request a custom rendering"],
    [/send the whole thing to Chief of Staff for a custom rendering/g, "ask for a custom rendering of the whole thing"],
    [/goes to Chief of Staff/g, "is reviewed by our team"],
    [/Chief of Staff/g, "our team"],
    [/comes back to this job's Job Photos\.?/g, "comes back to this project."],
    [/Finals are also saved to this job's Job Photos\.?/g, "Finals are also saved to this project."],
    [/contractor-ops-app/g, "Plan2Photo"]
  ];
  function rewriteText(root) {
    var w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT), n, nodes = [];
    while ((n = w.nextNode())) nodes.push(n);
    nodes.forEach(function (t) {
      var v = t.nodeValue, o = v;
      REWRITE.forEach(function (p) { o = o.replace(p[0], p[1]); });
      if (o !== v) t.nodeValue = o;
    });
  }
  function watchText() {
    var root = document.querySelector("main") || document.body;
    rewriteText(root);
    var pending = false;
    new MutationObserver(function () { if (pending) return; pending = true; setTimeout(function () { pending = false; rewriteText(root); }, 150); })
      .observe(root, { childList: true, subtree: true, characterData: true });
  }

  function start() {
    var root = $("#tab-rendering"); if (!root) return;
    addCSS();
    var again = welcome(root);
    meter(root);
    var bar = $("#testerBar"); if (bar) bar.appendChild(again); else root.insertBefore(again, root.firstChild);
    gallery(root);
    footer();
    watchText();
    refreshMeter(); refreshGallery();
    document.addEventListener("click", function (ev) {
      var b = ev.target.closest && ev.target.closest("button");
      if (b && /draft|final|revise|edit|preview|plan/i.test(b.textContent || "")) setTimeout(function () { refreshMeter(); refreshGallery(); }, 4000);
    });
    setInterval(function () { if (!document.hidden) { refreshMeter(); refreshGallery(); } }, 60000);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", function () { setTimeout(start, 800); }); else setTimeout(start, 800);
})();
