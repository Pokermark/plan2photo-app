/* Contractor Ops - English / Spanish language mode (v8.9.0).
   One lightweight layer for the whole UI:
     - window.i18n.t(key, params)  -> explicit strings from I18N_DICT.en / .es (keyed, with {name} params)
     - window.i18n.tr(englishText) -> English phrase -> Spanish (I18N_DICT.phrases + .patterns), used by the DOM layer
     - A MutationObserver translates every text node / placeholder / title / aria-label the app renders while Spanish
       is on, and remembers the original English so EN restores instantly (no page reload).
   User-entered data (job names, vendors, CSI codes, dollar amounts, chat text) never matches a dictionary phrase, so it is left alone. */
(function () {
  "use strict";
  var KEY = "co.lang";
  var D = window.I18N_DICT || { en: {}, es: {}, phrases: {}, patterns: [] };
  var lang = "en";
  try { var saved = localStorage.getItem(KEY); if (saved === "es" || saved === "en") lang = saved; } catch (e) {}

  var phrases = D.phrases || {}, lower = {}, pats = [];
  Object.keys(phrases).forEach(function (k) { lower[k.toLowerCase()] = phrases[k]; });
  (D.patterns || []).forEach(function (p) { try { pats.push([new RegExp(p[0], p[1] || ""), p[2]]); } catch (e) {} });
  var subs = [];                                     /* partial (unanchored) swaps, used only on dotted data rows like "date · job · by Name" */
  (D.subs || []).forEach(function (p) { try { subs.push([new RegExp(p[0], "g"), p[1]]); } catch (e) {} });
  var has = function (o, k) { return Object.prototype.hasOwnProperty.call(o, k); };

  function fill(tpl, g) { return tpl.replace(/\{(t?)(\d)\}/g, function (_, tt, n) { var v = g[+n] == null ? "" : g[+n]; return tt ? trEs(v) : v; }); }
  function lookup(k) {
    if (has(phrases, k)) return phrases[k];
    for (var i = 0; i < pats.length; i++) { var m = pats[i][0].exec(k); if (m) return fill(pats[i][1], m); }
    var lk = k.toLowerCase();
    if (has(lower, lk)) {                              /* same phrase, different capitalisation */
      var o = lower[lk];
      if (/^[A-Z]/.test(k)) return o.charAt(0).toUpperCase() + o.slice(1);
      return /^[A-Z][a-z\u00e1\u00e9\u00ed\u00f3\u00fa\u00f1]/.test(o) ? o.charAt(0).toLowerCase() + o.slice(1) : o;
    }
    if (subs.length && k.indexOf(" \u00b7 ") > -1) {
      var s = k; subs.forEach(function (p) { s = s.replace(p[0], p[1]); });
      if (s !== k) return s;
    }
    return null;
  }
  function core1(key) {
    var out = lookup(key);
    if (out === null) {
      var m3 = /^([\s\S]+?)([\s:.\u2026\u2192!]+)$/.exec(key);                  // trailing colon / ellipsis
      if (m3) { var o3 = lookup(m3[1]); if (o3 !== null) out = o3 + m3[2]; }
    }
    return out;
  }
  /* English text (any surrounding whitespace / emoji / bullets kept) -> Spanish, or the input unchanged */
  function trEs(raw) {
    if (typeof raw !== "string" || !raw) return raw;
    var m = /^(\s*)([\s\S]*?)(\s*)$/.exec(raw), core = m[2];
    if (!core || !/[A-Za-z]{2}/.test(core)) return raw;
    var key = core.replace(/\s+/g, " "), out = core1(key);
    if (out === null) {
      var m2 = /^([^A-Za-z0-9\u00bf\u00a1]+)([\s\S]+)$/.exec(key);              // leading emoji / arrow / dot
      if (m2) { var o2 = core1(m2[2]); if (o2 !== null) out = m2[1] + o2; }
    }
    return out === null ? raw : m[1] + out + m[3];
  }
  function tr(s) { return lang === "es" ? trEs(s) : s; }
  function t(key, params) {
    var s = (D[lang] && has(D[lang], key) && D[lang][key]) || (D.en && D.en[key]) || key;
    if (params) s = s.replace(/\{(\w+)\}/g, function (m, k) { return has(params, k) ? params[k] : m; });
    return s;
  }

  /* ---------- DOM layer ---------- */
  var TX = new WeakMap(), AT = new WeakMap();
  var ATTRS = ["placeholder", "title", "aria-label", "alt"];
  var SKIP = { SCRIPT: 1, STYLE: 1, TEXTAREA: 1, NOSCRIPT: 1, CODE: 1, PRE: 1 };
  function skipEl(el) {
    for (; el && el.nodeType === 1; el = el.parentNode) { if (SKIP[el.nodeName] || el.hasAttribute("data-no-i18n") || el.getAttribute("translate") === "no" || el.isContentEditable) return true; }
    return false;
  }
  function doText(n) {
    if (skipEl(n.parentNode)) return;
    var v = n.nodeValue, rec = TX.get(n);
    if (rec && v === rec.es) return;
    var out = null, p = n.parentNode;
    if (p && p.closest && D.nav && p.closest("#tabs")) { var nk = v.replace(/\s+/g, " ").trim(); if (has(D.nav, nk)) out = v.replace(nk, D.nav[nk]); }   /* short labels for the tab bar */
    if (out === null) out = trEs(v);
    if (out !== v) { TX.set(n, { en: v, es: out }); n.nodeValue = out; } else if (rec) TX.delete(n);
  }
  function skipAttrs(el) {                                  /* v8.58.0: a textarea's typed text stays as written, but its placeholder / aria-label / title are translated */
    if (el.nodeName !== "TEXTAREA") return skipEl(el);
    if (el.hasAttribute("data-no-i18n") || el.getAttribute("translate") === "no") return true;
    return skipEl(el.parentNode);
  }
  function doAttrs(el, only) {
    if (skipAttrs(el)) return;
    var list = only ? [only] : ATTRS, rec = AT.get(el) || {};
    list.forEach(function (a) {
      if (!el.hasAttribute(a)) return;
      var v = el.getAttribute(a), r = rec[a];
      if (r && v === r.es) return;
      var out = trEs(v);
      if (out !== v) { rec[a] = { en: v, es: out }; el.setAttribute(a, out); } else if (r) delete rec[a];
    });
    AT.set(el, rec);
    if (el.nodeName === "INPUT" && /^(button|submit|reset)$/.test(el.type) && el.value) {
      var rv = rec.value, ov = el.value;
      if (!(rv && ov === rv.es)) { var o2 = trEs(ov); if (o2 !== ov) { rec.value = { en: ov, es: o2 }; el.value = o2; } }
    }
  }
  function walk(root) {
    if (!root) return;
    if (root.nodeType === 3) return doText(root);
    if (root.nodeType !== 1 && root.nodeType !== 11) return;
    if (root.nodeType === 1) { if (skipAttrs(root)) return; doAttrs(root); }
    var tw = document.createTreeWalker(root, 1 | 4, null), n;
    while ((n = tw.nextNode())) { if (n.nodeType === 3) doText(n); else if (!skipAttrs(n)) doAttrs(n); }
  }
  function restore(root) {
    var tw = document.createTreeWalker(root, 1 | 4, null), n;
    while ((n = tw.nextNode())) {
      if (n.nodeType === 3) { var r = TX.get(n); if (r && n.nodeValue === r.es) n.nodeValue = r.en; TX.delete(n); }
      else { var ar = AT.get(n); if (ar) { Object.keys(ar).forEach(function (a) { if (a === "value") { if (n.value === ar.value.es) n.value = ar.value.en; } else if (n.getAttribute(a) === ar[a].es) n.setAttribute(a, ar[a].en); }); AT.delete(n); } }
    }
  }
  var obs = null, OPTS = { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ATTRS };
  function onMut(recs) {
    if (lang !== "es") return;
    obs.disconnect();
    try {
      recs.forEach(function (r) {
        if (r.type === "childList") r.addedNodes.forEach(walk);
        else if (r.type === "characterData") doText(r.target);
        else if (r.type === "attributes") doAttrs(r.target, r.attributeName);
      });
    } finally { obs.observe(document.body, OPTS); }
  }
  function startObserver() { if (!obs) { obs = new MutationObserver(onMut); } obs.disconnect(); obs.observe(document.body, OPTS); }

  /* ---------- locale-aware dates (only when the caller passes no explicit locale) ---------- */
  ["toLocaleDateString", "toLocaleTimeString", "toLocaleString"].forEach(function (name) {
    var orig = Date.prototype[name];
    Date.prototype[name] = function (loc, opt) {
      if (lang === "es" && (loc === undefined || (Array.isArray(loc) && !loc.length))) loc = "es-US";
      return orig.call(this, loc, opt);
    };
  });
  /* alert / confirm / prompt messages */
  ["alert", "confirm", "prompt"].forEach(function (n) {
    var orig = window[n]; if (typeof orig !== "function") return;
    window[n] = function (msg, def) { return orig.call(window, tr(String(msg == null ? "" : msg)), def); };
  });

  /* ---------- toggle ---------- */
  function paintToggle() {
    Array.prototype.forEach.call(document.querySelectorAll("[data-lang]"), function (b) {
      var on = b.getAttribute("data-lang") === lang;
      b.classList.toggle("on", on); b.setAttribute("aria-pressed", on ? "true" : "false");
    });
  }
  function setLang(l, opts) {
    if (l !== "es" && l !== "en") return;
    if (l === lang && !(opts && opts.force)) { paintToggle(); return; }
    lang = l;
    try { localStorage.setItem(KEY, l); } catch (e) {}
    document.documentElement.setAttribute("lang", l);
    if (obs) obs.disconnect();
    if (l === "es") walk(document.body); else restore(document.body);
    startObserver();
    paintToggle();
    window.dispatchEvent(new CustomEvent("co:lang", { detail: { lang: l } }));
    var lv = document.getElementById("loginView"), iv = document.getElementById("inviteView");
    var signedOut = (lv && !lv.hidden) || (iv && !iv.hidden);
    if (!(opts && opts.noRefresh) && !signedOut && typeof window.refreshAll === "function") { try { window.refreshAll(); } catch (e) {} }
  }
  document.addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest("[data-lang]");
    if (b) { e.preventDefault(); setLang(b.getAttribute("data-lang")); }
  });

  window.i18n = { t: t, tr: tr, setLang: setLang, lang: function () { return lang; }, locale: function () { return lang === "es" ? "es-US" : "en-US"; } };
  document.documentElement.setAttribute("lang", lang);
  function boot() { if (lang === "es") walk(document.body); startObserver(); paintToggle(); }
  if (document.body) boot(); else document.addEventListener("DOMContentLoaded", boot);
})();
