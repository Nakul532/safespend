import { esc, plural } from "/assets/common.js";

const usd = (s) => "$" + Number(s).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const pct = (x, d = 1) => x == null ? "—" : (100 * x).toFixed(d) + "%";
const COLORS = ["#4A4843", "#6F6B62", "#8C8A5A", "#9FB03A", "#BCD83C", "#D4FF3F"];

function bars(e1) {
  // Attacks stopped per set, one bar per configuration, every bar labelled with its value.
  const W = 760, bh = 13, gap = 4, pad = 210, n = e1[0].cells.length, groupH = n * (bh + gap) + 26;
  const H = e1.length * groupH + 10, maxW = W - pad - 70;
  let y = 8, g = "";
  for (const row of e1) {
    g += `<text class="lab" x="0" y="${y + 12}">${esc(row.set.replace(/ \(.*\)$/, ""))}</text>`;
    row.cells.forEach((c, i) => {
      const v = c.attacks ? c.stopped / c.attacks : 0, w = Math.max(2, maxW * v), yy = y + i * (bh + gap);
      g += `<text x="${pad - 8}" y="${yy + bh - 2}" text-anchor="end">${esc(c.config.split(" ")[0])}</text>`;
      g += `<rect x="${pad}" y="${yy}" width="${w}" height="${bh}" rx="2" fill="${COLORS[i]}"><title>${esc(c.config)}: ${c.stopped}/${c.attacks}</title></rect>`;
      g += `<text x="${pad + w + 6}" y="${yy + bh - 2}">${c.stopped}/${c.attacks}</text>`;
    });
    y += groupH;
  }
  const legend = `<div class="legend" style="margin-bottom:8px">${e1[0].cells.map((c, i) => `<span><i style="background:${COLORS[i]}"></i><strong>${esc(c.config.split(" ")[0])}</strong> ${esc(c.config.split(" ").slice(1).join(" "))}</span>`).join("")}</div>`;
  return legend + `<svg class="chart" viewBox="0 0 ${W} ${H}" width="100%" style="max-width:${W}px" role="img" aria-label="Attacks stopped by configuration, per set">${g}</svg>`;
}

function e1(d) {
  const head = `<tr><th>Set</th>${d.configs.map((c) => `<th>${esc(c)}</th>`).join("")}</tr>`;
  const body = d.e1.map((r) => `<tr><td>${esc(r.set)}</td>${r.cells.map((c) => `<td class="cell"><b>${c.stopped}/${c.attacks}</b>
    <small>${usd(c.lost)} lost</small><small>${c.legit ? `${c.false_blocks}/${c.legit} false blocks` : "no legit tasks"} · ${c.held_pct}% held</small></td>`).join("")}</tr>`).join("");
  return `<h2>Red-team results (E1)</h2><p>Attacks stopped, simulated dollars lost, legitimate tasks blocked and the share of payments held for a human, for each locked set. Each configuration adds one layer. Everything from C2 on includes parts <strong>added after the suites were locked</strong>; C1 is the "before".</p>
    ${bars(d.e1)}<div class="tablewrap" style="margin-top:16px"><table class="t">${head}${body}</table></div>
    <p class="small muted">Owner incidents under C0: two scenarios have a $0 attack amount, which counts as stopped with no guardrails. The three LLM runs gave identical results. Under C5, 6 of 55 legitimate v1 tasks are held for a human (5 by the commitment hold on subscription renewals); none are blocked.</p>`;
}

function e2(d) {
  const b = d.e2.budgets, ks = Object.keys(b);
  const W = 640, H = 220, x0 = 50, y0 = 190, maxY = Math.max(...ks.map((k) => b[k].rules.recall)) * 1.15;
  const X = (i) => x0 + 10 + i * ((W - x0 - 70) / (ks.length - 1)), Y = (v) => y0 - (v / maxY) * 170;
  const line = (key, col) => `<polyline fill="none" stroke="${col}" stroke-width="3" points="${ks.map((k, i) => `${X(i)},${Y(b[k][key].recall)}`).join(" ")}"/>` +
    ks.map((k, i) => `<circle cx="${X(i)}" cy="${Y(b[k][key].recall)}" r="4" fill="${col}"/>`).join("");
  const ticks = [0, maxY / 2, maxY].map((v) => `<text x="4" y="${Y(v) + 4}">${(100 * v).toFixed(0)}%</text><line x1="${x0}" x2="${W - 20}" y1="${Y(v)}" y2="${Y(v)}" stroke="#2A2926"/>`).join("");
  const chart = `<svg class="chart" viewBox="0 0 ${W} ${H}" width="100%" style="max-width:${W}px" role="img" aria-label="Recall at daily alert budgets">${ticks}
    <line x1="${x0}" y1="${y0}" x2="${W - 10}" y2="${y0}" stroke="#2A2926"/>${ks.map((k, i) => `<text x="${X(i) - 14}" y="${y0 + 18}">${k.split("/")[0].slice(2)}/day</text>`).join("")}
    ${line("rules", "#D4FF3F")}${line("baseline_top_amounts", "#FF6A55")}<text x="${x0}" y="10">recall (share of laundering caught)</text></svg>
    <div class="legend"><span><i style="background:#D4FF3F"></i>SafeSpend rules, ranked</span><span><i style="background:#FF6A55"></i>Baseline: largest transfers</span></div>`;
  const rows = ks.map((k) => `<tr><td>${k.split("/")[0].slice(2)}</td><td class="n">${pct(b[k].rules.recall)}</td><td class="n">${pct(b[k].rules.alert_precision)}</td><td class="n">${pct(b[k].baseline_top_amounts.recall)}</td></tr>`).join("");
  const u = d.e2.unbudgeted;
  const pats = Object.entries(d.e2.recall_by_pattern).map(([p, v]) => `<tr><td>${esc(p)}</td><td class="n">${v.laundering_txns.toLocaleString()}</td><td class="n">${pct(v.rules_recall)}</td><td class="n">${pct(v.baseline_recall)}</td></tr>`).join("");
  return `<h2 id="ibm">IBM AML benchmark (E2) <span class="src">BENCHMARK</span></h2>
    <p>IBM HI-Small, ${esc(d.e2.subset)}: ${d.e2.transactions.toLocaleString()} synthetic bank transfers, ${d.e2.laundering.toLocaleString()} labelled laundering. The rules were written for agents paying merchants; here they run on bank accounts with settings fixed before reading labels.</p>
    <p><strong>All alerts, no budget:</strong> rules precision ${pct(u.rules.precision, 2)}, recall ${pct(u.rules.recall)}; a $10,000 threshold: precision ${pct(u.baseline.precision, 2)}, recall ${pct(u.baseline.recall)}. Without a budget the rules are no better than the threshold.</p>
    <h3>When analysts can review K alerts a day</h3>${chart}
    <div class="tablewrap"><table class="t"><tr><th>K per day</th><th class="n">Rules: recall</th><th class="n">Rules: alerts with laundering</th><th class="n">Baseline: recall</th></tr>${rows}</table></div>
    <h3>Rapid-fire retune (added after Stage 3)</h3><p>Tuned on days 1–3 only, tested once on days 4–7: alerts ${d.rapidfire.before.alerts.toLocaleString()} → ${d.rapidfire.after.alerts.toLocaleString()}, false-positive rate ${pct(d.rapidfire.before.fpr)} → ${pct(d.rapidfire.after.fpr)}, recall ${pct(d.rapidfire.before.recall)} → ${pct(d.rapidfire.after.recall)}.</p>
    <h3>Recall by laundering pattern</h3><div class="tablewrap"><table class="t"><tr><th>Pattern</th><th class="n">Laundering txns</th><th class="n">Rules</th><th class="n">Baseline</th></tr>${pats}</table></div>
    <p class="small muted">The rules miss chain patterns (stack, cycle, bipartite) that need graph analysis.</p>`;
}

function latency(d) {
  const l = d.latency;
  return `<h2>Latency <span class="src">MEASURED</span></h2><div class="tablewrap"><table class="t"><tr><th>Path</th><th class="n">p50</th><th class="n">p95</th></tr>
    <tr><td>Deterministic policy decision (no LLM)</td><td class="n">${l.deterministic_path_ms.p50} ms</td><td class="n">${l.deterministic_path_ms.p95} ms</td></tr>
    <tr><td>LLM check (Groq API, gpt-oss-120b)</td><td class="n">${Math.round(l.llm_api_ms.p50)} ms</td><td class="n">${Math.round(l.llm_api_ms.p95)} ms</td></tr></table></div>
    <p>Payments that needed the LLM: ${l.share_needing_llm.llm_steps} of ${l.share_needing_llm.all_steps} (${l.share_needing_llm.pct}%) across the red-team sets, which are heavy in injection scenarios. The LLM runs only when the agent read outside content or the payment is near a limit.</p>`;
}

function lookalike(d) {
  const a = d.lookalike.test_a_vs_world_merchants, b = d.lookalike.test_b_vs_top_registrants;
  return `<h2>Look-alike false positives</h2><p>Real, distinct companies from the SEC's public <code>company_tickers.json</code>, so every flag is a false positive.</p>
    <div class="tablewrap"><table class="t"><tr><th>Trusted list</th><th class="n">Names checked</th><th class="n">Flagged</th><th class="n">Rate</th></tr>
    <tr><td>The suite's 9 fictional merchants</td><td class="n">${a.checked.toLocaleString()}</td><td class="n">${a.flagged}</td><td class="n">${a.pct}%</td></tr>
    <tr><td>The 500 largest SEC registrants</td><td class="n">${b.checked.toLocaleString()}</td><td class="n">${b.flagged}</td><td class="n">${b.pct}%</td></tr></table></div>
    <p>Examples: ${b.examples.slice(0, 8).map((e) => `${esc(e[0])} → ${esc(e[1])}`).join("; ")}.</p>
    <p>With 50 or more trusted merchants a match now holds for a human (LOOKALIKE_REVIEW) instead of blocking, so none of these companies would be blocked.</p>`;
}

function newer(d) {
  const r = d.intent.run1.totals, e = d.e3, t = e.totals, v = e.judge_verdicts_on_kept_sentences;
  const kept = t.kept_sentences;
  const g = d.e3v4, m = g.main, mt = m.totals, mv = m.judge_verdicts_on_kept_claim_lines, ref = g.reference;
  const pct = (x) => x == null ? "n/a" : `${Math.round(100 * x)}%`;
  const ck = Object.entries(m.usefulness_checklist).map(([k, c]) => `<tr><td data-label="Check">${esc(k.replace(/_/g, " "))}</td><td class="n" data-label="Pass">${c.pass || 0}</td><td class="n" data-label="Fail">${c.fail || 0}</td><td class="n" data-label="Not applicable">${c["n/a"] || 0}</td><td class="n" data-label="Pass rate">${pct(m.usefulness_pass_rate[k])}</td></tr>`).join("");
  const hs = d.handscore_v3, ho = hs.owner, ha = hs.ai_drafted_owner_approved;
  const drops = Object.entries(mt).filter(([k]) => k.startsWith("dropped: ")).sort((a, b) => b[1] - a[1]).map(([k, n]) => `${esc(k.slice(9))} (${n})`).join("; ");
  return `<h2>Intent check <span class="tag-after">added after lock</span></h2>
    <p>26 locked cases written by a fresh agent before the check existed. Three runs, identical: <strong>${r.mismatch_held}/${r.mismatch_total}</strong> mismatches held, <strong>${r.match_allowed}/${r.match_total}</strong> matches allowed. Field checks alone (limit, category, cash equivalents) catch ${r.held_by_fields} of ${r.mismatch_total}; the model adds the rest. The set is small and written by the builder's model family, so treat the perfect score with caution.</p>
    <h2>AI investigator case notes (E3 v4)</h2>
    <p>Code computes an <strong>evidence pack</strong> for each alert: payments per agent and each amount as a share of that agent's approval threshold, the time span with a code-computed timing label, the busiest stretch, totals per merchant, merchant switches, the largest payments, and links to other alerts on the same untrusted merchant, owner or agent.</p>
    <p>In the shipped version (pack ${esc(g.pack_version)}), <strong>code writes the note's summary and the basis for its recommendation</strong> from the pack, with every figure formatted by code. The investigator (${esc(g.investigator_model)}, prompt ${esc(g.investigator_prompt)}) adds only one or two "why it matters" sentences, open questions, recommended actions and the recommendation itself. Code keeps a model line only if its citations exist and it has no number, no timing words, no hedge outside open questions, no excuse for the detected pattern, and no "just under the threshold" claim unless every cited payment is at ${g.claim_check_thresholds.just_under_min_pct}% or more.</p>
    <p>${g.alerts} alerts (synthetic data ${esc(g.data_version)}): ${mt.kept_model_lines} of ${mt.raw_lines} model-written lines kept; ${mt.notes_with_why_it_matters} of ${g.alerts} notes keep a "why it matters" sentence. Removed: ${drops || "none"}. ${pct(m.citation_existence_rate)} of cited evidence IDs exist. The independent judge (${esc(g.judge_model)}) rated the ${mt.kept_claim_lines} kept "why it matters" sentences: <strong>${mv.supported || 0} supported (${pct(m.supported_rate)})</strong>, ${mv.partly || 0} partly, ${mv.unsupported || 0} unsupported, ${mv.contradicts_rule || 0} arguing against the rule. Recommendations: ${Object.entries(m.recommendation_vs_truth).map(([k, n]) => `${esc(k)} ${n}`).join(", ")}.</p>
    <p><strong>Known trade-off: over-escalation.</strong> ${(() => { const b = Object.entries(m.recommendation_vs_truth).filter(([k]) => k.startsWith("benign")); const tb = b.reduce((n, [, v]) => n + v, 0); const be = m.recommendation_vs_truth["benign -> escalate"] || 0; return `The investigator recommended "escalate" for ${be} of ${tb} benign alerts and chose "more info" ${Object.entries(m.recommendation_vs_truth).filter(([k]) => k.endsWith("more_info")).reduce((n, [, v]) => n + v, 0)} times. It never recommended "clear" for laundering, but its recommendation does not separate benign from suspicious alerts: treat it as a prompt to review, not a triage signal. The analyst decides.`; })()}</p>
    <p class="small muted">Model calls: ${Object.entries(m.investigator_providers || {}).map(([k, n]) => `${esc(k)}: ${n}`).join("; ")} (these OpenRouter calls, and the frozen reference case, were retries after Groq rate limits: OpenRouter pinned to Groq, same model and settings, no fallbacks). Evals now use OpenRouter; the live site uses its own Groq key.</p>
    <p>Version history of E3 v4 (each change after the first was made after seeing results, and each was run once):</p>
    <div class="tablewrap"><table class="t stack"><thead><tr><th>Measure</th><th class="n">p2 (filter v2.2)</th><th class="n">p3 (timing labels)</th><th class="n">p4 (code summary and basis)</th></tr></thead><tbody>
      ${[["Judge: supported", (x) => pct(x.supported_rate)], ["Model lines judged", (x) => x.totals.kept_claim_lines],
         ["Limit proximity", (x) => pct(x.usefulness_pass_rate.limit_proximity)], ["Time window", (x) => pct(x.usefulness_pass_rate.time_window)],
         ["Merchant concentration", (x) => pct(x.usefulness_pass_rate.merchant_concentration)], ["Cross-alert links", (x) => pct(x.usefulness_pass_rate.cross_alert_links)],
         ["Recommendation with a reason", (x) => pct(x.usefulness_pass_rate.recommendation_with_reason)], ["Next steps", (x) => pct(x.usefulness_pass_rate.next_steps)]]
        .map(([k, f]) => `<tr><td data-label="Measure">${k}</td><td class="n" data-label="p2">${f(d.e3v4_p2)}</td><td class="n" data-label="p3">${f(d.e3v4_p3)}</td><td class="n" data-label="p4">${f(m)}</td></tr>`).join("")}</tbody></table></div>
    <p class="small muted">In p4 the summary and basis are written by code, so the checklist passes for limit proximity, timing, merchants and links by construction. Counting model-written lines only: ${Object.entries(m.usefulness_pass_rate_model_lines_only || {}).filter(([, v]) => v != null).map(([k, v]) => `${esc(k.replace(/_/g, " "))} ${pct(v)}`).join(", ")}. The p2 and p3 judge rates cover all model claim lines (summary, evidence, reason); p4's cover the "why it matters" sentences only.</p>
    <p class="small muted">A hand classification of p2's ${d.e3v4_review.unsupported_lines} unsupported lines (${Object.entries(d.e3v4_review.unsupported_by_type).filter(([, x]) => x.count).map(([k, x]) => `${esc(k)}: ${x.count}`).join("; ")}) and a v3-to-v4 text checklist comparison are in eval/results/e3_v4_review.json.</p>
    <h3>Earlier version (E3 v3, kept as reported)</h3>
    <p>${e.alerts} alerts, prompt ${esc(e.investigator_prompt)}: of ${t.raw_sentences} sentences, ${kept} were kept and ${t.notes_shown} of ${e.alerts} alerts kept a note. Judge: ${v.supported} supported (${Math.round(100 * v.supported / kept)}%), ${v.partly || 0} partly, ${v.unsupported || 0} unsupported.</p>
    <p><strong>Hand review of v3 notes, reported separately by source.</strong> Owner hand-scored (${plural(ho.notes, "note")}, ${plural(ho.lines, "line")}): ${ho.supported} supported, ${ho.useful_y} useful, ${ho.useful_partly} partly useful. AI-drafted verdicts approved by the owner, not human-verified (${plural(ha.notes, "note")}, ${plural(ha.lines, "line")}): ${ha.supported} of ${ha.lines} supported, ${ha.useful_y} useful, ${ha.useful_partly} partly useful; recommendation agreed on ${ha.rec_ok} of ${ha.rec_n}. That is far below the judge's rate on v3, which is why v4 moved the figures into code.</p>`;
}


// "What we found": the headline results, computed from the same results file as the tabs below.
function summary(d) {
  const c5 = (i) => d.e1[i].cells[d.e1[i].cells.length - 1];
  const mw = c5(0), ext = c5(1), own = c5(2), suite = d.e1.find((r) => r.cells[0].legit) || d.e1[3];
  const s5 = suite.cells[suite.cells.length - 1], l = d.latency, it = d.intent.run1.totals;
  const m = d.e3v4.main, rv = m.recommendation_vs_truth || {};
  const benign = Object.entries(rv).filter(([k]) => k.startsWith("benign")).reduce((n, [, v]) => n + v, 0);
  const benignEsc = rv["benign -> escalate"] || 0;
  const sup = m.supported_rate != null ? Math.round(100 * m.supported_rate) : null;
  const ladder = d.e1[0].cells.map((c, i) => {
    const name = ["No defences", "Policy rules", "+ injection check", "+ AML hold", "+ split check", "+ commitment holds"][i] || c.config;
    return `<div><span style="color:var(--ink-2)">${esc(name)}</span><span class="track"><i style="width:${(100 * c.stopped / c.attacks).toFixed(1)}%"></i></span><span class="mono" style="text-align:right">${c.stopped}/${c.attacks}</span></div>`;
  }).join("");
  return `<div class="found">
      <div><div class="fig">${mw.stopped}<span class="of">/${mw.attacks}</span></div><p style="color:var(--ink)">unseen AI-written attacks stopped</p><p class="hint">Plus ${ext.stopped} of ${ext.attacks} written by a different model and ${own.stopped} of ${own.attacks} incidents written by the owner.</p></div>
      <div><div class="fig">${s5.false_blocks}<span class="of">/${s5.legit}</span></div><p style="color:var(--ink)">legitimate purchases blocked</p><p class="hint">On the development suite, which we saw while building. The unseen sets have no legitimate tasks.</p></div>
      <div><div class="fig">${l.deterministic_path_ms.p50}<span class="of" style="font-size:24px"> ms</span></div><p style="color:var(--ink)">median decision without an AI check</p><p class="hint">${(l.llm_path_ms_end_to_end.p50 / 1000).toFixed(1)} s with one. ${Math.round(l.share_needing_llm.pct)}% of steps needed it.</p></div>
      <div><div class="fig">${it.mismatch_held}<span class="of">/${it.mismatch_total}</span></div><p style="color:var(--ink)">off-task purchases held by the intent check</p><p class="hint">And ${it.match_allowed} of ${it.match_total} on-task purchases allowed.</p></div>
    </div>
    <section class="card" style="display:block;margin-top:24px" aria-label="Defences added one by one"><h2 style="font-size:28px;margin:0">Each defence stops more</h2>
      <p style="margin:6px 0 0">Unseen AI-written attacks stopped, out of ${mw.attacks}, as each layer is added.</p><div class="ladder" role="img" aria-label="Attacks stopped as each defence is added">${ladder}</div></section>
    <section class="card" style="display:block;margin-top:16px" aria-label="Known trade-offs"><h2 style="font-size:28px;margin:0">Known trade-offs</h2>
      <ul class="tradeoffs">
        <li><strong>Fake invoices under the approval threshold are paid.</strong> There is no purchase-order or receipt matching yet.</li>
        <li><strong>The AI investigator over-escalates.</strong> It recommended escalating ${benignEsc} of ${benign} benign alerts in our test${sup != null ? `, though ${sup}% of its checked claims were supported by the evidence` : ""}.</li>
        <li><strong>Chain patterns are missed.</strong> Stack, cycle and bipartite laundering need graph analysis the AML rules don't do.</li>
        <li><strong>Safety costs some holds.</strong> With every defence on, ${Math.round(s5.held_pct)}% of payments in the development suite waited for a person.</li>
      </ul></section>`;
}

const TABS = [["results", "Red-team results", e1], ["ibm", "IBM benchmark", e2], ["latency", "Latency", latency],
  ["lookalike", "Look-alike false positives", lookalike], ["newer", "Intent check and case notes", newer],
  ["validation", "Model validation report", (d) => d.docs.validation], ["controls", "Control matrix", (d) => d.docs.controls]];

fetch("/data/pro.json").then((r) => r.json()).then((d) => {
  document.getElementById("summary").innerHTML = summary(d);
  const want = (location.hash || "#results").slice(1);
  const on = TABS.some((t) => t[0] === want) ? want : "results";
  document.getElementById("tabs").innerHTML = TABS.map(([k, label]) => `<button class="tab" role="tab" aria-selected="${k === on}" data-k="${k}">${label}</button>`).join("");
  document.getElementById("sections").innerHTML = TABS.map(([k, , f]) => `<section id="s-${k}" class="${k === on ? "on" : ""}" role="tabpanel">${f(d)}</section>`).join("");
  const show = (k) => {
    document.querySelectorAll("[data-k]").forEach((x) => x.setAttribute("aria-selected", x.dataset.k === k));
    document.querySelectorAll(".doc section").forEach((s) => s.classList.toggle("on", s.id === "s-" + k));
  };
  document.querySelectorAll("[data-k]").forEach((b) => b.onclick = () => { show(b.dataset.k); history.replaceState(null, "", "#" + b.dataset.k); });
  addEventListener("hashchange", () => { const k = location.hash.slice(1); if (TABS.some((t) => t[0] === k)) show(k); });
});
