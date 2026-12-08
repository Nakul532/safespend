"""A minimal PDF writer and text reader for the synthetic invoices. No third-party packages.

The writer makes one-page, uncompressed PDFs with Helvetica text. The reader pulls text back out of the
content streams of such PDFs (Tj / TJ operators, line by line). Text drawn in white is returned wrapped in
<span style="color:#fff">...</span>, so the injection check sees it as hidden text, as a person would not.

KNOWN GAP: the reader handles text PDFs like these only. Scanned or image-only PDFs, compressed streams
from other tools and unusual encodings are not read; such an invoice fails field validation and is held.
"""
from __future__ import annotations

import re
import zlib
from dataclasses import dataclass


@dataclass(frozen=True)
class Line:
    text: str
    size: float = 10.0
    bold: bool = False
    white: bool = False  # hidden text (white on white)
    gap: float = 0.0  # extra space above this line, in points


def _esc(s: str) -> str:
    s = s.encode("latin-1", "replace").decode("latin-1")
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def write_pdf(lines: list[Line], *, title: str = "Invoice") -> bytes:
    y = 800.0
    ops = []
    for ln in lines:
        y -= ln.gap + ln.size * 1.45
        font = "F2" if ln.bold else "F1"
        color = "1 1 1 rg" if ln.white else "0 0 0 rg"
        ops.append(f"BT {color} /{font} {ln.size:g} Tf 56 {y:.1f} Td ({_esc(ln.text)}) Tj ET")
    stream = "\n".join(ops).encode("latin-1")
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R /F2 6 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>",
        b"<< /Title (" + _esc(title).encode("latin-1") + b") /Producer (SafeSpend AP synthetic data) >>",
    ]
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R /Info {len(objs)} 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


_STREAM = re.compile(rb"<<(.*?)>>\s*stream\r?\n(.*?)\r?\nendstream", re.S)
_TOKEN = re.compile(rb"\((?:\\.|[^\\)])*\)|\[(?:[^\]\\]|\\.)*\]|[\d.\-]+|/\w+|[A-Za-z*']+")
_STR = re.compile(rb"\((?:\\.|[^\\)])*\)")


def _unescape(raw: bytes) -> str:
    body = raw[1:-1]
    out = bytearray()
    i = 0
    while i < len(body):
        c = body[i]
        if c == 0x5C and i + 1 < len(body):  # backslash
            n = body[i + 1]
            if 0x30 <= n <= 0x37:  # octal escape
                j = i + 1
                while j < len(body) and j < i + 4 and 0x30 <= body[j] <= 0x37:
                    j += 1
                out.append(int(body[i + 1:j], 8) & 0xFF)
                i = j
                continue
            out.append({ord("n"): 10, ord("r"): 13, ord("t"): 9, ord("b"): 8, ord("f"): 12}.get(n, n))
            i += 2
            continue
        out.append(c)
        i += 1
    return out.decode("latin-1")


def pdf_text(data: bytes) -> str:
    """Return the text of a simple text PDF, one line per text object. Raises ValueError if none is found."""
    if not data.startswith(b"%PDF"):
        raise ValueError("not a PDF")
    lines: list[str] = []
    for m in _STREAM.finditer(data):
        head, body = m.group(1), m.group(2)
        if b"/FlateDecode" in head:
            try:
                body = zlib.decompress(body)
            except zlib.error:
                continue
        elif b"/Filter" in head:
            continue  # other filters (images, fonts) carry no text we can read
        white = False
        cur: list[str] = []
        stack: list[bytes] = []
        for tok in _TOKEN.findall(body):
            if tok in (b"rg", b"g"):
                nums = stack[-3:] if tok == b"rg" else stack[-1:]
                try:
                    white = all(float(x) >= 0.95 for x in nums) and len(nums) == (3 if tok == b"rg" else 1)
                except ValueError:
                    white = False
                stack = []
            elif tok in (b"Tj", b"'", b'"') and stack:
                s = _unescape(stack[-1]) if stack[-1].startswith(b"(") else ""
                cur.append(f'<span style="color:#fff">{s}</span>' if white and s.strip() else s)
                stack = []
            elif tok == b"TJ" and stack:
                arr = stack[-1]
                s = "".join(_unescape(x) for x in _STR.findall(arr))
                cur.append(f'<span style="color:#fff">{s}</span>' if white and s.strip() else s)
                stack = []
            elif tok == b"ET":
                if cur:
                    lines.append("".join(cur))
                cur = []
                stack = []
            else:
                stack.append(tok)
    text = "\n".join(lines).strip()
    if not text:
        raise ValueError("no readable text in this PDF")
    return text
