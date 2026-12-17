/* Contractor Ops v8.59.0: staff-only Plan2Photo invites and account list (Setup tab).
   Every change (invite, new set-password link, deactivate / reactivate) asks for Confirm first.
   The one-time set-password link is shown once so staff can copy it; nothing is emailed. */
"use strict";
(function () {
  const JSONH = { "Content-Type": "application/json" };
  const STAFF = ["owner", "pm", "bookkeeper", "superintendent"];
  const isStaff = () => S.me && S.me.kind === "user" && STAFF.indexOf(S.me.role) >= 0 && !S.me.field_only;
  const panel = () => document.getElementById("p2pAdminPanel");

  function showLink(email, url) {
    const box = document.getElementById("p2pLinkBox");
    box.hidden = false;
    box.innerHTML = '<p><b>One-time set-password link for ' + esc(email) + '</b> (shown once, not emailed - copy it and send it yourself):</p>' +
      '<div class="acct-toolbar"><input type="text" id="p2pLinkUrl" readonly value="' + esc(url) + '" style="flex:1;min-width:18rem"> ' +
      '<button type="button" class="ghost sm" id="p2pCopyLink">Copy link</button></div>';
    document.getElementById("p2pCopyLink").onclick = async () => {
      const i = document.getElementById("p2pLinkUrl"); i.select();
      try { await navigator.clipboard.writeText(i.value); toast("Link copied"); } catch (_) { document.execCommand("copy"); toast("Link copied"); }
    };
  }

  async function loadAccounts() {
    const t = document.getElementById("p2pAccounts"); if (!t || !isStaff()) return;
    try {
      const d = await api("/v1/plan2photo-admin/accounts");
      const rows = d.accounts || [];
      t.innerHTML = "<thead><tr><th>Email</th><th>Type</th><th>Status</th><th>Monthly cap</th><th>Password</th><th></th></tr></thead><tbody>" +
        (rows.length ? rows.map(a => "<tr><td>" + esc(a.email) + "</td><td>" + esc(a.kind) + "</td><td>" + (a.active ? "Active" : "Deactivated") +
          "</td><td>" + esc(String(a.monthly_cap)) + "</td><td>" + (a.password_set ? "Set" : "Not set yet") + "</td><td>" +
          '<button type="button" class="ghost sm" data-p2plink="' + a.id + '" data-email="' + esc(a.email) + '">New link</button> ' +
          '<button type="button" class="ghost sm" data-p2pactive="' + a.id + '" data-to="' + (a.active ? "0" : "1") + '" data-email="' + esc(a.email) + '">' +
          (a.active ? "Deactivate" : "Reactivate") + "</button></td></tr>").join("") : '<tr><td colspan="6">No Plan2Photo accounts yet.</td></tr>') + "</tbody>";
    } catch (e) {
      t.innerHTML = '<tbody><tr><td>' + esc(e.message || "Could not load Plan2Photo accounts") + "</td></tr></tbody>";
    }
  }

  // v8.69.0: "Try it free" counts (previews, unique visitors, cap hits) from the Plan2Photo service, one line per day.
  async function loadTryStats() {
    const t = document.getElementById("p2pAccounts"); if (!t || !isStaff()) return;
    let box = document.getElementById("p2pTryStats");
    if (!box) { box = document.createElement("div"); box.id = "p2pTryStats"; box.className = "muted"; box.style.marginTop = ".75rem"; t.insertAdjacentElement("afterend", box); }
    try {
      const d = await api("/v1/plan2photo-admin/try-stats");
      const c = d.config || {}, days = (d.days || []).slice(0, 7);
      const line = x => esc(x.day) + ": " + x.previews + " previews, " + x.unique_visitors + " visitors, " + x.cap_hits + " cap hits" +
        (x.avg_render_seconds ? ", avg " + x.avg_render_seconds + " s" : "");
      box.innerHTML = "<strong>Try it free</strong> (daily cap " + esc(String(c.daily_cap)) + ", " + esc(String(c.per_visitor_day)) + " per visitor): " +
        (days.length ? days.map(line).join(" &middot; ") : "no previews yet");
    } catch (e) {
      box.textContent = "Try it free counts: " + (e.message || "not available");
    }
  }

  function setup() {
    const p = panel(); if (!p) return;
    if (!isStaff()) { p.hidden = true; return; }
    p.hidden = false;
    loadAccounts();
    loadTryStats();
  }

  document.addEventListener("click", async ev => {
    const b = ev.target.closest && ev.target.closest("#p2pInviteBtn, #p2pRefresh, [data-p2plink], [data-p2pactive]");
    if (!b) return;
    try {
      if (b.id === "p2pRefresh") { await loadAccounts(); loadTryStats(); return; }
      if (b.id === "p2pInviteBtn") {
        const email = document.getElementById("p2pEmail").value.trim();
        const kind = document.getElementById("p2pKind").value;
        const cap = parseInt(document.getElementById("p2pCap").value || "3", 10);
        if (!email) { toast("Enter an email"); return; }
        if (!confirm("Create a Plan2Photo " + kind + " account for " + email + " with " + cap + " renders a month?\n\nYou will get a one-time set-password link to copy. Nothing is emailed.")) return;
        const d = await api("/v1/plan2photo-admin/invite", { method: "POST", headers: JSONH, body: JSON.stringify({ email, kind, monthly_cap: cap, confirm: true }) });
        showLink(d.email, d.set_password_url);
        document.getElementById("p2pEmail").value = "";
        await loadAccounts();
        return;
      }
      if (b.dataset.p2plink) {
        if (!confirm("Make a new one-time set-password link for " + b.dataset.email + "? Any older link for this account stops working.")) return;
        const d = await api("/v1/plan2photo-admin/accounts/" + b.dataset.p2plink + "/link", { method: "POST", headers: JSONH, body: JSON.stringify({ confirm: true }) });
        showLink(d.email, d.set_password_url);
        return;
      }
      if (b.dataset.p2pactive) {
        const on = b.dataset.to === "1";
        if (!confirm((on ? "Reactivate " : "Deactivate ") + b.dataset.email + "?" + (on ? "" : " They will not be able to sign in to Plan2Photo."))) return;
        await api("/v1/plan2photo-admin/accounts/" + b.dataset.p2pactive + "/active", { method: "POST", headers: JSONH, body: JSON.stringify({ active: on, confirm: true }) });
        toast(on ? "Reactivated" : "Deactivated");
        await loadAccounts();
      }
    } catch (e) { fail(e); }
  });

  window.addEventListener("co:signed-in", () => setTimeout(setup, 300));
  document.addEventListener("DOMContentLoaded", () => setTimeout(setup, 1500));
})();
