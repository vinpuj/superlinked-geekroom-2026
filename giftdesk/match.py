"""Messy reference -> master record, with a calibrated confidence and an explicit "No confident match found".

Pipeline per query:
  1. exact keys (GSTIN, phone, UPI VPA, UTR) short-circuit with high confidence
  2. hybrid retrieval over the store: SIE bge-m3 dense + sparse, plus trigram overlap for spelling noise
  3. SIE cross-encoder rerank of the top candidates
  4. confidence = blend of rerank score and hybrid score; accept only if high AND clearly ahead of the runner-up
Anything else comes back as status "no_confident_match" with the candidates, never a silent pick.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from . import sie
from .store import POLICY, Masters

NO_MATCH = "No confident match found"


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\wऀ-ॿ ]+", " ", s.lower())).strip()


def _trigrams(s: str) -> set[str]:
    s = f"  {_norm(s)}  "
    return {s[i:i + 3] for i in range(len(s) - 2)}


def _lex(q: str, doc_names: list[str]) -> float:
    """Best trigram Jaccard of the query against any name/alias. Robust to 'grafitti' vs 'graffiti'."""
    tq = _trigrams(q)
    best = 0.0
    for n in doc_names:
        tn = _trigrams(n)
        if tq and tn:
            best = max(best, len(tq & tn) / len(tq | tn))
    return best


def _sparse_dot(a: dict, b: dict) -> float:
    ia = dict(zip(a["indices"], a["values"]))
    return float(sum(v * ia.get(i, 0.0) for i, v in zip(b["indices"], b["values"])))


@dataclass
class Candidate:
    id: str
    name: str
    confidence: float
    evidence: dict[str, float] = field(default_factory=dict)


@dataclass
class MatchResult:
    query: str
    store: str
    status: str                    # matched | no_confident_match
    reason: str
    best: Candidate | None
    candidates: list[Candidate]
    message: str

    def to_dict(self) -> dict[str, Any]:
        d = {"query": self.query, "store": self.store, "status": self.status, "reason": self.reason, "message": self.message,
             "best": self.best.__dict__ if self.best else None, "candidates": [c.__dict__ for c in self.candidates]}
        return d


class Matcher:
    def __init__(self, masters: Masters) -> None:
        self.m = masters
        self.stores: dict[str, dict[str, Any]] = {}
        self._build()

    # ---- index
    def _build(self) -> None:
        defs = {
            "product": [(c["sku"], c["name"], [c["name"], *c["aliases"]], f'{c["name"]}. {c["desc"]}. Also called: {", ".join(c["aliases"])}') for c in self.m.catalogue],
            "supplier": [(s["id"], s["name"], [s["name"], *s["aliases"]], f'{s["name"]}, {s["category"]}, {s["city"]}. Also called: {", ".join(s["aliases"])}') for s in self.m.suppliers],
            "customer": [(c["id"], c["name"], [c["name"], *c["aliases"]], f'{c["name"]}, {c["city"]}, contact {c["contact"]}. Also called: {", ".join(c["aliases"])}') for c in self.m.customers],
        }
        for name, rows in defs.items():
            vecs = sie.embed([r[3] for r in rows])
            self.stores[name] = {
                "ids": [r[0] for r in rows], "names": [r[1] for r in rows], "alts": [r[2] for r in rows], "docs": [r[3] for r in rows],
                "dense": np.array([v["dense"] for v in vecs], dtype=np.float32), "sparse": [v["sparse"] for v in vecs],
            }
            n = np.linalg.norm(self.stores[name]["dense"], axis=1, keepdims=True)
            self.stores[name]["dense"] /= np.maximum(n, 1e-9)

    # ---- exact keys
    def _exact(self, query: str, store: str) -> Candidate | None:
        q = re.sub(r"[\s-]", "", query.upper())
        if store == "supplier":
            for s in self.m.suppliers:
                if (s["gstin"] and s["gstin"] in q) or s["upi"].upper() in q or re.sub(r"\D", "", s["phone"])[-10:] in re.sub(r"\D", "", query):
                    return Candidate(s["id"], s["name"], 0.99, {"exact_key": 1.0})
        if store == "customer":
            for c in self.m.customers:
                digits = re.sub(r"\D", "", query)
                if (c["gstin"] and c["gstin"] in q) or any(re.sub(r"\D", "", p)[-10:] in digits and len(digits) >= 10 for p in c["phones"]):
                    return Candidate(c["id"], c["name"], 0.99, {"exact_key": 1.0})
        return None

    # ---- match
    def match(self, query: str, store: str, *, context: str = "") -> MatchResult:
        query = query.strip()
        if not query:
            return MatchResult(query, store, "no_confident_match", "empty_query", None, [], NO_MATCH)
        ex = self._exact(query, store)
        if ex:
            return MatchResult(query, store, "matched", "exact_key", ex, [ex], f"{ex.id} ({ex.confidence:.0%} confidence, exact identifier)")

        S = self.stores[store]
        q = sie.embed([f"{query} {context}".strip()])[0]
        qd = np.array(q["dense"], dtype=np.float32)
        qd /= max(np.linalg.norm(qd), 1e-9)
        dense = S["dense"] @ qd
        sparse = np.array([_sparse_dot(q["sparse"], sp) for sp in S["sparse"]])
        sparse = sparse / max(sparse.max(), 1e-9) if sparse.max() > 0 else sparse
        lex = np.array([_lex(query, alts) for alts in S["alts"]])
        hybrid = 0.5 * np.clip(dense, 0, 1) + 0.2 * sparse + 0.3 * lex

        # Candidate pool = union of each signal's top hits (pool recall is the bottleneck, per SIE's retrieval ablation),
        # then one cross-encoder pass over the whole pool.
        pool: list[int] = []
        for sig in (hybrid, dense, sparse, lex):
            for i in np.argsort(-sig)[:4]:
                if int(i) not in pool:
                    pool.append(int(i))
        top = np.array(sorted(pool, key=lambda i: -hybrid[i])[:10])
        rr = sie.rerank(f"{query} {context}".strip(), [S["docs"][i] for i in top])
        # The cross-encoder is a plausibility gate (is this candidate relevant at all?); it saturates near 1.0 for
        # sibling products, so ranking among plausible candidates uses the hybrid retrieval score instead.
        plaus = [(i, r) for i, r in zip(top, rr) if r >= 0.30]
        T = 0.10
        denom = sum(np.exp(hybrid[i] / T) for i, _ in plaus) or 1.0
        cands: list[Candidate] = []
        for i, r in zip(top, rr):
            ev = {"dense": round(float(dense[i]), 3), "sparse": round(float(sparse[i]), 3), "lexical": round(float(lex[i]), 3),
                  "hybrid": round(float(hybrid[i]), 3), "rerank": round(float(r), 3)}
            if r >= 0.30:
                share = float(np.exp(hybrid[i] / T) / denom)
                conf = float(r) * share * min(1.0, 0.55 + float(hybrid[i]))
            else:
                conf = float(r) * 0.3
            cands.append(Candidate(S["ids"][i], S["names"][i], round(conf, 3), ev))
        cands.sort(key=lambda c: -c.confidence)
        best = cands[0]
        hs = sorted((c.evidence["hybrid"] for c in cands if c.evidence["rerank"] >= 0.30), reverse=True)
        margin = (hs[0] - hs[1]) if len(hs) > 1 else 1.0
        second = cands[1] if len(cands) > 1 and cands[1].evidence["rerank"] >= 0.30 else None

        if best.evidence["rerank"] >= 0.30 and best.confidence >= POLICY["match_accept"] and margin >= POLICY["match_margin"]:
            return MatchResult(query, store, "matched", "confident", best, cands[:3],
                               f"{best.id} ({best.confidence:.0%} confidence)")
        if best.evidence["rerank"] >= 0.30:
            names = " vs ".join(f"{c.id} {c.name}" for c in cands[:2] if c.evidence["rerank"] >= 0.30)
            if second and margin < POLICY["match_margin"]:
                return MatchResult(query, store, "no_confident_match", "ambiguous", None, cands[:3],
                                   f"{NO_MATCH} (ambiguous between {names})")
            return MatchResult(query, store, "no_confident_match", "low_confidence", None, cands[:3],
                               f"{NO_MATCH} (best candidate {best.id} only {best.confidence:.0%})")
        return MatchResult(query, store, "no_confident_match", "no_candidate", None, cands[:3], NO_MATCH)
