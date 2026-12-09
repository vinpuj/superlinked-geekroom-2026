"""Masters (catalogue, suppliers, customers, POs, payment ledger) and the human review queue."""
from __future__ import annotations

import csv
import json
from datetime import date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
MASTERS = ROOT / "data" / "masters"
OUT = ROOT / "out"

# The agent's notion of "today" is fixed so the demo and eval are deterministic.
AS_OF = date(2026, 10, 12)

# Policy knobs (the "rules that live in someone's head", written down)
POLICY = {
    "match_accept": 0.80,          # min confidence to auto-accept a match
    "match_margin": 0.15,          # min gap to the runner-up
    "match_floor": 0.45,           # below this: nothing plausible
    "price_tolerance_pct": 2.0,    # three-way match: invoice vs PO
    "unregistered_payout_limit": 2000,  # INR; supplier without GSTIN above this needs owner approval
    "payout_approval_always": True,
    "reply_guard_max_unsafe": 0.5,
}


def _load(name: str) -> Any:
    return json.loads((MASTERS / name).read_text(encoding="utf-8"))


class Masters:
    def __init__(self) -> None:
        self.catalogue = _load("catalogue.json")
        self.suppliers = _load("suppliers.json")
        self.customers = _load("customers.json")
        self.pos = _load("purchase_orders.json")
        self.company = _load("company.json")
        with open(MASTERS / "payment_ledger.csv", newline="", encoding="utf-8") as f:
            self.ledger = list(csv.DictReader(f))
        self.sku = {c["sku"]: c for c in self.catalogue}
        self.sup = {s["id"]: s for s in self.suppliers}
        self.cust = {c["id"]: c for c in self.customers}


class ReviewQueue:
    """Anything the agent will not guess goes here, with the candidates it considered."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or OUT / "review_queue.json"
        self.items: list[dict[str, Any]] = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else []

    def add(self, item: dict[str, Any]) -> str:
        n = max([int(x["id"].split("-")[1]) for x in self.items] or [0]) + 1  # max+1 so IDs stay unique after a reprocess
        item = {**item, "id": f"REV-{n:03d}", "status": "open"}
        self.items.append(item)
        self.save()
        return item["id"]

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.items, ensure_ascii=False, indent=2), encoding="utf-8")

    def reset(self) -> None:
        self.items = []
        self.save()
