"""Deterministic checks that sit next to the models: GSTIN format + checksum, arithmetic, dates, UTR/UPI refs."""
from __future__ import annotations

import re
from datetime import date, datetime

_GSTIN_RE = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
GST_STATE = {"27": "Maharashtra", "29": "Karnataka", "07": "Delhi", "24": "Gujarat", "33": "Tamil Nadu"}


def gstin_checksum(first14: str) -> str:
    total = 0
    for i, c in enumerate(first14):
        v = _CHARS.index(c) * (1 if i % 2 == 0 else 2)
        total += v // 36 + v % 36
    return _CHARS[(36 - total % 36) % 36]


def gstin_valid(g: str | None) -> bool:
    if not g:
        return False
    g = re.sub(r"\s", "", g.upper())
    return bool(_GSTIN_RE.match(g)) and gstin_checksum(g[:14]) == g[14]


def normalize_gstin(g: str | None) -> str | None:
    return re.sub(r"\s", "", g.upper()) if g else None


def parse_date(s: str | None) -> date | None:
    if not s:
        return None
    s = s.strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y", "%d-%m-%y", "%d.%m.%Y", "%d %b %Y", "%d %B %Y", "%d %b %y", "%b %d, %Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


def parse_amount(x) -> float | None:
    if x is None:
        return None
    if isinstance(x, (int, float)):
        return float(x)
    s = re.sub(r"[^\d.\-]", "", str(x).replace(",", ""))
    try:
        return float(s) if s not in ("", ".", "-") else None
    except ValueError:
        return None


def totals_consistent(items: list[dict], subtotal, gst_total, grand_total, tol: float = 1.0) -> dict:
    """Check line sums and subtotal + GST = grand total. Returns per-check booleans."""
    line_sum = sum(parse_amount(i.get("amount")) or 0 for i in items)
    st, gt, tot = parse_amount(subtotal), parse_amount(gst_total), parse_amount(grand_total)
    out = {"lines_sum_to_subtotal": None, "subtotal_plus_gst_equals_total": None}
    if st is not None and items:
        out["lines_sum_to_subtotal"] = abs(line_sum - st) <= tol
    if st is not None and gt is not None and tot is not None:
        out["subtotal_plus_gst_equals_total"] = abs(st + gt - tot) <= tol
    return out
