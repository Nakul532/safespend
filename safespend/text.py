"""Small wording helpers shared by code-written text (reasons, alert explanations, evidence)."""
from __future__ import annotations


def plural(n: int, word: str, many: str | None = None) -> str:
    """"1 payment", "3 payments". The noun is the last word, so "1 untrusted merchant" works too."""
    return f"{n} {word if n == 1 else (many or word + 's')}"
