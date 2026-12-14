/* Contractor Ops v8.11.0 (Phase 27): Sage 100 Contractor-style security in Setup (owners only).
   Security Groups (Group#, Group Name, Save / Delete / Void / Chg Period / Print Checks, GL Transaction Source Security,
   Notes), the User List (Group 1 - Group 5 per login) and Window & Menu Access ('Permit Access to' per window / menu /
   command). Every change is checked again on the server. Globals from app.js: $, $$, esc, api, S, can, toast, fail. */
"use strict";
(function () {
  const JSONH = { "Content-Type": "application/json" };
  const L = s => s;
  const X = { d: null, sub: "groups" };
  const RIGHTS = [["save", L("Save")], ["delete", L("Delete")], ["void", L("Void")], ["chg_period", L("Chg Period")], ["print_checks", L("Print Checks")], ["print", L("Print")]];
  const RIGHT_NAME = { null: L("Open"), save: L("Save"), delete: L("Delete"), void: L("Void"), chg_period: L("Chg Period"), print_checks: L("Print Checks"), print: L("Print") };
  const span = t => "<span>" + esc(t) + "</span>";
  const yes = b => "<span class='tag " + (b ? "approved" : "rejected") + "'>" + esc(b ? L("Yes") : L("No")) + "</span>";
  const allowed = () => S.me && can("security.manage") && S.me.role === "owner";

  async function load() { X.d = await api("/v1/security"); return X.d; }
  async function render() {
    if (!$("#secPanel") || !allowed()) return;
    await load();
    renderGroups(); renderUsers(); renderMenus();
  }
  function groupName(id) { const g = X.d.groups.find(x => x.id === id); return g ? g.group_number + " " + g.name : "?"; }

  function renderGroups() {
    const srcs = X.d.gl_sources;
    let html = "<thead><tr><th>" + esc(L("Group#")) + "</th><th>" + esc(L("Group Name")) + "</th>" + RIGHTS.map(r => "<th>" + esc(r[1]) + "</th>").join("") +
      "<th>" + esc(L("Field App Only")) + "</th><th>" + esc(L("GL Transaction Source Security")) + "</th><th>" + esc(L("Notes")) + "</th><th>" + esc(L("Users")) + "</th><th></th></tr></thead><tbody>";
    html += X.d.groups.map(g => "<tr data-sec-group='" + g.id + "'><td><input name='group_number' inputmode='numeric' size='3' value='" + g.group_number + "' aria-label='" + esc(L("Group#")) + "'></td>" +
      "<td><input name='name' maxlength='60' value='" + esc(g.name) + "' aria-label='" + esc(L("Group Name")) + "'></td>" +
      RIGHTS.map(r => "<td class='sec-chk'><label><input type='checkbox' name='" + r[0] + "'" + (g[r[0]] ? " checked" : "") + "> " + span(r[1]) + "</label></td>").join("") +
      "<td class='sec-chk'><label><input type='checkbox' name='field_app_only'" + (g.field_app_only ? " checked" : "") + "> " + span(L("Field App Only")) + "</label></td>" +
      "<td><details class='sec-src'><summary>" + esc(g.gl_sources ? L("Only selected sources") : L("All sources")) + "</summary>" +
      "<label><input type='checkbox' name='src_all'" + (g.gl_sources ? "" : " checked") + "> " + span(L("All sources")) + "</label>" +
      Object.entries(srcs).map(([k, v]) => "<label><input type='checkbox' name='src' value='" + k + "'" + (g.gl_sources && g.gl_sources.includes(k) ? " checked" : "") + "> " + esc(k) + " " + span(v) + "</label>").join("") +
      "</details></td><td><input name='notes' value='" + esc(g.notes) + "' aria-label='" + esc(L("Notes")) + "'></td><td class='num'>" + g.members + "</td>" +
      "<td class='acts'><button type='button' class='ok sm' data-sec-gsave='" + g.id + "'>" + esc(L("Save")) + "</button>" +
      (g.role_template ? "" : "<button type='button' class='flag sm' data-sec-gdel='" + g.id + "'>" + esc(L("Delete")) + "</button>") + "</td></tr>").join("");
    $("#secGroupsTable").innerHTML = html + "</tbody>";
  }
  function renderUsers() {
    const opts = sel => "<option value=''>" + esc(L("(none)")) + "</option>" + X.d.groups.map(g => "<option value='" + g.id + "'" + (g.id === sel ? " selected" : "") + ">" + g.group_number + " " + esc(g.name) + "</option>").join("");
    let html = "<thead><tr><th>" + esc(L("User")) + "</th>" + [1, 2, 3, 4, 5].map(i => "<th>" + span(L("Group")) + " " + i + "</th>").join("") + "<th>" + esc(L("Field app")) + "</th><th></th></tr></thead><tbody>";
    html += X.d.users.map(u => "<tr data-sec-user='" + u.id + "'><td class='div'>" + esc(u.display_name) + "<br><small class='useremail'>" + esc(u.username) + "</small>" +
      "<small class='fine'>" + span(roleName(u.role)) + (u.is_company_admin ? " \u00b7 " + span(L("Company administrator")) : "") + (u.uses_role_default ? " \u00b7 " + span(L("Role default")) : "") + (u.active ? "" : " \u00b7 " + span(L("Inactive"))) + (u.field_app_only ? " \u00b7 <b>" + span(L("Field app only")) + "</b>" : "") + "</small></td>" +
      [0, 1, 2, 3, 4].map(i => "<td><select name='g" + i + "' aria-label='" + esc(L("Group")) + " " + (i + 1) + "'>" + opts(u.group_ids[i]) + "</select></td>").join("") +
      "<td><select name='fieldapp' data-sec-fieldapp='" + u.id + "' aria-label='" + esc(L("Field app")) + "'" + (u.is_company_admin ? " disabled" : "") + ">" +
      [["", L("Follow group")], ["1", L("Always field app only")], ["0", L("Full app")]].map(o => "<option value='" + o[0] + "'" + (String(u.field_app_override === null || u.field_app_override === undefined ? "" : (u.field_app_override ? "1" : "0")) === o[0] ? " selected" : "") + ">" + esc(o[1]) + "</option>").join("") + "</select></td>" +
      "<td class='acts'><button type='button' class='ok sm' data-sec-usave='" + u.id + "'>" + esc(L("Save")) + "</button>" +
      "<button type='button' class='ghost sm' data-sec-ureset='" + u.id + "'>" + esc(L("Use role default")) + "</button>" +
      "<button type='button' class='ghost sm' data-sec-uview='" + u.id + "'>" + esc(L("View access")) + "</button></td></tr>").join("");
    $("#secUsersTable").innerHTML = html + "</tbody>";
  }
  const roleName = r => ({ owner: L("Owner"), pm: L("Project Manager"), bookkeeper: L("Bookkeeper"), superintendent: L("Superintendent"), field: L("Field"), subcontractor: L("Subcontractor") }[r] || r);

  function renderMenus() {
    const areaSel = $("#secArea");
    const areas = [...new Set(X.d.items.map(i => i.area))];
    if (areaSel.options.length !== areas.length + 1) areaSel.innerHTML = "<option value=''>" + esc(L("All areas")) + "</option>" + areas.map(a => "<option>" + esc(a) + "</option>").join("");
    const area = areaSel.value, q = ($("#secSearch").value || "").toLowerCase();
    let html = "", cur = "";
    for (const it of X.d.items) {
      if (area && it.area !== area) continue;
      if (q && !(it.label + " " + it.key).toLowerCase().includes(q)) continue;
      if (it.area !== cur) { cur = it.area; html += "<h3 class='gl-h3'>" + esc(it.area) + "</h3>"; }
      html += "<div class='sec-item' data-sec-item='" + esc(it.key) + "'><div class='sec-lbl'><b>" + esc(it.label) + "</b><small class='fine'>" +
        span(L("Right needed")) + ": " + span(RIGHT_NAME[it.right]) + (it.everyone ? " \u00b7 <b>" + esc(L("Every group")) + "</b>" : "") + "</small></div><div class='sec-gs'>" +
        X.d.groups.map(g => "<label class='sec-g'><input type='checkbox' value='" + g.id + "'" + (it.groups && it.groups.includes(g.id) ? " checked" : "") + "> " + g.group_number + " " + esc(g.name) + "</label>").join("") + "</div></div>";
    }
    $("#secMenus").innerHTML = html || "<p class='fine'>" + esc(L("Nothing matches.")) + "</p>";
  }

  async function saveGroup(id) {
    const row = $("[data-sec-group='" + id + "']"), v = n => row.querySelector("[name='" + n + "']");
    const body = { group_number: +v("group_number").value, name: v("name").value, notes: v("notes").value, field_app_only: v("field_app_only").checked };
    RIGHTS.forEach(r => (body[r[0]] = v(r[0]).checked));
    body.gl_sources = v("src_all").checked ? null : $$("[name='src']:checked", row).map(x => x.value);
    await api("/v1/security/groups/" + id, { method: "PATCH", headers: JSONH, body: JSON.stringify(body) });
    toast(L("Security group saved")); await render();
  }
  async function onClick(ev) {
    const t = ev.target;
    const sub = t.closest("[data-sec-sub]");
    if (sub) { X.sub = sub.dataset.secSub; $$("[data-sec-sub]").forEach(b => b.classList.toggle("active", b === sub)); $$("[data-sec-pane]").forEach(p => (p.hidden = p.dataset.secPane !== X.sub)); return; }
    try {
      const gs = t.closest("[data-sec-gsave]"); if (gs) return await saveGroup(gs.dataset.secGsave);
      const gd = t.closest("[data-sec-gdel]");
      if (gd) { if (confirm(L("Delete this security group?"))) { await api("/v1/security/groups/" + gd.dataset.secGdel, { method: "DELETE" }); toast(L("Security group deleted")); await render(); } return; }
      if (t.id === "secAddGroup") { const name = prompt(L("Group Name")); if (!name) return; await api("/v1/security/groups", { method: "POST", headers: JSONH, body: JSON.stringify({ name }) }); toast(L("Security group added")); return await render(); }
      const us = t.closest("[data-sec-usave]");
      if (us) { const row = t.closest("tr"); const ids = [0, 1, 2, 3, 4].map(i => row.querySelector("[name='g" + i + "']").value).filter(Boolean).map(Number);
        await api("/v1/security/users/" + us.dataset.secUsave + "/groups", { method: "PUT", headers: JSONH, body: JSON.stringify({ group_ids: ids }) }); toast(L("User groups saved")); return await render(); }
      const ur = t.closest("[data-sec-ureset]");
      if (ur) { await api("/v1/security/users/" + ur.dataset.secUreset + "/groups", { method: "PUT", headers: JSONH, body: JSON.stringify({ group_ids: null }) }); toast(L("User groups saved")); return await render(); }
      const uv = t.closest("[data-sec-uview]"); if (uv) return await viewAccess(uv.dataset.secUview);
    } catch (e) { fail(e); }
  }
  async function onChange(ev) {
    const fa = ev.target.closest("[data-sec-fieldapp]");
    if (fa) {
      const v = fa.value === "" ? null : fa.value === "1";
      try { await api("/v1/security/users/" + fa.dataset.secFieldapp + "/field-app", { method: "PUT", headers: JSONH, body: JSON.stringify({ field_app_only: v }) }); toast(L("Field app saved")); await render(); }
      catch (e) { fail(e); await render(); }
      return;
    }
    const box = ev.target.closest(".sec-item input[type=checkbox]");
    if (box) {
      const item = box.closest("[data-sec-item]"), ids = $$("input:checked", item).map(x => +x.value);
      if (!ids.length && !confirm(L("No group ticked means EVERY group can use this item (Sage rule). Continue?"))) { box.checked = true; return; }
      try { await api("/v1/security/menu/" + encodeURIComponent(item.dataset.secItem), { method: "PUT", headers: JSONH, body: JSON.stringify({ group_ids: ids }) }); toast(L("Access saved")); await load(); renderMenus(); }
      catch (e) { fail(e); box.checked = !box.checked; }
      return;
    }
    if (ev.target.name === "src_all" && ev.target.checked) $$("[name='src']", ev.target.closest("tr")).forEach(x => (x.checked = false));
    if (ev.target.name === "src" && ev.target.checked) { const a = ev.target.closest("tr").querySelector("[name='src_all']"); if (a) a.checked = false; }
    if (ev.target.id === "secArea") renderMenus();
  }
  async function viewAccess(id) {
    const d = await api("/v1/security/users/" + id);
    $("#secAccessTitle").textContent = d.display_name;
    $("#secAccessBody").innerHTML = "<p class='fine'>" + span(L("Groups")) + ": " + d.group_ids.map(i => esc(groupName(i))).join(", ") + "</p>" +
      d.areas.map(a => "<h3 class='gl-h3'>" + esc(a.area) + "</h3><ul class='sec-acc'>" + a.items.map(i => "<li class='" + (i.granted ? "on" : "off") + "'>" + (i.granted ? "\u2713 " : "\u2715 ") + esc(i.label) + "</li>").join("") + "</ul>").join("");
    $("#secAccessDlg").showModal();
  }
  function init() {
    const p = $("#secPanel"); if (!p) return;
    p.addEventListener("click", onClick);
    p.addEventListener("change", onChange);
    let qt; $("#secSearch").addEventListener("input", () => { clearTimeout(qt); qt = setTimeout(renderMenus, 200); });
    $("#secAccessClose").addEventListener("click", () => $("#secAccessDlg").close());
    window.addEventListener("co:tab", ev => { if (ev.detail === "setup") setTimeout(() => render().catch(fail), 0); });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
  window.Security = { render: () => render().catch(fail) };
})();
