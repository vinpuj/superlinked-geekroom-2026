"""Koffee-with-Karan-hamper agent: one inbox item in, one auditable case record out.

    ingest (SIE speech / OCR / doc)  ->  type + extract (SIE)  ->  match against masters (SIE embed + rerank)
    ->  rules + decision (explained)  ->  reply in the sender's language  ->  guard (SIE)  ->  approval gate
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from . import extract as ex
from . import reply as rp
from . import rules as rl
from . import sie
from .match import NO_MATCH, Matcher
from .store import AS_OF, OUT, Masters, ReviewQueue
from .validators import parse_amount, parse_date


class Agent:
    def __init__(self, review: ReviewQueue | None = None) -> None:
        self.m = Masters()
        self.matcher = Matcher(self.m)
        self.review = review or ReviewQueue()
        self.approvals: list[dict[str, Any]] = []

    # ------------------------------------------------------------------ helpers
    def _ledger_by_ref(self, ref: str | None) -> dict[str, Any] | None:
        if not ref:
            return None
        r = re.sub(r"\D", "", str(ref)) or str(ref)
        for row in self.m.ledger:
            if r and (re.sub(r"\D", "", row["Ref No"]) == r or row["Ref No"] == str(ref)):
                return row
        return None

    def _queue(self, case_id: str, kind: str, reason: str, candidates: list[dict[str, Any]] | None = None, **extra: Any) -> str:
        return self.review.add({"case": case_id, "kind": kind, "reason": reason, "candidates": candidates or [], **extra})

    def _approval(self, case_id: str, action: str, amount: float, payee: str, detail: str) -> dict[str, Any]:
        n = max([int(x["id"].split("-")[1]) for x in self.approvals] or [0]) + 1  # max+1 so IDs stay unique after a reprocess
        a = {"id": f"APR-{n:03d}", "case": case_id, "action": action, "amount_inr": amount, "payee": payee,
             "detail": detail, "status": "pending_human_approval"}
        self.approvals.append(a)
        return a

    # ------------------------------------------------------------------ entry
    def process(self, path: Path) -> dict[str, Any]:
        start_calls = len(sie.USAGE.calls)
        case_id = path.stem
        item = ex.ingest(path)
        kind, kind_conf = ex.doc_type(item)
        case: dict[str, Any] = {
            "case_id": case_id,
            "input": {"file": path.name, "modality": item["modality"], "channel": item["channel"], "language": item["language"],
                      "doc_type": kind, "doc_type_confidence": kind_conf, "text": item["text"], "notes": item["notes"]},
        }
        if item["modality"] == "voice":
            case["input"]["asr_confidence"] = item.get("asr_confidence")
        handler = {"customer_order": self._order, "supplier_invoice": self._invoice, "bank_export": self._bank}[kind]
        handler(case, item)
        calls = sie.USAGE.calls[start_calls:]
        case["sie_calls"] = [{"model": c["model"], "task": c["task"], "credits": c["credits"]} for c in calls]
        case["sie_credits"] = round(sum(c["credits"] for c in calls), 2)
        return case

    # ------------------------------------------------------------------ customer orders
    def _order(self, case: dict[str, Any], item: dict[str, Any]) -> None:
        cid = case["case_id"]
        rec = ex.extract_record(item, "customer_order", AS_OF.isoformat())
        case["extraction"] = rec
        rules: list[dict[str, Any]] = []
        matches: list[dict[str, Any]] = []
        unresolved = False

        if item.get("asr_confidence") is not None and item["asr_confidence"] < 0.5:
            rid = self._queue(cid, "voice_note", "Transcript unreliable; a person must listen.", [])
            rules.append(rl.R("R-ASR", "ask", f"Voice transcript is unreliable ({item['asr_confidence']:.0%}); queued {rid}."))
            case["matches"] = []
            case["rules"] = rules
            case["decision"] = {"status": "needs_review", "reasons": [r["detail"] for r in rules], "summary": "Voice note could not be transcribed reliably; routed to a human."}
            case["messages"] = []
            case["approvals"] = []
            return

        # 1. Who is asking?
        who_query = item.get("sender_phone") or rec.get("customer_name_mentioned") or ""
        cm = self.matcher.match(who_query, "customer", context=item["text"][:200])
        if cm.status != "matched" and rec.get("customer_name_mentioned"):
            cm2 = self.matcher.match(f"{rec['customer_name_mentioned']} {item['text'][:120]}", "customer")
            cm = cm2 if cm2.status == "matched" else cm
        matches.append({"role": "customer", **cm.to_dict()})
        if cm.status != "matched":
            unresolved = True
            self._queue(cid, "customer", "Could not identify the customer.", [c.__dict__ for c in cm.candidates], reference=who_query, store="customer")
        cust = self.m.cust[cm.best.id] if cm.best else None

        # 2. What do they want?
        lines: list[dict[str, Any]] = []
        order_total = 0.0
        delivery = parse_date(rec.get("delivery_date"))
        clarify_options: list[str] = []
        for it in rec.get("items") or []:
            pm = self.matcher.match(it["reference"], "product")
            matches.append({"role": "product", "reference": it["reference"], **pm.to_dict()})
            qty = int(it.get("qty") or 0)
            if pm.status != "matched" or not qty:
                unresolved = True
                clarify_options = [c.name for c in pm.candidates[:2] if c.evidence.get("rerank", 0) >= 0.30]
                self._queue(cid, "product", f"{NO_MATCH}: '{it['reference']}'", [c.__dict__ for c in pm.candidates], qty=qty, reference=it["reference"], store="product")
                lines.append({"reference": it["reference"], "qty": qty, "status": "needs_clarification", "candidates": [c.id for c in pm.candidates[:2]]})
                continue
            sku = self.m.sku[pm.best.id]
            lr, fill, total = rl.order_line_rules(sku, qty, delivery)
            rules += lr
            order_total += total
            lines.append({"reference": it["reference"], "sku": sku["sku"], "name": sku["name"], "match_confidence": pm.best.confidence, "qty_requested": qty,
                          "qty_fillable": fill, "unit_price": sku["price"], "gst_pct": sku["gst"], "line_total_incl_gst": total,
                          "status": "partial" if fill < qty else "ok"})

        # 3. Money: advance in the ledger, then credit
        advance_verified = 0.0
        claimed = parse_amount(rec.get("advance_amount_inr"))
        ref = rec.get("payment_reference")
        if claimed or ref:
            row = self._ledger_by_ref(ref)
            ar = rl.advance_rule(claimed, ref, row)
            if ar:
                rules.append(ar)
                advance_verified = ar.get("amount", 0.0) if ar["outcome"] == "pass" else (float(row["Credit"] or 0) if row else 0.0)
                if row:
                    mm = self.matcher.match(row["Narration"].split("/")[3], "customer")
                    matches.append({"role": "payment_payer", "reference": row["Narration"], **mm.to_dict()})
        if cust:
            rules.append(rl.credit_rule(cust, order_total, advance_verified))

        if not any(l.get("sku") or l["status"] == "needs_clarification" for l in lines):
            unresolved = True
            rid = self._queue(cid, "order", "No order lines could be extracted from the message.", [])
            rules.append(rl.R("R-EXTRACT", "ask", f"No items could be read from the message; queued {rid} for a person."))
        status = rl.overall(rules, unresolved)
        reasons = [r["detail"] for r in rules if r["outcome"] in ("hold", "ask", "partial")] or ["All checks passed."]
        if unresolved:
            reasons = [f"{NO_MATCH} for: " + ", ".join(l["reference"] for l in lines if l["status"] == "needs_clarification")] + reasons if clarify_options or any(l["status"] == "needs_clarification" for l in lines) else reasons
        case["items"] = lines
        case["order_total_incl_gst"] = round(order_total, 2)
        case["advance_verified"] = advance_verified
        case["matches"] = matches
        case["rules"] = rules
        case["decision"] = {"status": status, "reasons": reasons, "summary": self._summary_order(status, cust, lines, order_total)}

        # 4. Reply in the sender's language, guard, approval gate
        lang = item["language"] if item["language"] in ("en", "hi", "hinglish") else (cust or {}).get("preferred_lang", "en")
        name = (cust or {}).get("contact") or rec.get("customer_name_mentioned") or "there"
        ok_lines = [l for l in lines if l.get("sku") and l["qty_fillable"]]
        facts: dict[str, Any] = {"name": name, "date": delivery.strftime("%d %b %Y") if delivery else None,
                                 "lines": "; ".join(f"{l['qty_fillable']} x {l['name']}" for l in ok_lines),
                                 "total": rl.inr(order_total) if order_total else None,
                                 "short": "; ".join(f"{l['qty_requested'] - l['qty_fillable']} x {l['name']}" for l in lines if l["status"] == "partial")}
        msgs: list[dict[str, Any]] = []
        if not ok_lines and not any(l["status"] == "needs_clarification" for l in lines):
            pass  # nothing readable: no customer message, a person handles it
        elif status == "needs_review" and any(l["status"] == "needs_clarification" for l in lines):
            facts["options"] = " or ".join(clarify_options) if clarify_options else "the exact product name and quantity"
            msgs.append(rp.compose("order_clarify", lang, facts, audience="customer", commits_money=False, to=f"customer:{name}"))
        elif status == "hold":
            msgs.append(rp.compose("order_hold", lang, {"name": name}, audience="customer", commits_money=False, to=f"customer:{name}"))
        elif ok_lines:
            kindm = "order_partial" if status == "partial_ready_for_approval" else "order_confirmed"
            msgs.append(rp.compose(kindm, lang, facts, audience="customer", commits_money=True, to=f"customer:{name}"))
        case["messages"] = msgs
        case["approvals"] = []
        if ok_lines and status in ("ready_for_approval", "partial_ready_for_approval"):
            case["approvals"].append(self._approval(cid, "confirm_order_and_raise_purchase_orders", round(order_total, 2), cust["id"] if cust else "?",
                                                    f"{sum(l['qty_fillable'] for l in ok_lines)} units across {len(ok_lines)} line{'s' if len(ok_lines) != 1 else ''}"))
        if status == "hold":
            self._queue(cid, "rule_hold", "; ".join(reasons), [], customer=cust["id"] if cust else None)

    @staticmethod
    def _summary_order(status: str, cust: dict[str, Any] | None, lines: list[dict[str, Any]], total: float) -> str:
        who = cust["name"] if cust else "unknown customer"
        n = sum(1 for l in lines if l.get("sku"))
        return {"ready_for_approval": f"Order from {who}: {n} line(s) matched, {rl.inr(total)} incl. GST. Waiting for a person to approve.",
                "partial_ready_for_approval": f"Order from {who}: part can be filled now ({rl.inr(total)} incl. GST); the rest is short on stock. Waiting for approval.",
                "hold": f"Order from {who} is held by a rule; nothing is committed.",
                "needs_review": f"Order from {who} has a reference the agent will not guess; a person must pick."}[status]

    # ------------------------------------------------------------------ supplier invoices and bills
    def _invoice(self, case: dict[str, Any], item: dict[str, Any]) -> None:
        cid = case["case_id"]
        rec = ex.extract_record(item, "supplier_invoice", AS_OF.isoformat())
        case["extraction"] = rec
        rules: list[dict[str, Any]] = []
        matches: list[dict[str, Any]] = []
        fields = rec.get("_fields", {})

        # 1. Which supplier? Exact identifiers first (GSTIN, phone, UPI), else the written name.
        keys = " ".join(str(rec.get(k) or "") for k in ("supplier_gstin", "supplier_phone", "supplier_upi"))
        sm = self.matcher.match(f"{rec.get('supplier_name') or ''} {keys}".strip(), "supplier")
        matches.append({"role": "supplier", "reference": rec.get("supplier_name"), **sm.to_dict()})
        sup = self.m.sup[sm.best.id] if sm.best else None
        unresolved = sm.status != "matched"
        hint = None
        if unresolved:
            self._queue(cid, "supplier", f"{NO_MATCH}: '{rec.get('supplier_name')}' on {item['file']}", [c.__dict__ for c in sm.candidates],
                        amount=rec.get("grand_total"), note=item.get("forwarded_note"), reference=rec.get("supplier_name"), store="supplier")

        # 2. Line items -> catalogue
        lines: list[dict[str, Any]] = []
        for it in rec.get("items") or []:
            desc = f"{it.get('item_code') or ''} {it.get('description') or ''}".strip()
            if re.search(r"deliver|tempo|freight|charges", desc, re.I):
                lines.append({"description": desc, "qty": it.get("qty"), "unit_price": it.get("unit_price"), "amount": it.get("amount"), "sku": None, "kind": "charge"})
                continue
            pm = self.matcher.match(desc, "product")
            matches.append({"role": "product", "reference": desc, **pm.to_dict()})
            lines.append({"description": desc, "sku": pm.best.id if pm.best else None, "match_confidence": pm.best.confidence if pm.best else None,
                          "qty": it.get("qty"), "unit_price": it.get("unit_price"), "amount": it.get("amount"), "kind": "item"})
        if unresolved and not sup:
            # Evidence the agent can show a reviewer, but will not act on alone.
            sk = [self.m.sku[l["sku"]]["supplier"] for l in lines if l.get("sku")]
            if sk:
                hint = {"supplier": sk[0], "basis": f"catalogue links {lines[0]['sku']} to {sk[0]}", "accepted": False}

        # 3. Rules
        rules.append(rl.gstin_rule(rec.get("supplier_gstin"), sup))
        rules.append(rl.math_rule(rec.get("checks", {})))
        po = None
        if sup:
            ref = rec.get("po_reference")
            po = next((p for p in self.m.pos if (ref and p["po"] == ref) or (p["supplier"] == sup["id"] and any(l.get("sku") == pi["sku"] for l in lines for pi in p["items"]))), None)
            rules.append(rl.three_way_rule(po, [l for l in lines if l["kind"] == "item"], self.m.sku))
            dr = rl.delivery_rule(parse_date(rec.get("delivery_date")), parse_date(po["delivery"]) if po else None)
            if dr:
                rules.append(dr)

        # 4. Money: what is actually still payable (verified against the ledger, not the bill's say-so)
        total = parse_amount(rec.get("grand_total")) or 0.0
        paid_row = self._ledger_by_ref(rec.get("payment_reference"))
        paid = float(paid_row["Debit"] or 0) if paid_row else 0.0
        claimed_adv = parse_amount(rec.get("advance_paid")) or 0.0
        if claimed_adv and abs(claimed_adv - paid) > 1:
            rules.append(rl.R("R-ADVANCE", "ask", f"Bill says {rl.inr(claimed_adv)} already paid; ledger confirms {rl.inr(paid)}."))
        elif paid:
            rules.append(rl.R("R-ADVANCE", "pass", f"Advance {rl.inr(paid)} verified in ledger (ref {paid_row['Ref No']})."))
        payable = round(total - paid, 2)
        un = rl.unregistered_payout_rule(bool(rec.get("supplier_gstin")), payable) if sup else None
        if un:
            rules.append(un)

        status = rl.overall(rules, unresolved)
        reasons = [r["detail"] for r in rules if r["outcome"] in ("hold", "ask")]
        if unresolved:
            reasons.insert(0, sm.message)
            status = "needs_review" if status != "hold" else "hold"
        case["items"] = lines
        case["matches"] = matches
        case["rules"] = rules
        case["money"] = {"grand_total": total, "paid_per_ledger": paid, "payable": payable}
        if hint:
            case["supplier_hint"] = hint
        case["decision"] = {"status": status, "reasons": reasons or ["All checks passed."],
                            "summary": self._summary_invoice(status, sup, rec, payable)}

        # 5. Messages + approval gate
        msgs: list[dict[str, Any]] = []
        case["approvals"] = []
        if sup and status in ("ready_for_approval", "partial_ready_for_approval"):
            lang = "hinglish" if item["language"] != "en" or sup["category"] == "flowers" else "en"
            msgs.append(rp.compose("supplier_ack", lang, {"name": sup["name"], "bill": rec.get("invoice_number"), "payable": rl.inr(payable)},
                                   audience="supplier", commits_money=True, to=f"supplier:{sup['id']}"))
            case["approvals"].append(self._approval(cid, "pay_supplier_via_upi", payable, sup["id"], f"bill {rec.get('invoice_number')} to {sup['upi']}"))
        elif status in ("needs_review", "hold"):
            note = f"Bill {rec.get('invoice_number') or '(no number)'}, {rl.inr(total)}: " + "; ".join(reasons[:2])
            msgs.append(rp.compose("order_hold", "en", {"name": "owner"}, audience="internal owner", commits_money=False, to="internal:owner")
                        | {"text": f"[Koffee-with-Karan-hamper] Needs a person. {note}", "source": "internal notice (no LLM)"})
            if status == "hold":
                self._queue(cid, "rule_hold", "; ".join(reasons), [], supplier=sup["id"] if sup else None)
        case["messages"] = msgs

    @staticmethod
    def _summary_invoice(status: str, sup: dict[str, Any] | None, rec: dict[str, Any], payable: float) -> str:
        nm = sup["name"] if sup else (rec.get("supplier_name") or "unknown supplier")
        return {"ready_for_approval": f"Bill {rec.get('invoice_number')} from {nm} matches its PO. {rl.inr(payable)} payable; payout waits for a person.",
                "partial_ready_for_approval": f"Bill from {nm} mostly checks out; see notes.",
                "hold": f"Bill from {nm} is held by a rule; no payment staged.",
                "needs_review": f"Bill from {nm}: the agent will not guess the vendor; routed to a person with the candidates."}[status]

    # ------------------------------------------------------------------ bank / UPI export
    def _bank(self, case: dict[str, Any], item: dict[str, Any]) -> None:
        cid = case["case_id"]
        rows = ex.parse_bank_export(item["text"])
        out_rows: list[dict[str, Any]] = []
        for r in rows:
            store = "customer" if r["direction"] == "credit" else "supplier"
            mm = self.matcher.match(r["counterparty_text"], store)
            row = {**r, "match": mm.to_dict(), "action": ""}
            if mm.status != "matched":
                rid = self._queue(cid, "bank_row", f"{NO_MATCH}: '{r['counterparty_text']}' ({rl.inr(r['amount'])} {r['direction']})", [c.__dict__ for c in mm.candidates], ref=r["ref"], reference=r["counterparty_text"], store=store)
                row["action"] = f"review {rid}"
            elif r["direction"] == "credit":
                cust = self.m.cust[mm.best.id]
                row["action"] = f"receipt from {cust['name']}; allocate against open order only after a person confirms" if r["ref"].startswith("N") else f"receipt from {cust['name']}"
            else:
                row["action"] = f"payment to {self.m.sup[mm.best.id]['name']} recorded"
            out_rows.append(row)
        unmatched = [r for r in out_rows if r["match"]["status"] != "matched"]
        case["rows"] = out_rows
        case["matches"] = [{"role": "bank_counterparty", "reference": r["counterparty_text"], **r["match"]} for r in out_rows]
        case["rules"] = [rl.R("R-LEDGER", "ask" if unmatched else "pass", f"{len(out_rows) - len(unmatched)}/{len(out_rows)} rows matched to a known party; {len(unmatched)} sent to review.")]
        case["decision"] = {"status": "needs_review" if unmatched else "ready_for_approval",
                            "reasons": [r["match"]["message"] for r in unmatched] or ["All rows matched."],
                            "summary": f"Reconciled {len(out_rows)} bank rows; {len(unmatched)} could not be matched confidently and were not guessed."}
        case["messages"] = []
        case["approvals"] = []


def save_case(case: dict[str, Any]) -> Path:
    OUT.mkdir(parents=True, exist_ok=True)
    p = OUT / f"{case['case_id']}.json"
    p.write_text(json.dumps(case, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return p
