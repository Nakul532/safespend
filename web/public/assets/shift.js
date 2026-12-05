import { api, esc, fmt } from "/assets/common.js";

const S = { seed: "daily", data: null, sel: 0, opened: [], decided: {}, cur: {}, details: {}, t0: 0, left: 0, timer: null, relaxed: false, over: false };
const main = document.getElementById("main");

// Display only: "agent_28" reads as "Agent 28". The underlying IDs are unchanged.
const human = (t) => String(t ?? "").replace(/\bagent_0*(\d+)\b/g, "Agent $1");
const cap = (t) => t ? t[0].toUpperCase() + t.slice(1) : t;

function intro() {
  main.innerHTML = `<section style="padding:72px 0 40px;max-width:820px">
    <p class="eyebrow lime">02 · Analyst shift</p><h1 style="font-size:80px">Three minutes. Fifteen reviews.</h1>
    <p class="lead" style="margin-top:24px">Sixty alerts are waiting, grouped into cases: one case per agent, merchant or team. Some are laundering; most are agents doing their jobs. Opening a case uses one review and shows every alert in it, with the evidence and the AI investigator's note. Escalate each alert that looks like laundering; clear the rest.</p>
    <p class="muted">Score: laundering caught, false alarms (each costs $50.00 of analyst time, an assumption), and money recovered by holding the agent early. At the end you'll see how SafeSpend's own ranked queue did with the same 15 reviews.</p>
    <label class="chk" style="margin-top:20px"><input type="checkbox" id="relaxed"> <span>Relaxed mode: no timer</span></label>
    <div class="actions" style="margin-top:20px"><button class="btn btn-p btn-lg full-m" id="start-daily">Start today's shift <span aria-hidden="true">→</span></button><button class="btn btn-s btn-lg full-m" id="start-practice">Practice shift</button></div>
  </section>`;
  document.getElementById("start-daily").onclick = () => start("daily");
  document.getElementById("start-practice").onclick = () => start(String(1 + Math.floor(Math.random() * 1e6)));
}

async function start(seed) {
  S.relaxed = document.getElementById("relaxed").checked; S.seed = seed;
  const d = await api(`/api/shift?seed=${encodeURIComponent(seed)}`);
  if (d.error) { main.innerHTML = `<p class="banner err">${esc(d.error)}</p>`; return; }
  d.byId = Object.fromEntries(d.alerts.map((a) => [a.id, a]));
  Object.assign(S, { data: d, sel: 0, opened: [], decided: {}, cur: {}, details: {}, over: false, left: d.seconds });
  render();
  if (!S.relaxed) {
    S.t0 = Date.now();
    S.timer = setInterval(() => {
      if (document.hidden) { S.t0 += 1000; return; }  // pauses while the tab is hidden
      S.left = Math.max(0, S.data.seconds - Math.floor((Date.now() - S.t0) / 1000));
      const el = document.getElementById("clock"); if (el) el.textContent = clock();
      if (S.left === 0) finish();
    }, 1000);
  }
}

const clock = () => S.relaxed ? "No timer" : `${Math.floor(S.left / 60)}:${String(S.left % 60).padStart(2, "0")}`;
const used = () => S.opened.length;

function hud() {
  const esc_n = Object.values(S.decided).filter((x) => x === "escalate").length;
  return `<div class="hud" aria-live="polite">
    <div><span class="k">${S.relaxed ? "Pace" : "Time left"}</span><span class="n" id="clock">${clock()}</span></div>
    <div><span class="k">Cases opened</span><span class="n">${used()} / ${S.data.budget}</span></div>
    <div><span class="k">Escalated</span><span class="n" style="color:var(--lime)">${esc_n}</span></div>
    <button class="btn btn-s end" id="end" style="min-height:44px">End shift</button></div>`;
}

const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
const caseOf = () => S.data.cases[S.sel];
const alertsOf = (c) => c.alerts.map((id) => S.data.byId[id]);
const kind = (c) => c.subject_type === "merchant" ? "Merchant" : c.subject_type === "owner" ? "Team" : "Agent";
const rules = (c) => cap([...new Set(alertsOf(c).map((a) => a.rule))].join(", "));
const curAlert = (c) => S.data.byId[S.cur[c.id] || c.alerts[0]];

function queue() {
  return `<div class="queue"><div class="qh label" style="margin:0"><span>${S.data.cases.length} cases · ${S.data.alerts.length} alerts, oldest first</span><span>Total</span></div><ul>
    ${S.data.cases.map((c, i) => {
      const open = S.opened.includes(c.id), n = c.alerts.filter((id) => S.decided[id]).length;
      const pill = open ? `<span class="pill">${n === c.alerts.length ? "DONE" : n ? `${n}/${c.alerts.length} DECIDED` : "OPEN"}</span>` : "";
      return `<li><button class="qrow${open ? " done" : ""}" data-i="${i}" aria-current="${i === S.sel}">
        <span style="min-width:0"><b>${esc(human(c.subject))}${pill}</b><span class="sub">${plural(c.alerts.length, "alert")} · ${esc(rules(c))}</span></span>
        <span><span class="amt">${fmt(c.total)}</span><span class="sev">risk ${c.severity}</span></span></button></li>`;
    }).join("")}</ul></div>`;
}

function caseHead(c, kicker) {
  return `<div class="alert-h" style="display:flex;flex-wrap:wrap;justify-content:space-between;gap:12px">
      <div style="min-width:0"><p class="eyebrow" style="color:var(--held);margin:0">${kicker}</p><h1>${esc(human(c.subject))}</h1></div>
      <div class="alert-amt"><div class="a">${fmt(c.total)}</div><div class="muted">${plural(c.alerts.length, "alert")} · ${plural(c.payments, "payment")}</div></div></div>`;
}

function detail() {
  const c = caseOf();
  if (!S.opened.includes(c.id)) {
    const out = used() >= S.data.budget;
    return `<div class="card">${caseHead(c, `${kind(c)} case ${esc(c.id)} · highest risk ${c.severity} of 10 · not opened`)}
      <ul class="case-list">${alertsOf(c).map((a) => `<li><b>${esc(cap(a.rule))}</b> <span class="muted">· risk ${a.severity} · ${fmt(a.total)}</span><br><span style="color:var(--ink-2)">${esc(human(a.explanation))}</span></li>`).join("")}</ul>
      <button class="btn btn-p btn-lg" id="open" style="margin-top:20px" ${out ? "disabled" : ""}>Open case · uses 1 of ${S.data.budget - used()} reviews left <kbd>Enter</kbd></button>
      ${out ? '<p class="hint">No reviews left. End the shift to see your score.</p>' : ""}</div>`;
  }
  const a = curAlert(c), many = c.alerts.length > 1;
  const nDecided = c.alerts.filter((id) => S.decided[id]).length;
  const tabs = many ? `<div class="case-tabs" role="group" aria-label="Alerts in this case">${alertsOf(c).map((x) => {
      const dx = S.decided[x.id];
      return `<button class="ctab" data-a="${esc(x.id)}" aria-current="${x.id === a.id}"><b>${esc(cap(x.rule))}</b><span class="mono">${fmt(x.total)} · risk ${x.severity}</span>${dx ? `<span class="pill">${dx === "escalate" ? "ESCALATED" : "CLEARED"}</span>` : ""}</button>`; }).join("")}</div>
      <div class="decide" style="margin-top:14px"><button class="btn btn-s" id="esc-all">Escalate all ${c.alerts.length}</button><button class="btn btn-s" id="clr-all">Clear all ${c.alerts.length}</button><span class="hint" style="margin:0;flex-basis:100%">${nDecided} of ${c.alerts.length} decided · <kbd>N</kbd> next alert</span></div>` : "";
  const top = `<div class="card">${caseHead(c, `${kind(c)} case ${esc(c.id)} · ${plural(c.alerts.length, "alert")} · highest risk ${c.severity} of 10`)}${tabs}</div>`;
  return `<div class="alert-col">${top}${alertDetail(a)}</div>`;
}

function alertDetail(a) {
  const head = (kicker) => `<div style="display:flex;flex-wrap:wrap;justify-content:space-between;gap:12px">
      <div style="min-width:0"><p class="eyebrow" style="color:var(--held);margin:0">${kicker}</p><h2 style="font-size:32px;margin:6px 0 0">${esc(cap(a.rule))}</h2></div>
      <div class="alert-amt"><div class="a" style="font-size:28px">${fmt(a.total)}</div><div class="muted">${plural(a.payments, "payment")}</div></div></div>`;
  const d = S.details[a.id];
  if (!d || d === "loading") return `<div class="card"><p class="muted" style="display:flex;gap:10px;align-items:center;margin:0"><span class="spinner" aria-hidden="true"></span> Loading the evidence and the investigator's note…</p></div>`;
  if (d.error) return `<div class="card">${head(`Alert ${esc(a.id)} · risk ${a.severity} of 10`)}<p class="banner err">${esc(d.error)}</p><button class="btn btn-s" id="retry">Try again</button></div>`;
  const note = d.case_note, ns = note && !note.error ? note.sections : null;
  const cite = (c) => `<button class="cite" data-e="${esc(c)}" aria-label="Show evidence ${esc(c)}">${esc(c)}</button>`;
  const line = (x, max = 99) => `${esc(human(x.text))} ${x.cites.slice(0, max).map(cite).join("")}${x.cites.length > max
    ? `<button class="cite" data-more="1" aria-label="Show all evidence">+${x.cites.length - max} more</button>` : ""}`;
  const sec = (title, items) => items && items.length ? `<h3 class="note-h">${title}</h3><ul class="note">${items.map((x) => `<li>${line(x)}</li>`).join("")}</ul>` : "";
  const kept = ns ? ["why", "open_questions", "actions"].reduce((n, k) => n + (ns[k] || []).length, 0) : 0;
  const nDropped = note && note.dropped ? Object.values(note.dropped).reduce((x, y) => x + y, 0) : 0;
  const summary = ns && ns.summary.length ? line(ns.summary[0], 4) : esc(human(a.explanation));
  const rec = note && !note.error ? note.recommendation : null;
  const dec = S.decided[a.id];
  const undo = dec ? ` <button class="link-btn" id="undo">Change</button>` : "";
  const decideHtml = dec ? `<p class="banner" style="margin:0">You ${dec === "escalate" ? "escalated" : "cleared"} this alert.${undo}</p>`
    : `<button class="btn btn-p btn-lg" id="esc">Escalate <kbd>E</kbd></button><button class="btn btn-s btn-lg" id="clr">Clear <kbd>C</kbd></button>`;
  const noteBody = !note ? '<p class="muted" style="margin:0">The investigator is unavailable right now; decide from the evidence below.</p>'
    : note.error ? '<p class="muted" style="margin:0">The investigator could not draft a note for this alert; decide from the evidence below.</p>'
    : `${!kept ? `<p class="muted">Every line the investigator wrote was removed by the checker (${esc(Object.keys(note.dropped || {}).join(", ") || "no usable lines")}).</p>` : ""}
      ${sec("Why it matters", ns.why)}${sec("Open questions", ns.open_questions)}${sec("Recommended actions", ns.actions)}
      ${nDropped ? `<p class="hint">${nDropped} line${nDropped === 1 ? "" : "s"} removed by the checker: ${esc(Object.entries(note.dropped).map(([k, v]) => `${k} (${v})`).join("; "))}.</p>` : ""}`;
  const packOpen = !ns;  // with no note, the evidence is the main thing to read
  return `<article class="card">${head(`Alert ${esc(a.id)} · risk ${a.severity} of 10`)}
      <p class="summary">${summary}</p>
      ${rec ? `<div style="display:flex;flex-wrap:wrap;align-items:center;gap:8px 14px;margin-top:16px"><span class="rec ${esc(rec)}">Investigator recommends: ${esc(rec.replace("_", " "))}</span>
        ${ns.reason.length ? `<details style="flex-basis:100%"><summary class="link-btn" style="display:inline-flex;align-items:center">Why? +</summary><p style="margin:4px 0 0;color:var(--ink-2)">${line(ns.reason[0], 4)}</p></details>` : ""}</div>` : ""}
      <p class="hint">${ns ? "Summary and basis written by code from the ledger." : "Summary: the rule's explanation, computed by code."}</p>
      <div class="decide">${decideHtml}</div>
    </article>
    <article class="card"><h2 style="font-size:24px;margin:0">AI investigator's note</h2>
      <p class="hint" style="margin:4px 0 0">Written by the model, then checked line by line against the evidence. Figures come from the evidence, not the model.</p>${noteBody}</article>
    <details class="fold" id="pack-fold"${packOpen ? " open" : ""}><summary>Evidence <span class="muted">${d.pack.length} lines computed from the ledger</span></summary><div class="body">
      <ol class="pack" id="pack">${d.pack.map((f) => `<li data-e="${esc(f.id)}"><span class="mono">${esc(f.id)}</span><span>${esc(human(f.text))}</span></li>`).join("")}</ol></div></details>
    <details class="fold" id="tx-fold"><summary>Payments <span class="muted">${d.transactions.length === a.payments ? `all ${a.payments} shown` : `${d.transactions.length} of ${a.payments} shown`}</span></summary><div class="body">
      <div class="tablewrap"><table class="t stack" id="txns"><thead><tr><th>Time (UTC)</th><th>Payment</th><th>Agent</th><th>Merchant</th><th class="n">Amount</th></tr></thead><tbody>
      ${d.transactions.map((t) => `<tr data-id="${t.id}"><td class="mono" data-label="Time (UTC)">${t.at.slice(5, 16).replace("T", " ")}</td><td class="mono" data-label="Payment">${t.id}</td><td data-label="Agent">${esc(human(t.agent))}</td>
        <td data-label="Merchant"><span>${esc(t.merchant)} <span class="muted">· ${esc(t.category)}${t.trusted ? "" : " · untrusted"}</span></span></td><td class="n" data-label="Amount">${fmt(t.amount)}</td></tr>`).join("")}</tbody></table></div></div></details>`;
}

function render() {
  if (S.over) return;
  main.innerHTML = hud() + `<div class="layout"><section aria-label="Queue">${queue()}</section><section id="detail" aria-label="Alert">${detail()}</section></div>`;
  main.querySelectorAll("button[data-i]").forEach((b) => b.onclick = () => { S.sel = +b.dataset.i; render(); });
  document.getElementById("open")?.addEventListener("click", openSel);
  main.querySelectorAll("button[data-a]").forEach((b) => b.onclick = () => { S.cur[caseOf().id] = b.dataset.a; load(b.dataset.a); render(); });
  document.getElementById("esc-all")?.addEventListener("click", () => decideAll("escalate"));
  document.getElementById("clr-all")?.addEventListener("click", () => decideAll("clear"));
  document.getElementById("undo")?.addEventListener("click", () => { delete S.decided[curAlert(caseOf()).id]; render(); });
  document.getElementById("retry")?.addEventListener("click", () => { const id = curAlert(caseOf()).id; delete S.details[id]; load(id); });
  document.getElementById("esc")?.addEventListener("click", () => decide("escalate"));
  document.getElementById("clr")?.addEventListener("click", () => decide("clear"));
  document.getElementById("end").onclick = finish;
  main.querySelectorAll(".cite[data-more]").forEach((b) => b.onclick = () => {
    const f = document.getElementById("pack-fold"); f?.setAttribute("open", ""); f?.scrollIntoView({ block: "start", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  });
  main.querySelectorAll(".cite[data-e]").forEach((b) => b.onclick = () => {
    const f = (S.details[curAlert(caseOf()).id]?.pack || []).find((x) => x.id === b.dataset.e);
    const ids = new Set(f ? f.txns : []);
    document.getElementById("pack-fold")?.setAttribute("open", "");
    if (ids.size) document.getElementById("tx-fold")?.setAttribute("open", "");
    main.querySelectorAll("#pack li").forEach((li) => li.classList.toggle("hl", li.dataset.e === b.dataset.e));
    main.querySelectorAll("#txns tr").forEach((r) => r.classList.toggle("hl", ids.has(r.dataset.id)));
    main.querySelector(`#pack li[data-e="${b.dataset.e}"]`)?.scrollIntoView({ block: "center", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  });
}

function openSel() {
  const c = caseOf();
  if (S.opened.includes(c.id) || used() >= S.data.budget) return;
  S.opened.push(c.id); load(curAlert(c).id); render();
}

async function load(id) {
  if (S.details[id]) return;
  S.details[id] = "loading";
  const d = await api("/api/shift/open", { seed: S.seed, alert_id: id });
  S.details[id] = d;
  if (!S.over) render();
}

function decide(x) {
  const c = caseOf(); if (!S.opened.includes(c.id)) return;
  S.decided[curAlert(c).id] = x;
  const next = c.alerts.find((id) => !S.decided[id]);  // move to the next undecided alert in the case
  if (next) { S.cur[c.id] = next; load(next); }
  render();
}

function decideAll(x) { const c = caseOf(); if (S.opened.includes(c.id)) { c.alerts.forEach((id) => S.decided[id] = x); render(); } }

function nextAlert() {
  const c = caseOf(); if (!S.opened.includes(c.id) || c.alerts.length < 2) return;
  const id = c.alerts[(c.alerts.indexOf(curAlert(c).id) + 1) % c.alerts.length];
  S.cur[c.id] = id; load(id); render();
}

async function finish() {
  if (S.over) return; S.over = true; clearInterval(S.timer);
  const escd = Object.entries(S.decided).filter(([, v]) => v === "escalate").map(([k]) => k);
  const r = await api("/api/shift/score", { seed: S.seed, opened: S.opened, escalated: escd });
  const byId = S.data.byId, byCase = Object.fromEntries(S.data.cases.map((c) => [c.id, c]));
  const row = (label, s) => `<tr><td data-label="">${label}</td><td class="n" data-label="Laundering caught">${fmt(s.caught_micros)}</td><td class="n" data-label="False alarms">${s.false_alarms}</td><td class="n" data-label="Money recovered">${fmt(s.recovered_micros)}</td><td class="n" data-label="Score"><strong>${fmt(s.score_micros)}</strong></td></tr>`;
  const yours = S.opened.flatMap((cid) => byCase[cid].alerts).map((id) => { const t = r.truth[id], a = byId[id], d = S.decided[id] || "not decided (counts as cleared)";
    const right = (t.laundering && d === "escalate") || (!t.laundering && d !== "escalate");
    return `<tr><td data-label="Alert">${esc(human(a.subject))} · ${esc(cap(a.rule))}</td><td data-label="You">${d}</td><td data-label="Truth">${t.laundering ? `laundering (${esc(t.patterns.join(", "))})` : "benign"}</td><td data-label="Right?">${right ? "✓ right" : "✗ wrong"}</td></tr>`; }).join("");
  main.innerHTML = `<section style="padding:56px 0 24px">
    <p class="eyebrow">End of shift · seed ${esc(String(r.truth ? S.data.seed : ""))}</p>
    <h1 style="font-size:72px">You caught <span style="color:var(--lime)">${fmt(r.you.caught_micros)}</span> of laundering.</h1>
    <div class="tablewrap"><table class="t stack"><thead><tr><th>With ${S.data.budget} case reviews</th><th class="n">Laundering caught</th><th class="n">False alarms</th><th class="n">Money recovered</th><th class="n">Score</th></tr></thead>
      <tbody>${row("You", r.you)}${row("SafeSpend's ranked queue (its top alerts by severity, then amount)", r.engine_ranked)}${row("Best possible picks", r.best)}</tbody></table></div>
    <p class="hint">${esc(r.penalty_note)} Money recovered = later laundering payments by the same agents, stopped because escalation holds the agent.</p>
    <p><strong>Laundering in cases you didn't open:</strong> ${fmt(r.you.missed_in_queue_micros)} · <strong>Laundering no rule alerted on</strong> (mostly a slow drip kept under the structuring band): ${fmt(r.you.never_alerted_micros)}</p>
    <div class="why approved"><p><strong>The lesson from the IBM benchmark:</strong> with a limited review budget, ranking matters more than catching everything. On IBM HI-Small, SafeSpend's ranked rules found about ten times more laundering than an amount threshold at 50 reviews a day.</p></div>
    <h3 style="margin-top:16px">Your reviews</h3><div class="tablewrap"><table class="t stack"><thead><tr><th>Alert</th><th>You</th><th>Truth</th><th></th></tr></thead><tbody>${yours || '<tr><td colspan="4">You opened no cases.</td></tr>'}</tbody></table></div>
    <div class="actions" style="margin-top:16px"><button class="btn btn-p" id="again">Play a practice shift</button><a class="btn btn-s" href="/pro#ibm">See the IBM results</a></div></section>`;
  document.getElementById("again").onclick = () => { intro(); };
}

addEventListener("keydown", (e) => {
  if (!S.data || S.over || e.target.matches?.("input, textarea")) return;
  const k = e.key.toLowerCase();
  if (k === "j") { S.sel = Math.min(S.data.cases.length - 1, S.sel + 1); render(); }
  else if (k === "k") { S.sel = Math.max(0, S.sel - 1); render(); }
  else if (k === "enter") openSel();
  else if (k === "e") decide("escalate");
  else if (k === "c") decide("clear");
  else if (k === "n") nextAlert();
});
intro();
