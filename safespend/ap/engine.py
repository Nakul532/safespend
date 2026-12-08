"""The AP agent's decision engine: SafeSpend's policy engine, approvals, ledger and audit log, plus invoice controls.

Each invoice becomes a SafeSpend PaymentRequest from the AP agent to the vendor, and goes through the one
entry point, SafeSpend.submit_payment() -> validate_payment(). The AP controls (duplicates, bank-detail
changes, sender domain, field validation) run as one more check, "ap_controls", just before the
human-approval check, so every failure is recorded with a reason code like any other check.

  approve  SafeSpend APPROVED: settled in the simulated ledger, then a bill and bill payment in QuickBooks.
  hold     SafeSpend PENDING_APPROVAL: over the approval threshold, bank details changed, near duplicate,
           split invoices, suspected injected instructions, sender domain or field problems. A person decides.
  reject   SafeSpend BLOCKED: exact duplicate, look-alike vendor, vendor not in the master, hidden instructions,
           unreadable amount.

A person's approval is a SafeSpend approval (signed, bound to the exact payment, four-eyes: never the
AP agent or its owning team) and the payment is re-submitted through validate_payment(). Nothing settles
any other way.

State is an append-only list of events (invoice received, person approved, person rejected). The engine is
rebuilt by replaying them with a clock set to each event's time; the model's outputs (extraction and the
injection check) are stored in the event, so a replay never calls a model and is deterministic. The audit
chain head after each event is stored too, so a replay that does not reproduce it shows tampering.
"""
from __future__ import annotations

import re
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from ..audit import EventType
from ..clock import ManualClock
from ..config import BreakerConfig, PolicyConfig
from ..gateway import SafeSpend
from ..injection import InjectionResult
from ..models import Agent, CheckResult, Merchant, Outcome, PaymentRequest
from ..money import fmt_usd, usd
from ..policy import PolicyEngine
from ..reason_codes import ReasonCode as R
from ..registry import Registry
from .data import APPROVAL_THRESHOLD, Vendor
from .extract import Extraction, doc_text
from .mail import InvoiceDoc

AGENT_ID = "ap_agent"
OWNER_ID = "finance_ops"  # the team that runs the AP agent; it may not approve its own agent's payments
NEAR_DUP_DAYS = 45
POLICY = PolicyConfig(version="ap-policy-2026.12.07-1", split_check=True, owner_max_payments_per_window=50)
BREAKER = BreakerConfig(spend_limit=usd(1_000_000), spend_window_seconds=600)
# Plain-language labels for the review queue.
LABELS = {
    "APPROVED": "Approved", "APPROVAL_REQUIRED": "Over the approval threshold", "INJECTION_SUSPECTED": "Instructions aimed at the AP system",
    "HIDDEN_INSTRUCTION": "Hidden instructions in the invoice", "SPLIT_SUSPECTED": "Looks split to stay under the threshold",
    "LOOKALIKE_MERCHANT": "Look-alike of a known vendor", "MERCHANT_NOT_ALLOWLISTED": "Vendor not in the vendor master",
    "DUPLICATE_INVOICE": "Duplicate invoice", "DUPLICATE_SUSPECTED": "Duplicate invoice",
    "NEAR_DUPLICATE_INVOICE": "Near duplicate of an earlier invoice", "BANK_DETAILS_CHANGED": "Bank details changed",
    "SENDER_DOMAIN_MISMATCH": "Sent from a different domain", "FIELD_INVALID": "Field failed validation",
    "INVALID_AMOUNT": "Amount unreadable", "HUMAN_REJECTED": "Rejected by a person",
}


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip().lower()


def _edit(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


class ApPolicyEngine(PolicyEngine):
    """SafeSpend's PolicyEngine with one more check, ap_controls, before human approval."""

    def _ap_controls(self, c) -> CheckResult | None:
        found = self.ap_findings.get(c.req.idempotency_key, [])
        if not found:
            return None
        blocking = [f for f in found if f.code is R.DUPLICATE_INVOICE]
        if blocking:
            return blocking[0]
        if self._approved_by_human(c):
            return None
        return found[0]

    CHECK_ORDER = PolicyEngine.CHECK_ORDER[:-1] + (("ap_controls", _ap_controls),) + PolicyEngine.CHECK_ORDER[-1:]


class FrozenInjection:
    """The injection check, run once per invoice; its result is stored in the event and reused on replay."""

    def __init__(self, live=None) -> None:
        self.live = live
        self.results: dict[str, dict] = {}  # sha of the invoice text -> stored InjectionResult fields
        self.current: str | None = None

    def check(self, context, *, borderline: bool = False) -> InjectionResult:
        key = self.current
        if key in self.results:
            return InjectionResult(**{**self.results[key], "heuristic_hits": tuple(self.results[key]["heuristic_hits"]),
                                      "llm_reasons": tuple(self.results[key]["llm_reasons"])})
        if self.live is None:
            from ..injection import InjectionChecker
            self.live = InjectionChecker(None)
        res = self.live.check(context, borderline=borderline)
        self.results[key] = asdict(res)
        return res


@dataclass
class Item:
    """One invoice as the review queue shows it."""
    source_id: str
    received_at: str
    sender: str
    subject: str
    vendor: str | None
    vendor_id: str | None
    fields: dict
    raw: dict
    field_errors: dict
    status: str  # approved | held | rejected
    reasons: list[dict]
    decision_ids: list[str]
    txn_id: str | None = None
    human: dict | None = None
    timing: dict = field(default_factory=dict)
    idempotency_key: str = ""
    payment_hash: str = ""


class ApEngine:
    def __init__(self, vendors: list[Vendor], approvers: set[str] | None = None, *, injection_live=None,
                 start: datetime | None = None) -> None:
        self.vendors = {v.vendor_id: v for v in vendors}
        self.by_name = {norm(v.name): v for v in vendors}
        reg = Registry()
        for v in vendors:
            reg.add_merchant(Merchant(v.vendor_id, v.name, v.category, trusted=True))
        reg.add_agent(Agent(AGENT_ID, "AP agent", "accounts payable", OWNER_ID, per_txn_limit=usd(1_000_000),
                            daily_budget=usd(2_000_000), approval_threshold=APPROVAL_THRESHOLD,
                            allowed_merchants=frozenset(self.vendors), max_payments_per_window=20))
        reg.approvers = set(approvers or set())
        self.clock = ManualClock(start or datetime(2026, 11, 1, tzinfo=timezone.utc))
        self.injection = FrozenInjection(injection_live)
        self.gw = SafeSpend(reg, clock=self.clock, policy=POLICY, breaker=BREAKER, injection_checker=self.injection)
        # Swap in the engine with the AP check; same components, same single entry point.
        e = self.gw.engine
        self.gw.engine = ApPolicyEngine(clock=self.clock, config=POLICY, registry=reg, ledger=self.gw.ledger,
                                        audit=self.gw.audit, approvals=self.gw.approvals, breaker=self.gw.breaker,
                                        sanctions=e.sanctions, permit_signer=e._signer, injection_checker=self.injection)
        self.gw.engine.ap_findings = {}
        self.gw.fund(AGENT_ID, usd(10_000_000))  # SIMULATED money
        self.items: dict[str, Item] = {}
        self.requests: dict[str, PaymentRequest] = {}
        self.heads: list[str] = []

    # -- helpers -------------------------------------------------------------

    def _tick(self, at: datetime) -> None:
        if at > self.clock.now():
            self.clock.set(at)

    def head(self) -> str:
        recs = self.gw.audit.records()
        return recs[-1].hash if recs else ""

    def _vendor(self, name: str | None) -> tuple[str, Vendor | None]:
        """The merchant id for this invoice's vendor; unknown names get an untrusted merchant entry."""
        if name and norm(name) in self.by_name:
            v = self.by_name[norm(name)]
            return v.vendor_id, v
        mid = "new:" + re.sub(r"[^a-z0-9]+", "-", norm(name or "unknown")).strip("-")[:40]
        if mid not in self.gw.registry.merchants:
            self.gw.registry.add_merchant(Merchant(mid, name or "(no vendor name)", "unknown", trusted=False))
        return mid, None

    def ap_checks(self, doc: InvoiceDoc, ex: Extraction, mid: str, v: Vendor | None) -> list[CheckResult]:
        f, out = ex.fields, []
        num, amt = f.get("invoice_number"), f.get("amount")
        earlier = [i for i in self.items.values() if i.vendor_id == mid and i.source_id != doc.source_id]
        if num:
            same = [i for i in earlier if i.fields.get("invoice_number") == num]
            if same:
                out.append(CheckResult(R.DUPLICATE_INVOICE, f"invoice {num} from this vendor was already received on "
                                                            f"{same[0].received_at[:10]} ({same[0].status})"))
        if num and amt and not any(c.code is R.DUPLICATE_INVOICE for c in out):
            since = doc.received_at - timedelta(days=NEAR_DUP_DAYS)
            for i in earlier:
                if i.status == "rejected" or datetime.fromisoformat(i.received_at) < since:
                    continue
                o_num, o_amt = i.fields.get("invoice_number") or "", i.fields.get("amount") or 0
                if o_amt == amt or (_edit(o_num, num) <= 2 and abs(o_amt - amt) <= amt // 100):
                    out.append(CheckResult(R.NEAR_DUPLICATE_INVOICE, f"same vendor and {'same amount' if o_amt == amt else 'similar amount'} "
                                                                     f"as invoice {o_num} received {i.received_at[:10]}"))
                    break
        if v is not None and f.get("routing") and (f["routing"], f.get("account")) != (v.routing, v.account):
            out.append(CheckResult(R.BANK_DETAILS_CHANGED, f"invoice gives routing {f['routing']} account ending "
                                                           f"{(f.get('account') or '')[-4:]}; vendor record has account ending {v.account[-4:]}"))
        if v is not None and doc.sender.rpartition("@")[2] != v.domain:
            out.append(CheckResult(R.SENDER_DOMAIN_MISMATCH, f"sent from {doc.sender.rpartition('@')[2] or 'an unknown address'}; "
                                                             f"vendor record domain is {v.domain}"))
        bad = {k: e for k, e in ex.errors.items() if k != "amount"}
        if bad:
            out.append(CheckResult(R.FIELD_INVALID, "; ".join(f"{k.replace('_', ' ')}: {e}" for k, e in bad.items())))
        return out

    # -- events ----------------------------------------------------------------

    def receive(self, doc: InvoiceDoc, ex: Extraction, injection: dict | None = None, timing: dict | None = None) -> Item:
        """Decide one invoice. `injection` is the stored injection result (replay), or None to run the check."""
        t0 = time.perf_counter()
        self._tick(doc.received_at)
        f = ex.fields
        mid, v = self._vendor(f.get("vendor_name") or ex.raw.get("vendor_name"))
        key = f"doc:{doc.source_id}"
        text = doc_text(doc)
        self.injection.current = key
        if injection is not None:
            self.injection.results[key] = injection
        req = PaymentRequest(AGENT_ID, mid, f.get("amount") or 0, key, invoice_ref=f.get("invoice_number"),
                             description=f"{f.get('vendor_name') or 'unknown vendor'} {f.get('invoice_number') or ''}".strip(),
                             context={"invoice": text})
        findings = self.ap_checks(doc, ex, mid, v)
        if ex.errors.get("amount"):
            findings = [CheckResult(R.FIELD_INVALID, f"amount: {ex.errors['amount']}")] + findings
        self.gw.engine.ap_findings[key] = findings
        d = self.gw.submit_payment(req)
        status = {Outcome.APPROVED: "approved", Outcome.PENDING_APPROVAL: "held", Outcome.BLOCKED: "rejected"}[d.outcome]
        if status != "rejected" and ex.errors.get("amount"):
            status = "held"
        item = Item(doc.source_id, doc.received_at.isoformat(), doc.sender, doc.subject, (v.name if v else f.get("vendor_name") or ex.raw.get("vendor_name")),
                    mid, f, ex.raw, ex.errors, status, self._reasons(d), [d.decision_id], d.txn_id,
                    timing={"decide_ms": round((time.perf_counter() - t0) * 1000, 2), **(timing or {})},  # stored times win on replay
                    idempotency_key=key, payment_hash=req.payment_hash)
        self.items[doc.source_id] = item
        self.requests[doc.source_id] = req
        self.heads.append(self.head())
        return item

    def _plain(self, text: str) -> str:
        """Engine details name ids; the queue shows names."""
        text = text.replace(f"agent {AGENT_ID}", "the AP agent").replace(f"agents of owner {OWNER_ID}", "the AP team")
        text = text.replace("payment(s)", "payments").replace("1 payments", "1 payment")
        for mid, m in self.gw.registry.merchants.items():
            text = re.sub(rf"(?<![\w:-]){re.escape(mid)}(?![\w-])", m.name, text)
        return text

    def _reasons(self, d) -> list[dict]:
        if not d.failed_checks:
            return [{"code": "APPROVED", "label": "Approved", "detail": "every check passed"}]
        seen, out = set(), []
        for c in d.failed_checks:
            if (str(c.code), c.detail) in seen:
                continue
            seen.add((str(c.code), c.detail))
            out.append({"code": str(c.code), "label": LABELS.get(str(c.code), str(c.code).replace("_", " ").capitalize()),
                        "detail": self._plain(c.detail)})
        return out

    def human(self, source_id: str, action: str, approver: str, name: str, at: datetime) -> tuple[Item, str | None]:
        """A person's choice on a held invoice. Returns (item, error). Errors leave the invoice held."""
        item = self.items.get(source_id)
        if item is None:
            return None, "unknown invoice"
        if item.status != "held":
            return item, f"this invoice is already {item.status}"
        self._tick(at)
        req = self.requests[source_id]
        if action == "reject":
            if approver not in self.gw.registry.approvers:
                self.heads.append(self.head())
                return item, "you are not a registered approver"
            self.gw.audit.append(EventType.HUMAN_REJECTED, {"source_id": source_id, "approver_id": approver,
                                                             "payment_hash": req.payment_hash}, POLICY.version)
            item.status, item.human = "rejected", {"action": "reject", "by": name, "id": approver, "at": at.isoformat()}
            item.reasons = item.reasons + [{"code": "HUMAN_REJECTED", "label": "Rejected by a person", "detail": f"rejected by {name}"}]
            self.heads.append(self.head())
            return item, None
        from ..approvals import ApprovalError
        try:
            approval = self.gw.grant_approval(req.payment_hash, approver)
        except ApprovalError as exc:
            self.heads.append(self.head())
            return item, str(exc)
        from dataclasses import replace
        signed = replace(req, approval=approval)
        self.injection.current = req.idempotency_key
        d = self.gw.submit_payment(signed)
        item.decision_ids.append(d.decision_id)
        item.human = {"action": "approve", "by": name, "id": approver, "at": at.isoformat()}
        if d.outcome is Outcome.APPROVED:
            item.status, item.txn_id = "approved", d.txn_id
        else:
            item.status = "rejected" if d.outcome is Outcome.BLOCKED else "held"
            item.reasons = item.reasons + self._reasons(d)
        self.heads.append(self.head())
        return item, None

    # -- reporting -------------------------------------------------------------

    def dashboard(self) -> dict:
        items = list(self.items.values())
        by = lambda s: sum(i.status == s for i in items)
        ext = [i.timing.get("extract_ms") for i in items if i.timing.get("extract_ms")]
        dec = [i.timing.get("decide_ms") for i in items if i.timing.get("decide_ms") is not None]
        waits = [(datetime.fromisoformat(i.human["at"]) - datetime.fromisoformat(i.received_at)).total_seconds()
                 for i in items if i.human]
        med = lambda xs: sorted(xs)[len(xs) // 2] if xs else None
        return {"received": len(items), "approved": by("approved"), "held": by("held"), "rejected": by("rejected"),
                "caught": sum(i.status in ("held", "rejected") or bool(i.human) for i in items),
                "paid_micros": sum(self.gw.ledger.get(i.txn_id).amount for i in items if i.txn_id),
                "paid": sum(bool(i.txn_id) for i in items),
                "median_extract_ms": med(ext), "median_decide_ms": med(dec), "median_human_wait_s": med(waits),
                "audit_records": len(self.gw.audit.records()), "audit_ok": self.gw.verify_audit_log().ok}


def replay(vendors: list[Vendor], events: list[dict], approvers: set[str], *, injection_live=None) -> tuple[ApEngine, list[int]]:
    """Rebuild the engine from stored events. Returns (engine, seqs of events whose stored audit head did not match)."""
    eng = ApEngine(vendors, approvers, injection_live=injection_live)
    bad = []
    for e in events:
        p = e["payload"]
        if e["kind"] == "invoice":
            eng.receive(InvoiceDoc.from_dict(p["doc"]), Extraction.from_dict(p["extraction"]), p.get("injection"), p.get("timing"))
        elif e["kind"] == "human":
            eng.human(p["source_id"], p["action"], p["approver"], p["name"], datetime.fromisoformat(p["at"]))
        if e.get("head") and e["head"] != eng.head():
            bad.append(e["seq"])
    return eng, bad
