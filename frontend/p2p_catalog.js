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
    selectedNoteTags: {},   // id -> true for landscape/note-backed selections (LP2 starts false)
    localValues: {},        // fallback field -> value when fields haven't rendered yet
    pendingApply: null      // { item, scene } waiting for scene switch to finish rendering fields
  };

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

  function filteredItems() {
    var sc = currentScene();
    var q = state.query.trim().toLowerCase();
    var terms = q ? q.split(/\s+/).filter(Boolean) : [];
    return state.items.filter(function (it) {
      if (!q && it.category !== state.activeCategory) return false;
      if (!q && state.activeSubcategory && it.subcategory !== state.activeSubcategory) return false;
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
      var active = c.id === state.activeCategory && !state.query.trim();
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
    if (state.query.trim()) {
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
      if (state.query.trim()) {
        status.textContent = 'Showing ' + list.length + ' match' + (list.length === 1 ? '' : 'es') + ' for "' + state.query.trim() + '"';
      } else {
        status.textContent = (catObj ? catObj.label + " — " + catObj.description : "") + " (" + list.length + " shown)";
      }
    }

    if (!list.length) {
      grid.innerHTML = '<div class="p2p-cat-empty">No matching items in this view. Try clearing your search or turning off "This scene only".</div>';
      return;
    }

    grid.innerHTML = list.map(function (it) {
      var sel = isItemSelected(it);
      return '<button type="button" class="p2p-cat-card' + (sel ? ' is-selected' : '') +
        '" data-id="' + esc(it.id) + '" aria-pressed="' + (sel ? 'true' : 'false') + '">' +
        '<div class="p2p-cat-thumb-wrap">' +
        '<img class="p2p-cat-thumb" src="' + esc(it.thumb) + '" alt="' + esc(it.label) + '" loading="lazy" width="256" height="192">' +
        (it.opt_in ? '<span class="p2p-cat-optin">Opt-in</span>' : '') +
        '<span class="p2p-cat-check" aria-hidden="true">&#10003; Selected</span>' +
        '</div>' +
        '<div class="p2p-cat-meta">' +
        '<span class="p2p-cat-subcat">' + esc(it.subcategory) + '</span>' +
        '<span class="p2p-cat-name">' + esc(it.label) + '</span>' +
        '<span class="p2p-cat-desc">' + esc(it.subtitle) + '</span>' +
        '</div></button>';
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
            '<input type="search" id="p2pCatSearch" class="p2p-cat-search" placeholder="Search sofas, palms, brass, siding..." aria-label="Search visual catalog">' +
            '<button type="button" id="p2pCatScope" class="p2p-cat-scope" aria-pressed="false" title="Show only items matching the current scene">This scene only</button>' +
          '</div>' +
        '</div>' +
        '<div id="p2pCatSubtabs" class="p2p-cat-subtabs" role="group" aria-label="Subcategory filters"></div>' +
        '<div class="p2p-cat-status">' +
          '<span id="p2pCatStatusText"></span>' +
          '<div id="p2pCatChips" class="p2p-cat-chips"></div>' +
        '</div>' +
        '<div id="p2pCatGrid" class="p2p-cat-grid" role="region" aria-label="Asset thumbnails"></div>' +
      '</div>';

    fieldsBox.parentNode.insertBefore(wrap, fieldsBox);

    // Wire UI events
    wrap.addEventListener("click", function (ev) {
      var tab = ev.target.closest && ev.target.closest(".p2p-cat-tab");
      if (tab) {
        state.activeCategory = tab.dataset.cat;
        state.activeSubcategory = "";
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
        selectedIds: selectedItems().map(function (x) { return x.id; })
      };
    },
    refresh: renderGrid
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", mount);
  } else {
    mount();
  }
})();
