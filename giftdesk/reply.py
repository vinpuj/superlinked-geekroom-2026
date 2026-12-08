"""Reply drafting in the other person's language, then the guard.

Every outbound message goes: draft (Qwen3.8-27B, facts only) -> numeric faithfulness check (no number that is not in the
facts) -> SIE guard (GLiGuard + Qwen3Guard) -> status. A draft that fails is replaced by a deterministic template.
Messages that commit money are never "sent": status is awaiting_approval until a person approves.
"""
from __future__ import annotations

import json
import re
from typing import Any

from . import sie

LANG_STYLE = {
    "en": "clear, polite business English",
    "hinglish": "natural Hinglish: Hindi written in Roman script mixed with English business words, the way an Indian ops desk texts on WhatsApp",
    "hi": "polite, simple Hindi in Devanagari script (English product names and numerals may stay as they are)",
}
DEVA_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


def _numbers(s: str) -> set[str]:
    s = s.translate(DEVA_DIGITS)
    return {re.sub(r"[,]", "", n) for n in re.findall(r"\d[\d,]*\.?\d*", s)}


def numeric_check(draft: str, facts: dict[str, Any]) -> dict[str, Any]:
    allowed = _numbers(json.dumps(facts, ensure_ascii=False))
    allowed |= {a.rstrip("0").rstrip(".") if "." in a else a for a in allowed}
    extra = sorted(n for n in _numbers(draft) if n not in allowed and n.rstrip("0").rstrip(".") not in allowed and len(n) > 0)
    return {"ok": not extra, "unexpected_numbers": extra}


def _template(kind: str, lang: str, f: dict[str, Any]) -> str:
    T = {
        "order_confirmed": {
            "en": "Hello {name}, we have your order: {lines}. Delivery by {date}. Total {total}. Our team will confirm shortly.",
            "hinglish": "Namaste {name}, aapka order note kar liya hai: {lines}. Delivery {date} tak. Total {total}. Team jaldi confirm karegi.",
            "hi": "नमस्ते {name}, आपका ऑर्डर दर्ज हो गया है: {lines}। डिलीवरी {date} तक। कुल {total}। हमारी टीम जल्द पुष्टि करेगी।"},
        "order_partial": {
            "en": "Hello {name}, we can fill part of your order now: {lines}. The rest ({short}) will follow once stock arrives. Total for the confirmed part: {total}.",
            "hinglish": "Namaste {name}, abhi hum aapka aadha order de sakte hain: {lines}. Baaki ({short}) stock aane par bhejenge. Confirmed hisse ka total {total}.",
            "hi": "नमस्ते {name}, अभी हम आपका आंशिक ऑर्डर दे सकते हैं: {lines}। बाकी ({short}) स्टॉक आने पर भेजेंगे। पक्के हिस्से का कुल {total}।"},
        "order_hold": {
            "en": "Hello {name}, your order is with our accounts team for a quick approval before we confirm. We will update you shortly.",
            "hinglish": "Namaste {name}, aapka order confirm karne se pehle humari accounts team ke approval me hai. Jaldi update denge.",
            "hi": "नमस्ते {name}, आपका ऑर्डर पुष्टि से पहले हमारी अकाउंट्स टीम के अनुमोदन में है। हम जल्द सूचित करेंगे।"},
        "order_clarify": {
            "en": "Hello {name}, to confirm your order please tell us exactly which one you want: {options}.",
            "hinglish": "Namaste {name}, order confirm karne ke liye bataiye aapko exactly kaunsa chahiye: {options}.",
            "hi": "नमस्ते {name}, ऑर्डर पक्का करने के लिए कृपया बताइए आपको ठीक-ठीक कौन सा चाहिए: {options}।"},
        "supplier_ack": {
            "en": "Hello {name}, we received your bill {bill}. Payable {payable}; payment will go out after approval.",
            "hinglish": "Namaste {name}, aapka bill {bill} mil gaya. Baki rakam {payable}; approval ke baad payment bhej denge.",
            "hi": "नमस्ते {name}, आपका बिल {bill} मिल गया है। बकाया {payable}; अनुमोदन के बाद भुगतान भेजा जाएगा।"},
    }
    return T[kind][lang].format(**{k: (v if v is not None else "") for k, v in f.items()})


def compose(kind: str, lang: str, facts: dict[str, Any], *, audience: str, commits_money: bool, to: str) -> dict[str, Any]:
    lang = lang if lang in LANG_STYLE else "en"
    sys_msg = (f"You write one short WhatsApp message for a corporate gifting company's ops desk, to a {audience}. Style: {LANG_STYLE[lang]}. "
               "Use ONLY the facts provided. Do not add prices, dates, quantities, discounts, promises, bank details, UPI IDs, links or personal "
               "data that are not in the facts. Never ask for OTP, PIN, password or card details. 2 to 4 sentences. Output the message only.")
    user = f"Message purpose: {kind}\nFacts (JSON): {json.dumps(facts, ensure_ascii=False)}"
    draft, source = "", "llm"
    try:
        draft = sie.chat([{"role": "system", "content": sys_msg}, {"role": "user", "content": user}], max_tokens=300).strip().strip('"')
    except Exception:
        draft = ""
    num = numeric_check(draft, facts) if draft else {"ok": False, "unexpected_numbers": ["<no draft>"]}
    g = sie.guard(draft) if draft else {"blocked": True, "verdict": "NoDraft", "categories": "None", "unsafe_score": 1.0}
    if not draft or not num["ok"] or g["blocked"]:
        reason = "numeric mismatch" if draft and not num["ok"] else ("guard blocked" if draft else "no draft")
        draft, source = _template(kind, lang, facts), f"template (LLM draft rejected: {reason})"
        g = sie.guard(draft)
        num = numeric_check(draft, facts)
    status = "blocked_by_guard" if g["blocked"] else ("awaiting_approval" if commits_money else "ready_to_send")
    return {"to": to, "language": lang, "kind": kind, "text": draft, "source": source, "numeric_check": num,
            "guard": {"verdict": g["verdict"], "categories": g["categories"], "gliguard_unsafe": round(g["unsafe_score"], 3)},
            "commits_money": commits_money, "status": status}
