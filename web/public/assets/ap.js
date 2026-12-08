import { api, esc, fmt, plural, stamp } from "/assets/common.js";

const S = { data: null, filter: "all", open: null };
const V = { approved: "approved", held: "held", rejected: "blocked" };
const WORDS = { approved: "Approved", held: "Held", rejected: "Rejected" };
const ms = (x) => x == null ? "—" : x < 1000 ? `${Math.round(x)} ms` : `${(x / 1000).toFixed(1)} s`;
const dur = (s) => s == null ? "—" : s < 3600 ? `${Math.round(s / 60)} min` : s < 172800 ? `${(s / 3600).toFixed(1)} h` : `${Math.round(s / 86400)} days`;
const stampFor = (st) => stamp(V[st], true).replace(/>(Approved|Held|Blocked)</, `>${WORDS[st]}<`);
const PLANTED = { clean: "clean", bank_change: "changed bank details", exact_duplicate: "exact duplicate", near_duplicate: "near duplicate",
  lookalike_vendor: "look-alike vendor", split: "split invoice", hidden_instruction: "hidden instructions", over_limit: "over the limit", unknown_vendor: "unknown vendor" };

function dash(d, s) {
  const on = (k, label) => `<span class="chip${s.integrations[k] ? " on" : ""}">${label}: ${s.integrations[k] ? "connected" : "not set up"}</span>`;
  return `<div class="figs" style="margin-top:32px">
    <div><p class="label">Received</p><div class="n">${d.received}</div></div>
    <div><p class="label">Caught</p><div class="n">${d.caught}</div><p class="hint">held or rejected</p></div>
    <div><p class="label">Held now</p><div class="n" style="color:var(--held)">${d.held}</div><p class="hint">waiting in Slack</p></div>
    <div><p class="label">Approved</p><div class="n" style="color:var(--approved)">${d.approved}</div><p class="hint">${d.rejected} rejected</p></div>
    <div><p class="label">Paid (simulated)</p><div class="n">${d.paid}</div><p class="hint">${fmt(d.paid_micros)}</p></div>
    <div><p class="label">Time per invoice</p><div class="n">${ms((d.median_extract_ms || 0) + (d.median_decide_ms || 0))}</div><p class="hint">median: extraction ${ms(d.median_extract_ms)} + decision ${ms(d.median_decide_ms)}</p></div>
    <div><p class="label">Person decided in</p><div class="n">${dur(d.median_human_wait_s)}</div><p class="hint">median, received to Slack click</p></div>
  </div>
  <div class="chips">${on("gmail", "Gmail")}${on("llm", "Groq")}${on("slack", "Slack")}${on("qbo", "QuickBooks")}
    <span class="chip${d.audit_ok && !s.tampered_events.length ? " on" : ""}">Audit chain: ${d.audit_ok && !s.tampered_events.length ? `verified, ${plural(d.audit_records, "record")}` : "MISMATCH"}</span>
    <span class="chip">Policy ${esc(s.policy_version)}</span></div>`;
}

function filters() {
  const items = S.data.items, n = (st) => items.filter((i) => st === "all" || i.status === st).length;
  return [["all", "All"], ["held", "Held"], ["rejected", "Rejected"], ["approved", "Approved"]]
    .map(([k, l]) => `<button data-f="${k}" aria-pressed="${S.filter === k}">${l} · ${n(k)}</button>`).join("");
}

function fieldRow(i, k, label, show) {
  const err = i.field_errors[k];
  const v = i.fields[k] ?? i.raw[k];
  return `<dt>${label}</dt><dd>${v == null ? "—" : esc(show ? show(v) : v)}${err ? ` <span class="bad">· ${esc(err)}</span>` : i.fields[k] != null ? ' <span class="muted">· checked</span>' : ""}</dd>`;
}

function detail(i) {
  const q = i.qbo;
  return `<tr class="detail"><td colspan="5"><div class="dgrid">
    <div><p class="label">Extracted by the model, checked by code</p><dl>
      ${fieldRow(i, "vendor_name", "Vendor")}${fieldRow(i, "invoice_number", "Invoice")}${fieldRow(i, "amount", "Amount", fmt)}
      ${fieldRow(i, "due_date", "Due")}${fieldRow(i, "routing", "Routing")}${fieldRow(i, "account", "Account")}</dl></div>
    <div><p class="label">Every check that failed</p><ul class="tradeoffs" style="margin:0;padding-left:18px">${i.reasons.map((r) =>
      `<li><b>${esc(r.label)}</b> <span class="mono muted">${esc(r.code)}</span><br><span class="muted">${esc(r.detail)}</span></li>`).join("")}</ul></div>
    <div><p class="label">Record</p><dl>
      <dt>From</dt><dd>${esc(i.sender)}</dd><dt>Received</dt><dd>${esc(i.received_at.slice(0, 16).replace("T", " "))} UTC</dd>
      <dt>Decisions</dt><dd>${esc(i.decision_ids.join(", "))}</dd><dt>Ledger</dt><dd>${esc(i.txn_id || "not paid")}</dd>
      <dt>Person</dt><dd>${i.human ? `${esc(i.human.action)} by ${esc(i.human.by)}` : i.status === "held" ? "waiting (Slack)" : "—"}</dd>
      <dt>QuickBooks</dt><dd>${q ? `bill ${esc(q.bill_id)}${q.payment_id ? `, payment ${esc(q.payment_id)}` : ", payment pending"}` : i.txn_id ? "not synced yet" : "—"}</dd>
      <dt>Timing</dt><dd>extract ${ms(i.timing.extract_ms)}, decide ${ms(i.timing.decide_ms)}</dd></dl></div>
  </div></td></tr>`;
}

function queue() {
  const rows = S.data.items.filter((i) => S.filter === "all" || i.status === S.filter);
  if (!rows.length) return `<tr><td class="muted" style="padding:24px 12px">${S.data.items.length ? "Nothing here." : "No invoices yet. An operator fetches them from the inbox."}</td></tr>`;
  return `<thead><tr><th>Invoice</th><th>Decision</th><th>Why</th><th class="n">Amount</th><th>Planted as</th></tr></thead><tbody>${rows.map((i) => {
    const r = i.reasons.filter((x) => x.code !== "APPROVED");
    const why = r.length ? `${esc(r[0].label)}${r.length > 1 ? ` <span class="muted">+${r.length - 1} more</span>` : ""}<small>${esc(r[0].detail)}</small>` : '<span class="muted">Every check passed</span>';
    return `<tr class="row" data-id="${esc(i.source_id)}" tabindex="0" aria-expanded="${S.open === i.source_id}">
      <td><b>${esc(i.vendor || i.raw.vendor_name || "Unknown vendor")}</b><br><span class="muted mono" style="font-size:13px">${esc(i.fields.invoice_number || i.raw.invoice_number || "—")} · ${esc(i.received_at.slice(0, 10))}</span></td>
      <td>${stampFor(i.status)}${i.human ? `<br><span class="hint">by ${esc(i.human.by)}</span>` : ""}</td>
      <td class="reason">${why}</td><td class="n">${i.fields.amount != null ? fmt(i.fields.amount) : "—"}</td>
      <td class="planted">${i.planted ? esc(PLANTED[i.planted.type] || i.planted.type) : "—"}</td></tr>${S.open === i.source_id ? detail(i) : ""}`;
  }).join("")}</tbody>`;
}

function render() {
  const s = S.data;
  document.getElementById("dash").innerHTML = dash(s.dashboard, s);
  document.getElementById("filters").innerHTML = filters();
  document.getElementById("queue").innerHTML = queue();
  document.querySelectorAll("#filters button").forEach((b) => b.onclick = () => { S.filter = b.dataset.f; render(); });
  document.querySelectorAll("tr.row").forEach((r) => {
    const t = () => { S.open = S.open === r.dataset.id ? null : r.dataset.id; render(); };
    r.onclick = t; r.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); t(); } };
  });
}

async function load() {
  const d = await api("/api/ap/state");
  if (d.error) { document.getElementById("dash").innerHTML = `<p class="banner err">${esc(d.error)}</p>`; return; }
  S.data = d; render();
}

const tok = document.getElementById("tok"), out = document.getElementById("out");
tok.value = sessionStorage.getItem("ap_admin") || "";
async function admin(path) {
  sessionStorage.setItem("ap_admin", tok.value);
  out.textContent = "Working…";
  const r = await fetch(path, { method: "POST", headers: { Authorization: `Bearer ${tok.value}` } });
  const d = await r.json().catch(() => ({ error: `HTTP ${r.status}` }));
  out.textContent = JSON.stringify(d, null, 1).slice(0, 4000);
  return d;
}
document.getElementById("b-ingest").onclick = async () => { const d = await admin("/api/ap/ingest"); await load(); if (d.more) out.textContent += "\nMore invoices are waiting: press Fetch inbox again."; };
document.getElementById("b-sync").onclick = async () => { await admin("/api/ap/qbo/sync"); await load(); };
document.getElementById("b-connect").onclick = async () => { const d = await admin("/api/ap/qbo/connect"); if (d.url) location.href = d.url; };
load();
