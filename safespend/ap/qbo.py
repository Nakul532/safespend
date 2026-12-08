"""QuickBooks Online (sandbox): approved invoices become a Bill and a recorded BillPayment.

OAuth 2.0 authorization-code flow, accounting scope only. Tokens live in the app database (never in git);
the access token is refreshed when it expires, and the newest refresh token is kept.

Duplicates never create a second bill, three ways: (1) the AP engine rejects duplicate invoices before
anything is approved; (2) this module records every bill it creates under (vendor, invoice number) and
reuses it; (3) before creating, it asks QuickBooks for a bill with the same DocNumber and vendor, and every
create call carries a requestid, so a retried request is not applied twice by Intuit.
"""
from __future__ import annotations

import base64
import hashlib
import os
import secrets
from typing import Any, Callable
from urllib.parse import urlencode

import requests

from ..clock import SystemClock
from ..money import fmt_usd

AUTH_URL = "https://appcenter.intuit.com/connect/oauth2"
TOKEN_URL = "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"
SCOPE = "com.intuit.quickbooks.accounting"
MINOR = "75"


def _now() -> float:
    return SystemClock().now().timestamp()


def api_base() -> str:
    return ("https://sandbox-quickbooks.api.intuit.com" if os.environ.get("QBO_ENV", "sandbox") == "sandbox"
            else "https://quickbooks.api.intuit.com")


def configured() -> bool:
    return bool(os.environ.get("QBO_CLIENT_ID") and os.environ.get("QBO_CLIENT_SECRET"))


def auth_url(redirect_uri: str, state: str) -> str:
    return AUTH_URL + "?" + urlencode({"client_id": os.environ["QBO_CLIENT_ID"], "response_type": "code", "scope": SCOPE,
                                       "redirect_uri": redirect_uri, "state": state})


def _basic() -> str:
    raw = f"{os.environ['QBO_CLIENT_ID']}:{os.environ['QBO_CLIENT_SECRET']}".encode()
    return "Basic " + base64.b64encode(raw).decode()


def exchange(code: str, redirect_uri: str, realm_id: str) -> dict:
    r = requests.post(TOKEN_URL, data={"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri},
                      headers={"Authorization": _basic(), "Accept": "application/json"}, timeout=15)
    r.raise_for_status()
    t = r.json()
    return {"access_token": t["access_token"], "refresh_token": t["refresh_token"], "realm_id": realm_id,
            "expires_at": _now() + int(t.get("expires_in", 3600)) - 120}


class Qbo:
    """A small QuickBooks client. `store` is a get(key)/put(key, value) store for tokens and the bill map."""

    def __init__(self, store, http: Callable[..., Any] | None = None) -> None:
        self.store = store
        self.http = http or requests.request

    # -- auth --------------------------------------------------------------------

    def tokens(self) -> dict | None:
        return self.store.get("tokens")

    def connected(self) -> bool:
        return bool(self.tokens())

    def _access(self) -> tuple[str, str]:
        t = self.tokens()
        if not t:
            raise RuntimeError("QuickBooks is not connected")
        if _now() >= t["expires_at"]:
            r = requests.post(TOKEN_URL, data={"grant_type": "refresh_token", "refresh_token": t["refresh_token"]},
                              headers={"Authorization": _basic(), "Accept": "application/json"}, timeout=15)
            r.raise_for_status()
            n = r.json()
            t = {**t, "access_token": n["access_token"], "refresh_token": n.get("refresh_token", t["refresh_token"]),
                 "expires_at": _now() + int(n.get("expires_in", 3600)) - 120}
            self.store.put("tokens", t)
        return t["access_token"], t["realm_id"]

    def _req(self, method: str, path: str, *, body: dict | None = None, params: dict | None = None) -> dict:
        token, realm = self._access()
        url = f"{api_base()}/v3/company/{realm}/{path}"
        r = self.http(method, url, json=body, params={**(params or {}), "minorversion": MINOR}, timeout=15,
                      headers={"Authorization": f"Bearer {token}", "Accept": "application/json", "Content-Type": "application/json"})
        if r.status_code >= 400:
            raise RuntimeError(f"QuickBooks {path} failed: HTTP {r.status_code} {r.text[:300]}")
        return r.json()

    def query(self, q: str) -> dict:
        return self._req("GET", "query", params={"query": q}).get("QueryResponse", {})

    @staticmethod
    def _q(s: str) -> str:
        return s.replace("\\", "\\\\").replace("'", "\\'")

    # -- reference data ---------------------------------------------------------------

    def vendor_id(self, name: str) -> str:
        key = "vendor:" + name
        if (v := self.store.get(key)):
            return v
        found = self.query(f"select Id, DisplayName from Vendor where DisplayName = '{self._q(name)}'").get("Vendor", [])
        vid = found[0]["Id"] if found else self._req("POST", "vendor", body={"DisplayName": name[:100]},
                                                     params={"requestid": _rid("vendor", name)})["Vendor"]["Id"]
        self.store.put(key, vid)
        return vid

    def account_id(self, kind: str) -> str:
        key = "account:" + kind
        if (v := self.store.get(key)):
            return v
        accts = self.query(f"select Id, Name from Account where AccountType = '{kind}' maxresults 1").get("Account", [])
        if not accts:
            raise RuntimeError(f"no {kind} account in this QuickBooks company")
        self.store.put(key, accts[0]["Id"])
        return accts[0]["Id"]

    # -- bills ------------------------------------------------------------------------

    def bill_for(self, *, vendor: str, invoice_number: str, amount: int, due_date: str | None, memo: str) -> tuple[dict, bool]:
        """Return (bill record, created_now). Never creates a second bill for the same vendor + invoice number."""
        key = f"bill:{vendor}:{invoice_number}"
        if (rec := self.store.get(key)):
            return rec, False
        vid = self.vendor_id(vendor)
        doc = invoice_number[:21]
        found = [b for b in self.query(f"select * from Bill where DocNumber = '{self._q(doc)}'").get("Bill", [])
                 if b.get("VendorRef", {}).get("value") == vid]
        if found:
            rec = {"bill_id": found[0]["Id"], "doc_number": doc, "amount": amount, "reused": True}
            self.store.put(key, rec)
            return rec, False
        body = {"VendorRef": {"value": vid}, "DocNumber": doc,
                "Line": [{"Amount": amount / 1e6, "DetailType": "AccountBasedExpenseLineDetail", "Description": memo[:4000],
                          "AccountBasedExpenseLineDetail": {"AccountRef": {"value": self.account_id("Expense")}}}],
                "PrivateNote": "SafeSpend AP: synthetic invoice, simulated money. " + memo[:3000]}
        if due_date:
            body["DueDate"] = due_date
        b = self._req("POST", "bill", body=body, params={"requestid": _rid("bill", key)})["Bill"]
        rec = {"bill_id": b["Id"], "doc_number": doc, "amount": amount, "reused": False}
        self.store.put(key, rec)
        return rec, True

    def pay(self, *, vendor: str, invoice_number: str, amount: int, memo: str) -> dict:
        key = f"bill:{vendor}:{invoice_number}"
        rec = self.store.get(key)
        if not rec:
            raise RuntimeError("no bill to pay")
        if rec.get("payment_id"):
            return rec
        body = {"VendorRef": {"value": self.vendor_id(vendor)}, "PayType": "Check", "TotalAmt": amount / 1e6,
                "CheckPayment": {"BankAccountRef": {"value": self.account_id("Bank")}},
                "Line": [{"Amount": amount / 1e6, "LinkedTxn": [{"TxnId": rec["bill_id"], "TxnType": "Bill"}]}],
                "PrivateNote": "SafeSpend AP simulated payment " + memo[:3000]}
        p = self._req("POST", "billpayment", body=body, params={"requestid": _rid("pay", key)})["BillPayment"]
        rec = {**rec, "payment_id": p["Id"]}
        self.store.put(key, rec)
        return rec


def _rid(kind: str, key: str) -> str:
    """Stable requestid for Intuit's idempotency: the same create is never applied twice."""
    salt = os.environ.get("AP_SIGNING_KEY", "safespend-ap")
    return hashlib.sha256(f"{salt}:{kind}:{key}".encode()).hexdigest()[:36]


def new_state() -> str:
    return secrets.token_urlsafe(24)


def memo_for(item) -> str:
    return (f"Invoice {item.fields.get('invoice_number')} from {item.vendor}, {fmt_usd(item.fields.get('amount') or 0)}; "
            f"SafeSpend decisions {', '.join(item.decision_ids)}; ledger {item.txn_id}"
            + (f"; approved by {item.human['by']}" if item.human else "; approved by policy"))
