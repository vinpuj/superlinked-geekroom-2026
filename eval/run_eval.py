"""Proof for the README: matching accuracy with abstention, vs a baseline that always picks the nearest neighbour.

  Koffee-with-Karan-hamper      : hybrid retrieval (SIE bge-m3 dense+sparse+lexical) -> SIE cross-encoder rerank -> accept only if confident
  Baseline      : bge-m3 dense nearest neighbour, always answers (what most 'embed and pick top-1' pipelines do)
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from rich.table import Table

from koffee_with_karan_hamper import sie
from koffee_with_karan_hamper.match import Matcher
from koffee_with_karan_hamper.store import Masters

HERE = Path(__file__).resolve().parent


def run(console) -> dict:
    data = json.loads((HERE / "match_set.json").read_text(encoding="utf-8"))
    matcher = Matcher(Masters())
    rows, stats = [], {"answerable": 0, "correct": 0, "wrong": 0, "abstained_answerable": 0, "unanswerable": 0, "correct_abstain": 0, "false_accept": 0,
                       "base_correct": 0, "base_false_accept": 0}
    for q, store, exp in data:
        r = matcher.match(q, store)
        pred = r.best.id if r.status == "matched" else None
        # baseline: dense top-1, always answers
        S = matcher.stores[store]
        v = np.array(sie.embed([q])[0]["dense"], dtype=np.float32)
        v /= max(np.linalg.norm(v), 1e-9)
        base = S["ids"][int(np.argmax(S["dense"] @ v))]
        if exp:
            stats["answerable"] += 1
            stats["correct"] += pred == exp
            stats["wrong"] += (pred is not None and pred != exp)
            stats["abstained_answerable"] += pred is None
            stats["base_correct"] += base == exp
        else:
            stats["unanswerable"] += 1
            stats["correct_abstain"] += pred is None
            stats["false_accept"] += pred is not None
            stats["base_false_accept"] += 1  # baseline never abstains
        rows.append({"query": q, "store": store, "expected": exp, "predicted": pred, "confidence": r.best.confidence if r.best else None,
                     "status": r.status, "baseline": base, "ok": pred == exp})
    a, u = stats["answerable"], stats["unanswerable"]
    t = Table(title=f"Matching eval: {len(data)} messy references ({a} answerable, {u} should abstain)")
    t.add_column("metric"); t.add_column("Koffee-with-Karan-hamper", justify="right"); t.add_column("top-1 baseline", justify="right")
    t.add_row("correct on answerable", f"{stats['correct']}/{a} ({stats['correct']/a:.0%})", f"{stats['base_correct']}/{a} ({stats['base_correct']/a:.0%})")
    t.add_row("wrong confident answer", f"{stats['wrong']}", f"{a - stats['base_correct']}")
    t.add_row("abstained on answerable (sent to human)", f"{stats['abstained_answerable']}", "0")
    t.add_row("correctly refused to guess", f"{stats['correct_abstain']}/{u}", f"0/{u}")
    t.add_row("false accept on unanswerable", f"{stats['false_accept']}/{u}", f"{u}/{u}")
    console.print(t)
    for r in rows:
        if not r["ok"]:
            console.print(f"  [yellow]miss[/] {r['store']:<8} {r['query']!r:<42} expected {r['expected']} got {r['predicted']} ({r['status']}, baseline {r['baseline']})")
    out = {"stats": stats, "rows": rows, "sie": sie.USAGE.summary()}
    (HERE / "results.json").write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    console.print(f"[dim]SIE: {out['sie']['total_calls']} calls, {out['sie']['total_credits']} credits. Details in eval/results.json[/]")
    return out
