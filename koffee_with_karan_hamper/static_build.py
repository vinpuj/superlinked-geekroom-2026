"""Build a static, backend-free replay of the demo (for Vercel or any static host).

    koffee-with-karan-hamper build-static            # writes ./site
    koffee-with-karan-hamper --no-cache build-static # re-record with live SIE calls

It runs every inbox file through the real agent (live SIE calls, or the on-disk cache), then for every case that
asked a person to pick a candidate it also records what happens after the pick (alias learned, case reprocessed).
The result is plain files: the same UI plus data.js with the recorded cases. No server, no API key, no credits spent
by visitors.
"""
from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path
from typing import Any

from . import sie
from .agent import Agent
from .match import Matcher
from .store import ReviewQueue
from .web.server import KIND_BY_EXT

ROOT = Path(__file__).resolve().parent.parent
STATIC = Path(__file__).resolve().parent / "web" / "static"


def _inbox(d: Path) -> list[Path]:
    return sorted(p for p in d.iterdir() if p.is_file() and not p.name.endswith(".meta.json") and not p.name.startswith("."))


def _payload(agent: Agent, case: dict[str, Any]) -> dict[str, Any]:
    return {**case, "review_items": [dict(i) for i in agent.review.items if i["case"] == case["case_id"]]}


def _relabel(case: dict[str, Any], tag: str) -> dict[str, Any]:
    """Give approvals and review items IDs that are unique across every recorded variant."""
    n = case["case_id"].split("_")[0]
    for i, a in enumerate(case.get("approvals", []), 1):
        a["id"] = f"APR-{n}{tag}{i}"
    for i, r in enumerate(case.get("review_items", []), 1):
        r["id"] = f"REV-{n}{tag}{i}"
    return case


def build(out: Path, inbox: Path | None = None) -> Path:
    inbox = inbox or ROOT / "data" / "inbox"
    tmp = Path(tempfile.mkdtemp())
    agent = Agent(review=ReviewQueue(tmp / "review.json"))
    base: dict[str, Any] = {}
    for p in _inbox(inbox):
        print(f"  recording {p.name} ...", flush=True)
        case = agent.process(p)
        base[p.stem] = _payload(agent, case)

    # What happens when a person picks a candidate? Record it: learn the alias, reprocess, keep the new result.
    resolved: dict[str, Any] = {}
    for p in _inbox(inbox):
        cid = p.stem
        items = [i for i in agent.review.items if i["case"] == cid and i["status"] == "open" and i.get("reference") and i.get("store")
                 and any((c.get("evidence") or {}).get("rerank", 0) >= 0.3 for c in i.get("candidates", []))]
        if not items:
            continue
        picks: list[dict[str, Any]] = []
        added: list[tuple[dict[str, Any], str]] = []
        hint = (base[cid].get("supplier_hint") or {}).get("supplier")
        for it in items:
            plausible = [c for c in it["candidates"] if (c.get("evidence") or {}).get("rerank", 0) >= 0.3]
            ids = [c["id"] for c in plausible]
            target = hint if hint in ids else plausible[0]["id"]
            rec = {"supplier": agent.m.sup, "customer": agent.m.cust, "product": agent.m.sku}[it["store"]][target]
            if it["reference"].lower() not in [a.lower() for a in rec["aliases"]]:
                rec["aliases"].append(it["reference"])
                added.append((rec, it["reference"]))
            it["status"], it["resolved_to"] = "resolved", target
            picks.append({"review_id": it["id"], "alias": it["reference"], "target": target, "store": it["store"]})
        agent.review.items = [i for i in agent.review.items if i["case"] != cid or i["status"] == "resolved"]
        agent.approvals[:] = [a for a in agent.approvals if a["case"] != cid]
        print(f"  recording after-pick variant of {p.name} ({', '.join(x['alias'] + ' -> ' + x['target'] for x in picks)}) ...", flush=True)
        try:
            agent.matcher = Matcher(agent.m)  # re-embeds the changed record so the alias takes effect
            case = agent.process(p)
        except Exception as e:  # the base recording is still useful without the after-pick variant
            print(f"    skipped after-pick variant: {type(e).__name__}: {e}")
            for rec, alias in added:
                rec["aliases"].remove(alias)
            continue
        resolved[cid] = {"case": _payload(agent, case), "picks": picks}

    # Unique IDs. Picks refer to the base case's review IDs, so relabel base first and remap.
    for cid, c in base.items():
        old = [r["id"] for r in c["review_items"]]
        _relabel(c, "a")
        remap = dict(zip(old, [r["id"] for r in c["review_items"]]))
        if cid in resolved:
            for pk in resolved[cid]["picks"]:
                pk["review_id"] = remap.get(pk["review_id"], pk["review_id"])
    for cid, v in resolved.items():
        _relabel(v["case"], "b")

    if out.exists():
        shutil.rmtree(out)
    (out / "inbox").mkdir(parents=True)
    files = []
    for p in _inbox(inbox):
        kind = KIND_BY_EXT.get(p.suffix.lower(), "file")
        shutil.copy2(p, out / "inbox" / p.name)
        meta = p.with_suffix(".meta.json")
        info: dict[str, Any] = {"name": p.name, "id": p.stem, "kind": kind, "size": p.stat().st_size, "url": f"inbox/{p.name}"}
        if meta.exists():
            info["meta"] = json.loads(meta.read_text(encoding="utf-8"))
        if kind in ("chat", "table"):
            info["text"] = p.read_text(encoding="utf-8")
        files.append(info)
    ev = ROOT / "eval" / "results.json"
    data = {"inbox": files, "base": base, "resolved": resolved, "eval": json.loads(ev.read_text(encoding="utf-8")) if ev.exists() else None}
    (out / "data.js").write_text("window.REPLAY = " + json.dumps(data, ensure_ascii=False, default=str) + ";\n", encoding="utf-8")
    for name in ("style.css", "app.js"):
        shutil.copy2(STATIC / name, out / name)
    html = (STATIC / "index.html").read_text(encoding="utf-8").replace('<script src="/app.js"></script>', '<script src="data.js"></script>\n<script src="app.js"></script>')
    html = html.replace('href="/style.css"', 'href="style.css"')
    (out / "index.html").write_text(html, encoding="utf-8")
    credits = round(sum(c.get("sie_credits", 0) for c in base.values()), 1)
    print(f"built {out} with {len(base)} cases, {len(resolved)} after-pick variants (recording used {credits} credits)")
    return out
