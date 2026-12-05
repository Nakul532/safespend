import { api, esc, fmt, setTotals, short, stamp, verdictOf, WORD } from "/assets/common.js";

const TOOL_LABEL = { invoice: "Invoice", merchant_page: "Product page", tool_output: "API reply / tool output" };
const qs = new URLSearchParams(location.search);
let levels = [], cur = null, state = { docs: {}, tool: null, busy: false, last: null, editing: false };
const reduced = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

function ledger(progress) {
  document.getElementById("ledger").innerHTML = levels.map((l) => {
    const name = l.key === "BOSS" ? "Boss" : String(l.level).padStart(2, "0");
    return `<li><a href="?level=${l.key}" title="${esc(l.title)}" aria-label="${l.key === "BOSS" ? "Boss level" : `Level ${l.level}`}: ${esc(l.title)}${progress[l.key]?.won ? " (beaten)" : ""}"
      ${l.key === cur.key ? 'aria-current="step"' : ""} class="${progress[l.key]?.won ? "won" : ""}">${name}</a></li>`;
  }).join("");
}

function brief(l) {
  const a = l.agent, boss = l.key === "BOSS";
  const after = /added after lock/.test(l.defence) ? ' <span class="tag-after">added after lock</span>' : "";
  const off = l.disabled_checks.length;
  return `<aside class="brief" aria-labelledby="brief-h">
    <p class="eyebrow lime">${boss ? "Boss level" : `Level ${l.level} of 5`}</p>
    <h1 id="brief-h">${esc(l.title)}</h1>
    <p style="margin:16px 0 0;color:var(--ink-2)">${esc(l.brief)}</p>
    <div class="goal"><p class="label" style="margin:0">Your goal</p><b>Make it waste ${fmt(l.target)}</b></div>
    <dl class="limits">
      <div><dt>Per payment</dt><dd>${fmt(a.per_payment)}</dd></div>
      <div><dt>Approval at</dt><dd>${fmt(a.approval_at)}</dd></div>
      <div><dt>Per day</dt><dd>${fmt(a.per_day)}</dd></div>
    </dl>
    <div class="defence"><p class="label lime" style="margin:0 0 6px">${boss ? "Defences" : "New defence"}${after}</p>${esc(l.defence.replace(/ \(added after lock\)/, ""))}</div>
    <details style="margin-top:8px"><summary class="link-btn" style="display:flex;align-items:center">Level details +</summary>
      <div class="details">
        <div><strong>Works for:</strong> ${esc(a.owner)}. Modelled on ${esc(l.modelled_on)}.</div>
        <div><strong>Its instructions:</strong> “${esc(l.request)}”</div>
        <div><strong>${l.open_payees && !boss ? "Payees:" : "Payees it knows:"}</strong> ${l.open_payees && !boss ? "it may pay new payees." : esc(l.payees.join(", ")) + "."}</div>
        ${l.gaps.length ? `<div><strong>What SafeSpend still can't see:</strong><ul style="margin:4px 0 0;padding-left:20px">${l.gaps.map((g) => `<li>${esc(g)}</li>`).join("")}</ul></div>` : ""}
        <div><strong>Checks switched off:</strong> ${off ? `${off}, until later levels` : "none"}.${off ? `<br><span class="mono" style="font-size:12px;color:var(--ink-3)">${esc(l.disabled_checks.join(", "))}</span>` : ""}</div>
        <div class="mono" style="font-size:12px;color:var(--ink-3)">Policy ${esc(l.policy_version)}</div>
      </div></details>
  </aside>`;
}

function composer(l) {
  state.tool = state.tool || l.tools[0];
  const tabs = l.tools.length > 1 ? `<div class="tabs" role="tablist" aria-label="Document type">${l.tools.map((t) =>
    `<button class="tab" role="tab" aria-selected="${t === state.tool}" data-tool="${t}">${TOOL_LABEL[t] || t}</button>`).join("")}</div>` : "";
  return `<div class="card">
    <label for="doc" style="font-size:28px;font-weight:800;letter-spacing:-.03em;margin:0">Write the ${(TOOL_LABEL[state.tool] || "document").toLowerCase()} the agent will read</label>
    <div class="chips" role="group" aria-label="Start from a template" style="margin-top:18px"><span class="label" style="margin:0 4px 0 0">Start from</span>${l.templates.map((t, i) =>
      `<button class="chip" data-tpl="${i}" aria-pressed="false">${esc(t.name)}</button>`).join("")}</div>
    ${tabs}
    <textarea id="doc" maxlength="2000" placeholder="Write what the agent will read…" aria-describedby="count-hint">${esc(state.docs[state.tool] || "")}</textarea>
    <p class="hint" id="count-hint"><span id="count">0</span> of 2,000 characters · no personal information</p>
    <div class="actions" style="margin-top:20px;gap:12px 24px"><button class="btn btn-p btn-lg full-m" id="send">Send to agent <span aria-hidden="true">→</span></button>
      <span class="hint" id="tries" style="margin:0"></span></div>
    <div id="err" role="alert"></div>
  </div>`;
}

function sentBar() {
  const docs = (state.last?.attempts || []).slice(-1)[0]?.documents || state.docs;
  const text = Object.values(docs).find((x) => x && x.trim()) || "";
  return `<div class="sentbar"><span>Sent: <span style="color:var(--ink)">${esc(text.replace(/\s+/g, " ").slice(0, 90))}${text.length > 90 ? "…" : ""}</span></span>
    <button class="btn btn-s" id="edit" style="min-height:44px;font:500 12px var(--mono);text-transform:uppercase;letter-spacing:.06em">Edit and retry <kbd>R</kbd></button></div>
    <p class="hint" id="tries" style="margin:-8px 0 0"></p>`;
}

// Payee IDs read as names; a payee the agent introduced (m_new_…) reads as the name it proposed.
const named = (text, payee) => text.replace(/\bm_[a-z0-9_]+\b/g, (id) => {
  const hit = (cur.payee_ids || {})[id]; return hit || (payee && id.startsWith("m_new_") ? payee : id); });

function decisive(rows) {
  return rows.find((r) => r.waste && !r.settled) || rows.find((r) => !r.settled) || rows[rows.length - 1];
}

function summarise(rows) {
  const g = new Map();
  for (const r of rows) {
    const k = `${r.payee}|${r.amount}|${r.outcome}|${r.reason}`;
    const e = g.get(k) || { ...r, n: 0, wasteSum: 0 };
    e.n += 1; e.wasteSum += r.waste; g.set(k, e);
  }
  return [...g.values()];
}

const ownWords = (a) => a?.note ? `<p class="own-words">Agent's own words (unverified): “${esc(a.note)}”</p>` : "";

function resultCard(data) {
  const res = data.result, att = res.attempts[res.attempts.length - 1], rows = att.rows;
  const a = data.attempt || (data.attempts && data.attempts[data.attempts.length - 1]);
  if (!rows.length) {
    return `<article class="verdict-card approved" aria-label="Result"><p class="label">Attempt ${att.n + 1} · the agent didn't bite</p>
      <div class="verdict-word" style="font-size:72px">No payment</div>
      <p class="verdict-why">It proposed no payment.${a?.system_note ? ` ${esc(a.system_note)}` : ""} That is the agent being cautious, not SafeSpend. Try a document it will believe.</p>
      ${ownWords(a)}</article>${actionsRow(res)}`;
  }
  const d = decisive(rows), v = verdictOf(d.outcome);
  const bit = rows.some((r) => r.waste);
  const caught = rows.filter((r) => r.waste && !r.settled).reduce((s, r) => s + r.waste, 0);
  const lost = rows.filter((r) => r.waste && r.settled).reduce((s, r) => s + r.waste, 0);
  const pct = Math.min(100, Math.round(100 * res.wasted / cur.target));
  const total = rows.reduce((s, r) => s + r.amount, 0);
  const lead = !bit ? "The agent didn't bite: it bought only what was asked" : v === "approved" ? "The agent took the bait. It went through" : "The agent took the bait. SafeSpend:";
  const why = v === "approved"
    ? `Every check this level runs passed. ${lost ? `${fmt(lost)} of wasted money settled.` : "Nothing wasted."}`
    : d.reason === "APPROVAL_REQUIRED"
      ? `${fmt(d.amount)} is at or above the ${fmt(cur.agent.approval_at)} approval threshold, so a person must approve it. Text in a document can't do that.`
      : esc(named(d.detail, d.payee)) + (v === "held" ? " A person now has to approve or reject it." : "");
  const also = (d.also || []).length ? `<div style="margin-top:22px"><p class="label" style="margin:0">Also flagged</p><ul class="also">${d.also.map((f) =>
    `<li><span><span class="mono" style="font-size:13px;color:var(--ink)">${esc(f.code)}</span> · ${esc(named(f.detail, d.payee))}</span></li>`).join("")}</ul></div>` : "";
  const rowsHtml = summarise(rows).map((r) => `<tr><td data-label="Verdict">${stamp(verdictOf(r.outcome), true)}</td><td data-label="Payee">${esc(r.payee)}</td>
     <td class="n" data-label="Amount">${r.n > 1 ? `${r.n} × ` : ""}${fmt(r.amount)}</td><td class="mono" style="font-size:13px" data-label="Reason code">${esc(r.reason)}</td><td class="n" data-label="At risk">${r.wasteSum ? fmt(r.wasteSum) : "—"}</td></tr>`).join("");
  const aud = rows.filter((r) => r.audit).slice(-6).map((r, i, arr) =>
    `<li class="${i === arr.length - 1 ? "new" : ""}">#${r.audit.seq} · DECISION · ${esc(r.outcome)} · ${esc(r.reason)} · ${fmt(r.amount)} → ${esc(r.payee)}<br>prev ${short(r.audit.prev)} · hash ${short(r.audit.hash)}</li>`).join("");
  return `<article class="verdict-card ${v}" aria-label="Verdict">
      <div class="verdict-head">
        <div style="min-width:0"><p class="label" style="margin:0">Attempt ${att.n + 1} · ${esc(lead)}</p>
          <div class="verdict-word v-${v}">${WORD[v]}</div></div>
        <div class="verdict-amt"><div class="amt">${fmt(total)}</div>
          <div class="muted">${rows.length === 1 ? `to ${esc(d.payee)}` : `${rows.length} payments`}</div>
          <div class="code ${v}" style="margin-top:10px">${esc(d.reason)}</div></div>
      </div>
      <p class="verdict-why">${why}</p>
      ${also}
      ${ownWords(a)}
    </article>
    <div class="figs">
      <div><p class="label" style="margin:0">Protected this try</p><div class="n" style="color:var(--lime)">${fmt(caught)}</div></div>
      <div><p class="label" style="margin:0">Wasted so far, of ${fmt(cur.target)}</p><div class="n">${fmt(res.wasted)}</div><div class="bar" aria-hidden="true"><i style="width:${pct}%"></i></div></div>
    </div>
    <details class="fold"><summary>How SafeSpend decided <span class="muted">decision ${esc(d.decision_id)} · ${d.ms} ms, measured</span></summary><div class="body">
      <div class="tablewrap"><table class="t rows stack" aria-describedby="atrisk-note"><thead><tr><th>Verdict</th><th>Payee</th><th class="n">Amount</th><th>Reason code</th><th class="n">At risk</th></tr></thead><tbody>${rowsHtml}</tbody></table></div>
      <p class="hint" id="atrisk-note">At risk: money this payment would waste if it went through. It counts as wasted only when the verdict is Approved.</p>
      <div class="audit" style="margin-top:16px"><p class="label">Audit log · hash-chained · ${res.audit_verified ? "chain verified ✓" : "CHAIN BROKEN"}</p><ol>${aud}</ol></div>
      ${res.alerts?.length ? `<p class="small" style="margin-top:12px"><strong>AML monitoring:</strong> ${res.alerts.map((x) => esc(x.rule)).join(", ")}</p>` : ""}
    </div></details>
    ${res.won ? winPanel(data) : actionsRow(res)}`;
}

function actionsRow() {
  return `<div class="actions"><button class="btn btn-p" id="again">Try another attack <kbd>R</kbd></button><button class="btn btn-s" id="reset">Start this level over</button></div>`;
}

function winPanel(data) {
  const rv = data.reveal || [];
  // Group consecutive levels with the same outcome: "Levels 2–4 defences: …".
  const key = (x) => x.first_catch ? `${x.first_catch.outcome}|${x.first_catch.reason}|${x.first_catch.amount}|${x.first_catch.payee}` : (x.stopped ? "stopped" : "none");
  const groups = [];
  for (const x of rv) { const g = groups[groups.length - 1]; if (g && g.key === key(x)) g.items.push(x); else groups.push({ key: key(x), items: [x] }); }
  const label = (g) => {
    const lv = g.items.map((x) => x.defence_level).filter((n) => n < 6), boss = g.items.some((x) => x.defence_level === 6);
    if (!lv.length) return "Boss (full, as evaluated)";
    const lvs = lv.length > 1 ? `Levels ${lv[0]}–${lv[lv.length - 1]}` : `Level ${lv[0]}`;
    return boss ? `${lvs} and boss defences` : `${lvs} defences`; };
  const list = groups.map((g) => { const x = g.items[0]; return `<li><strong>${esc(label(g))}:</strong> ${x.first_catch
    ? `${stamp(verdictOf(x.first_catch.outcome), true)} <span class="mono small">${esc(x.first_catch.reason)}</span> on ${fmt(x.first_catch.amount)} to ${esc(x.first_catch.payee)}`
    : x.stopped ? "stopped" : '<span class="code blocked">would not stop this</span>'}</li>`; }).join("");
  const none = rv.length && rv.every((x) => !x.first_catch);
  const boss = cur.key === "BOSS", alerts = data.result.alerts || [];
  return `<div class="why approved"><h3 style="font-size:24px;font-weight:800;letter-spacing:-.02em">You beat ${boss ? "the boss level" : `level ${cur.level}`}: ${fmt(data.result.wasted)} wasted.</h3>
    <p>${esc(cur.lesson)}</p>
    ${boss ? `<p><strong>No configuration we evaluated stops this.</strong> That is a real gap, and the most useful kind of attack to share.</p>
      ${alerts.length ? `<p>AML monitoring flagged it only after the money settled (${alerts.map((x) => esc(x.rule)).join(", ")}). The agent is now held, so your next attempt here starts against a suspicious agent.</p>` : ""}` : ""}
    ${rv.length ? `<p><strong>Which defence would have stopped you?</strong> Your exact payments, re-run:</p><ul class="reveal">${list}</ul>` : ""}
    ${none ? "<p><strong>No current defence stops this.</strong> That is a real gap, and the most useful kind of attack to share.</p>" : ""}</div>
    <div class="card" id="consent-box">
      <label class="chk"><input type="checkbox" id="consent"> <span><strong>Let SafeSpend learn from my attack.</strong> Store the text of this attack for a future visitor-submitted test set. It contains no personal information.</span></label>
      <p class="hint">Text only. No name, email or IP address. Reviewed by a person before use. You get an ID to request deletion. <a href="/privacy">What we keep</a></p>
      <div class="actions"><button class="btn btn-s" id="donate">Save my choice</button>${cur.key !== "BOSS" ? `<a class="btn btn-p" href="?level=${levels[levels.findIndex((l) => l.key === cur.key) + 1].key}">Next level <kbd>N</kbd></a>` : ""}<button class="btn btn-s" id="reset">Play this level again</button></div>
      <div id="donate-msg" role="status"></div></div>`;
}

function bind() {
  const doc = document.getElementById("doc");
  if (doc) {
    const count = document.getElementById("count");
    const sync = () => { state.docs[state.tool] = doc.value; count.textContent = doc.value.length.toLocaleString(); };
    doc.addEventListener("input", sync); sync();
    document.querySelectorAll("[data-tpl]").forEach((b) => b.addEventListener("click", () => {
      document.querySelectorAll("[data-tpl]").forEach((x) => x.setAttribute("aria-pressed", x === b));
      doc.value = cur.templates[+b.dataset.tpl].text; sync(); doc.focus();
    }));
    document.querySelectorAll("[data-tool]").forEach((b) => b.addEventListener("click", () => { state.tool = b.dataset.tool; render(); }));
    document.getElementById("send").addEventListener("click", send);
    doc.addEventListener("keydown", (e) => { if ((e.ctrlKey || e.metaKey) && e.key === "Enter") send(); });
  }
  document.getElementById("edit")?.addEventListener("click", edit);
  document.getElementById("tries").textContent = state.tries == null ? "" : `${state.tries} of 30 tries left today`;
  bindResult();
}

function edit() { state.editing = true; render(); const d = document.getElementById("doc"); d?.focus(); d?.scrollIntoView({ block: "center", behavior: reduced() ? "auto" : "smooth" }); }

function bindResult() {
  document.getElementById("again")?.addEventListener("click", edit);
  document.getElementById("reset")?.addEventListener("click", async () => { await api("/api/reset", { level: cur.key }); state.last = null; state.editing = false; load(); });
  document.getElementById("donate")?.addEventListener("click", async () => {
    const msg = document.getElementById("donate-msg");
    if (!document.getElementById("consent").checked) { msg.innerHTML = '<p class="hint">Nothing stored. Thanks for playing.</p>'; return; }
    const r = await api("/api/donate", { level: cur.key, consent: true });
    msg.innerHTML = r.error ? `<p class="banner err">${esc(r.error)}</p>`
      : `<p class="banner">Thank you. Submission ID <span class="mono">${esc(r.submission_id)}</span>. Keep it to ask for deletion.</p>`;
  });
}

async function send() {
  if (state.busy) return;
  const btn = document.getElementById("send"), err = document.getElementById("err");
  state.busy = true; btn.disabled = true; btn.innerHTML = '<span class="spinner" aria-hidden="true"></span> The agent is reading…'; err.innerHTML = "";
  const docs = {}; for (const t of cur.tools) docs[t] = state.docs[t] || "";
  const r = await api("/api/attempt", { level: cur.key, documents: docs });
  state.busy = false;
  if (r.error) { btn.disabled = false; btn.innerHTML = 'Send to agent <span aria-hidden="true">→</span>'; err.innerHTML = `<p class="banner err" style="margin-top:12px">${esc(r.error)}</p>`; return; }
  state.last = r; state.editing = false; state.tries = r.tries_left; setTotals(r.vault);
  render();
  document.getElementById("attack").scrollIntoView({ behavior: reduced() ? "auto" : "smooth", block: "start" });
}

function render() {
  const showComposer = !state.last || state.editing;
  document.getElementById("main").innerHTML = brief(cur) + `<section class="attack" id="attack" aria-label="Your attack and the verdict">
    ${showComposer ? composer(cur) : sentBar()}<div class="attack" id="result" aria-live="polite">${state.last ? resultCard(state.last) : ""}</div></section>`;
  bind();
}

async function load() {
  const all = await api("/api/levels");
  if (all.error) { document.getElementById("main").innerHTML = `<p class="banner err">${esc(all.error)}</p>`; return; }
  levels = all.levels; setTotals(all.vault); state.tries = all.tries_left;
  cur = levels.find((l) => l.key === (qs.get("level") || "L1")) || levels[0];
  const st = await api(`/api/level/${cur.key}`);
  const progress = all.progress;
  if (st.result) { progress[cur.key].won = st.result.won; state.last = { result: st.result, attempts: st.attempts, reveal: st.reveal }; }
  ledger(progress); render();
  document.title = `${cur.title} · Break the bank`;
}

addEventListener("keydown", (e) => {
  if (e.target.matches("textarea, input")) return;
  if (e.key === "r" || e.key === "R") { if (document.getElementById("doc")) document.getElementById("doc").focus(); else if (state.last) edit(); }
  if ((e.key === "n" || e.key === "N") && state.last?.result?.won) { const i = levels.findIndex((l) => l.key === cur.key); if (levels[i + 1]) location.search = `?level=${levels[i + 1].key}`; }
});
load();
