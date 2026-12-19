/* Plan2Photo Visual Asset Catalog Picker
 * Interactive thumbnail grid for Furniture, Plants & Landscape, Kitchen & Bath,
 * Lighting, and Exterior & Finishes. Synchronizes two-way with #rnFields, #rnScene,
 * #rnNoteIn, and window.CoRendering.applySettings (AI Design Assistant).
 */
(function () {
  "use strict";

  var state = {
    loaded: false,
    categories: [],
    items: [],
    activeCategory: "furniture",
    activeSubcategory: "",
    query: "",
    sceneOnly: false,
    collapsed: false,
    view: "",                 // "" | "favorites" | "collection"
    activeCollection: "",
    boardsOpen: false,
    selectedNoteTags: {},   // id -> true for landscape/note-backed selections (LP2 starts false)
    localValues: {},        // fallback field -> value when fields haven't rendered yet
    pendingApply: null      // { item, scene } waiting for scene switch to finish rendering fields
  };

  var BUILTIN_BOARDS = [
    { id: "kitchen", name: "Kitchen" },
    { id: "living_room", name: "Living Room" },
    { id: "master_bath", name: "Master Bath" },
    { id: "outdoor", name: "Outdoor" }
  ];
  var ID_RE = /^[A-Za-z0-9_.:-]{1,80}$/;
  var HEART_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="M12 20.2s-6.6-4.1-6.6-8.6C5.4 8.6 7.2 7 9.2 7c1.2 0 2.2.6 2.8 1.5.6-.9 1.6-1.5 2.8-1.5 2 0 3.8 1.6 3.8 4.6 0 4.5-6.6 8.6-6.6 8.6z"></path></svg>';
  var BOOKMARK_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="M7 4.5h10a1 1 0 0 1 1 1V20l-6-3.2L6 20V5.5a1 1 0 0 1 1-1z"></path></svg>';
  var SHARE_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="M12 3.5v10"></path><path d="M8.2 7.2 12 3.5l3.8 3.7"></path><path d="M6 11.5V19a1.5 1.5 0 0 0 1.5 1.5h9A1.5 1.5 0 0 0 18 19v-7.5"></path></svg>';

  var userScope = "";
  var curation = null;
  var snapshot = null;
  var dirty = false;
  var ready = false;
  var serverOk = null;
  var syncTimer = null;
  var lastAnchor = null;

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function currentScene() {
    var sel = document.getElementById("rnScene");
    return sel && sel.value ? String(sel.value) : "";
  }

  function getFieldEl(fieldName) {
    var box = document.getElementById("rnFields");
    if (!box || !fieldName) return null;
    return box.querySelector('[data-f="' + fieldName + '"]');
  }

  function setFieldValue(fieldName, val) {
    if (!fieldName) return false;
    state.localValues[fieldName] = String(val);
    var el = getFieldEl(fieldName);
    if (!el) return false;
    var strVal = String(val);
    if (el.tagName === "SELECT") {
      var opt = Array.prototype.find.call(el.options, function (o) {
        return String(o.value) === strVal;
      });
      if (!opt) return false;
      el.value = opt.value;
      // Keep custom swatch dropdown (.swpick) synchronized if present
      var sw = el.closest && el.closest(".swpick");
      if (sw) {
        var b = sw.querySelector('.swopt[data-v="' + strVal.replace(/"/g, '\\"') + '"]');
        if (b) {
          sw.querySelectorAll(".swopt").forEach(function (x) {
            x.setAttribute("aria-selected", String(x === b));
          });
          var btn = sw.querySelector(".swbtn");
          if (btn) {
            var chip = b.querySelector(".swchip");
            var lab = b.querySelector(".swlabel");
            btn.innerHTML = (chip ? chip.outerHTML : "") +
              '<span class="swlabel">' + esc(lab ? lab.textContent : strVal) + '</span>' +
              '<span class="swcaret" aria-hidden="true">&#9662;</span>';
          }
        }
      }
    } else {
      el.value = strVal;
    }
    el.dispatchEvent(new Event("change", { bubbles: true }));
    return true;
  }

  function readFieldValue(fieldName) {
    var el = getFieldEl(fieldName);
    if (el) return String(el.value || "");
    return state.localValues[fieldName] || "";
  }

  function syncNoteFromTags() {
    var noteIn = document.getElementById("rnNoteIn");
    if (!noteIn) return;
    var pickedLabels = [];
    state.items.forEach(function (it) {
      if (it.note_tag && state.selectedNoteTags[it.id]) {
        pickedLabels.push(it.note_tag);
      }
    });
    // Strip previous catalog tag suffix cleanly while preserving user's own notes
    var cur = String(noteIn.value || "");
    var base = cur.replace(/\s*\|\s*Catalog:\s*[^|]*$/i, "").replace(/^Catalog:\s*[^|]*$/i, "").trim();
    if (!pickedLabels.length) {
      noteIn.value = base;
    } else {
      var tagStr = "Catalog: " + pickedLabels.join(", ");
      noteIn.value = (base ? base + " | " + tagStr : tagStr).slice(0, 300);
    }
  }

  function syncTagsFromNote() {
    var noteIn = document.getElementById("rnNoteIn");
    if (!noteIn) return;
    var txt = String(noteIn.value || "").toLowerCase();
    state.items.forEach(function (it) {
      if (!it.note_tag) return;
      if (txt.indexOf(it.note_tag.toLowerCase()) !== -1) {
        state.selectedNoteTags[it.id] = true;
      }
    });
  }

  function isItemSelected(it) {
    // Note-tag items (landscape shrubs/trees, opt-in Pink Azalea, etc.)
    if (it.note_tag) {
      return Boolean(state.selectedNoteTags[it.id]);
    }
    var val = readFieldValue(it.field);
    if (val && val === String(it.value)) return true;
    // Check extra_fields fallback (e.g. ceiling_fixture_asset vs pendant_asset)
    if (it.extra_fields) {
      var keys = Object.keys(it.extra_fields);
      for (var i = 0; i < keys.length; i++) {
        var k = keys[i];
        var v = readFieldValue(k);
        if (v && v === String(it.extra_fields[k])) return true;
      }
    }
    return false;
  }

  function applyItemDirect(it) {
    if (it.note_tag) {
      // Toggle landscape / note-backed selection (Pink Azalea LP2 starts OFF and is strictly opt-in)
      state.selectedNoteTags[it.id] = !state.selectedNoteTags[it.id];
      if (state.selectedNoteTags[it.id]) {
        // Ensure landscaping is enabled when user selects a landscape plant
        if (it.field === "landscaping") {
          var curL = readFieldValue("landscaping");
          if (!curL || curL === "none") setFieldValue("landscaping", it.value);
        } else {
          setFieldValue(it.field, it.value);
        }
      }
      syncNoteFromTags();
      renderGrid();
      return;
    }

    var applied = setFieldValue(it.field, it.value);
    if (it.extra_fields) {
      Object.keys(it.extra_fields).forEach(function (k) {
        if (setFieldValue(k, it.extra_fields[k])) applied = true;
      });
    }
    renderGrid();
    return applied;
  }

  function handleCardClick(it) {
    var sc = currentScene();
    var sel = document.getElementById("rnScene");
    // If item belongs to a different scene and that scene exists in #rnScene, switch smoothly
    if (sel && sc && it.scenes && it.scenes.length && it.scenes.indexOf(sc) === -1) {
      var target = it.scenes.find(function (s) {
        return Array.prototype.some.call(sel.options, function (o) { return o.value === s; });
      });
      if (target) {
        state.pendingApply = { item: it, scene: target };
        sel.value = target;
        sel.dispatchEvent(new Event("change", { bubbles: true }));
        // Also apply shortly in case rendering.js updates synchronously
        setTimeout(flushPendingApply, 60);
        return;
      }
    }
    applyItemDirect(it);
  }

  function flushPendingApply() {
    if (!state.pendingApply) return;
    var p = state.pendingApply;
    state.pendingApply = null;
    applyItemDirect(p.item);
  }

  function cleanName(name) {
    return String(name == null ? "" : name).replace(/[\u0000-\u001f]/g, "").trim().slice(0, 40);
  }

  function cleanIds(raw) {
    var out = [];
    var seen = {};
    if (!raw || !raw.length) return out;
    for (var i = 0; i < raw.length && out.length < 500; i++) {
      var s = String(raw[i] == null ? "" : raw[i]).trim();
      if (!ID_RE.test(s) || seen[s]) continue;
      seen[s] = true;
      out.push(s);
    }
    return out;
  }

  function normalize(payload) {
    payload = payload || {};
    var favorites = cleanIds(payload.favorites);
    var incoming = payload.collections || [];
    var builtinItems = {};
    BUILTIN_BOARDS.forEach(function (b) { builtinItems[b.id] = []; });
    var custom = [];
    var seen = {};
    for (var i = 0; i < incoming.length && custom.length < 24; i++) {
      var row = incoming[i];
      if (!row) continue;
      var cid = String(row.id || "").trim();
      var ids = cleanIds(row.item_ids);
      if (Object.prototype.hasOwnProperty.call(builtinItems, cid)) {
        builtinItems[cid] = ids;
        continue;
      }
      var name = cleanName(row.name);
      if (!ID_RE.test(cid) || seen[cid] || !name || row.builtin) continue;
      seen[cid] = true;
      custom.push({ id: cid, name: name, builtin: false, item_ids: ids });
    }
    return {
      favorites: favorites,
      collections: BUILTIN_BOARDS.map(function (b) {
        return { id: b.id, name: b.name, builtin: true, item_ids: builtinItems[b.id] };
      }).concat(custom)
    };
  }

  function mergeCuration(a, b) {
    a = normalize(a);
    b = normalize(b);
    var fav = [];
    var seenFav = {};
    a.favorites.concat(b.favorites).forEach(function (id) {
      if (!seenFav[id]) { seenFav[id] = true; fav.push(id); }
    });
    var map = {};
    var order = [];
    function take(list) {
      list.forEach(function (c) {
        if (!map[c.id]) {
          map[c.id] = { id: c.id, name: c.name, builtin: !!c.builtin, item_ids: c.item_ids.slice() };
          order.push(c.id);
          return;
        }
        var dest = map[c.id];
        var have = {};
        dest.item_ids.forEach(function (id) { have[id] = true; });
        c.item_ids.forEach(function (id) {
          if (!have[id]) { have[id] = true; dest.item_ids.push(id); }
        });
        if (!dest.builtin && c.name) dest.name = c.name;
      });
    }
    take(a.collections);
    take(b.collections);
    return normalize({ favorites: fav, collections: order.map(function (id) { return map[id]; }) });
  }

  function applyEdits(base, edited, onto) {
    base = normalize(base);
    edited = normalize(edited);
    var out = normalize(onto);
    function setFav(id, on) {
      var i = out.favorites.indexOf(id);
      if (on && i < 0) out.favorites.push(id);
      if (!on && i >= 0) out.favorites.splice(i, 1);
    }
    var baseFav = {};
    var editFav = {};
    base.favorites.forEach(function (id) { baseFav[id] = true; });
    edited.favorites.forEach(function (id) { editFav[id] = true; });
    Object.keys(editFav).forEach(function (id) { if (!baseFav[id]) setFav(id, true); });
    Object.keys(baseFav).forEach(function (id) { if (!editFav[id]) setFav(id, false); });

    function mapCols(list) {
      var m = {};
      list.forEach(function (c) { m[c.id] = c; });
      return m;
    }
    var bMap = mapCols(base.collections);
    var eMap = mapCols(edited.collections);
    var oMap = mapCols(out.collections);
    Object.keys(eMap).forEach(function (id) {
      if (!bMap[id] && !oMap[id]) {
        out.collections.push({ id: eMap[id].id, name: eMap[id].name, builtin: false, item_ids: eMap[id].item_ids.slice() });
        oMap[id] = out.collections[out.collections.length - 1];
      }
    });
    Object.keys(bMap).forEach(function (id) {
      if (!eMap[id] && bMap[id] && !bMap[id].builtin) {
        out.collections = out.collections.filter(function (c) { return c.id !== id; });
        delete oMap[id];
      }
    });
    Object.keys(eMap).forEach(function (id) {
      if (!bMap[id] || !oMap[id]) return;
      var bSet = {};
      var eSet = {};
      bMap[id].item_ids.forEach(function (x) { bSet[x] = true; });
      eMap[id].item_ids.forEach(function (x) { eSet[x] = true; });
      var dest = oMap[id];
      Object.keys(eSet).forEach(function (x) {
        if (!bSet[x] && dest.item_ids.indexOf(x) < 0) dest.item_ids.push(x);
      });
      Object.keys(bSet).forEach(function (x) {
        if (!eSet[x]) dest.item_ids = dest.item_ids.filter(function (y) { return y !== x; });
      });
      if (!dest.builtin && eMap[id].name && eMap[id].name !== bMap[id].name) dest.name = eMap[id].name;
    });
    return normalize(out);
  }

  function storageKey() {
    return userScope ? "p2p.curation.v1." + userScope : "p2p.curation.v1";
  }

  function detectUser() {
    try {
      if (typeof S !== "undefined" && S.me && S.me.user_id) return "u" + S.me.user_id;
    } catch (e) {}
    return "";
  }

  function loadLocal() {
    try {
      var raw = localStorage.getItem(storageKey());
      if (!raw) return normalize({});
      return normalize(JSON.parse(raw));
    } catch (e) {
      return normalize({});
    }
  }

  function saveLocal() {
    try { localStorage.setItem(storageKey(), JSON.stringify(curation)); } catch (e) {}
  }

  function isFav(id) { return curation.favorites.indexOf(id) !== -1; }

  function collectionById(id) {
    for (var i = 0; i < curation.collections.length; i++) {
      if (curation.collections[i].id === id) return curation.collections[i];
    }
    return null;
  }

  function inCollection(colId, itemId) {
    var c = collectionById(colId);
    return !!(c && c.item_ids.indexOf(itemId) !== -1);
  }

  function inAny(id) {
    return curation.collections.some(function (c) { return c.item_ids.indexOf(id) !== -1; });
  }

  function knownCount(c) {
    if (!state.items.length) return c.item_ids.length;
    var known = {};
    state.items.forEach(function (it) { known[it.id] = true; });
    var n = 0;
    c.item_ids.forEach(function (id) { if (known[id]) n += 1; });
    return n;
  }

  function schedulePush() {
    clearTimeout(syncTimer);
    syncTimer = setTimeout(pushServer, 250);
  }

  function pushServer() {
    if (!ready || serverOk === false) return;
    fetch("/v1/p2p/curation", {
      method: "PUT",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ favorites: curation.favorites, collections: curation.collections })
    }).then(function (r) {
      if (r.status === 401 || r.status === 403) { serverOk = false; return; }
      if (r.ok) serverOk = true;
    }).catch(function () {});
  }

  function persist() {
    curation = normalize(curation);
    saveLocal();
    dirty = true;
    if (ready && serverOk !== false) schedulePush();
  }

  function pullServer() {
    var dirtyAtStart = dirty;
    fetch("/v1/p2p/curation", { credentials: "same-origin" })
      .then(function (r) {
        if (r.status === 401 || r.status === 403) {
          serverOk = false;
          ready = true;
          return null;
        }
        if (!r.ok) throw new Error("curation");
        serverOk = true;
        return r.json();
      })
      .then(function (data) {
        if (!data) {
          renderCurationChrome();
          return;
        }
        var edited = curation;
        var base = snapshot;
        if (data.user_id) userScope = "u" + data.user_id;
        var merged = mergeCuration(loadLocal(), data);
        if (dirtyAtStart || dirty) merged = applyEdits(base, edited, merged);
        curation = normalize(merged);
        snapshot = JSON.parse(JSON.stringify(curation));
        dirty = false;
        saveLocal();
        ready = true;
        if (JSON.stringify(curation) !== JSON.stringify(normalize(data))) schedulePush();
        renderCurationChrome();
        var pop = document.getElementById("p2pPop");
        if (state.loaded && (!pop || pop.hidden)) renderGrid();
      })
      .catch(function () {
        ready = true;
        if (serverOk !== false) serverOk = null;
      });
  }

  function bootCuration() {
    userScope = detectUser();
    curation = loadLocal();
    snapshot = JSON.parse(JSON.stringify(curation));
    dirty = false;
    pullServer();
  }

  function say(msg, isErr) {
    if (typeof toast === "function") { toast(msg, !!isErr); return; }
    var t = document.getElementById("toast");
    if (!t) return;
    t.textContent = msg;
    t.className = "show" + (isErr ? " err" : "");
    clearTimeout(say._t);
    say._t = setTimeout(function () { t.className = ""; }, 3200);
  }

  function absoluteUrl(u) {
    try { return new URL(u || window.location.href, window.location.href).href; } catch (e) { return String(u || ""); }
  }

  function copyText(value) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(value).catch(function () { return copyFallback(value); });
    }
    return copyFallback(value);
  }

  function copyFallback(value) {
    return new Promise(function (resolve, reject) {
      try {
        var ta = document.createElement("textarea");
        ta.value = value;
        ta.setAttribute("readonly", "");
        ta.style.position = "fixed";
        ta.style.left = "-9999px";
        document.body.appendChild(ta);
        ta.select();
        var ok = document.execCommand("copy");
        ta.remove();
        if (ok) resolve(); else reject(new Error("copy"));
      } catch (e) { reject(e); }
    });
  }

  function nativeShareOk() {
    var ua = navigator.userAgent || "";
    var mobile = /Android|iPhone|iPad|iPod/i.test(ua) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    return mobile && typeof navigator.share === "function";
  }

  function openExternal(url) {
    var w = window.open(url, "_blank", "noopener,noreferrer");
    if (w) { try { w.opener = null; } catch (e) {} }
  }

  function itemShare(it) {
    var page = new URL(window.location.href);
    page.searchParams.set("catalog", it.id);
    page.hash = "";
    var text = it.label + (it.subtitle ? " \u2014 " + it.subtitle : "") + " \u00b7 Plan2Photo™";
    return { title: it.label, text: text, url: page.toString(), media: absoluteUrl(it.thumb || "") };
  }

  function buttonHtml(o) {
    o = o || {};
    var title = o.title || "Plan2Photo™";
    var url = absoluteUrl(o.url || window.location.href);
    var media = absoluteUrl(o.media || url);
    var text = o.text || (title + " \u00b7 Plan2Photo™");
    var cls = "p2p-share-btn" + (o.extraClass ? " " + o.extraClass : "");
    var act = o.act ? ' data-act="' + esc(o.act) + '"' : "";
    return '<button type="button" class="' + cls + '" data-p2p-share="1"' + act + ' aria-label="Share ' + esc(title) + '"' +
      ' data-share-title="' + esc(title) + '" data-share-text="' + esc(text) + '"' +
      ' data-share-url="' + esc(url) + '" data-share-media="' + esc(media) + '">' + SHARE_SVG + "</button>";
  }

  function ensurePop() {
    var pop = document.getElementById("p2pPop");
    if (pop) return pop;
    pop = document.createElement("div");
    pop.id = "p2pPop";
    pop.className = "p2p-pop";
    pop.hidden = true;
    pop.setAttribute("role", "dialog");
    pop.addEventListener("change", function (ev) {
      var box = ev.target;
      if (!box || !box.getAttribute || !box.getAttribute("data-col")) return;
      onColCheck(box);
    });
    pop.addEventListener("submit", function (ev) {
      ev.preventDefault();
      onNewCollection(ev.target);
    });
    pop.addEventListener("click", function (ev) {
      var go = ev.target.closest && ev.target.closest(".p2p-share-go");
      if (!go) return;
      ev.preventDefault();
      doShare(go.getAttribute("data-kind"), pop._payload);
    });
    document.body.appendChild(pop);
    return pop;
  }

  function placePop(anchor) {
    var pop = document.getElementById("p2pPop");
    if (!pop || !anchor || !anchor.getBoundingClientRect) return;
    pop.hidden = false;
    var narrow = window.innerWidth < 520;
    pop.style.right = narrow ? "8px" : "auto";
    pop.style.left = narrow ? "8px" : "0px";
    var rect = anchor.getBoundingClientRect();
    var w = pop.offsetWidth;
    var h = pop.offsetHeight;
    var left = narrow ? 8 : Math.min(window.innerWidth - w - 8, Math.max(8, rect.left));
    var top = rect.bottom + 6;
    if (top + h > window.innerHeight - 8) top = Math.max(8, rect.top - h - 6);
    pop.style.left = left + "px";
    pop.style.top = Math.max(8, top) + "px";
  }

  function closePop() {
    var pop = document.getElementById("p2pPop");
    if (!pop || pop.hidden) return;
    pop.hidden = true;
  }

  function openCollection(anchor, itemId) {
    if (!itemId) return;
    var pop = ensurePop();
    pop.dataset.mode = "collection";
    pop.dataset.item = itemId;
    pop._payload = null;
    pop.setAttribute("aria-label", "Add to Collection");
    var rows = curation.collections.map(function (c) {
      var on = c.item_ids.indexOf(itemId) !== -1;
      return '<label class="p2p-pop-row"><input type="checkbox" data-col="' + esc(c.id) + '"' + (on ? " checked" : "") + ">" +
        "<span>" + esc(c.name) + '</span><span class="p2p-pop-cnt">' + knownCount(c) + "</span></label>";
    }).join("");
    pop.innerHTML =
      '<p class="p2p-pop-title">Add to Collection</p>' +
      '<div class="p2p-pop-list">' + rows + "</div>" +
      '<form class="p2p-pop-new"><input type="text" name="name" maxlength="40" placeholder="Room board name" aria-label="New collection name" autocomplete="off">' +
      "<button type=\"submit\">+ New Collection</button></form>";
    pop.hidden = false;
    placePop(anchor);
    lastAnchor = anchor;
  }

  function shareRow(kind, label) {
    return '<button type="button" class="p2p-share-go" data-kind="' + kind + '"><span class="p2p-share-mark p2p-share-mark-' + kind + '" aria-hidden="true"></span><span>' + label + "</span></button>";
  }

  function openShareFromBtn(btn) {
    var payload = {
      title: btn.getAttribute("data-share-title") || "",
      text: btn.getAttribute("data-share-text") || "",
      url: absoluteUrl(btn.getAttribute("data-share-url") || ""),
      media: absoluteUrl(btn.getAttribute("data-share-media") || btn.getAttribute("data-share-url") || "")
    };
    if (!payload.text) payload.text = payload.title ? payload.title + " \u00b7 Plan2Photo™" : "Plan2Photo™";
    var pop = ensurePop();
    pop.dataset.mode = "share";
    pop.dataset.item = "";
    pop._payload = payload;
    pop.setAttribute("aria-label", "Share");
    pop.innerHTML = '<p class="p2p-pop-title">Share</p><div class="p2p-pop-list">' +
      shareRow("facebook", "Facebook") +
      shareRow("x", "X") +
      shareRow("pinterest", "Pinterest") +
      shareRow("instagram", "Instagram") +
      shareRow("muse", "Muse") +
      shareRow("copy", "Copy Link") +
      "</div>";
    pop.hidden = false;
    placePop(btn);
    lastAnchor = btn;
  }

  function doShare(kind, payload) {
    payload = payload || {};
    var url = payload.url || "";
    var text = payload.text || "";
    var title = payload.title || "";
    var media = payload.media || "";
    if (kind === "facebook") {
      openExternal("https://www.facebook.com/sharer/sharer.php?u=" + encodeURIComponent(url));
      return;
    }
    if (kind === "x") {
      openExternal("https://twitter.com/intent/tweet?text=" + encodeURIComponent(text) + "&url=" + encodeURIComponent(url));
      return;
    }
    if (kind === "pinterest") {
      openExternal("https://pinterest.com/pin/create/button/?url=" + encodeURIComponent(url) + "&media=" + encodeURIComponent(media) + "&description=" + encodeURIComponent(text));
      return;
    }
    if (kind === "instagram") {
      var ig = text + "\n" + url;
      if (nativeShareOk()) {
        navigator.share({ title: title, text: text, url: url }).catch(function (err) {
          if (err && err.name === "AbortError") return;
          copyText(ig).then(function () { say("Link copied — paste into Instagram"); }, function () { say("Could not copy the link", true); });
        });
        return;
      }
      copyText(ig).then(function () { say("Link copied — paste into Instagram"); }, function () { say("Could not copy the link", true); });
      return;
    }
    if (kind === "muse") {
      var muse = url + "\n" + title;
      if (nativeShareOk()) {
        navigator.share({ title: title, text: title, url: url }).catch(function (err) {
          if (err && err.name === "AbortError") return;
          copyText(muse).then(function () { say("Link copied for Muse"); }, function () { say("Could not copy the link", true); });
        });
        return;
      }
      copyText(muse).then(function () { say("Link copied for Muse"); }, function () { say("Could not copy the link", true); });
      return;
    }
    if (kind === "copy") {
      copyText(url).then(function () { say("Copied!"); }, function () { say("Could not copy the link", true); });
    }
  }

  function paintCard(id) {
    if (!ID_RE.test(id || "")) return;
    var card = document.querySelector('.p2p-cat-card[data-id="' + id + '"]');
    if (!card) return;
    var heart = card.querySelector(".p2p-heart");
    if (heart) {
      var on = isFav(id);
      heart.classList.toggle("is-on", on);
      heart.setAttribute("aria-pressed", on ? "true" : "false");
      heart.setAttribute("aria-label", on ? "Remove favorite" : "Favorite");
    }
    var col = card.querySelector(".p2p-collect-btn");
    if (col) col.classList.toggle("is-on", inAny(id));
  }

  function toggleFavorite(id, anchor) {
    if (!id) return;
    var on = !isFav(id);
    if (on) curation.favorites.push(id);
    else curation.favorites = curation.favorites.filter(function (x) { return x !== id; });
    persist();
    renderCurationChrome();
    if (state.view === "favorites" && !on) {
      closePop();
      renderGrid();
      return;
    }
    paintCard(id);
    var heart = anchor && anchor.classList && anchor.classList.contains("p2p-heart") ? anchor : null;
    if (heart) {
      heart.classList.remove("pop");
      void heart.offsetWidth;
      heart.classList.add("pop");
    }
    if (on) openCollection(heart || anchor, id);
    else closePop();
  }

  function setMembership(colId, itemId, on) {
    var c = collectionById(colId);
    if (!c || !itemId) return;
    var i = c.item_ids.indexOf(itemId);
    if (on && i < 0) c.item_ids.push(itemId);
    if (!on && i >= 0) c.item_ids.splice(i, 1);
    persist();
  }

  function onColCheck(box) {
    var pop = document.getElementById("p2pPop");
    var colId = box.getAttribute("data-col");
    var itemId = pop ? pop.dataset.item : "";
    setMembership(colId, itemId, box.checked);
    var c = collectionById(colId);
    var cnt = box.parentNode && box.parentNode.querySelector(".p2p-pop-cnt");
    if (cnt && c) cnt.textContent = String(knownCount(c));
    paintCard(itemId);
    renderCurationChrome();
    if (state.view === "collection" && state.activeCollection === colId && !box.checked) {
      closePop();
      renderGrid();
    }
  }

  function slugId(name) {
    var base = cleanName(name).toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 24);
    if (!base) base = "board";
    var used = {};
    curation.collections.forEach(function (c) { used[c.id] = true; });
    var id = "c_" + base;
    var n = 2;
    while (used[id] || !ID_RE.test(id)) {
      id = ("c_" + base + "_" + n).slice(0, 80);
      n += 1;
      if (n > 40) { id = "c_board_" + Math.random().toString(36).slice(2, 8); break; }
    }
    return id;
  }

  function onNewCollection(form) {
    var pop = document.getElementById("p2pPop");
    var input = form.querySelector("input[name=name]");
    var name = cleanName(input ? input.value : "");
    if (!name) { if (input) input.focus(); return; }
    var itemId = pop ? pop.dataset.item : "";
    var existing = null;
    curation.collections.forEach(function (c) {
      if (c.name.toLowerCase() === name.toLowerCase()) existing = c;
    });
    if (existing) {
      if (itemId && existing.item_ids.indexOf(itemId) < 0) existing.item_ids.push(itemId);
    } else {
      curation.collections.push({ id: slugId(name), name: name, builtin: false, item_ids: itemId ? [itemId] : [] });
    }
    persist();
    paintCard(itemId);
    renderCurationChrome();
    if (state.boardsOpen) renderCurationChrome();
    openCollection(lastAnchor, itemId);
  }

  function removeFromActive(id) {
    var c = collectionById(state.activeCollection);
    if (!c) return;
    c.item_ids = c.item_ids.filter(function (x) { return x !== id; });
    persist();
    closePop();
    renderGrid();
  }

  function deleteBoard(id) {
    var c = collectionById(id);
    if (!c || c.builtin) return;
    if (!window.confirm('Delete the "' + c.name + '" collection? Saved items stay in the catalog.')) return;
    curation.collections = curation.collections.filter(function (x) { return x.id !== id; });
    if (state.activeCollection === id) {
      state.view = "";
      state.activeCollection = "";
    }
    persist();
    closePop();
    renderTabs();
    renderSubtabs();
    renderGrid();
  }

  function toggleFavView() {
    if (state.view === "favorites") state.view = "";
    else {
      state.view = "favorites";
      state.activeCollection = "";
      state.boardsOpen = false;
    }
    closePop();
    renderTabs();
    renderSubtabs();
    renderGrid();
    var g = document.getElementById("p2pCatGrid");
    if (g) g.scrollTop = 0;
  }

  function toggleBoards() {
    if (state.boardsOpen) {
      state.boardsOpen = false;
      if (state.view === "collection") {
        state.view = "";
        state.activeCollection = "";
      }
    } else {
      state.boardsOpen = true;
      if (state.view === "favorites") state.view = "";
    }
    closePop();
    renderTabs();
    renderSubtabs();
    renderGrid();
  }

  function selectBoard(id) {
    if (!collectionById(id)) return;
    if (state.view === "collection" && state.activeCollection === id) {
      state.view = "";
      state.activeCollection = "";
    } else {
      state.view = "collection";
      state.activeCollection = id;
      state.boardsOpen = true;
    }
    closePop();
    renderTabs();
    renderSubtabs();
    renderGrid();
    var g = document.getElementById("p2pCatGrid");
    if (g) g.scrollTop = 0;
  }

  function renderCurationChrome() {
    if (!curation) return;
    var favBtn = document.getElementById("p2pCatFav");
    if (favBtn) {
      favBtn.textContent = "Favorites (" + curation.favorites.length + ")";
      favBtn.setAttribute("aria-pressed", state.view === "favorites" ? "true" : "false");
    }
    var colBtn = document.getElementById("p2pCatCols");
    var activeBoard = state.view === "collection" ? collectionById(state.activeCollection) : null;
    if (colBtn) {
      colBtn.textContent = activeBoard ? "Collections \u00b7 " + activeBoard.name : "Collections";
      var open = !!(state.boardsOpen || state.view === "collection");
      colBtn.setAttribute("aria-pressed", open ? "true" : "false");
      colBtn.setAttribute("aria-expanded", state.boardsOpen ? "true" : "false");
    }
    var box = document.getElementById("p2pCatBoards");
    if (!box) return;
    if (!state.boardsOpen) {
      box.hidden = true;
      box.innerHTML = "";
      return;
    }
    box.hidden = false;
    box.innerHTML = curation.collections.map(function (c) {
      var on = state.view === "collection" && state.activeCollection === c.id;
      var del = c.builtin ? "" : '<button type="button" class="p2p-board-del" data-del-board="' + esc(c.id) + '" aria-label="Delete ' + esc(c.name) + '">&times;</button>';
      return '<span class="p2p-board"><button type="button" class="p2p-cat-board" data-board="' + esc(c.id) + '" aria-pressed="' + (on ? "true" : "false") + '">' +
        esc(c.name) + ' <span class="p2p-cat-board-cnt">' + knownCount(c) + "</span></button>" + del + "</span>";
    }).join("");
  }

  function onCatalogAction(act) {
    var card = act.closest(".p2p-cat-card");
    var id = card ? card.getAttribute("data-id") : "";
    var kind = act.getAttribute("data-act");
    if (kind === "fav") { toggleFavorite(id, act); return; }
    if (kind === "collect") { openCollection(act, id); return; }
    if (kind === "share") { openShareFromBtn(act); return; }
    if (kind === "remove") removeFromActive(id);
  }

  function initGlobal() {
    document.addEventListener("click", function (ev) {
      var share = ev.target.closest && ev.target.closest("[data-p2p-share]");
      if (share && !(share.closest && share.closest("#p2pVisualCatalog"))) {
        ev.preventDefault();
        openShareFromBtn(share);
        return;
      }
      var pop = document.getElementById("p2pPop");
      if (!pop || pop.hidden) return;
      if (pop.contains(ev.target)) return;
      if (ev.target.closest && ev.target.closest(".p2p-act")) return;
      closePop();
    });
    document.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape") closePop();
    });
  }

  curation = normalize({});
  snapshot = normalize({});

  function filteredItems() {
    var sc = currentScene();
    var q = state.query.trim().toLowerCase();
    var terms = q ? q.split(/\s+/).filter(Boolean) : [];
    var special = state.view === "favorites" || state.view === "collection";
    return state.items.filter(function (it) {
      if (state.view === "favorites" && !isFav(it.id)) return false;
      if (state.view === "collection" && !inCollection(state.activeCollection, it.id)) return false;
      if (!special && !q && it.category !== state.activeCategory) return false;
      if (!special && !q && state.activeSubcategory && it.subcategory !== state.activeSubcategory) return false;
      if (state.sceneOnly && sc && it.scenes && it.scenes.indexOf(sc) === -1) return false;
      if (terms.length) {
        var hay = (
          it.label + " " + it.subtitle + " " + it.subcategory + " " +
          it.category + " " + it.field + " " + it.value + " " +
          (it.tags || []).join(" ")
        ).toLowerCase();
        for (var i = 0; i < terms.length; i++) {
          if (hay.indexOf(terms[i]) === -1) return false;
        }
      }
      return true;
    });
  }

  function selectedItems() {
    return state.items.filter(isItemSelected);
  }

  function renderTabs() {
    var tabsEl = document.getElementById("p2pCatTabs");
    if (!tabsEl) return;
    tabsEl.innerHTML = state.categories.map(function (c) {
      var active = !state.view && c.id === state.activeCategory && !state.query.trim();
      return '<button type="button" role="tab" class="p2p-cat-tab" data-cat="' + esc(c.id) +
        '" aria-selected="' + (active ? "true" : "false") + '">' +
        '<span>' + esc(c.label) + '</span>' +
        '<span class="p2p-cat-tab-cnt">' + esc(c.count) + '</span></button>';
    }).join("");
    var act = tabsEl.querySelector('[aria-selected="true"]');
    if (act && act.scrollIntoView) act.scrollIntoView({ behavior: "instant", inline: "nearest", block: "nearest" });
  }


  function renderSubtabs() {
    var box = document.getElementById("p2pCatSubtabs");
    if (!box) return;
    if (state.view || state.query.trim()) {
      box.innerHTML = "";
      box.style.display = "none";
      return;
    }
    var catObj = state.categories.find(function (c) { return c.id === state.activeCategory; });
    var subs = (catObj && catObj.subcategories) ? catObj.subcategories : [];
    if (!subs.length) {
      box.innerHTML = "";
      box.style.display = "none";
      return;
    }
    box.style.display = "";
    var totalCount = catObj ? catObj.count : 0;
    var pills = [
      '<button type="button" class="p2p-cat-subpill" data-sub="" aria-pressed="' +
      (state.activeSubcategory === "" ? "true" : "false") + '">All <span class="p2p-cat-subpill-cnt">' +
      esc(totalCount) + '</span></button>'
    ];
    subs.forEach(function (s) {
      var active = state.activeSubcategory === s.name;
      pills.push(
        '<button type="button" class="p2p-cat-subpill" data-sub="' + esc(s.name) +
        '" aria-pressed="' + (active ? "true" : "false") + '">' +
        esc(s.name) + ' <span class="p2p-cat-subpill-cnt">' + esc(s.count) + '</span></button>'
      );
    });
    box.innerHTML = pills.join("");
  }

  function renderGrid() {
    var grid = document.getElementById("p2pCatGrid");
    var badge = document.getElementById("p2pCatSelBadge");
    var status = document.getElementById("p2pCatStatusText");
    var chips = document.getElementById("p2pCatChips");
    if (!grid) return;
    renderCurationChrome();

    var picked = selectedItems();
    if (badge) {
      badge.textContent = picked.length ? picked.length + " selected" : state.items.length + " items";
    }
    if (chips) {
      chips.innerHTML = picked.slice(0, 6).map(function (it) {
        return '<span class="p2p-cat-chip">&#10003; ' + esc(it.label) + '</span>';
      }).join("") + (picked.length > 6 ? '<span class="p2p-cat-chip">+' + (picked.length - 6) + ' more</span>' : "");
    }

    var list = filteredItems();
    if (status) {
      var catObj = state.categories.find(function (c) { return c.id === state.activeCategory; });
      if (state.view === "favorites") {
        status.textContent = "Favorites \u2014 " + list.length + " item" + (list.length === 1 ? "" : "s");
      } else if (state.view === "collection") {
        var boardName = collectionById(state.activeCollection);
        status.textContent = (boardName ? boardName.name : "Collection") + " \u2014 " + list.length + " item" + (list.length === 1 ? "" : "s");
      } else if (state.query.trim()) {
        status.textContent = 'Showing ' + list.length + ' match' + (list.length === 1 ? '' : 'es') + ' for "' + state.query.trim() + '"';
      } else {
        status.textContent = (catObj ? catObj.label + " — " + catObj.description : "") + " (" + list.length + " shown)";
      }
    }

    if (!list.length) {
      var empty = 'No matching items in this view. Try clearing your search or turning off "This scene only".';
      if (state.view === "favorites") empty = "No favorites yet. Tap the heart on any item to save it here.";
      else if (state.view === "collection") {
        var emptyBoard = collectionById(state.activeCollection);
        empty = "Nothing in " + (emptyBoard ? emptyBoard.name : "this collection") + " yet. Use Add to Collection on an item to add it.";
      }
      grid.innerHTML = '<div class="p2p-cat-empty">' + esc(empty) + "</div>";
      return;
    }

    grid.innerHTML = list.map(function (it) {
      var sel = isItemSelected(it);
      var fav = isFav(it.id);
      var remove = "";
      if (state.view === "collection" && state.activeCollection) {
        var board = collectionById(state.activeCollection);
        remove = '<button type="button" class="p2p-act p2p-remove-btn" data-act="remove" aria-label="Remove from ' +
          esc(board ? board.name : "collection") + '">Remove</button>';
      }
      return '<article class="p2p-cat-card' + (sel ? " is-selected" : "") + '" data-id="' + esc(it.id) +
        '" role="button" tabindex="0" aria-pressed="' + (sel ? "true" : "false") + '">' +
        '<div class="p2p-cat-thumb-wrap">' +
        '<img class="p2p-cat-thumb" src="' + esc(it.thumb) + '" alt="' + esc(it.label) + '" loading="lazy" width="256" height="192">' +
        (it.opt_in ? '<span class="p2p-cat-optin">Opt-in</span>' : "") +
        '<button type="button" class="p2p-act p2p-heart' + (fav ? " is-on" : "") + '" data-act="fav" aria-pressed="' +
        (fav ? "true" : "false") + '" aria-label="' + (fav ? "Remove favorite" : "Favorite") + '">' + HEART_SVG + "</button>" +
        '<span class="p2p-cat-check" aria-hidden="true">&#10003; Selected</span>' +
        "</div>" +
        '<div class="p2p-cat-meta">' +
        '<span class="p2p-cat-subcat">' + esc(it.subcategory) + "</span>" +
        '<span class="p2p-cat-name">' + esc(it.label) + "</span>" +
        '<span class="p2p-cat-desc">' + esc(it.subtitle) + "</span>" +
        '<div class="p2p-cat-actions">' +
        '<button type="button" class="p2p-act p2p-collect-btn' + (inAny(it.id) ? " is-on" : "") +
        '" data-act="collect" aria-label="Add to Collection" title="Add to Collection">' + BOOKMARK_SVG + "</button>" +
        buttonHtml(Object.assign({ extraClass: "p2p-act", act: "share" }, itemShare(it))) +
        remove +
        "</div></div></article>";
    }).join("");
  }

  function mount() {
    var fieldsBox = document.getElementById("rnFields");
    if (!fieldsBox || document.getElementById("p2pVisualCatalog")) return;

    var wrap = document.createElement("section");
    wrap.id = "p2pVisualCatalog";
    wrap.className = "p2p-cat";
    wrap.setAttribute("aria-label", "Visual Asset Catalog Picker");
    wrap.innerHTML =
      '<div class="p2p-cat-head">' +
        '<div class="p2p-cat-title-wrap">' +
          '<h3 class="p2p-cat-title">Visual Asset Catalog <span id="p2pCatSelBadge" class="p2p-cat-badge">Loading...</span></h3>' +
          '<p class="p2p-cat-sub">Tap a snapshot to select furniture, plants, fixtures, lighting &amp; finishes — stays synced with the options below.</p>' +
        '</div>' +
        '<div class="p2p-cat-head-actions">' +
          '<button type="button" id="p2pCatToggle" class="p2p-cat-toggle" aria-expanded="true">Hide picker</button>' +
        '</div>' +
      '</div>' +
      '<div class="p2p-cat-body">' +
        '<div class="p2p-cat-toolbar">' +
          '<div id="p2pCatTabs" class="p2p-cat-tabs" role="tablist" aria-label="Asset categories"></div>' +
          '<div class="p2p-cat-controls">' +
            '<button type="button" id="p2pCatFav" class="p2p-cat-filter" aria-pressed="false">Favorites (0)</button>' +
            '<button type="button" id="p2pCatCols" class="p2p-cat-filter" aria-pressed="false" aria-expanded="false">Collections</button>' +
            '<input type="search" id="p2pCatSearch" class="p2p-cat-search" placeholder="Search sofas, palms, brass, siding..." aria-label="Search visual catalog">' +
            '<button type="button" id="p2pCatScope" class="p2p-cat-scope" aria-pressed="false" title="Show only items matching the current scene">This scene only</button>' +
          '</div>' +
        '</div>' +
        '<div id="p2pCatSubtabs" class="p2p-cat-subtabs" role="group" aria-label="Subcategory filters"></div>' +
        '<div id="p2pCatBoards" class="p2p-cat-boards" hidden></div>' +
        '<div class="p2p-cat-status">' +
          '<span id="p2pCatStatusText"></span>' +
          '<div id="p2pCatChips" class="p2p-cat-chips"></div>' +
        '</div>' +
        '<div id="p2pCatGrid" class="p2p-cat-grid" role="region" aria-label="Asset thumbnails"></div>' +
      '</div>';

    fieldsBox.parentNode.insertBefore(wrap, fieldsBox);

    // Wire UI events
    wrap.addEventListener("keydown", function (ev) {
      if (ev.key !== "Enter" && ev.key !== " ") return;
      if (!ev.target.classList || !ev.target.classList.contains("p2p-cat-card")) return;
      ev.preventDefault();
      var keyed = state.items.find(function (x) { return x.id === ev.target.getAttribute("data-id"); });
      if (keyed) handleCardClick(keyed);
    });

    var gridEl = document.getElementById("p2pCatGrid");
    if (gridEl) gridEl.addEventListener("scroll", function () { closePop(); }, { passive: true });

    wrap.addEventListener("click", function (ev) {
      var act = ev.target.closest && ev.target.closest(".p2p-act");
      if (act && wrap.contains(act)) {
        ev.preventDefault();
        ev.stopPropagation();
        onCatalogAction(act);
        return;
      }
      if (ev.target.closest && ev.target.closest("#p2pCatFav")) { toggleFavView(); return; }
      if (ev.target.closest && ev.target.closest("#p2pCatCols")) { toggleBoards(); return; }
      var delBoard = ev.target.closest && ev.target.closest(".p2p-board-del");
      if (delBoard) { deleteBoard(delBoard.getAttribute("data-del-board")); return; }
      var boardBtn = ev.target.closest && ev.target.closest(".p2p-cat-board");
      if (boardBtn) { selectBoard(boardBtn.getAttribute("data-board")); return; }
      var tab = ev.target.closest && ev.target.closest(".p2p-cat-tab");
      if (tab) {
        state.activeCategory = tab.dataset.cat;
        state.activeSubcategory = "";
        state.view = "";
        state.activeCollection = "";
        state.boardsOpen = false;
        state.query = "";
        var si = document.getElementById("p2pCatSearch");
        if (si) si.value = "";
        renderTabs();
        renderSubtabs();
        renderGrid();
        var g = document.getElementById("p2pCatGrid");
        if (g) g.scrollTop = 0;
        return;
      }
      var subpill = ev.target.closest && ev.target.closest(".p2p-cat-subpill");
      if (subpill) {
        state.activeSubcategory = subpill.dataset.sub || "";
        renderSubtabs();
        renderGrid();
        var g2 = document.getElementById("p2pCatGrid");
        if (g2) g2.scrollTop = 0;
        return;
      }
      var card = ev.target.closest && ev.target.closest(".p2p-cat-card");
      if (card) {
        var it = state.items.find(function (x) { return x.id === card.dataset.id; });
        if (it) handleCardClick(it);
        return;
      }
    });

    var toggleBtn = document.getElementById("p2pCatToggle");
    if (toggleBtn) {
      toggleBtn.addEventListener("click", function () {
        state.collapsed = !state.collapsed;
        wrap.classList.toggle("is-collapsed", state.collapsed);
        toggleBtn.textContent = state.collapsed ? "Show visual picker" : "Hide picker";
        toggleBtn.setAttribute("aria-expanded", String(!state.collapsed));
      });
    }

    var searchIn = document.getElementById("p2pCatSearch");
    if (searchIn) {
      searchIn.addEventListener("input", function () {
        state.query = searchIn.value || "";
        renderTabs();
        renderSubtabs();
        renderGrid();
      });
    }

    var scopeBtn = document.getElementById("p2pCatScope");
    if (scopeBtn) {
      scopeBtn.addEventListener("click", function () {
        state.sceneOnly = !state.sceneOnly;
        scopeBtn.setAttribute("aria-pressed", String(state.sceneOnly));
        renderGrid();
      });
    }

    // Two-way sync with #rnFields, #rnScene, and #rnNoteIn
    fieldsBox.addEventListener("change", function () {
      renderGrid();
    });

    var sceneSel = document.getElementById("rnScene");
    if (sceneSel) {
      sceneSel.addEventListener("change", function () {
        setTimeout(function () {
          flushPendingApply();
          renderGrid();
        }, 40);
      });
    }

    var noteIn = document.getElementById("rnNoteIn");
    if (noteIn) {
      noteIn.addEventListener("input", function () {
        syncTagsFromNote();
        renderGrid();
      });
    }

    if (window.MutationObserver) {
      new MutationObserver(function () {
        flushPendingApply();
        renderGrid();
      }).observe(fieldsBox, { childList: true });
    }

    // Hook window.CoRendering.applySettings so AI Assistant option updates sync immediately
    function hookCoRendering() {
      if (!window.CoRendering || !window.CoRendering.applySettings || window.CoRendering._p2pCatHooked) return;
      var orig = window.CoRendering.applySettings;
      window.CoRendering.applySettings = function () {
        var res = orig.apply(this, arguments);
        Promise.resolve(res).then(function () {
          syncTagsFromNote();
          renderGrid();
        });
        return res;
      };
      window.CoRendering._p2pCatHooked = true;
    }
    hookCoRendering();
    setTimeout(hookCoRendering, 800);
    bootCuration();
    renderCurationChrome();

    // Fetch catalog data
    fetch("/v1/p2p/catalog", { credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) {
        if (!data || !data.ok) return;
        state.loaded = true;
        state.categories = data.categories || [];
        state.items = data.items || [];
        syncTagsFromNote();
        renderTabs();
        renderSubtabs();
        renderGrid();
      })
      .catch(function () {});
  }

  // Expose lightweight API for testing / automation
  window.P2PVisualCatalog = {
    selectCategory: function (cat) {
      state.activeCategory = cat;
      state.activeSubcategory = "";
      state.view = "";
      state.activeCollection = "";
      state.boardsOpen = false;
      renderTabs();
      renderSubtabs();
      renderGrid();
    },
    selectSubcategory: function (sub) {
      state.activeSubcategory = sub || "";
      renderSubtabs();
      renderGrid();
    },
    selectItem: function (itemId) {
      var it = state.items.find(function (x) { return x.id === itemId; });
      if (it) handleCardClick(it);
    },
    getState: function () {
      return {
        loaded: state.loaded,
        activeCategory: state.activeCategory,
        total: state.items.length,
        selectedIds: selectedItems().map(function (x) { return x.id; }),
        favorites: curation.favorites.slice(),
        view: state.view,
        activeCollection: state.activeCollection
      };
    },
    refresh: renderGrid
  };

  window.P2PShare = { buttonHtml: buttonHtml, open: openShareFromBtn };
  window.P2PCuration = {
    get: function () { return JSON.parse(JSON.stringify(curation)); },
    ready: function () { return ready; }
  };

  function start() {
    initGlobal();
    mount();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start);
  } else {
    start();
  }
})();
