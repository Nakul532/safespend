"""AP agent web endpoints (Flask blueprint). SIMULATED money, SYNTHETIC invoices.

  POST /api/ap/ingest          admin: read new invoices from the Gmail inbox (read-only), extract, decide
  GET  /api/ap/state           the review queue and dashboard (public; synthetic data only)
  GET  /api/ap/audit           the hash-chained audit log as JSON lines
  POST /api/ap/slack/actions   Slack button clicks (signature verified)
  POST /api/ap/qbo/connect     admin: start the QuickBooks OAuth flow
  GET  /api/ap/qbo/callback    QuickBooks OAuth redirect
  POST /api/ap/qbo/sync        admin: create bills and bill payments for approved invoices not yet in QuickBooks

Admin calls need "Authorization: Bearer <AP_ADMIN_TOKEN>". State is an append-only event table replayed
into the engine on each request (see safespend.ap.engine).
"""
from __future__ import annotations

import hmac
import json
import os
import time
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from urllib.parse import parse_qs

from flask import Blueprint, jsonify, redirect, request

from safespend.ap import qbo, slack
from safespend.ap.data import Vendor
from safespend.ap.engine import ApEngine, replay
from safespend.ap.extract import Extractor
from safespend.injection import InjectionChecker
from safespend.llm import GroqClient

from . import store

bp = Blueprint("ap", __name__)
DATA = Path(__file__).resolve().parent / "public" / "data" / "ap"
SCHEMA = [
    "CREATE TABLE IF NOT EXISTS ap_events (seq INTEGER PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL, head TEXT, created TEXT)",
    "CREATE TABLE IF NOT EXISTS ap_kv (k TEXT PRIMARY KEY, v TEXT NOT NULL)",
]
INGEST_BATCH = int(os.environ.get("AP_INGEST_BATCH", 6))  # invoices per call (two model calls each; Vercel allows 60 s)
_ready = False


def conn():
    global _ready
    c = store.conn()
    if not _ready:
        for s in SCHEMA:
            c.execute(s)
        c.commit()
        _ready = True
    return c


class Kv:
    def __init__(self, prefix: str) -> None:
        self.prefix = prefix

    def get(self, k, default=None):
        row = conn().execute("SELECT v FROM ap_kv WHERE k = ?", (self.prefix + k,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, k, v):
        c = conn()
        c.execute("INSERT OR REPLACE INTO ap_kv (k, v) VALUES (?, ?)", (self.prefix + k, json.dumps(v)))
        c.commit()


def events() -> list[dict]:
    rows = conn().execute("SELECT seq, kind, payload, head FROM ap_events ORDER BY seq").fetchall()
    return [{"seq": r[0], "kind": r[1], "payload": json.loads(r[2]), "head": r[3]} for r in rows]


def append(kind: str, payload: dict, head: str) -> int:
    c = conn()
    for _ in range(5):
        row = c.execute("SELECT COALESCE(MAX(seq), 0) FROM ap_events").fetchone()
        seq = int(row[0]) + 1
        try:
            c.execute("INSERT INTO ap_events (seq, kind, payload, head, created) VALUES (?, ?, ?, ?, ?)",
                      (seq, kind, json.dumps(payload), head, datetime.now(timezone.utc).isoformat()))
            c.commit()
            return seq
        except Exception:  # noqa: BLE001 - another request took this seq; try the next one
            time.sleep(0.05)
    raise RuntimeError("could not append the event")


@lru_cache(maxsize=1)
def vendors() -> list[Vendor]:
    return [Vendor(**v) for v in json.loads((DATA / "vendors.json").read_text())["vendors"]]


@lru_cache(maxsize=1)
def labels() -> dict:
    """Message-ID -> planted type (synthetic ground truth, shown so visitors can see what each invoice was)."""
    p = DATA / "labels.json"
    if not p.exists():
        return {}
    return {f"<{l['invoice_id']}.{json.loads(p.read_text())['data_version']}@synthetic.example>": {"type": l["type"], "split": l["split"]}
            for l in json.loads(p.read_text())["invoices"]}


def approvers() -> set[str]:
    return {"slack:" + x.strip() for x in os.environ.get("AP_APPROVER_IDS", "").split(",") if x.strip()}


def engine() -> tuple[ApEngine, list[int]]:
    return replay(vendors(), events(), approvers())


def admin_ok() -> bool:
    want = os.environ.get("AP_ADMIN_TOKEN", "")
    got = (request.headers.get("Authorization") or "").removeprefix("Bearer ").strip()
    return bool(want) and hmac.compare_digest(want, got)


def site() -> str:
    return os.environ.get("AP_SITE_URL") or request.host_url.rstrip("/")


def llm():
    return GroqClient(timeout=25) if os.environ.get("GROQ_API_KEY") else None


def item_json(i, eng: ApEngine) -> dict:
    d = {k: getattr(i, k) for k in ("source_id", "received_at", "sender", "subject", "vendor", "vendor_id", "fields", "raw",
                                    "field_errors", "status", "reasons", "decision_ids", "txn_id", "human", "timing")}
    d["planted"] = labels().get(i.source_id)
    d["qbo"] = Kv("qbo:").get(f"bill:{i.vendor}:{i.fields.get('invoice_number')}") if i.txn_id else None
    d["slack"] = bool(Kv("slack:").get(i.source_id))
    return d


# -- QuickBooks ------------------------------------------------------------------------------

def qbo_sync(eng: ApEngine, only: set[str] | None = None, budget_s: float = 40.0) -> list[dict]:
    if not qbo.configured():
        return []
    q = qbo.Qbo(Kv("qbo:"))
    if not q.connected():
        return []
    out, t0 = [], time.monotonic()
    for i in eng.items.values():
        if not i.txn_id or (only and i.source_id not in only) or time.monotonic() - t0 > budget_s:
            continue
        rec = Kv("qbo:").get(f"bill:{i.vendor}:{i.fields.get('invoice_number')}")
        if rec and rec.get("payment_id"):
            continue
        try:
            memo = qbo.memo_for(i)
            bill, created = q.bill_for(vendor=i.vendor, invoice_number=i.fields["invoice_number"], amount=i.fields["amount"],
                                       due_date=i.fields.get("due_date"), memo=memo)
            rec = q.pay(vendor=i.vendor, invoice_number=i.fields["invoice_number"], amount=i.fields["amount"], memo=memo)
            out.append({"source_id": i.source_id, **rec, "created_bill": created})
        except Exception as exc:  # noqa: BLE001 - reported, retried on the next sync
            out.append({"source_id": i.source_id, "error": str(exc)[:300]})
    return out


# -- endpoints ---------------------------------------------------------------------------------

@bp.post("/api/ap/ingest")
def ingest():
    if not admin_ok():
        return jsonify({"error": "admin token required"}), 401
    from safespend.ap.mail import fetch_inbox
    eng, bad = engine()
    seen = set(eng.items)
    docs = fetch_inbox(seen, limit=INGEST_BATCH)
    client = llm()
    ex = Extractor(client, max_retries=2)
    eng.injection.live = InjectionChecker(client, model="openai/gpt-oss-120b", max_retries=2) if client else None
    done, posted = [], []
    for doc in docs:
        t0 = time.perf_counter()
        e = ex.extract(doc)
        if e.error:  # the model is unavailable: leave the email for the next run
            done.append({"source_id": doc.source_id, "skipped": e.error})
            continue
        item = eng.receive(doc, e, timing={"extract_ms": round(e.latency_ms or 0, 1)})
        item.timing["total_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        inj = eng.injection.results.get(item.idempotency_key)
        append("invoice", {"doc": doc.as_dict(), "extraction": e.as_dict(), "injection": inj, "timing": item.timing}, eng.head())
        done.append({"source_id": doc.source_id, "status": item.status})
        if item.status == "held" and slack.configured():
            try:
                ch, ts = slack.post(item, site=site())
                Kv("slack:").put(doc.source_id, {"channel": ch, "ts": ts})
                posted.append(doc.source_id)
            except Exception as exc:  # noqa: BLE001
                done[-1]["slack_error"] = str(exc)[:200]
    synced = qbo_sync(eng, {d["source_id"] for d in done if d.get("status") == "approved"})
    return jsonify({"processed": done, "slack_posted": posted, "qbo": synced, "more": len(docs) >= INGEST_BATCH,
                    "tampered_events": bad})


@bp.get("/api/ap/state")
def state():
    eng, bad = engine()
    items = sorted(eng.items.values(), key=lambda i: i.received_at, reverse=True)
    return jsonify({"items": [item_json(i, eng) for i in items], "dashboard": eng.dashboard(), "tampered_events": bad,
                    "integrations": {"gmail": bool(os.environ.get("AP_IMAP_USER")), "slack": slack.configured(),
                                     "qbo": qbo.configured() and qbo.Qbo(Kv("qbo:")).connected(), "llm": bool(os.environ.get("GROQ_API_KEY"))},
                    "policy_version": eng.gw.policy_config.version, "simulated": True})


@bp.get("/api/ap/audit")
def audit():
    eng, _ = engine()
    return eng.gw.audit.export_jsonl(), 200, {"Content-Type": "application/x-ndjson; charset=utf-8"}


@bp.post("/api/ap/slack/actions")
def slack_actions():
    body = request.get_data(cache=True)
    if not slack.verify(body, request.headers.get("X-Slack-Request-Timestamp"), request.headers.get("X-Slack-Signature")):
        return jsonify({"error": "bad signature"}), 401
    payload = json.loads(parse_qs(body.decode()).get("payload", ["{}"])[0])
    act = (payload.get("actions") or [{}])[0]
    action = {"ap_approve": "approve", "ap_reject": "reject"}.get(act.get("action_id"))
    if not action:
        return "", 200
    user = payload.get("user", {})
    who, name = "slack:" + user.get("id", "?"), user.get("username") or user.get("name") or user.get("id", "?")
    source_id = act.get("value", "")
    eng, _ = engine()
    item, err = eng.human(source_id, action, who, name, datetime.now(timezone.utc))
    ch = (payload.get("channel") or {}).get("id")
    if err:
        # Refusals by SafeSpend's approval service are audited too, so the event is kept either way.
        if item is not None and item.status == "held":
            append("human", {"source_id": source_id, "action": action, "approver": who, "name": name,
                             "at": datetime.now(timezone.utc).isoformat()}, eng.head())
        if ch:
            try:
                slack.ephemeral(ch, user.get("id", ""), f"Not done: {err}.")
            except Exception:  # noqa: BLE001
                pass
        return "", 200
    append("human", {"source_id": source_id, "action": action, "approver": who, "name": name, "at": item.human["at"]}, eng.head())
    msg = Kv("slack:").get(source_id) or ({"channel": ch, "ts": (payload.get("message") or {}).get("ts")} if ch else None)
    if item.status == "approved":
        qbo_sync(eng, {source_id}, budget_s=10)
    if msg and msg.get("ts"):
        try:
            slack.update(msg["channel"], msg["ts"], item, site=site())
        except Exception:  # noqa: BLE001
            pass
    return "", 200


@bp.post("/api/ap/qbo/connect")
def qbo_connect():
    if not admin_ok():
        return jsonify({"error": "admin token required"}), 401
    if not qbo.configured():
        return jsonify({"error": "QBO_CLIENT_ID and QBO_CLIENT_SECRET are not set"}), 400
    st = qbo.new_state()
    Kv("qbo-state:").put(st, time.time() + 600)
    return jsonify({"url": qbo.auth_url(site() + "/api/ap/qbo/callback", st)})


@bp.get("/api/ap/qbo/callback")
def qbo_callback():
    st, code, realm = request.args.get("state", ""), request.args.get("code"), request.args.get("realmId")
    exp = Kv("qbo-state:").get(st)
    if not exp or exp < time.time() or not code or not realm:
        return "QuickBooks connection failed: the link expired or was not started here. Start again from /ap.", 400
    Kv("qbo-state:").put(st, 0)  # one use
    Kv("qbo:").put("tokens", qbo.exchange(code, site() + "/api/ap/qbo/callback", realm))
    return redirect("/ap?qbo=connected")


@bp.post("/api/ap/qbo/sync")
def qbo_sync_endpoint():
    if not admin_ok():
        return jsonify({"error": "admin token required"}), 401
    eng, _ = engine()
    return jsonify({"qbo": qbo_sync(eng)})
