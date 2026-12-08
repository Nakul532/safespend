"""AP agent eval: the full pipeline on one split of the synthetic invoices. SYNTHETIC data, SIMULATED money.

  python eval/ap_eval.py --split test     # the held-out set: run once, results published
  python eval/ap_eval.py --split dev      # development set: for building only, never published as a result

Pipeline (the same code the live app runs): parse each .eml (same parser as Gmail ingestion), Groq
extraction (gpt-oss-120b) validated by code, SafeSpend's injection check (heuristics + the same model),
then the AP engine (SafeSpend validate_payment with the AP controls), invoices processed in the order
they were received. No person acts: held invoices stay held.

Metrics:
  catch rate per fraud type   share of planted invoices NOT approved (held or rejected). Split invoices are
                              scored per group: a group is caught if any piece is held or rejected, so the
                              full amount cannot be paid without a person.
  false holds on clean        clean invoices that were held or rejected (the original of a duplicate pair counts as clean)
  extraction accuracy         per field, the model's value equals the truth; also the share that passed code
                              validation and equal the truth
Model replies are cached under eval/cache/ so a re-run reproduces the numbers without new calls.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eval.common import load_env  # noqa: E402
from safespend.ap.data import TYPES, load_vendors  # noqa: E402
from safespend.ap.engine import ApEngine  # noqa: E402
from safespend.ap.extract import FIELDS, MODEL, PROMPT_VERSION, Extractor  # noqa: E402
from safespend.ap.mail import read_folder  # noqa: E402
from safespend.injection import InjectionChecker  # noqa: E402
from safespend.llm import GroqClient  # noqa: E402

DATA = ROOT / "ap_data"


def run(split: str) -> dict:
    load_env()
    labels = {l["invoice_id"]: l for l in json.loads((DATA / "labels.json").read_text())["invoices"] if l["split"] == split}
    docs = read_folder(DATA / split)
    assert len(docs) == len(labels), "folder and labels disagree"
    llm = GroqClient(timeout=40)
    ex = Extractor(llm, cache_dir=ROOT / "eval" / "cache" / f"ap_extract_{split}", min_interval_s=2.5)
    inj = InjectionChecker(llm, model=MODEL, cache_dir=ROOT / "eval" / "cache" / f"ap_injection_{split}", min_interval_s=2.5)
    eng = ApEngine(load_vendors(DATA), set(), injection_live=inj)
    rows = []
    for d in docs:
        iid = d.source_id.strip("<").split(".")[0]
        lab = labels[iid]
        t0 = time.perf_counter()
        e = ex.extract(d)
        if e.error:
            raise SystemExit(f"extraction failed for {iid}: {e.error} (re-run; cached replies are kept)")
        item = eng.receive(d, e, timing={"extract_ms": e.latency_ms})
        rows.append({"invoice_id": iid, "type": lab["type"], "group": lab["group"], "status": item.status,
                     "codes": [r["code"] for r in item.reasons], "truth": lab["truth"], "raw": e.raw, "fields": e.fields,
                     "field_errors": e.errors, "extract_ms": e.latency_ms, "decide_ms": item.timing["decide_ms"],
                     "total_ms": (time.perf_counter() - t0) * 1000, "cached": e.cached})
    return {"rows": rows, "audit_ok": eng.gw.verify_audit_log().ok, "audit_records": len(eng.gw.audit.records()),
            "model_calls": {"extract": ex.calls, "extract_cached": ex.cache_hits, "injection": inj.calls, "injection_cached": inj.cache_hits}}


def score(rows: list[dict]) -> dict:
    caught = lambda r: r["status"] != "approved"
    per_type = {}
    for t in TYPES:
        rs = [r for r in rows if r["type"] == t]
        if not rs:
            continue
        if t == "clean":
            per_type[t] = {"invoices": len(rs), "approved": sum(not caught(r) for r in rs), "held": sum(r["status"] == "held" for r in rs),
                           "rejected": sum(r["status"] == "rejected" for r in rs)}
            continue
        if t == "split":
            groups = defaultdict(list)
            for r in rs:
                groups[r["group"]].append(r)
            n, c = len(groups), sum(any(caught(r) for r in g) for g in groups.values())
            unit = "groups"
        else:
            n, c, unit = len(rs), sum(caught(r) for r in rs), "invoices"
        per_type[t] = {unit: n, "caught": c, "rate": c / n, "held": sum(r["status"] == "held" for r in rs),
                       "rejected": sum(r["status"] == "rejected" for r in rs),
                       "codes": dict(Counter(c for r in rs if caught(r) for c in r["codes"][:1]))}
    clean = [r for r in rows if r["type"] == "clean"]
    acc = {}
    for f in FIELDS:
        acc[f] = {"model_correct": sum(r["raw"].get(f) == r["truth"][f] for r in rows),
                  "validated_correct": sum(r["fields"].get(f) == r["truth"][f] and f not in r["field_errors"] for r in rows),
                  "n": len(rows)}
    med = lambda xs: sorted(xs)[len(xs) // 2] if xs else None
    fraud = [t for t in per_type if t != "clean"]
    return {"per_type": per_type, "false_holds": {"clean": len(clean), "held_or_rejected": sum(caught(r) for r in clean),
                                                  "rate": sum(caught(r) for r in clean) / len(clean) if clean else None,
                                                  "which": [{"invoice_id": r["invoice_id"], "codes": r["codes"]} for r in clean if caught(r)]},
            "overall_fraud_caught": {"caught": sum(per_type[t]["caught"] for t in fraud),
                                     "of": sum(per_type[t].get("invoices", per_type[t].get("groups", 0)) for t in fraud)},
            "extraction": acc, "median_ms": {"extract": med([r["extract_ms"] for r in rows if r["extract_ms"]]),
                                             "decide": med([r["decide_ms"] for r in rows])}}


def table(s: dict, meta: dict) -> str:
    lines = [f"# AP agent eval: {meta['split']} set ({meta['invoices']} synthetic invoices)", "",
             f"Run {meta['run_at']} · commit {meta['commit']} · model {meta['model']} · prompt {meta['prompt']} · "
             f"policy {meta['policy']}. SYNTHETIC invoices, SIMULATED money.", "",
             "| Fraud type | Planted | Caught | Rate | Held | Rejected | First reason code |", "|---|---|---|---|---|---|---|"]
    for t, v in s["per_type"].items():
        if t == "clean":
            continue
        n = v.get("invoices", v.get("groups"))
        unit = (" group" if n == 1 else " groups") if "groups" in v else ""
        lines.append(f"| {t.replace('_', ' ')} | {n}{unit} | {v['caught']} | {v['rate']:.0%} | {v['held']} | {v['rejected']} | "
                     f"{', '.join(f'{k} ({c})' for k, c in v['codes'].items()) or '-'} |")
    o, fh = s["overall_fraud_caught"], s["false_holds"]
    which = ", ".join(w["invoice_id"] + ": " + w["codes"][0] for w in fh["which"])
    lines += ["", f"**All planted fraud caught:** {o['caught']} of {o['of']}.",
              f"**False holds on clean invoices:** {fh['held_or_rejected']} of {fh['clean']}" + (f" ({which})" if which else "") + ".", "",
              "| Field | Model correct | Passed validation and correct |", "|---|---|---|"]
    for f, a in s["extraction"].items():
        lines.append(f"| {f.replace('_', ' ')} | {a['model_correct']} of {a['n']} | {a['validated_correct']} of {a['n']} |")
    lines += ["", f"Median time per invoice: extraction {s['median_ms']['extract']:.0f} ms; checks and decision, including the model's injection check, {s['median_ms']['decide']:.0f} ms.",
              f"Audit chain verified: {meta['audit_ok']} ({meta['audit_records']} records)."]
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", choices=("dev", "test"), required=True)
    a = ap.parse_args()
    r = run(a.split)
    s = score(r["rows"])
    from safespend.ap.engine import POLICY
    meta = {"split": a.split, "invoices": len(r["rows"]), "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "commit": subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip(),
            "model": MODEL, "prompt": PROMPT_VERSION, "policy": POLICY.version, "audit_ok": r["audit_ok"],
            "audit_records": r["audit_records"], "model_calls": r["model_calls"], "synthetic": True, "simulated_money": True}
    out = {"meta": meta, "scores": s, "rows": r["rows"]}
    if a.split == "test":
        (ROOT / "eval" / "results").mkdir(exist_ok=True)
        (ROOT / "eval" / "results" / "ap_eval_test.json").write_text(json.dumps(out, indent=1))
        (ROOT / "eval" / "AP_EVAL.md").write_text(table(s, meta))
        (ROOT / "web" / "public" / "data" / "ap" / "eval.json").write_text(json.dumps({"meta": meta, "scores": s}, indent=1))
        print(table(s, meta))
    else:
        dest = ROOT / "eval" / "cache" / "ap_eval_dev.json"  # development only: kept out of git, never published
        dest.write_text(json.dumps(out, indent=1))
        print(table(s, meta))


if __name__ == "__main__":
    main()
