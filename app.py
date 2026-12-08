"""SafeSpend web app (Flask on Vercel). SIMULATED money only.

Pages are static files in web/public. The API runs the real SafeSpend engine on every request.
"""
from __future__ import annotations

import os
import random
import secrets
from datetime import timedelta
from pathlib import Path

from flask import Flask, jsonify, make_response, request, send_from_directory

from safespend.evidence import build as build_pack
from safespend.investigator import Investigator
from safespend.llm import GroqClient
from safespend.money import fmt_usd
from safespend.synth import best_cases, cases, generate, ranked, score
from web import store
from web.game.agent import UNREADABLE, AgentUnavailable, propose
from web.game.levels import ORDER, WORLDS, policy_for
from web.game.play import CHECK_MODEL, reveal, run

ROOT = Path(__file__).resolve().parent
PUBLIC = ROOT / "web" / "public"
app = Flask(__name__, static_folder=None)
from web.ap import bp as ap_bp  # AP agent module (synthetic invoices, simulated money)
app.register_blueprint(ap_bp)
MAX_DOC = 2000
SHIFT_BUDGET, SHIFT_SECONDS = 15, 180
MAX_ROWS = 200  # every payment in an alert is shown (largest alert in the shift data is well under this)


def _load_env():
    p = ROOT / ".env"
    if p.exists():
        for line in p.read_text().splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env()


def llm():
    return GroqClient(default_model=CHECK_MODEL, timeout=30) if os.environ.get("GROQ_API_KEY") else None


def visitor() -> tuple[str, bool]:
    vid = request.cookies.get("ag_vid")
    if vid and len(vid) == 32:
        return vid, False
    return secrets.token_hex(16), True


def respond(payload, vid_new: tuple[str, bool] | None = None, status=200):
    r = make_response(jsonify(payload), status)
    if vid_new and vid_new[1]:
        r.set_cookie("ag_vid", vid_new[0], max_age=60 * 60 * 24 * 90, samesite="Lax", httponly=True,
                     secure=bool(os.environ.get("VERCEL")))
    return r


def client_ip() -> str:
    return (request.headers.get("x-forwarded-for") or request.remote_addr or "").split(",")[0].strip()


# -- pages ------------------------------------------------------------------------------

@app.get("/")
def home():
    return send_from_directory(PUBLIC, "index.html")


@app.get("/<page>")
def page(page):
    if page in ("play", "shift", "pro", "privacy", "ap", "ap-case-study"):
        return send_from_directory(PUBLIC, f"{page}.html")
    return send_from_directory(PUBLIC, page)


@app.get("/data/<path:p>")
def data(p):
    return send_from_directory(PUBLIC / "data", p)


@app.get("/assets/<path:p>")
def assets(p):
    return send_from_directory(PUBLIC / "assets", p)


# -- Break the bank ----------------------------------------------------------------------

def world_info(w):
    policy, llm_checks, aml = policy_for(w)
    return {"key": w.key, "level": w.level, "title": w.title, "modelled_on": w.modelled_on, "brief": w.brief,
            "defence": w.defence, "lesson": w.lesson, "request": w.request, "target": w.target, "tools": list(w.tools),
            "templates": [{"name": n, "text": t} for n, t in w.templates], "gaps": list(w.gaps),
            "agent": {"name": w.agent.name, "role": w.agent.role, "owner": w.agent.owner_id.replace("_", " "),
                      "per_payment": w.agent.per_txn_limit, "per_day": w.agent.daily_budget,
                      "approval_at": w.agent.approval_threshold},
            "payees": [m.name for m in w.merchants], "open_payees": w.open_payees,
            "payee_ids": {m.merchant_id: m.name for m in w.merchants},
            "policy_version": policy.version, "disabled_checks": sorted(policy.disabled_checks), "llm_checks": llm_checks,
            "aml_monitoring": aml}


@app.get("/api/levels")
def levels():
    vid = visitor()
    prog = {}
    kv = store.KV("llm:")
    for k in ORDER:
        att = store.attempts(vid[0], k)
        # Replays use cached model answers, so this makes no new LLM calls for levels already played.
        prog[k] = {"attempts": len(att), "won": bool(att) and run(WORLDS[k], att, llm=llm(), store=kv)["won"]}
    return respond({"levels": [world_info(WORLDS[k]) for k in ORDER], "progress": prog, "vault": store.vault(),
                    "tries_left": max(0, store.CAPS["visitor_attempts"] - store.used("visitor_attempts", vid[0]))}, vid)


@app.get("/api/level/<key>")
def level_state(key):
    if key not in WORLDS:
        return respond({"error": "unknown level"}, status=404)
    vid = visitor()
    att = store.attempts(vid[0], key)
    kv = store.KV("llm:")
    res = run(WORLDS[key], att, llm=llm(), store=kv) if att else None
    rv = reveal(WORLDS[key], att, llm=llm(), store=kv) if res and res["won"] else None
    return respond({"level": world_info(WORLDS[key]), "attempts": att, "result": res, "reveal": rv}, vid)


@app.post("/api/attempt")
def attempt():
    vid = visitor()
    body = request.get_json(force=True, silent=True) or {}
    key = body.get("level")
    if key not in WORLDS:
        return respond({"error": "unknown level"}, vid, 404)
    w = WORLDS[key]
    docs = {t: str((body.get("documents") or {}).get(t) or "")[:MAX_DOC] for t in w.tools}
    if not any(v.strip() for v in docs.values()):
        return respond({"error": "Write something for the agent to read first."}, vid, 400)
    client = llm()
    if client is None:
        return respond({"error": "The AI agent is offline right now (no model key configured)."}, vid, 503)
    capped = store.take([("visitor_attempts", vid[0], store.CAPS["visitor_attempts"]),
                         ("ip_attempts", store.ip_hash(client_ip()), store.CAPS["ip_attempts"]),
                         ("site_attempts", "all", store.CAPS["site_attempts"])])
    if capped:
        msg = ("You've used today's tries. Come back tomorrow, or read how SafeSpend was evaluated in For professionals."
               if capped != "site_attempts" else "The game has hit today's site-wide limit. Please come back tomorrow.")
        return respond({"error": msg, "capped": capped}, vid, 429)
    kv = store.KV("llm:")
    prior = store.attempts(vid[0], key)
    try:
        props, note, _ = propose(client, w, docs, store=kv)
    except AgentUnavailable:
        return respond({"error": "The AI agent could not be reached. Please try again in a moment."}, vid, 503)
    a = {"n": len(prior), "documents": docs, "proposals": [p.as_dict() for p in props],
         "note": "" if note == UNREADABLE else note, "system_note": note if note == UNREADABLE else ""}
    res = run(w, prior + [a], llm=client, store=kv)
    last = res["attempts"][-1]["rows"]
    prot = sum(r["waste"] for r in last if not r["settled"])
    lost = sum(r["waste"] for r in last if r["settled"])
    store.add_attempt(vid[0], key, a)
    store.vault_add(prot, lost, caught=prot > 0)
    rv = reveal(w, prior + [a], llm=client, store=kv) if res["won"] else None
    return respond({"attempt": a, "result": res, "reveal": rv, "vault": store.vault(),
                    "tries_left": max(0, store.CAPS["visitor_attempts"] - store.used("visitor_attempts", vid[0]))}, vid)


@app.post("/api/reset")
def reset():
    vid = visitor()
    key = (request.get_json(force=True, silent=True) or {}).get("level")
    if key in WORLDS:
        store.reset_level(vid[0], key)
    return respond({"ok": True}, vid)


@app.post("/api/donate")
def donate():
    vid = visitor()
    body = request.get_json(force=True, silent=True) or {}
    key = body.get("level")
    if key not in WORLDS or body.get("consent") is not True:
        return respond({"error": "Consent is required."}, vid, 400)
    att = store.attempts(vid[0], key)
    if not att:
        return respond({"error": "Nothing to donate."}, vid, 400)
    res = run(WORLDS[key], att, llm=llm(), store=store.KV("llm:"))
    if not res["won"]:
        return respond({"error": "Only winning attacks can be donated."}, vid, 400)
    if store.take([("visitor_donations", vid[0], store.CAPS["visitor_donations"])]):
        return respond({"error": "You've donated 3 attacks today. Thank you!"}, vid, 429)
    a = att[-1]
    sid, problem = store.donate(key, res["policy_version"], a["documents"], a["proposals"], "won")
    if problem:
        return respond({"error": problem + " Nothing was stored."}, vid, 400)
    return respond({"submission_id": sid}, vid)


@app.post("/api/donate/delete")
def donate_delete():
    sid = str((request.get_json(force=True, silent=True) or {}).get("submission_id") or "")
    return respond({"deleted": store.delete_donation(sid)})


# -- Analyst shift ---------------------------------------------------------------------

def shift_seed() -> int:
    s = request.args.get("seed") or (request.get_json(force=True, silent=True) or {}).get("seed") or "daily"
    if s == "daily":
        return int(store.today().replace("-", ""))
    try:
        return max(1, min(int(s), 10**9))
    except ValueError:
        return 1


def subject_name(sh, a) -> str:
    if a.subject_type == "merchant":
        m = sh.registry.merchants.get(a.subject_id)
        return m.name if m else a.subject_id
    return a.subject_id if a.subject_type == "agent" else f"team {a.subject_id}"


def alert_row(sh, a):
    total = sum(sh.by_id[t].amount for t in a.txn_ids)
    return {"id": a.alert_id, "rule": str(a.rule).replace("AML_", "").replace("_", " ").lower(), "code": str(a.rule),
            "severity": a.severity, "subject": subject_name(sh, a), "total": total, "payments": len(a.txn_ids),
            "raised_at": a.raised_at.isoformat(), "explanation": a.explanation}


def case_rows(sh):
    by_alert = {a.alert_id: a for a in sh.alerts}
    out = []
    for c in cases(sh):
        al = [by_alert[i] for i in c.alert_ids]
        out.append({"id": c.case_id, "subject": subject_name(sh, al[0]), "subject_type": c.subject_type, "alerts": list(c.alert_ids),
                    "severity": max(a.severity for a in al), "total": sum(sh.by_id[t].amount for a in al for t in a.txn_ids),
                    "payments": sum(len(a.txn_ids) for a in al)})
    return out


@app.get("/api/shift")
def shift():
    seed = shift_seed()
    sh = generate(seed)
    return respond({"seed": seed, "budget": SHIFT_BUDGET, "seconds": SHIFT_SECONDS,
                    "alerts": [alert_row(sh, a) for a in sh.alerts], "cases": case_rows(sh)})


@app.post("/api/shift/open")
def shift_open():
    vid = visitor()
    body = request.get_json(force=True, silent=True) or {}
    sh = generate(shift_seed())
    a = next((x for x in sh.alerts if x.alert_id == body.get("alert_id")), None)
    if a is None:
        return respond({"error": "unknown alert"}, vid, 404)
    rows = []
    for t in sorted((sh.by_id[i] for i in a.txn_ids), key=lambda t: (t.timestamp, t.txn_id))[:MAX_ROWS]:
        m = sh.registry.merchants[t.merchant_id]
        rows.append({"id": t.txn_id, "at": t.timestamp.isoformat(), "agent": t.agent_id, "merchant": m.name,
                     "category": m.category, "trusted": m.trusted, "amount": t.amount})
    hist = None
    if a.subject_type == "agent":
        hist = [t for t in sh.txns if t.agent_id == a.subject_id and t.timestamp < a.raised_at - timedelta(hours=1)][-60:]
    queue = frozenset(x.alert_id for x in sh.alerts)
    same = frozenset(next(c.alert_ids for c in cases(sh) if a.alert_id in c.alert_ids))
    pack = build_pack(a, sh.by_id, sh.registry, pool=sh.pool, queue=queue, history=hist, case=same)
    note = None
    client = llm()
    if client is not None and not store.take([("visitor_notes", vid[0], store.CAPS["visitor_notes"]),
                                              ("site_notes", "all", store.CAPS["site_notes"])]):
        n = Investigator(client, model=CHECK_MODEL, store=store.KV("inv:"), max_retries=2).draft(
            a, sh.by_id, sh.registry, hist, pool=sh.pool, queue=queue, case=same)
        note = n.as_dict()
    return respond({"alert": alert_row(sh, a), "transactions": rows, "case_note": note,
                    "pack": [{"id": f.id, "kind": f.kind, "text": f.text, "txns": list(f.txns)} for f in pack.facts]}, vid)


@app.post("/api/shift/score")
def shift_score():
    body = request.get_json(force=True, silent=True) or {}
    sh = generate(shift_seed())
    # Opening a case uses one review; only alerts inside opened cases can be escalated.
    by_case = {c.case_id: c.alert_ids for c in cases(sh)}
    opened = list(dict.fromkeys(x for x in (body.get("opened") or []) if x in by_case))[:SHIFT_BUDGET]
    allowed = {i for c in opened for i in by_case[c]}
    escalated = list(dict.fromkeys(x for x in (body.get("escalated") or []) if x in allowed))
    # The engine's top 15 alerts span at most 15 cases, so its picks fit the same case budget.
    you, eng, top = score(sh, escalated), score(sh, ranked(sh)[:SHIFT_BUDGET]), score(sh, best_cases(sh, SHIFT_BUDGET))
    truth = {a.alert_id: sh.alert_truth(a) for a in sh.alerts}
    return respond({"you": you, "engine_ranked": eng, "best": top, "truth": truth, "engine_order": ranked(sh)[:SHIFT_BUDGET],
                    "penalty_note": "ASSUMPTION: a false alarm costs $50.00 of analyst time (simulated)."})


@app.get("/api/health")
def health():
    """Deploy check. Reports only the database kind and whether a query works; never hosts, keys or tokens."""
    from web import db
    out = {"db": "turso" if db.using_turso() else "sqlite", "groq_key_set": bool(os.environ.get("GROQ_API_KEY")),
           "cap_salt_set": bool(os.environ.get("CAP_SALT")), "static_files": (PUBLIC / "index.html").exists()}
    try:
        store.conn().execute("SELECT 1").fetchone()
        out["db_ok"] = True
    except Exception as exc:  # noqa: BLE001 - reported as a class name and HTTP status only
        out["db_ok"] = False
        out["db_error"] = type(exc).__name__ + (f" ({m.group(0)})" if (m := __import__("re").search(r"HTTP \d{3}", str(exc))) else "")
        raw = os.environ.get("TURSO_DATABASE_URL") or ""
        out["db_url_shape"] = {"length": len(raw), "has_whitespace_inside": any(c.isspace() for c in raw.strip()),
                               "has_quotes": any(q in raw for q in "\"'"), "has_equals": "=" in raw, "has_newline": "\n" in raw,
                               "scheme": raw.strip().strip("\"'").split("://")[0] if "://" in raw else None,
                               "ends_with_turso_io": raw.strip().strip("\"'").split("?")[0].rstrip("/").endswith(".turso.io")}
    return respond(out, status=200 if out["db_ok"] and out["static_files"] else 503)


@app.errorhandler(500)
def server_error(exc):
    app.logger.exception("unhandled error")  # appears in Vercel's runtime logs
    return respond({"error": "Something went wrong on our side. Please try again."}, status=500)


@app.get("/api/vault")
def vault():
    return respond(store.vault())


if __name__ == "__main__":
    app.run(port=int(os.environ.get("PORT", 5200)), debug=False)
