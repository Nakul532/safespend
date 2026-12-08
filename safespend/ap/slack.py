"""Slack: post held invoices with Approve / Reject buttons, verify button clicks, update the message.

Every click is checked against Slack's request signature (signing secret, 5-minute window) before
anything happens, and the clicking Slack user becomes the approver id ("slack:<user id>") that SafeSpend's
approval service checks: only registered approvers may approve, and never the AP agent or its owner.
"""
from __future__ import annotations

import hashlib
import hmac
import os

import requests

from ..clock import SystemClock
from ..money import fmt_usd
from .engine import Item

API = "https://slack.com/api/"
MAX_SKEW_S = 300


def configured() -> bool:
    return bool(os.environ.get("SLACK_BOT_TOKEN") and os.environ.get("SLACK_CHANNEL_ID") and os.environ.get("SLACK_SIGNING_SECRET"))


def verify(body: bytes, timestamp: str | None, signature: str | None, secret: str | None = None, now: float | None = None) -> bool:
    secret = secret if secret is not None else os.environ.get("SLACK_SIGNING_SECRET", "")
    if not secret or not timestamp or not signature:
        return False
    try:
        ts = int(timestamp)
    except ValueError:
        return False
    if abs((now if now is not None else SystemClock().now().timestamp()) - ts) > MAX_SKEW_S:
        return False
    base = b"v0:" + timestamp.encode() + b":" + body
    want = "v0=" + hmac.new(secret.encode(), base, hashlib.sha256).hexdigest()
    return hmac.compare_digest(want, signature)


def _money(m) -> str:
    return fmt_usd(m) if m is not None else "unreadable"


def blocks(item: Item, *, site: str = "") -> list[dict]:
    f = item.fields
    acct = (f.get("account") or "")[-4:]
    status = {"held": "Held for a person", "approved": "Approved", "rejected": "Rejected"}[item.status]
    reasons = "\n".join(f"• *{r['label']}* ({r['code']}): {r['detail']}" for r in item.reasons if r["code"] != "APPROVED")
    out = [
        {"type": "header", "text": {"type": "plain_text", "text": f"{status}: {item.vendor or 'Unknown vendor'} {_money(f.get('amount'))}"[:150]}},
        {"type": "context", "elements": [{"type": "mrkdwn", "text": "SafeSpend AP · *synthetic invoice, simulated money*"}]},
        {"type": "section", "text": {"type": "mrkdwn", "text": ("*Why it was held*\n" + reasons)[:2900] if reasons else "*No reasons recorded*"}},
        {"type": "section", "fields": [
            {"type": "mrkdwn", "text": f"*Vendor*\n{item.vendor or '-'}"},
            {"type": "mrkdwn", "text": f"*Invoice*\n{f.get('invoice_number') or item.raw.get('invoice_number') or '-'}"},
            {"type": "mrkdwn", "text": f"*Amount*\n{_money(f.get('amount'))}"},
            {"type": "mrkdwn", "text": f"*Due*\n{f.get('due_date') or '-'}"},
            {"type": "mrkdwn", "text": f"*Bank on invoice*\n{('routing ' + f['routing'] + ', account …' + acct) if f.get('routing') else 'none (vendor record)'}"},
            {"type": "mrkdwn", "text": f"*From*\n{item.sender}"},
        ]},
    ]
    if item.field_errors:
        out.append({"type": "context", "elements": [{"type": "mrkdwn", "text": "Field checks: " + "; ".join(
            f"{k.replace('_', ' ')} {v}" for k, v in item.field_errors.items())[:2900]}]})
    if item.status == "held":
        out.append({"type": "actions", "block_id": "ap_decision", "elements": [
            {"type": "button", "action_id": "ap_approve", "style": "primary", "text": {"type": "plain_text", "text": "Approve"},
             "value": item.source_id[:2000],
             "confirm": {"title": {"type": "plain_text", "text": "Approve this payment?"},
                         "text": {"type": "mrkdwn", "text": f"Pays {_money(f.get('amount'))} to {item.vendor or 'this vendor'} (simulated)."},
                         "confirm": {"type": "plain_text", "text": "Approve"}, "deny": {"type": "plain_text", "text": "Cancel"}}},
            {"type": "button", "action_id": "ap_reject", "style": "danger", "text": {"type": "plain_text", "text": "Reject"},
             "value": item.source_id[:2000]},
        ]})
    elif item.human:
        verb = "Approved" if item.human["action"] == "approve" else "Rejected"
        out.append({"type": "context", "elements": [{"type": "mrkdwn", "text": f"{verb} by <@{item.human['id'].removeprefix('slack:')}> · "
                                                                               f"outcome: *{item.status}* · recorded in the audit log"}]})
    if site:
        out.append({"type": "context", "elements": [{"type": "mrkdwn", "text": f"<{site}/ap|Open the review queue>"}]})
    return out


def _call(method: str, payload: dict, timeout: float = 8.0) -> dict:
    r = requests.post(API + method, json=payload, timeout=timeout,
                      headers={"Authorization": f"Bearer {os.environ['SLACK_BOT_TOKEN']}", "Content-Type": "application/json; charset=utf-8"})
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(f"Slack {method} failed: {data.get('error', r.status_code)}")
    return data


def post(item: Item, *, site: str = "") -> tuple[str, str]:
    d = _call("chat.postMessage", {"channel": os.environ["SLACK_CHANNEL_ID"], "text": f"Held invoice: {item.vendor} {_money(item.fields.get('amount'))}",
                                   "blocks": blocks(item, site=site), "unfurl_links": False})
    return d["channel"], d["ts"]


def update(channel: str, ts: str, item: Item, *, site: str = "") -> None:
    _call("chat.update", {"channel": channel, "ts": ts, "text": f"Invoice {item.status}: {item.vendor}", "blocks": blocks(item, site=site)})


def ephemeral(channel: str, user: str, text: str) -> None:
    _call("chat.postEphemeral", {"channel": channel, "user": user, "text": text})
