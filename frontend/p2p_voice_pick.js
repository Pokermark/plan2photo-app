/* Plan2Photo™ voice picker. Uses the browser speech voices already on the device.
   No new paid voice service. Choice is remembered and applied immediately. */
(function () {
  "use strict";
  if (window.P2PVoicePick) return;

  var KEY = "p2p-voice-name";
  var PREVIEW = "Hello, I'm your Plan2Photo assistant. I can answer questions and help with the work on this page.";

  function voices() {
    if (!window.speechSynthesis) return [];
    return speechSynthesis.getVoices() || [];
  }

  function score(v) {
    var name = String(v.name || "");
    var lang = String(v.lang || "");
    var s = 0;
    if (/^en(-|_|$)/i.test(lang)) s += 20;
    if (/female|woman|samantha|karen|moira|tessa|fiona|victoria|susan|zira|aria|jenny|sonia|natasha|google us english|microsoft aria|microsoft jenny|samantha/i.test(name)) s += 40;
    if (/natural|neural|premium|enhanced|samantha|aria|jenny/i.test(name)) s += 25;
    if (v.localService) s += 4;
    if (/male|david|daniel|fred|alex|google uk english male/i.test(name) && !/female/i.test(name)) s -= 30;
    if (/compact|eloquence|whisper/i.test(name)) s -= 10;
    return s;
  }

  function preferred(list) {
    var saved = "";
    try { saved = localStorage.getItem(KEY) || ""; } catch (e) {}
    if (saved) {
      for (var i = 0; i < list.length; i++) if (list[i].name === saved) return list[i];
    }
    var best = null, bestScore = -999;
    for (var j = 0; j < list.length; j++) {
      var sc = score(list[j]);
      if (sc > bestScore) { best = list[j]; bestScore = sc; }
    }
    return best;
  }

  function fill(select) {
    if (!select) return;
    var list = voices().slice().sort(function (a, b) { return score(b) - score(a) || String(a.name).localeCompare(String(b.name)); });
    var current = preferred(list);
    select.innerHTML = "";
    if (!list.length) {
      var opt = document.createElement("option");
      opt.value = "";
      opt.textContent = "Default voice";
      select.appendChild(opt);
      return;
    }
    list.forEach(function (v) {
      var o = document.createElement("option");
      o.value = v.name;
      o.textContent = v.name + (v.lang ? " (" + v.lang + ")" : "");
      if (current && v.name === current.name) o.selected = true;
      select.appendChild(o);
    });
  }

  function chosen() {
    var list = voices();
    return preferred(list);
  }

  function remember(name) {
    try { if (name) localStorage.setItem(KEY, name); } catch (e) {}
  }

  function apply(utterance) {
    var v = chosen();
    if (v) {
      utterance.voice = v;
      if (v.lang) utterance.lang = v.lang;
    }
    utterance.rate = 0.96;
    utterance.pitch = 1;
    return utterance;
  }

  function preview() {
    if (!window.speechSynthesis) return;
    speechSynthesis.cancel();
    var u = new SpeechSynthesisUtterance(PREVIEW);
    apply(u);
    speechSynthesis.speak(u);
  }

  function bind(select, previewBtn) {
    if (!select) return;
    fill(select);
    select.addEventListener("change", function () {
      remember(select.value);
      preview();
    });
    if (previewBtn) previewBtn.addEventListener("click", preview);
    if (window.speechSynthesis) {
      speechSynthesis.addEventListener("voiceschanged", function () { fill(select); });
    }
  }

  window.P2PVoicePick = {
    bind: bind,
    apply: apply,
    preview: preview,
    chosen: chosen,
    fill: fill
  };
})();
