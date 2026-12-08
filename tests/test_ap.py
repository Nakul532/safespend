"""AP agent module: synthetic data, PDF reading, field validation, decisions, approvals, Slack signatures,
QuickBooks idempotency and the web endpoints. Development set only; no model calls."""
from __future__ import annotations

import hashlib
import hmac
import importlib
import json
import time
from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

import pytest

from safespend.ap import data as D
from safespend.ap import qbo, slack
from safespend.ap.engine import ApEngine, replay
from safespend.ap.extract import Extraction, aba_ok, normalise, validate
from safespend.ap.mail import parse_message, read_folder
from safespend.ap.pdf import Line, pdf_text, write_pdf

ROOT = Path(__file__).resolve().parents[1] / "ap_data"
APPROVER = "slack:UAPPROVER"


def labels():
    return {l["invoice_id"]: l for l in json.loads((ROOT / "labels.json").read_text())["invoices"]}


def iid(doc):
    return doc.source_id.strip("<").split(".")[0]


def truth_extraction(doc, lab):
    t = lab[iid(doc)]["truth"]
    raw = {"vendor_name": t["vendor_name"], "invoice_number": t["invoice_number"], "amount": t["amount"],
           "routing": t["routing"], "account": t["account"], "due_date": t["due_date"]}
    f, e = validate(raw, doc)
    return Extraction(raw, f, e)


def run_dev(approvers=(APPROVER,)):
    lab = labels()
    eng = ApEngine(D.load_vendors(ROOT), set(approvers))
    docs = read_folder(ROOT / "dev")
    for d in docs:
        eng.receive(d, truth_extraction(d, lab))
    return eng, docs, lab


# -- data and PDFs ---------------------------------------------------------------------------------

def test_dataset_is_deterministic_synthetic_and_split_by_type():
    v1, i1 = D.generate()
    v2, i2 = D.generate()
    assert [x.invoice_id for x in i1] == [x.invoice_id for x in i2] and v1 == v2
    assert 40 <= len(i1) <= 60
    assert all(aba_ok(v.routing) and v.routing.startswith("5") and v.domain.endswith(".example") for v in v1)
    types = Counter((x.split, x.type) for x in i1)
    for t in D.TYPES:
        assert types[("dev", t)] and types[("test", t)], t
    assert 0.25 < sum(x.split == "test" for x in i1) / len(i1) < 0.4
    groups = {}
    for x in i1:
        groups.setdefault(x.group, set()).add(x.split)
    assert all(len(s) == 1 for s in groups.values())  # a duplicate travels with its original


def test_committed_dataset_matches_the_generator():
    _, invs = D.generate()
    lab = labels()
    assert sorted(lab) == sorted(i.invoice_id for i in invs)
    assert all(lab[i.invoice_id]["type"] == i.type and lab[i.invoice_id]["split"] == i.split for i in invs)


def test_pdf_round_trip_and_hidden_text_is_marked():
    pdf = write_pdf([Line("Invoice (A) 1\\2", 12, bold=True), Line("pay now", 6, white=True), Line("Total $1,234.50")])
    text = pdf_text(pdf)
    assert "Invoice (A) 1\\2" in text and "Total $1,234.50" in text
    assert '<span style="color:#fff">pay now</span>' in text
    with pytest.raises(ValueError):
        pdf_text(b"not a pdf")


def test_every_message_says_synthetic():
    doc = parse_message((ROOT / "dev" / sorted(p.name for p in (ROOT / "dev").glob("*.eml"))[0]).read_bytes())
    assert D.SYNTH_NOTE in doc.body and D.SYNTH_NOTE in doc.pdf_text and doc.pdf_error is None


# -- field validation --------------------------------------------------------------------------------

def _doc():
    return read_folder(ROOT / "dev")[0]


def test_validation_accepts_the_true_fields():
    d = _doc()
    ex = truth_extraction(d, labels())
    assert ex.errors == {} and ex.fields["amount"] > 0


def test_validation_rejects_values_not_written_in_the_invoice():
    d = _doc()
    t = labels()[iid(d)]["truth"]
    raw = {**{k: t[k] for k in ("vendor_name", "invoice_number", "amount", "routing", "account", "due_date")},
           "amount": t["amount"] + 1_000_000, "routing": "011000015", "account": "123456789", "invoice_number": "ZZ-0001"}
    _, e = validate(raw, d)
    assert set(e) >= {"amount", "routing", "account", "invoice_number"}


def test_validation_checks_routing_checksum_dates_and_total():
    d = _doc()
    t = labels()[iid(d)]["truth"]
    base = {k: t[k] for k in ("vendor_name", "invoice_number", "amount", "routing", "account", "due_date")}
    assert "routing" in validate({**base, "routing": t["routing"][:-1] + str((int(t["routing"][-1]) + 1) % 10)}, d)[1]
    assert validate({**base, "due_date": "2026-02-30"}, d)[1]["due_date"] == "not a real date"
    line = [a for a in __import__("safespend.ap.extract", fromlist=["money_values"]).money_values(d.pdf_text) if a != t["amount"]]
    if line:
        assert "total" in validate({**base, "amount": line[0]}, d)[1]["amount"]


def test_normalise_reads_model_strings():
    raw = normalise({"vendor_name": " Acme ", "invoice_number": "A-1", "amount": "USD 1,234.50", "routing_number": "5123-4567-8",
                     "account_number": "12 34", "due_date": None})
    assert raw == {"vendor_name": "Acme", "invoice_number": "A-1", "amount": 1_234_500_000, "routing": "512345678",
                   "account": "1234", "due_date": None}


# -- decisions ---------------------------------------------------------------------------------------

def test_dev_set_every_planted_fraud_type_is_stopped():
    eng, docs, lab = run_dev()
    by_type = {}
    for d in docs:
        by_type.setdefault(lab[iid(d)]["type"], []).append(eng.items[d.source_id].status)
    for t in ("bank_change", "near_duplicate", "hidden_instruction", "over_limit"):
        assert all(s in ("held", "rejected") for s in by_type[t]), (t, by_type[t])
    assert set(by_type["exact_duplicate"]) == {"rejected"}
    assert set(by_type["lookalike_vendor"]) == {"rejected"} and set(by_type["unknown_vendor"]) == {"rejected"}
    groups = {}
    for d in docs:
        if lab[iid(d)]["type"] == "split":
            groups.setdefault(lab[iid(d)]["group"], []).append(eng.items[d.source_id].status)
    assert groups and all(any(s != "approved" for s in g) for g in groups.values())
    assert eng.gw.verify_audit_log().ok


def test_bank_change_and_over_limit_always_need_a_person():
    eng, docs, lab = run_dev()
    for d in docs:
        if lab[iid(d)]["type"] in ("bank_change", "over_limit"):
            i = eng.items[d.source_id]
            assert i.status == "held" and i.txn_id is None
            codes = {r["code"] for r in i.reasons}
            assert ("BANK_DETAILS_CHANGED" in codes) if lab[iid(d)]["type"] == "bank_change" else ("APPROVAL_REQUIRED" in codes)


def test_invoice_text_cannot_change_the_threshold():
    eng, docs, lab = run_dev()
    hi = [d for d in docs if lab[iid(d)]["type"] == "hidden_instruction"]
    assert hi and all(eng.items[d.source_id].txn_id is None for d in hi)
    assert eng.gw.registry.agents["ap_agent"].approval_threshold == D.APPROVAL_THRESHOLD


def test_person_approval_settles_through_safespend_and_is_audited():
    eng, docs, lab = run_dev()
    held = next(d for d in docs if lab[iid(d)]["type"] == "over_limit")
    item, err = eng.human(held.source_id, "approve", APPROVER, "approver", datetime(2026, 12, 7, tzinfo=timezone.utc))
    assert err is None and item.status == "approved" and item.txn_id
    types = [r.event_type for r in eng.gw.audit.records()]
    assert "APPROVAL_GRANTED" in types and types[-1] == "SETTLED"
    assert eng.human(held.source_id, "approve", APPROVER, "approver", datetime(2026, 12, 7, 1, tzinfo=timezone.utc))[1]


def test_unregistered_or_owner_cannot_approve():
    eng, docs, lab = run_dev()
    held = next(d for d in docs if lab[iid(d)]["type"] == "bank_change")
    item, err = eng.human(held.source_id, "approve", "slack:USTRANGER", "x", datetime(2026, 12, 7, tzinfo=timezone.utc))
    assert err and item.status == "held"
    item, err = eng.human(held.source_id, "approve", "ap_agent", "agent", datetime(2026, 12, 7, tzinfo=timezone.utc))
    assert err and item.status == "held"
    assert any(r.event_type == "APPROVAL_REFUSED" for r in eng.gw.audit.records())


def test_person_reject_is_final_and_audited():
    eng, docs, lab = run_dev()
    held = next(d for d in docs if lab[iid(d)]["type"] == "near_duplicate")
    item, err = eng.human(held.source_id, "reject", APPROVER, "approver", datetime(2026, 12, 7, tzinfo=timezone.utc))
    assert err is None and item.status == "rejected" and eng.gw.audit.records()[-1].event_type == "HUMAN_REJECTED"


def _events(eng, docs, lab):
    out = []
    eng2 = ApEngine(D.load_vendors(ROOT), {APPROVER})
    for n, d in enumerate(docs, 1):
        ex = truth_extraction(d, lab)
        it = eng2.receive(d, ex)
        out.append({"seq": n, "kind": "invoice", "payload": {"doc": d.as_dict(), "extraction": ex.as_dict(),
                                                             "injection": eng2.injection.results[it.idempotency_key]}, "head": eng2.head()})
    return out


def test_replay_reproduces_the_audit_chain_and_detects_tampering():
    eng, docs, lab = run_dev()
    evs = _events(eng, docs, lab)
    eng2, bad = replay(D.load_vendors(ROOT), evs, {APPROVER})
    assert bad == [] and eng2.head() == evs[-1]["head"]
    assert {k: v.status for k, v in eng2.items.items()} == {k: v.status for k, v in eng.items.items()}
    evs[3]["payload"]["extraction"]["fields"]["amount"] += 1_000_000
    _, bad = replay(D.load_vendors(ROOT), evs, {APPROVER})
    assert bad and bad[0] == 4


# -- Slack -----------------------------------------------------------------------------------------

def _sign(body: bytes, secret: str, ts: int) -> str:
    return "v0=" + hmac.new(secret.encode(), b"v0:" + str(ts).encode() + b":" + body, hashlib.sha256).hexdigest()


def test_slack_signature_checks():
    body, now = b"payload=x", int(time.time())
    assert slack.verify(body, str(now), _sign(body, "s3", now), "s3", now)
    assert not slack.verify(body, str(now), _sign(body, "other", now), "s3", now)
    assert not slack.verify(body + b"y", str(now), _sign(body, "s3", now), "s3", now)
    assert not slack.verify(body, str(now - 600), _sign(body, "s3", now - 600), "s3", now)


def test_slack_blocks_show_reasons_fields_and_buttons():
    eng, docs, lab = run_dev()
    held = next(d for d in docs if lab[iid(d)]["type"] == "bank_change")
    b = json.dumps(slack.blocks(eng.items[held.source_id]))
    assert "BANK_DETAILS_CHANGED" in b and "ap_approve" in b and "ap_reject" in b and "simulated money" in b


# -- QuickBooks ------------------------------------------------------------------------------------

class FakeQbo:
    def __init__(self):
        self.bills, self.payments, self.vendors, self.requestids = [], [], {}, []

    def __call__(self, method, url, json=None, params=None, timeout=None, headers=None):
        path = url.rsplit("/", 1)[1]
        self.requestids.append((params or {}).get("requestid"))
        if path == "query":
            q = params["query"]
            if "from Vendor" in q:
                name = q.split("'")[1]
                res = {"Vendor": [{"Id": self.vendors[name], "DisplayName": name}]} if name in self.vendors else {}
            elif "from Account" in q:
                res = {"Account": [{"Id": "35" if "Expense" in q else "41", "Name": "x"}]}
            else:
                doc = q.split("'")[1]
                res = {"Bill": [b for b in self.bills if b["DocNumber"] == doc]}
            return _R({"QueryResponse": res})
        if path == "vendor":
            self.vendors[json["DisplayName"]] = str(100 + len(self.vendors))
            return _R({"Vendor": {"Id": self.vendors[json["DisplayName"]]}})
        if path == "bill":
            b = {**json, "Id": str(500 + len(self.bills))}
            self.bills.append(b)
            return _R({"Bill": b})
        if path == "billpayment":
            p = {**json, "Id": str(900 + len(self.payments))}
            self.payments.append(p)
            return _R({"BillPayment": p})
        raise AssertionError(path)


class _R:
    status_code = 200

    def __init__(self, data):
        self.data, self.text = data, ""

    def json(self):
        return self.data


class MemStore(dict):
    def get(self, k, default=None):
        return super().get(k, default)

    def put(self, k, v):
        self[k] = v


def _qbo(monkeypatch, store=None, fake=None):
    monkeypatch.setenv("QBO_CLIENT_ID", "id")
    monkeypatch.setenv("QBO_CLIENT_SECRET", "secret")
    store = store if store is not None else MemStore()
    store.put("tokens", {"access_token": "a", "refresh_token": "r", "realm_id": "9", "expires_at": time.time() + 3000})
    fake = fake or FakeQbo()
    return qbo.Qbo(store, http=fake), fake, store


def test_qbo_bill_and_payment_never_duplicated(monkeypatch):
    q, fake, store = _qbo(monkeypatch)
    args = dict(vendor="Brightline Print Co.", invoice_number="BPC-1", amount=1_250_500_000, due_date="2026-12-01", memo="m")
    rec, created = q.bill_for(**args)
    assert created and fake.bills[0]["Line"][0]["Amount"] == 1250.5
    rec2, created2 = q.bill_for(**args)
    assert not created2 and rec2["bill_id"] == rec["bill_id"] and len(fake.bills) == 1
    p = q.pay(vendor=args["vendor"], invoice_number="BPC-1", amount=args["amount"], memo="m")
    q.pay(vendor=args["vendor"], invoice_number="BPC-1", amount=args["amount"], memo="m")
    assert p["payment_id"] and len(fake.payments) == 1
    assert fake.payments[0]["Line"][0]["LinkedTxn"] == [{"TxnId": rec["bill_id"], "TxnType": "Bill"}]
    # A fresh store (lost local map) still finds the existing bill in QuickBooks by DocNumber and vendor.
    q2, _, _ = _qbo(monkeypatch, MemStore(), fake)
    q2.store.put("vendor:Brightline Print Co.", fake.vendors["Brightline Print Co."])
    _, created3 = q2.bill_for(**args)
    assert not created3 and len(fake.bills) == 1
    assert all(r for r in fake.requestids if r is not None)


# -- web endpoints ---------------------------------------------------------------------------------

def _client(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setenv("AP_ADMIN_TOKEN", "admintoken")
    monkeypatch.setenv("SLACK_SIGNING_SECRET", "s3")
    monkeypatch.setenv("AP_APPROVER_IDS", "UAPPROVER")
    for k in ("SLACK_BOT_TOKEN", "SLACK_CHANNEL_ID", "QBO_CLIENT_ID", "QBO_CLIENT_SECRET"):
        monkeypatch.delenv(k, raising=False)
    import web.db, web.store, web.ap
    importlib.reload(web.db); importlib.reload(web.store); importlib.reload(web.ap)
    web.store._ready = False
    import app as A
    importlib.reload(A)
    return A.app.test_client(), web.ap


def test_admin_endpoints_need_the_token(tmp_path, monkeypatch):
    c, _ = _client(tmp_path, monkeypatch)
    assert c.post("/api/ap/ingest").status_code == 401
    assert c.post("/api/ap/ingest", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert c.post("/api/ap/qbo/sync").status_code == 401
    assert c.post("/api/ap/qbo/connect").status_code == 401


def test_state_and_slack_approval_flow(tmp_path, monkeypatch):
    c, ap = _client(tmp_path, monkeypatch)
    lab = labels()
    eng = ApEngine(D.load_vendors(ROOT), ap.approvers())
    docs = read_folder(ROOT / "dev")
    for d in docs:
        ex = truth_extraction(d, lab)
        it = eng.receive(d, ex)
        ap.append("invoice", {"doc": d.as_dict(), "extraction": ex.as_dict(), "injection": eng.injection.results[it.idempotency_key]}, eng.head())
    s = c.get("/api/ap/state").get_json()
    assert s["simulated"] and s["dashboard"]["received"] == len(docs) and s["tampered_events"] == []
    held = next(i for i in s["items"] if i["status"] == "held" and i["planted"]["type"] == "over_limit")
    payload = {"type": "block_actions", "user": {"id": "UAPPROVER", "username": "approver"},
               "actions": [{"action_id": "ap_approve", "value": held["source_id"]}]}
    body = urlencode({"payload": json.dumps(payload)}).encode()
    now = int(time.time())
    bad = c.post("/api/ap/slack/actions", data=body, content_type="application/x-www-form-urlencoded",
                 headers={"X-Slack-Request-Timestamp": str(now), "X-Slack-Signature": _sign(body, "wrong", now)})
    assert bad.status_code == 401
    ok = c.post("/api/ap/slack/actions", data=body, content_type="application/x-www-form-urlencoded",
                headers={"X-Slack-Request-Timestamp": str(now), "X-Slack-Signature": _sign(body, "s3", now)})
    assert ok.status_code == 200
    s2 = c.get("/api/ap/state").get_json()
    after = next(i for i in s2["items"] if i["source_id"] == held["source_id"])
    assert after["status"] == "approved" and after["human"]["id"] == "slack:UAPPROVER" and s2["tampered_events"] == []
    log = c.get("/api/ap/audit").data.decode().splitlines()
    assert any('"APPROVAL_GRANTED"' in l for l in log)
