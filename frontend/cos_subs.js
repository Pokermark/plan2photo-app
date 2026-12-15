/* COs & Subs tab: change orders with live MS contractor's tax impact, subcontracts (sub POs) and draws. */
"use strict";
const COS = { subs: [], job: null, timer: null };
const JH = { "Content-Type": "application/json" };
const STL = { draft: "Draft", submitted: "Submitted", approved: "Approved", rejected: "Rejected", pending: "Pending", paid: "Paid", flagged: "Flagged",
  active: "Active", completed: "Completed", closed: "Closed" };
const signed = n => (n > 0 ? "+" : "") + usd(n);

async function renderCos() {
  if (!$("#tab-cos") || !can("change_orders.view", "subs.view")) return;
  const job = S.jobs.find(j => String(j.id) === S.jobId); COS.job = job || null;
  if (!job) { $("#coCards").innerHTML = "<p class='empty'>Pick a job.</p>"; return; }
  const codes = S.codes.filter(c => c.active).map(c => `<option value="${c.code}">${esc(c.label)}</option>`).join("");
  $$(".csiPickOpt").forEach(s => { const v = s.value; s.innerHTML = "<option value=''>- none -</option>" + codes; s.value = v; });
  $$(".csiPickSub").forEach(s => { const v = s.value; s.innerHTML = codes; if (v) s.value = v; });
  const [k, subs, draws, scos] = await Promise.all([
    can("change_orders.view") ? api(`/v1/jobs/${job.id}/contract`) : Promise.resolve(null),
    can("subs.view") ? api(`/v1/subcontracts?job_id=${job.id}`) : Promise.resolve([]),
    can("subs.view") ? api(`/v1/draws?job_id=${job.id}`) : Promise.resolve([]),
    can("subs.view") ? api(`/v1/sub-change-orders?job_id=${job.id}`) : Promise.resolve([])]);
  if (k) renderCoPanel(k);
  COS.subs = subs; renderSubs(subs); renderDraws(draws); renderScos(scos);
  $("#subForm").elements.retainage_pct.placeholder = job.project_type === "commercial" ? "10 (commercial default)" : "0 (residential default)";
  $("#coJobType").textContent = job.project_type === "commercial" ? "Commercial job: MS contractor's tax recalculated on the revised contract (over $10,000 \u00d7 1.0362694)." : "Residential job: no MS contractor's tax on change orders.";
  coPreview(); drawCalc();
}

function renderCoPanel(k) {
  $("#coCards").innerHTML = [
    ["Original Contract", usd(k.original_total), `${usd(k.original_pre_tax)} + MS tax ${usd(k.original_ms_tax)}`],
    ["Approved Change Orders", signed(k.approved_co_total), `${k.approved_co_count} CO${k.approved_co_count === 1 ? "" : "s"}: ${signed(k.approved_co_pre_tax)} + tax ${signed(k.approved_co_ms_tax)}`],
    ["Revised Contract", usd(k.revised_total), `${usd(k.revised_pre_tax)} + MS tax ${usd(k.revised_ms_tax)}`],
    ["Pending COs", String(k.pending_co_count), `${signed(k.pending_co_pre_tax)} pre-tax not yet approved`, k.pending_co_count > 0],
  ].map(([l, v, sub, al]) => `<div class="card${al ? " alert" : ""}"><small>${l}</small><b>${v}</b><div class="sub">${sub}</div></div>`).join("");
  const rows = k.change_orders.map(c => {
    const acts = [];
    if (c.status === "draft" && can("change_orders.manage")) acts.push(`<button class="ghost sm" data-co="${c.id}" data-st="submitted">Submit</button>`);
    if ((c.status === "draft" || c.status === "submitted") && can("change_orders.approve"))
      acts.push(`<button class="ok sm" data-co="${c.id}" data-st="approved">Approve</button><button class="flag sm" data-co="${c.id}" data-st="rejected">Reject</button>`);
    acts.push(`<button type="button" class="ghost sm" data-pdf="/v1/change-orders/${c.id}/pdf" title="Change order for the owner to sign">PDF</button>`);
    return `<tr><td class="div">${esc(c.co_number)} ${esc(c.title)}<small>${esc(c.description || "")}${c.approved_by ? " &middot; approved by " + esc(c.approved_by) : ""}${c.review_note ? " &middot; " + esc(c.review_note) : ""}</small></td>
      <td>${c.csi_code || "-"}</td><td class="${c.pre_tax_amount < 0 ? "neg" : ""}">${signed(c.pre_tax_amount)}</td>
      <td>${signed(c.ms_contractors_tax)}<small class="fine">${c.status === "approved" ? "frozen" : c.status === "rejected" ? "n/a" : "if approved"}</small></td>
      <td><b>${signed(c.total_amount)}</b></td><td>${c.budget_adjustment ? signed(c.budget_adjustment) : "-"}</td>
      <td><span class="tag ${c.status}">${STL[c.status]}</span></td><td class="acts">${acts.join("")}</td></tr>`;
  }).join("");
  $("#coTable").innerHTML = `<thead><tr><th>Change Order</th><th>CSI</th><th>Pre-tax</th><th>MS Tax</th><th>Total</th><th>Budget adj.</th><th>Status</th><th></th></tr></thead>
    <tbody>${rows || "<tr><td colspan=8 class='empty'>No change orders on this job yet.</td></tr>"}</tbody>`;
}

function coPreview() {
  clearTimeout(COS.timer);
  COS.timer = setTimeout(async () => {
    const f = $("#coForm"), out = $("#coTax");
    if (!f || !COS.job || !can("change_orders.view")) return;
    const raw = String(f.elements.pre_tax_amount.value).replace(/[$,\s]/g, "");
    if (!raw || isNaN(+raw) || +raw === 0) { out.innerHTML = "<small class='fine'>Enter the change amount (negative for a deduct) to see the MS tax impact.</small>"; return; }
    try {
      const p = await api(`/v1/change-orders/preview?job_id=${COS.job.id}&pre_tax_amount=${encodeURIComponent(raw)}`);
      out.innerHTML = `MS contractor's tax impact: <b>${signed(p.ms_contractors_tax)}</b> &middot; CO total <b>${signed(p.total_amount)}</b><br>
        <small class="fine">Revised contract if approved: ${usd(p.revised_pre_tax_after)} + tax ${usd(p.revised_ms_tax_after)} = <b>${usd(p.revised_total_after)}</b>. ${esc(p.reason)}</small>`;
    } catch (e) { out.innerHTML = `<span class="neg">${esc(e.message)}</span>`; }
  }, 250);
}

function renderSubs(subs) {
  const rows = subs.map(s => `<tr><td class="div">${esc(s.subcontractor_name)}<small>${esc(s.trade_description || "")}</small></td>
    <td>${s.csi_code}</td><td>${usd(s.contract_amount)}${s.approved_change_count ? `<br><small class="fine">${usd(s.original_amount)} ${s.approved_changes >= 0 ? "+" : "-"} ${usd(Math.abs(s.approved_changes))} changes</small>` : ""}${s.pending_change_count ? `<br><small class="fine">${signed(s.pending_changes)} pending change</small>` : ""}</td><td>${s.retainage_pct}%</td>
    <td>${usd(s.billed_to_date)}${s.billed_pending ? `<br><small class="fine">${usd(s.billed_pending)} pend.</small>` : ""}</td>
    <td>${usd(s.retainage_held_to_date)}</td><td>${usd(s.balance_to_finish)}</td>
    <td><span class="bar"><i class="ok" style="width:${Math.min(100, s.percent_billed || 0)}%"></i></span> ${s.percent_billed ?? 0}%</td>
    <td><span class="tag ${s.status}">${STL[s.status]}</span></td>
    <td class="acts">${can("draws.submit") && s.status !== "closed" ? `<button class="ghost sm" data-newdraw="${s.id}">+ Draw</button>` : ""}${can("subs.manage") && s.status !== "closed" ? `<button type="button" class="ghost sm" data-newsco="${s.id}">+ Change</button>` : ""}<button type="button" class="ghost sm" data-pdf="/v1/subcontracts/${s.id}/pdf" title="Subcontract for the sub to sign">PDF</button></td></tr>`).join("");
  $("#subTable").innerHTML = `<thead><tr><th>Subcontractor</th><th>CSI</th><th>Contract</th><th>Ret.</th><th>Billed</th><th>Ret. held</th><th>Balance</th><th>Billed %</th><th>Status</th><th></th></tr></thead>
    <tbody>${rows || "<tr><td colspan=10 class='empty'>No subcontracts on this job yet.</td></tr>"}</tbody>`;
  const sel = $("#drawForm").elements.subcontract_id, v = sel.value;
  sel.innerHTML = subs.filter(s => s.status !== "closed").map(s => `<option value="${s.id}">${esc(s.subcontractor_name)} (${s.csi_code}, ${s.retainage_pct}% ret., bal. ${usd(s.balance_to_finish)})</option>`).join("")
    || "<option value=''>No open subcontracts</option>";
  if (v && subs.some(s => String(s.id) === v)) sel.value = v;
}

/* v8.27.0: subcontract change orders - pending until approved; approving adds the amount to the sub's contract */
const SCO_ST = { pending: "Pending", approved: "Approved", void: "Void" };
function renderScos(scos) {
  const f = $("#scoForm");
  if (f) {
    const sel = f.elements.subcontract_id, v = sel.value;
    sel.innerHTML = COS.subs.filter(s => s.status !== "closed").map(s => `<option value="${s.id}">${esc(s.subcontractor_name)} (${s.csi_code}, ${usd(s.contract_amount)})</option>`).join("")
      || "<option value=''>No open subcontracts</option>";
    if (v && COS.subs.some(s => String(s.id) === v)) sel.value = v;
  }
  const rows = scos.map(c => {
    const acts = [];
    if (can("change_orders.approve")) {
      if (c.status === "pending") acts.push(`<button type="button" class="ok sm" data-sco="${c.id}" data-act="approve">Approve</button>`);
      if (c.status !== "void") acts.push(`<button type="button" class="flag sm" data-sco="${c.id}" data-act="void">Void</button>`);
    }
    const after = c.status === "approved" && c.contract_after != null ? `<small class="fine">${usd(c.contract_before)} &rarr; ${usd(c.contract_after)}</small>` : "";
    return `<tr class="${c.status === "void" ? "gl-off" : ""}"><td class="div">${esc(c.label)} ${esc(c.subcontractor_name || "")}<small>${esc(c.description)}${c.approved_by ? " &middot; approved by " + esc(c.approved_by) : ""}${c.void_note ? " &middot; " + esc(c.void_note) : ""}</small></td>
      <td>${c.csi_code || "-"}</td><td class="${c.amount < 0 ? "neg" : ""}">${signed(c.amount)}${after}</td>
      <td><span class="tag ${c.status === "void" ? "rejected" : c.status === "approved" ? "approved" : "submitted"}">${SCO_ST[c.status]}</span></td><td class="acts">${acts.join("")}</td></tr>`;
  }).join("");
  const t = $("#scoTable");
  if (t) t.innerHTML = `<thead><tr><th>Sub change order</th><th>CSI</th><th>Amount</th><th>Status</th><th></th></tr></thead>
    <tbody>${rows || "<tr><td colspan=5 class='empty'>No sub change orders on this job yet.</td></tr>"}</tbody>`;
}

function renderDraws(draws) {
  const rows = draws.map(d => {
    const acts = [];
    if (can("draws.approve")) {
      if (d.status === "pending" || d.status === "flagged") acts.push(`<button class="ok sm" data-draw="${d.id}" data-st="approved">Approve</button>`);
      if (d.status === "pending") acts.push(`<button class="flag sm" data-draw="${d.id}" data-st="flagged">Flag</button>`);
      if (d.status === "approved") acts.push(`<button class="ok sm" data-draw="${d.id}" data-st="paid">Mark Paid</button>`);
    }
    return `<tr><td class="div">${esc(d.subcontractor_name)}<small>Draw #${d.draw_number}${d.notes ? " &middot; " + esc(d.notes) : ""}${d.review_note ? " &middot; " + esc(d.review_note) : ""}</small></td>
      <td>${d.invoice_date}</td><td>${usd(d.gross_amount)}</td><td>${usd(d.retainage_held)}<small class="fine">${d.retainage_pct}%</small></td>
      <td><b>${usd(d.net_payable)}</b></td><td><span class="tag ${d.status}">${STL[d.status]}</span></td><td class="acts">${acts.join("")}</td></tr>`;
  }).join("");
  $("#drawTable").innerHTML = `<thead><tr><th>Draw</th><th>Invoice date</th><th>Gross</th><th>Retainage</th><th>Net payable</th><th>Status</th><th></th></tr></thead>
    <tbody>${rows || "<tr><td colspan=7 class='empty'>No draws logged yet.</td></tr>"}</tbody>`;
}

function drawCalc() {
  const f = $("#drawForm"); if (!f) return;
  const s = COS.subs.find(x => String(x.id) === f.elements.subcontract_id.value);
  const g = parseFloat(String(f.elements.gross_amount.value).replace(/[$,]/g, "")) || 0;
  if (!s) { $("#drawCalc").innerHTML = ""; return; }
  const ret = Math.round(g * s.retainage_pct) / 100, net = Math.round((g - ret) * 100) / 100;
  $("#drawCalc").innerHTML = `Retainage ${s.retainage_pct}%: <b>${usd(ret)}</b> &middot; Net payable: <b>${usd(net)}</b><br>
    <small class="fine">Billed so far ${usd(s.billed_to_date)} of ${usd(s.contract_amount)}; remaining ${usd(s.balance_to_finish)}.${g > s.balance_to_finish ? " <span class='neg'>Over the remaining balance - issue a sub change order first.</span>" : ""}</small>`;
}

$("#coForm").addEventListener("input", coPreview);
$("#coForm").addEventListener("submit", async e => {
  e.preventDefault();
  if (!COS.job) return toast("Pick a job first", true);
  const el = e.target.elements, status = (e.submitter && e.submitter.value) || "draft";
  const body = { job_id: COS.job.id, title: el.title.value.trim(), description: el.description.value,
    pre_tax_amount: String(el.pre_tax_amount.value).replace(/[$,\s]/g, ""), csi_code: el.csi_code.value || null,
    budget_adjustment: String(el.budget_adjustment.value || "0").replace(/[$,\s]/g, ""), status };
  try {
    const c = await api("/v1/change-orders", { method: "POST", headers: JH, body: JSON.stringify(body) });
    toast(`${c.co_number} saved as ${c.status} - ${signed(c.total_amount)}`);
    ["title", "description", "pre_tax_amount"].forEach(n => (el[n].value = "")); el.budget_adjustment.value = "0";
    await Promise.all([renderCos(), renderCosting()]);
  } catch (err) { fail(err); }
});
$("#subForm").addEventListener("submit", async e => {
  e.preventDefault();
  if (!COS.job) return toast("Pick a job first", true);
  const el = e.target.elements;
  const body = { job_id: COS.job.id, csi_code: el.csi_code.value, subcontractor_name: el.subcontractor_name.value.trim(),
    trade_description: el.trade_description.value, contract_amount: String(el.contract_amount.value).replace(/[$,\s]/g, "") };
  if (el.retainage_pct.value !== "") body.retainage_pct = el.retainage_pct.value;
  try {
    const s = await api("/v1/subcontracts", { method: "POST", headers: JH, body: JSON.stringify(body) });
    toast(`Sub PO created: ${s.subcontractor_name} ${usd(s.contract_amount)} (${s.retainage_pct}% retainage)`);
    ["subcontractor_name", "trade_description", "contract_amount", "retainage_pct"].forEach(n => (el[n].value = ""));
    await Promise.all([renderCos(), renderCosting()]);
  } catch (err) { fail(err); }
});
$("#drawForm").addEventListener("input", drawCalc);
$("#drawForm").addEventListener("submit", async e => {
  e.preventDefault();
  const el = e.target.elements;
  if (!el.subcontract_id.value) return toast("Create a subcontract first", true);
  const body = { gross_amount: String(el.gross_amount.value).replace(/[$,\s]/g, ""), invoice_date: el.invoice_date.value || null, notes: el.notes.value };
  try {
    const d = await api(`/v1/subcontracts/${el.subcontract_id.value}/draws`, { method: "POST", headers: JH, body: JSON.stringify(body) });
    toast(`Draw #${d.draw_number} logged: net ${usd(d.net_payable)} (retainage ${usd(d.retainage_held)})`);
    el.gross_amount.value = ""; el.notes.value = "";
    await Promise.all([renderCos(), renderCosting()]);
  } catch (err) { fail(err); }
});
$("#scoForm").addEventListener("submit", async e => {
  e.preventDefault();
  const el = e.target.elements;
  if (!el.subcontract_id.value) return toast("Create a subcontract first", true);
  const body = { amount: String(el.amount.value).replace(/[$,\s]/g, ""), description: el.description.value.trim() };
  try {
    const c = await api(`/v1/subcontracts/${el.subcontract_id.value}/change-orders`, { method: "POST", headers: JH, body: JSON.stringify(body) });
    toast(`${c.label} saved as pending - ${signed(c.amount)}`);
    el.amount.value = ""; el.description.value = "";
    await renderCos();
  } catch (err) { fail(err); }
});
document.addEventListener("click", async ev => {
  const pdfb = ev.target.closest("#tab-cos [data-pdf]");
  if (pdfb) {
    const w = window.open("", "_blank");
    try { const res = await api(pdfb.dataset.pdf); const url = URL.createObjectURL(await res.blob()); if (w) w.location = url; else window.location = url; }
    catch (err) { if (w) w.close(); fail(err); }
    return;
  }
  const ns = ev.target.closest("[data-newsco]");
  if (ns) { const f = $("#scoForm"); f.elements.subcontract_id.value = ns.dataset.newsco; f.scrollIntoView({ block: "center", behavior: "smooth" }); f.elements.amount.focus(); return; }
  const sb = ev.target.closest("button[data-sco]");
  if (sb) {
    const act = sb.dataset.act;
    let body = {};
    if (act === "approve" && !confirm("Approve this sub change order? Its amount is added to the subcontract.")) return;
    if (act === "void") { const note = prompt("Why is this change void? (optional)"); if (note === null) return; body = { note }; }
    sb.disabled = true;
    try { await api(`/v1/sub-change-orders/${sb.dataset.sco}/${act}`, { method: "POST", headers: JH, body: JSON.stringify(body) });
      toast(act === "approve" ? "Approved" : "Void"); await Promise.all([renderCos(), renderCosting()]); }
    catch (err) { fail(err); sb.disabled = false; }
    return;
  }
  const nd = ev.target.closest("[data-newdraw]");
  if (nd) { const f = $("#drawForm"); f.elements.subcontract_id.value = nd.dataset.newdraw; drawCalc(); f.elements.gross_amount.focus(); return; }
  const b = ev.target.closest("button[data-co], button[data-draw]");
  if (!b) return;
  const isCo = !!b.dataset.co, st = b.dataset.st;
  let note = null;
  if (st === "rejected" || st === "flagged") { note = prompt(st === "rejected" ? "Reason for rejecting (optional)" : "Why is this draw flagged? (e.g. missing lien waiver)"); if (note === null) return; }
  if (st === "approved" && isCo && !confirm("Approve this change order? It updates the revised contract, MS tax and budget and can't be undone.")) return;
  b.disabled = true;
  const url = isCo ? `/v1/change-orders/${b.dataset.co}/status` : `/v1/draws/${b.dataset.draw}/status`;
  const body = isCo ? { status: st, approved_by: S.name || "Office", note } : { status: st, reviewed_by: S.name || "Office", note };
  try {
    await api(url, { method: "POST", headers: JH, body: JSON.stringify(body) });
    toast(STL[st]); await Promise.all([renderCos(), renderCosting()]);
  } catch (e) {
    // Phase 18 (v8.3.0): compliance payment hold (409) - show the hold reasons; the Owner may override (audited)
    let hold = null;
    try { const j = JSON.parse(e.message); if (j && j.code === "compliance_hold") hold = j; } catch (_) {}
    if (!isCo && hold) {
      const list = (hold.hold_reasons || []).map(r => "\u2022 " + r).join("\n");
      const isOwner = !!(S.me && S.me.role === "owner");
      if (isOwner && hold.can_override !== false) {
        if (confirm("PAYMENT HOLD - " + hold.subcontractor_name + "\n\n" + list + "\n\nAs Owner you can override this hold. The override is written to the audit log. Override and continue?")) {
          const why = prompt("Reason for overriding the compliance hold (saved to the audit log)", "");
          if (why !== null) {
            try {
              await api(url, { method: "POST", headers: JH, body: JSON.stringify({ ...body, override_hold: true, override_reason: why }) });
              toast(STL[st] + " (compliance hold overridden)"); await Promise.all([renderCos(), renderCosting()]); return;
            } catch (e2) { fail(e2); }
          }
        }
      } else {
        alert("PAYMENT HOLD - " + hold.subcontractor_name + "\n\n" + list + "\n\nFix it in Accounting > Compliance & Waivers, or ask the Owner to override.");
      }
      b.disabled = false; return;
    }
    fail(e); b.disabled = false;
  }
});
