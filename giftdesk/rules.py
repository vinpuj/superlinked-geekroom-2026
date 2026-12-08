"""Business rules, written down. Each rule returns {id, outcome, detail}; outcome is pass | partial | hold | ask | info.

These are the "rules that live in someone's head" for a corporate gifting desk: credit, stock, lead time,
GST registration, three-way match. Swap the numbers in store.POLICY; the agent explains every outcome from these records.
"""
from __future__ import annotations

from datetime import date
from typing import Any

from .store import AS_OF, POLICY
from .validators import gstin_valid, parse_date


def R(id: str, outcome: str, detail: str, **extra: Any) -> dict[str, Any]:
    return {"id": id, "outcome": outcome, "detail": detail, **extra}


def inr(x: float) -> str:
    s = f"{abs(x):,.0f}" if float(x).is_integer() else f"{abs(x):,.2f}"
    return ("-" if x < 0 else "") + "₹" + s


# ------------------------------------------------------------------ customer orders
def order_line_rules(sku: dict[str, Any], qty: int, delivery: date | None) -> tuple[list[dict[str, Any]], int, float]:
    """Returns (rules, fillable_qty, line_total_incl_gst)."""
    rules: list[dict[str, Any]] = []
    fill = qty
    if qty > sku["stock"]:
        fill = sku["stock"]
        rules.append(R("R-STOCK", "partial", f"{sku['sku']} {sku['name']}: asked {qty}, only {sku['stock']} in stock; can fill {fill} now, {qty - fill} short."))
    else:
        rules.append(R("R-STOCK", "pass", f"{sku['sku']}: {qty} requested, {sku['stock']} in stock."))
    if delivery:
        days = (delivery - AS_OF).days
        if days < sku["lead_days"]:
            rules.append(R("R-LEAD", "hold", f"{sku['sku']} needs {sku['lead_days']} days lead time; delivery date {delivery} is {days} days away."))
        else:
            rules.append(R("R-LEAD", "pass", f"{sku['sku']}: {days} days to delivery, lead time {sku['lead_days']}."))
    line_total = round(fill * sku["price"] * (1 + sku["gst"] / 100), 2)
    return rules, fill, line_total


def credit_rule(customer: dict[str, Any], order_total: float, advance_verified: float) -> dict[str, Any]:
    exposure = customer["outstanding"] + order_total - advance_verified
    limit = customer["credit_limit"]
    if exposure > limit:
        return R("R-CREDIT", "hold", f"{customer['name']}: outstanding {inr(customer['outstanding'])} + this order {inr(order_total)}"
                 f"{' - verified advance ' + inr(advance_verified) if advance_verified else ''} = {inr(exposure)}, above the {inr(limit)} credit limit.",
                 exposure=exposure, limit=limit)
    return R("R-CREDIT", "pass", f"Exposure {inr(exposure)} within the {inr(limit)} credit limit.", exposure=exposure, limit=limit)


def advance_rule(claimed: float | None, ref: str | None, ledger_row: dict[str, Any] | None) -> dict[str, Any] | None:
    if not claimed and not ref:
        return None
    if ledger_row is None:
        return R("R-ADVANCE", "ask", f"Customer says advance {inr(claimed or 0)} (ref {ref}) but no such credit in the bank/UPI ledger; not counted.")
    got = float(ledger_row["Credit"] or 0)
    if claimed and abs(got - claimed) > 1:
        return R("R-ADVANCE", "ask", f"Ledger shows {inr(got)} for ref {ref}, customer claims {inr(claimed)}; counting only the ledger amount.")
    return R("R-ADVANCE", "pass", f"Advance {inr(got)} verified in ledger (ref {ref}, {ledger_row['Date']}).", amount=got)


# ------------------------------------------------------------------ supplier invoices
def gstin_rule(doc_gstin: str | None, master: dict[str, Any] | None) -> dict[str, Any]:
    if not doc_gstin:
        return R("R-GSTIN", "info", "No GSTIN on the document (unregistered supplier or kachha bill): no input tax credit can be claimed.")
    if not gstin_valid(doc_gstin):
        return R("R-GSTIN", "hold", f"GSTIN {doc_gstin} fails the checksum; possible OCR error or wrong number.")
    if master and master.get("gstin") and master["gstin"] != doc_gstin:
        return R("R-GSTIN", "hold", f"GSTIN {doc_gstin} differs from the supplier master ({master['gstin']}).")
    return R("R-GSTIN", "pass", f"GSTIN {doc_gstin} valid (checksum) and matches the supplier master.")


def math_rule(checks: dict[str, Any]) -> dict[str, Any]:
    bad = [k for k, v in checks.items() if v is False]
    if bad:
        return R("R-MATH", "hold", "Arithmetic check failed: " + ", ".join(bad).replace("_", " ") + ".")
    return R("R-MATH", "pass", "Line amounts and totals reconcile.")


def three_way_rule(po: dict[str, Any] | None, lines: list[dict[str, Any]], catalogue: dict[str, Any]) -> dict[str, Any]:
    if po is None:
        return R("R-3WAY", "hold", "No purchase order found for this supplier and these items; cannot three-way match.")
    tol = POLICY["price_tolerance_pct"]
    problems: list[str] = []
    for ln in lines:
        sku = ln.get("sku")
        po_line = next((p for p in po["items"] if p["sku"] == sku), None)
        if po_line is None:
            problems.append(f"{sku or ln.get('description')} is not on {po['po']}")
            continue
        if ln.get("qty") is not None and ln["qty"] > po_line["qty"]:
            problems.append(f"{sku}: billed {ln['qty']} > PO {po_line['qty']}")
        if ln.get("unit_price") and abs(ln["unit_price"] - po_line["rate"]) / po_line["rate"] * 100 > tol:
            problems.append(f"{sku}: rate {ln['unit_price']} vs PO {po_line['rate']} (> {tol}% tolerance)")
    if problems:
        return R("R-3WAY", "hold", f"{po['po']} mismatch: " + "; ".join(problems) + ".")
    return R("R-3WAY", "pass", f"Matches {po['po']} on item, quantity and rate (tolerance {tol}%).")


def unregistered_payout_rule(has_gstin: bool, amount: float) -> dict[str, Any] | None:
    if has_gstin:
        return None
    if amount > POLICY["unregistered_payout_limit"]:
        return R("R-UNREG", "hold", f"Unregistered supplier, payout {inr(amount)} above the {inr(POLICY['unregistered_payout_limit'])} limit: needs owner sign-off and a proper bill.")
    return R("R-UNREG", "info", "Unregistered supplier, payout under the limit.")


def delivery_rule(delivered: date | None, promised: date | None) -> dict[str, Any] | None:
    if delivered and promised and delivered > promised:
        return R("R-DELIVERY", "info", f"Delivered {delivered}, promised {promised}: {(delivered - promised).days} days late.")
    return None


def overall(rules: list[dict[str, Any]], unresolved: bool) -> str:
    outs = [r["outcome"] for r in rules]
    if "hold" in outs:
        return "hold"
    if unresolved or "ask" in outs:
        return "needs_review"
    if "partial" in outs:
        return "partial_ready_for_approval"
    return "ready_for_approval"
