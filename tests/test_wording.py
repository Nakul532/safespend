"""Counts in code-written text agree with their nouns: "1 payment", never "1 payments"."""
from __future__ import annotations

import re

from safespend import ReasonCode as R, usd
from safespend.aml import AmlConfig
from safespend.aml import rules
from safespend.evidence import build
from safespend.investigator import code_reason, code_summary
from safespend.synth import generate
from safespend.text import plural
from conftest import START, req, txn
from test_aml import H, reg
from test_policy import set_agent

NOUNS = r"payment|agent|merchant|alert|day|hour|minute|line|note|case|review|attempt|trie|check"
ONE_PLURAL = re.compile(rf"(?<![\d.,$])\b1 (?:[\w-]+ )?(?:{NOUNS})s\b")
MANY_SINGULAR = re.compile(rf"(?<![\d.,$])\b(?:0|[2-9]|\d{{2,}}) (?:[\w-]+ )?(?:{NOUNS})\b(?!s)")


def bad(text: str) -> list[str]:
    return [m.group(0) for rx in (ONE_PLURAL, MANY_SINGULAR) for m in rx.finditer(text)]


def test_plural():
    assert plural(1, "payment") == "1 payment" and plural(0, "payment") == "0 payments"
    assert bad("made 1 payments") and bad("3 trusted merchant here") and not bad("1 payment, 2 agents, $1 payments")
    assert plural(3, "untrusted merchant") == "3 untrusted merchants" and plural(2, "entry", "entries") == "2 entries"


def test_shift_text_has_no_count_noun_mismatch():
    found = []
    for seed in (42, 7, 11, 301):
        sh = generate(seed)
        queue = frozenset(a.alert_id for a in sh.alerts)
        for a in sh.alerts:
            hist = [t for t in sh.txns if a.subject_type == "agent" and t.agent_id == a.subject_id and t.timestamp < a.raised_at][-60:]
            pack = build(a, sh.by_id, sh.registry, pool=sh.pool, queue=queue, history=hist or None)
            texts = [a.explanation, code_summary(pack)["text"], code_reason(pack)["text"], *(f.text for f in pack.facts)]
            found += [x for t in texts for x in bad(t)]
    assert not found, found[:5]


def test_rule_explanation_with_a_count_of_one():
    cfg = AmlConfig(round_min_count=1)
    ts = [txn("agent_002", "m_computemesh", usd(10), START)]
    out = rules.round_amounts(ts, reg(), cfg)
    assert out and out[0].explanation.startswith("1 payment in exact") and not bad(out[0].explanation)


def test_velocity_reason_with_a_count_of_one(guard, clock):
    set_agent(guard, "agent_001", max_payments_per_window=1)
    assert guard.submit_payment(req(amount=usd("0.001"))).approved
    d = guard.submit_payment(req(amount=usd("0.002")))
    assert d.reason_code is R.VELOCITY_EXCEEDED
    detail = d.failed_checks[0].detail
    assert detail.startswith("1 payment in the last") and not bad(detail)


def test_history_line_with_one_earlier_payment():
    sh = generate(42)
    a = next(x for x in sh.alerts if x.subject_type == "agent")
    one = [t for t in sh.txns if t.agent_id == a.subject_id][:1]
    f = next(f for f in build(a, sh.by_id, sh.registry, history=one).facts if f.kind == "history")
    assert "made 1 payment over" in f.text and not bad(f.text)
