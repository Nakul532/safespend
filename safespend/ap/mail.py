"""Invoice email: parse a message, read a Gmail inbox read-only over IMAP, and seed the inbox.

Ingestion is read-only: the mailbox is opened with EXAMINE and messages are fetched with BODY.PEEK[],
so nothing is marked read, moved or deleted. Seeding (seed_inbox) is separate and only used to put the
synthetic invoices into the dedicated demo inbox with IMAP APPEND; it sends no email.
"""
from __future__ import annotations

import email
import hashlib
import imaplib
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from email import policy
from email.utils import parseaddr, parsedate_to_datetime
from pathlib import Path

from ..clock import SystemClock
from .pdf import pdf_text

MAX_PDF_BYTES = 2_000_000
MAX_TEXT = 12_000


@dataclass(frozen=True)
class InvoiceDoc:
    source_id: str  # Message-ID (or a hash of the message), the ingestion idempotency key
    sender: str  # email address only
    subject: str
    received_at: datetime
    body: str
    pdf_name: str | None
    pdf_text: str  # "" when there is no readable PDF
    pdf_error: str | None = None

    def as_dict(self) -> dict:
        return {"source_id": self.source_id, "sender": self.sender, "subject": self.subject,
                "received_at": self.received_at.isoformat(), "body": self.body, "pdf_name": self.pdf_name,
                "pdf_text": self.pdf_text, "pdf_error": self.pdf_error}

    @staticmethod
    def from_dict(d: dict) -> "InvoiceDoc":
        return InvoiceDoc(**{**d, "received_at": datetime.fromisoformat(d["received_at"])})


def parse_message(raw: bytes) -> InvoiceDoc:
    m = email.message_from_bytes(raw, policy=policy.default)
    sender = parseaddr(str(m.get("From", "")))[1].lower()
    subject = str(m.get("Subject", ""))[:300]
    try:
        received = parsedate_to_datetime(str(m.get("Date"))).astimezone(timezone.utc)
    except (TypeError, ValueError):
        received = SystemClock().now()
    mid = str(m.get("Message-ID") or "").strip() or "sha256:" + hashlib.sha256(raw).hexdigest()[:32]
    body_part = m.get_body(preferencelist=("plain",))
    body = body_part.get_content() if body_part is not None else ""
    pdf_name, text, err = None, "", None
    for part in m.iter_attachments():
        if part.get_content_type() == "application/pdf" or (part.get_filename() or "").lower().endswith(".pdf"):
            pdf_name = part.get_filename()
            data = part.get_content()
            if len(data) > MAX_PDF_BYTES:
                err = "PDF too large"
                break
            try:
                text = pdf_text(data)[:MAX_TEXT]
            except ValueError as exc:
                err = str(exc)
            break
    if pdf_name is None:
        err = "no PDF attached"
    return InvoiceDoc(mid, sender, subject, received, body[:MAX_TEXT], pdf_name, text, err)


def read_folder(folder: Path) -> list[InvoiceDoc]:
    """Local source (tests and the eval): every .eml in a folder, oldest first."""
    docs = [parse_message(p.read_bytes()) for p in sorted(folder.glob("*.eml"))]
    return sorted(docs, key=lambda d: (d.received_at, d.source_id))


def _imap(host: str | None = None, user: str | None = None, password: str | None = None) -> imaplib.IMAP4_SSL:
    host = host or os.environ.get("AP_IMAP_HOST", "imap.gmail.com")
    user = user or os.environ.get("AP_IMAP_USER")
    password = password or os.environ.get("AP_IMAP_PASSWORD")
    if not user or not password:
        raise RuntimeError("AP_IMAP_USER and AP_IMAP_PASSWORD are not set")
    c = imaplib.IMAP4_SSL(host, timeout=30)
    c.login(user, password.replace(" ", ""))
    return c


def fetch_inbox(seen: set[str], *, mailbox: str = "INBOX", limit: int = 100, conn=None) -> list[InvoiceDoc]:
    """New invoice emails, oldest first. Read-only: EXAMINE + BODY.PEEK[]; messages already seen are skipped."""
    c = conn or _imap()
    try:
        typ, _ = c.select(mailbox, readonly=True)  # imaplib sends EXAMINE for readonly=True
        if typ != "OK":
            raise RuntimeError(f"cannot open {mailbox}")
        typ, data = c.uid("SEARCH", None, "ALL")
        uids = (data[0] or b"").split()[-limit * 3:]
        out = []
        for uid in uids:
            typ, hdr = c.uid("FETCH", uid, "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
            mid = (hdr[0][1] if hdr and isinstance(hdr[0], tuple) else b"").decode("latin-1").partition(":")[2].strip()
            if mid and mid in seen:
                continue
            typ, msg = c.uid("FETCH", uid, "(BODY.PEEK[])")
            if typ == "OK" and msg and isinstance(msg[0], tuple):
                doc = parse_message(msg[0][1])
                if doc.source_id not in seen:
                    out.append(doc)
            if len(out) >= limit:
                break
        return sorted(out, key=lambda d: (d.received_at, d.source_id))
    finally:
        if conn is None:
            try:
                c.logout()
            except Exception:  # noqa: BLE001 - logout failures do not matter
                pass


def seed_inbox(folder: Path, *, mailbox: str = "INBOX") -> int:
    """Put every .eml in a folder into the demo inbox with IMAP APPEND (no email is sent). Skips ones already there."""
    c = _imap()
    try:
        c.select(mailbox)
        typ, data = c.search(None, "HEADER", "X-SafeSpend-Synthetic", "true")
        have = set()
        for num in (data[0] or b"").split():
            typ, hdr = c.fetch(num, "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
            have.add((hdr[0][1] if hdr and isinstance(hdr[0], tuple) else b"").decode("latin-1").partition(":")[2].strip())
        n = 0
        for p in sorted(folder.glob("*.eml")):
            raw = p.read_bytes()
            doc = parse_message(raw)
            if doc.source_id in have:
                continue
            c.append(mailbox, None, imaplib.Time2Internaldate(doc.received_at), raw)
            n += 1
        return n
    finally:
        c.logout()
