"""Messy input -> typed records with per-field confidence.

Layers (all SIE):  Whisper / LightOnOCR / docling turn the input into text  ->  GLiNER2.5-Decide types the document
-> Qwen3.5-4B fills a strict JSON schema -> GLiNER2 entity spans ground each scalar field in the source text
-> deterministic validators (GSTIN checksum, arithmetic, dates) adjust confidence.
"""
from __future__ import annotations

import csv
import io
import json
import re
from pathlib import Path
from typing import Any

from . import sie
from .validators import gstin_valid, normalize_gstin, parse_amount, parse_date, totals_consistent

DOC_TYPES = ["customer order", "supplier invoice", "handwritten bill", "bank statement export"]


# ------------------------------------------------------------------ language
def detect_language(text: str) -> str:
    deva = len(re.findall(r"[ऀ-ॿ]", text))
    letters = len(re.findall(r"[A-Za-zऀ-ॿ]", text)) or 1
    if deva / letters > 0.35:
        return "hi"
    hinglish_markers = r"\b(bhaiya|chahiye|bhej|dena|kar|hai|hu|hoon|bhi|wala|wale|tak|mil|gaya|baki|karo|kya|nahi|aap|hamare|bolo|lagana|diya)\b"
    if len(re.findall(hinglish_markers, text.lower())) >= 2:
        return "hinglish"
    return "en"


# ------------------------------------------------------------------ ingest
def ingest(path: Path) -> dict[str, Any]:
    """Return {kind, channel, text, language, sender_phone, confidence, notes} for any supported input file."""
    meta_path = path.with_suffix(".meta.json")
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    ext = path.suffix.lower()
    out: dict[str, Any] = {"file": path.name, "channel": meta.get("channel", "file"), "sender_phone": meta.get("sender_phone"),
                           "forwarded_note": meta.get("forwarded_note"), "notes": []}
    if ext == ".txt":  # WhatsApp export line: [dd/mm/yy, hh:mm am] +91 98xxx xxxxx: message
        raw = path.read_text(encoding="utf-8")
        m = re.match(r"\[(?P<ts>[^\]]+)\]\s*(?P<who>[^:]+?):\s*(?P<msg>.*)", raw.strip(), re.S)
        if m:
            out["sender_phone"] = out["sender_phone"] or (m["who"] if re.search(r"\d{5}", m["who"]) else None)
            out["timestamp"] = m["ts"]
            out["text"], out["modality"] = m["msg"].strip(), "text"
        else:
            out["text"], out["modality"] = raw.strip(), "text"
        out["asr_confidence"] = None
    elif ext in (".wav", ".mp3", ".ogg", ".m4a", ".opus", ".flac"):
        # Pick the ASR language hint from who is speaking (customer master), default Hindi for this market.
        from .store import Masters
        digits = re.sub(r"\D", "", out.get("sender_phone") or "")[-10:]
        cust = next((c for c in Masters().customers if any(re.sub(r"\D", "", ph)[-10:] == digits for ph in c["phones"])), None) if digits else None
        asr_lang = (cust or {}).get("preferred_lang", "hi")
        tr = sie.transcribe(path.read_bytes(), language=asr_lang if asr_lang in ("hi", "en") else "hi")
        out["asr_language_hint"] = asr_lang
        text = tr["text"]
        out["modality"] = "voice"
        out["detected_audio_language"] = tr["language"]
        # Whisper can loop on bad audio. A repeated n-gram is a signal to distrust the transcript, not to use it.
        words = text.split()
        rep = len(words) - len(set(words))
        out["asr_confidence"] = 0.35 if (len(words) > 12 and rep / len(words) > 0.6) else 0.9
        if out["asr_confidence"] < 0.5:
            out["notes"].append("Transcript looks degenerate (repeating tokens); needs a human listen.")
        out["text"] = text
    elif ext in (".png", ".jpg", ".jpeg", ".webp"):
        data = path.read_bytes()
        printed = sie.ocr_image(data, ext.strip("."))
        out["modality"] = "image"
        out["ocr_printed"] = printed
        out["text"] = printed
    elif ext == ".pdf":
        out["modality"] = "pdf"
        out["text"] = sie.parse_document(str(path))
    elif ext == ".csv":
        out["modality"] = "csv"
        out["text"] = path.read_text(encoding="utf-8")
    else:
        raise ValueError(f"unsupported input: {path.name}")
    out["language"] = detect_language(out["text"])
    return out


def doc_type(item: dict[str, Any]) -> tuple[str, float]:
    if item["modality"] == "csv":
        return "bank_export", 1.0
    labels = ["customer order", "supplier invoice", "handwritten bill"]
    res = sie.classify(item["text"][:1500], labels)
    top = res[0]
    if item["modality"] in ("text", "voice"):
        # Chat messages and voice notes come from customers; the classifier is only trusted to type documents.
        # Score reported is the model's score for "customer order".
        co = next((c["score"] for c in res if c["label"] == "customer order"), 0.0)
        return "customer_order", round(float(co), 3)
    mapping = {"customer order": "customer_order", "supplier invoice": "supplier_invoice", "handwritten bill": "supplier_invoice"}
    t = mapping[top["label"]]
    # Deterministic backstop for obvious cases: invoices carry GSTIN/invoice words; orders come from a phone with items + 'chahiye'.
    if re.search(r"\b(invoice|bill no|bill\b|total|gstin|kachha)\b", item["text"].lower()) and item["modality"] in ("pdf", "image"):
        t = "supplier_invoice"
    return t, round(float(top["score"]), 3)


# ------------------------------------------------------------------ structured extraction
_ORDER_SCHEMA = """{
 "customer_name_mentioned": string|null,
 "items": [{"reference": string (exactly how the sender wrote the product, keep Hindi/Hinglish), "qty": integer|null, "notes": string|null}],
 "delivery_date": "YYYY-MM-DD"|null,
 "delivery_city": string|null,
 "advance_amount_inr": number|null,
 "payment_reference": string|null (UTR / UPI ref as written),
 "add_on_to_previous_order": boolean,
 "special_instructions": string|null
}"""

_INVOICE_SCHEMA = """{
 "invoice_number": string|null,
 "invoice_date": "YYYY-MM-DD"|null,
 "supplier_name": string|null (as printed or written; if only a descriptor like 'graffiti vendor' is written, copy it exactly),
 "supplier_gstin": string|null,
 "supplier_phone": string|null,
 "supplier_upi": string|null,
 "recipient_name": string|null,
 "recipient_gstin": string|null,
 "po_reference": string|null,
 "items": [{"item_code": string|null, "description": string, "hsn": string|null, "qty": number|null, "unit_price": number|null, "amount": number|null, "gst_rate_pct": number|null}],
 "subtotal": number|null,
 "gst_total": number|null,
 "grand_total": number|null,
 "payment_reference": string|null,
 "advance_paid": number|null,
 "delivery_date": "YYYY-MM-DD"|null
}"""


def _llm_extract(kind: str, text: str, today: str, forwarded_note: str | None) -> dict[str, Any]:
    schema = _ORDER_SCHEMA if kind == "customer_order" else _INVOICE_SCHEMA
    sys_msg = ("You extract fields from messy Indian business documents (English, Hindi, Hinglish). Return ONE JSON object matching the "
               "schema. Use null for anything not present; never invent values. Dates are DD/MM/YY or DD-MM-YY in India: convert to "
               f"YYYY-MM-DD. Today is {today}; an order that says '28 Oct' means the next 28 October. Amounts are INR numbers without commas. "
               "Convert Hindi number words and Devanagari digits to numerals. Copy numbers that are printed in the document; NEVER compute or "
               "infer totals, taxes or subtotals yourself (use null if not printed). grand_total is the final amount payable as printed.\nSchema:\n" + schema)
    user = f"Document text:\n\"\"\"\n{text}\n\"\"\""
    if forwarded_note:
        user += f"\nForwarding note from the sender (context only, do not extract from it): {forwarded_note}"
    return sie.chat_json([{"role": "system", "content": sys_msg}, {"role": "user", "content": user}], max_tokens=900)


def _compact(s: Any) -> str:
    return re.sub(r"[\s,]", "", str(s)).lower()


def _ground(value: Any, text: str, spans: list[dict[str, Any]]) -> tuple[float, str]:
    """How well is this value supported by the source text? Span model score if it found it, substring otherwise."""
    if value in (None, "", []):
        return 0.0, "absent"
    v = _compact(value)
    for sp in spans:
        if v and (v in _compact(sp["text"]) or _compact(sp["text"]) in v):
            return round(float(sp["score"]), 2), "span-model"
    t = _compact(text)
    if v in t:
        return 0.88, "substring"
    if isinstance(value, (int, float)):
        for token in re.findall(r"\d[\d,]*\.?\d*", text):
            if abs((parse_amount(token) or -1) - float(value)) < 0.01:
                return 0.85, "numeric-match"
    return 0.45, "inferred"


def extract_record(item: dict[str, Any], kind: str, today: str) -> dict[str, Any]:
    text = item["text"]
    raw = _llm_extract(kind, text, today, item.get("forwarded_note") if kind == "supplier_invoice" else None)
    labels = ["invoice number", "supplier name", "GSTIN", "payment reference", "UPI reference number", "date", "amount", "phone number"]
    try:
        spans = sie.entities(text[:3000], labels)
    except Exception:
        spans = []
    conf: dict[str, Any] = {}
    scalar_keys = (["invoice_number", "invoice_date", "supplier_name", "supplier_gstin", "supplier_phone", "supplier_upi", "recipient_name",
                    "recipient_gstin", "po_reference", "subtotal", "gst_total", "grand_total", "payment_reference", "advance_paid", "delivery_date"]
                   if kind == "supplier_invoice" else
                   ["customer_name_mentioned", "delivery_date", "delivery_city", "advance_amount_inr", "payment_reference"])
    for k in scalar_keys:
        v = raw.get(k)
        if v in (None, ""):
            continue
        g, how = _ground(v, text, spans)
        if k in ("invoice_date", "delivery_date"):  # normalised dates are not literally in the text
            g, how = (0.85, "normalised") if parse_date(str(v)) else (0.3, "unparseable")
        conf[k] = {"value": v, "confidence": g, "support": how}
    if kind == "supplier_invoice":
        gs = normalize_gstin(raw.get("supplier_gstin"))
        if gs:
            ok = gstin_valid(gs)
            conf["supplier_gstin"] = {"value": gs, "confidence": 0.99 if ok else 0.3, "support": "checksum-valid" if ok else "checksum-FAILED"}
        raw["checks"] = totals_consistent(raw.get("items") or [], raw.get("subtotal"), raw.get("gst_total"), raw.get("grand_total"))
        raw["supplier_gstin"] = gs
        for it in raw.get("items") or []:
            it["confidence"] = _ground(it.get("description"), text, spans)[0]
    else:
        for it in raw.get("items") or []:
            it["reference"] = re.sub(r"^\s*\d+\s*(x|pcs|pc|nos|boxes|box of)?\s+", "", str(it.get("reference", "")), flags=re.I).strip() or it.get("reference")
            it["confidence"] = _ground(it.get("reference"), text, spans)[0]
    raw["_fields"] = conf
    return raw


# ------------------------------------------------------------------ bank / UPI export (deterministic parse, SIE for matching later)
def parse_bank_export(text: str) -> list[dict[str, Any]]:
    rows = []
    for r in csv.DictReader(io.StringIO(text)):
        debit, credit = parse_amount(r.get("Debit")), parse_amount(r.get("Credit"))
        parts = (r.get("Narration") or "").split("/")
        party = parts[3] if len(parts) > 3 else r.get("Narration", "")
        rows.append({"date": r["Date"], "narration": r["Narration"], "ref": r["Ref No"], "direction": "debit" if debit else "credit",
                     "amount": debit or credit, "counterparty_text": party})
    return rows
