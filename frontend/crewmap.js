/* Contractor Ops - Crew Map (Phase 7). Leaflet + OpenStreetMap tiles (no API keys). Uses app.js helpers ($, esc, api, S, can, toast, fail,
   geofenceBadge, fmtDist). Office roles see the whole crew; the server only returns a field user their own punches. The pin table
   under the map always works, even when the map library / tiles can't load (offline, blocked CDN). */
"use strict";
(function () {
  const panel = $("#crewMapPanel");
  if (!panel) return;
  const LEAFLET = [   // first source that loads wins; hashes are the official Leaflet 1.9.4 files (SRI)
    { js: "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js", css: "https://unpkg.com/leaflet@1.9.4/dist/leaflet.css" },
    { js: "https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/leaflet.js", css: "https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/leaflet.css" },
  ];
  const SRI = { js: "sha256-20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo=", css: "sha256-p4NxAoJBhIIN+hmNHrzRCf9tD/miZyoHS5obTRR9BMY=" };
  const FT_M = 0.3048, GREEN = "#16a34a", RED = "#dc2626", GRAY = "#6b7280", BLUE = "#2563eb";
  const M = { map: null, layer: null, data: null, lib: null, busy: false, timer: null, tileFail: false };

  function loadLeaflet() {
    if (window.L) return Promise.resolve();
    if (M.lib) return M.lib;
    M.lib = (async () => {
      for (const src of LEAFLET) {
        try {
          await new Promise((ok, bad) => {
            const css = document.createElement("link");
            css.rel = "stylesheet"; css.href = src.css; css.integrity = SRI.css; css.crossOrigin = "";
            document.head.appendChild(css);
            const js = document.createElement("script");
            js.src = src.js; js.integrity = SRI.js; js.crossOrigin = ""; js.async = true;
            js.onload = () => (window.L ? ok() : bad(new Error("no L")));
            js.onerror = () => { css.remove(); js.remove(); bad(new Error("blocked")); };
            document.head.appendChild(js);
          });
          return;
        } catch (_) { /* try the next CDN */ }
      }
      M.lib = null;
      throw new Error("map library unavailable");
    })();
    return M.lib;
  }

  const hhmm = iso => new Date(iso).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  const when = iso => { const d = new Date(iso), t = hhmm(iso); return d.toDateString() === new Date().toDateString() ? t : d.toLocaleDateString([], { month: "short", day: "numeric" }) + " " + t; };
  const mapLink = (lat, lng) => (lat == null ? "" : `<a class="pin" target="_blank" rel="noopener" href="https://maps.google.com/?q=${lat},${lng}">&#128205;</a>`);
  const pinColor = st => (st === "inside" ? GREEN : st === "outside" ? RED : GRAY);

  /* ---------- fallback table (always rendered) ---------- */
  function renderTable() {
    const d = M.data, tbl = $("#crewMapTable");
    if (!d) { tbl.innerHTML = ""; return; }
    const rows = d.punches.map(p => `<tr>
      <td><b>${esc(p.employee_name || "")}</b><br><small class="fine">${p.status === "open" ? '<span class="tag ok">on the clock</span>' : "clocked out"}</small>${p.needs_review ? '<br><span class="geo out" title="' + esc(p.review_reason || "") + '">&#9873; Location review</span>' : ""}</td>
      <td>${esc(p.job_number || "")}<br><small class="fine">${esc(p.job_name || "")}</small></td>
      <td>${esc(when(p.clock_in_at))} ${mapLink(p.clock_in_lat, p.clock_in_lng)}${typeof punchPhotos === "function" ? punchPhotos({ clock_in_photo_url: p.clock_in_photo_url }) : ""}<br>${geofenceBadge(p.clock_in_geofence_status, p.clock_in_distance_ft) || '<small class="fine">-</small>'}</td>
      <td>${p.clock_out_at ? esc(when(p.clock_out_at)) + " " + mapLink(p.clock_out_lat, p.clock_out_lng) + (typeof punchPhotos === "function" ? punchPhotos({ clock_out_photo_url: p.clock_out_photo_url }) : "") + "<br>" + (geofenceBadge(p.clock_out_geofence_status, p.clock_out_distance_ft) || "") : '<small class="fine">still working</small>'}</td></tr>`).join("");
    tbl.innerHTML = "<thead><tr><th>Crew</th><th>Job</th><th>Clock in</th><th>Clock out</th></tr></thead><tbody>" +
      (rows || "<tr><td colspan=4 class='empty'>No punches in this time window.</td></tr>") + "</tbody>";
    const noSite = d.jobs.filter(j => j.site_lat == null).length;
    $("#crewMapNote").textContent = d.scope === "mine" ? "Showing your own punches." :
      (d.counts.open + " on the clock" + (d.counts.outside ? " \u00b7 " + d.counts.outside + " outside a geofence" : "") +
       (noSite ? " \u00b7 " + noSite + " active job" + (noSite > 1 ? "s" : "") + " without a jobsite location (set it under Setup \u203a Edit Job)" : ""));
  }

  /* ---------- map ---------- */
  function popup(p) {
    const inn = `<b>${esc(p.employee_name || "")}</b><br>${esc(p.job_number || "")} ${esc(p.job_name || "")}<br>Clocked in ${esc(when(p.clock_in_at))}`;
    const dist = p.clock_in_distance_ft != null ? "<br>" + fmtDist(p.clock_in_distance_ft) + " from jobsite" : "";
    const out = p.clock_out_at ? `<br>Clocked out ${esc(when(p.clock_out_at))}${p.clock_out_distance_ft != null ? " (" + fmtDist(p.clock_out_distance_ft) + " from jobsite)" : ""}` : "<br><b>On the clock</b>";
    return inn + dist + out + "<br>" + (geofenceBadge(p.clock_out_at ? p.clock_out_geofence_status : p.clock_in_geofence_status, p.clock_out_at ? p.clock_out_distance_ft : p.clock_in_distance_ft) || "");
  }
  function drawMap() {
    const d = M.data;
    if (!d || !window.L) return;
    const el = $("#crewMap");
    if (!M.map) {
      M.map = L.map(el, { zoomControl: true, scrollWheelZoom: false }).setView([30.4, -89.0], 8);
      const tiles = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19, attribution: "&copy; OpenStreetMap contributors" }).addTo(M.map);
      tiles.on("tileerror", () => { if (!M.tileFail) { M.tileFail = true; $("#crewMapMsg").textContent = "Map tiles can't load right now (offline?) - the pin table below still works."; $("#crewMapMsg").hidden = false; } });
      tiles.on("tileload", () => { if (M.tileFail) { M.tileFail = false; $("#crewMapMsg").hidden = true; } });
      M.layer = L.layerGroup().addTo(M.map);
    }
    M.layer.clearLayers();
    const pts = [];
    for (const j of d.jobs) {
      if (j.site_lat == null || j.site_lng == null) continue;
      const c = [j.site_lat, j.site_lng]; pts.push(c);
      L.circle(c, { radius: j.geofence_radius_ft * FT_M, color: BLUE, weight: 2, fillColor: "#3b82f6", fillOpacity: 0.18 }).addTo(M.layer)
        .bindPopup(`<b>${esc(j.code)} \u2013 ${esc(j.name)}</b><br>${esc(j.address || "")}<br>Geofence ${j.geofence_radius_ft.toLocaleString("en-US")} ft`);
      L.circleMarker(c, { radius: 4, color: BLUE, fillColor: BLUE, fillOpacity: 1, weight: 1 }).addTo(M.layer).bindTooltip(esc(j.code), { permanent: false });
      // keep the whole circle in view
      const dLat = (j.geofence_radius_ft * FT_M) / 111320;
      pts.push([j.site_lat + dLat, j.site_lng], [j.site_lat - dLat, j.site_lng]);
    }
    for (const p of d.punches) {
      const open = p.status === "open";
      if (p.clock_in_lat != null) {
        const c = [p.clock_in_lat, p.clock_in_lng]; pts.push(c);
        L.circleMarker(c, { radius: open ? 11 : 7, color: "#fff", weight: open ? 3 : 2, fillColor: pinColor(p.clock_in_geofence_status), fillOpacity: open ? 0.95 : 0.6 })
          .addTo(M.layer).bindPopup(popup(p)).bindTooltip(esc(p.employee_name || ""), { direction: "top" });
      }
      if (p.clock_out_lat != null) {
        const c = [p.clock_out_lat, p.clock_out_lng]; pts.push(c);
        L.circleMarker(c, { radius: 6, color: pinColor(p.clock_out_geofence_status), weight: 3, dashArray: "3 3", fillColor: "#fff", fillOpacity: 0.7 })
          .addTo(M.layer).bindPopup(popup(p));
      }
    }
    setTimeout(() => {
      M.map.invalidateSize();
      if (pts.length) M.map.fitBounds(L.latLngBounds(pts).pad(0.15), { maxZoom: 16 });
    }, 60);
  }

  async function load() {
    if (M.busy || panel.hidden || !S.me || !can("timeclock.view_all")) return;
    M.busy = true; $("#crewMapRefresh").disabled = true;
    try {
      M.data = await api("/v1/timeclock/map?hours=" + encodeURIComponent($("#crewMapHours").value));
      renderTable();
      try { await loadLeaflet(); $("#crewMap").hidden = false; drawMap(); }
      catch (_) { $("#crewMap").hidden = true; $("#crewMapMsg").textContent = "The map couldn't load (offline or blocked). The pin table below shows the same information."; $("#crewMapMsg").hidden = false; }
    } catch (e) { if (e.offline) { $("#crewMapNote").textContent = "You're offline - showing the last data."; } else fail(e); }
    finally { M.busy = false; $("#crewMapRefresh").disabled = false; }
  }
  function active() { return $("#tab-timesheets").classList.contains("active") && !panel.hidden; }
  function start() { stop(); M.timer = setInterval(() => { if (active() && !document.hidden) load(); }, 60000); }
  function stop() { if (M.timer) clearInterval(M.timer); M.timer = null; }

  $("#crewMapRefresh").addEventListener("click", load);
  $("#crewMapHours").addEventListener("change", load);
  window.addEventListener("co:tab", ev => { if (ev.detail === "timesheets") { load(); start(); } else stop(); });
  window.addEventListener("co:signed-in", () => { if (can("timeclock.view_all") && active()) { load(); start(); } });
  window.addEventListener("co:signed-out", () => { stop(); M.data = null; if (M.layer) M.layer.clearLayers(); renderTable(); });
  document.addEventListener("visibilitychange", () => { if (!document.hidden && active()) load(); });
})();
