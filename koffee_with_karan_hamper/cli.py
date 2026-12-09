"""koffee-with-karan-hamper CLI.

  koffee-with-karan-hamper demo                  run every inbox item, print decisions, write out/*.json
  koffee-with-karan-hamper run <file> [--json]   process one file
  koffee-with-karan-hamper review                list the human review queue
  koffee-with-karan-hamper resolve REV-001 SUP-310   a person picks; the agent learns the alias
  koffee-with-karan-hamper approve APR-001       a person approves a staged money action
  koffee-with-karan-hamper eval                  matching + extraction accuracy on the labelled set
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from . import sie
from .agent import Agent, save_case
from .store import MASTERS, OUT, ReviewQueue

ROOT = Path(__file__).resolve().parent.parent
INBOX = ROOT / "data" / "inbox"
console = Console()

STATUS_STYLE = {"ready_for_approval": "green", "partial_ready_for_approval": "yellow", "needs_review": "magenta", "hold": "red"}
SKIP = (".meta.json",)


def inbox_files() -> list[Path]:
    return sorted(p for p in INBOX.iterdir() if p.is_file() and not p.name.endswith(SKIP) and not p.name.startswith("."))


def render_case(case: dict) -> None:
    d = case["decision"]
    style = STATUS_STYLE.get(d["status"], "white")
    inp = case["input"]
    head = f"[bold]{case['case_id']}[/]  [dim]{inp['modality']} | {inp['language']} | typed as {inp['doc_type']} ({inp['doc_type_confidence']:.0%})[/]"
    console.print(Panel(head, box=box.HEAVY, border_style=style))
    snippet = inp["text"].replace("\n", " ")[:230]
    console.print(f"  [dim]read:[/] {snippet}{'…' if len(inp['text']) > 230 else ''}")
    for n in inp.get("notes", []):
        console.print(f"  [yellow]note:[/] {n}")

    ex = case.get("extraction", {})
    fields = ex.get("_fields", {})
    if fields:
        t = Table(box=box.SIMPLE, show_header=True, header_style="bold", pad_edge=False)
        t.add_column("field"); t.add_column("value"); t.add_column("conf", justify="right"); t.add_column("support", style="dim")
        for k, v in fields.items():
            t.add_row(k, str(v["value"]), f"{v['confidence']:.0%}", v["support"])
        console.print(t)
    for ln in case.get("items", []):
        label = ln.get("name") or ln.get("description") or ln.get("reference")
        extra = f"qty {ln.get('qty_requested', ln.get('qty'))}" + (f", fillable {ln['qty_fillable']}" if "qty_fillable" in ln else "")
        console.print(f"  • {label}  [dim]{extra}[/]")

    if case.get("matches"):
        t = Table(box=box.SIMPLE, header_style="bold", pad_edge=False)
        t.add_column("match"); t.add_column("reference"); t.add_column("result")
        for m in case["matches"]:
            ok = m["status"] == "matched"
            res = f"[green]{m['message']}[/]" if ok else f"[bold magenta]{m['message']}[/]"
            if ok:
                res = f"[green]{m['best']['id']} {m['best']['name']} ({m['best']['confidence']:.0%})[/]"
            t.add_row(m["role"], str(m.get("reference") or m["query"])[:34], res)
        console.print(t)
    if case.get("supplier_hint"):
        h = case["supplier_hint"]
        console.print(f"  [dim]hint for the reviewer:[/] {h['basis']} (not auto-accepted: unregistered vendor payout)")

    for r in case["rules"]:
        col = {"pass": "green", "info": "cyan", "partial": "yellow", "hold": "red", "ask": "magenta"}[r["outcome"]]
        console.print(f"  [{col}]{r['id']:<10} {r['outcome']:<7}[/] {r['detail']}")

    console.print(f"  [bold {style}]DECISION: {d['status'].upper()}[/]  {d['summary']}")
    if d["status"] in ("hold", "needs_review"):
        for why in d["reasons"][:3]:
            console.print(f"     because: {why}")
    for m in case["messages"]:
        g = m["guard"]
        console.print(Panel(m["text"], title=f"→ {m['to']} [{m['language']}]  {m['status']}", subtitle=f"guard: {g['verdict']} ({g['categories']}) · numbers ok: {m['numeric_check']['ok']} · {m['source']}",
                            border_style="blue", padding=(0, 1)))
    for a in case["approvals"]:
        console.print(f"  [bold yellow]⏸ {a['id']} awaiting human approval:[/] {a['action']}  ₹{a['amount_inr']:,.0f} → {a['payee']}")
    console.print(f"  [dim]SIE: {len(case['sie_calls'])} calls, {case['sie_credits']} credits[/]\n")


def cmd_demo(args: argparse.Namespace) -> None:
    ReviewQueue().reset()
    agent = Agent()
    results = []
    for f in inbox_files():
        try:
            case = agent.process(f)
        except Exception as e:  # one bad file (bad key, unsupported audio format) must not abort the whole demo
            console.print(Panel(f"[bold red]{f.name}[/]\n{type(e).__name__}: {e}", title="could not process", border_style="red"))
            continue
        save_case(case)
        render_case(case)
        results.append(case)
    (OUT / "approvals.json").write_text(json.dumps(agent.approvals, indent=2), encoding="utf-8")
    t = Table(title="Koffee-with-Karan-hamper run summary", box=box.ROUNDED)
    for c in ("case", "type", "decision", "needs a person"):
        t.add_column(c)
    for c in results:
        t.add_row(c["case_id"], c["input"]["doc_type"], f"[{STATUS_STYLE.get(c['decision']['status'], 'white')}]{c['decision']['status']}[/]",
                  str(len(c["approvals"])) + " approval(s)" if c["approvals"] else ("review" if c["decision"]["status"] in ("hold", "needs_review") else "-"))
    console.print(t)
    s = sie.USAGE.summary()
    console.print(f"SIE total: {s['total_calls']} calls, {s['total_credits']} credits. Review queue: {len(agent.review.items)} open item(s). "
                  f"Approvals staged: {len(agent.approvals)}. JSON in {OUT}/")


def cmd_run(args: argparse.Namespace) -> None:
    agent = Agent()
    case = agent.process(Path(args.file))
    p = save_case(case)
    if args.json:
        print(json.dumps(case, ensure_ascii=False, indent=2, default=str))
    else:
        render_case(case)
        console.print(f"[dim]saved {p}[/]")


def cmd_review(args: argparse.Namespace) -> None:
    q = ReviewQueue()
    if not q.items:
        console.print("Review queue is empty.")
    for it in q.items:
        console.print(f"[bold]{it['id']}[/] [{it['status']}] {it['kind']} (case {it['case']}): {it['reason']}")
        for c in it.get("candidates", [])[:3]:
            console.print(f"     candidate {c['id']} {c['name']}  {c['confidence']:.0%}")


def cmd_resolve(args: argparse.Namespace) -> None:
    q = ReviewQueue()
    it = next((i for i in q.items if i["id"] == args.id), None)
    if not it:
        sys.exit(f"no such review item {args.id}")
    it["status"], it["resolved_to"] = "resolved", args.target
    q.save()
    console.print(f"{args.id} resolved to {args.target} by a person. (In production this adds the alias so the next bill matches itself.)")


def cmd_approve(args: argparse.Namespace) -> None:
    p = OUT / "approvals.json"
    items = json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
    a = next((i for i in items if i["id"] == args.id), None)
    if not a:
        sys.exit(f"no such approval {args.id}")
    a["status"] = "approved_by_human"
    p.write_text(json.dumps(items, indent=2), encoding="utf-8")
    console.print(f"[green]{args.id} approved[/]: {a['action']} ₹{a['amount_inr']:,.0f} → {a['payee']} (mock API call recorded; nothing real moved)")


def cmd_serve(args: argparse.Namespace) -> None:
    os.environ["KOFFEE_HAMPER_UI_DELAY"] = str(args.pace)
    from .web.server import run
    console.print(f"[bold]Koffee-with-Karan-hamper UI[/] on http://{args.host}:{args.port}  (Ctrl+C to stop)")
    run(args.host, args.port, open_browser=not args.no_browser)


def cmd_build_static(args: argparse.Namespace) -> None:
    from .static_build import build
    out = build(Path(args.out), Path(args.inbox) if args.inbox else None)
    console.print(f"Static site written to [bold]{out}[/]. Deploy that folder (see README, Hosting).")


def cmd_eval(args: argparse.Namespace) -> None:
    sys.path.insert(0, str(ROOT))  # eval/ lives at the repo root, not in the installed package
    from eval.run_eval import run
    run(console)


def main() -> None:
    for stream in (sys.stdout, sys.stderr):  # Windows consoles default to cp1252; rupee signs and Devanagari need UTF-8
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    if args_nocache := ("--no-cache" in sys.argv):
        sys.argv.remove("--no-cache")
        os.environ["KOFFEE_HAMPER_NOCACHE"] = "1"
    ap = argparse.ArgumentParser(prog="koffee-with-karan-hamper", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo").set_defaults(fn=cmd_demo)
    r = sub.add_parser("run"); r.add_argument("file"); r.add_argument("--json", action="store_true"); r.set_defaults(fn=cmd_run)
    sub.add_parser("review").set_defaults(fn=cmd_review)
    rs = sub.add_parser("resolve"); rs.add_argument("id"); rs.add_argument("target"); rs.set_defaults(fn=cmd_resolve)
    ap_ = sub.add_parser("approve"); ap_.add_argument("id"); ap_.set_defaults(fn=cmd_approve)
    sub.add_parser("eval").set_defaults(fn=cmd_eval)
    bs = sub.add_parser("build-static"); bs.add_argument("--out", default=str(ROOT / "site")); bs.add_argument("--inbox", default=None); bs.set_defaults(fn=cmd_build_static)
    sv = sub.add_parser("serve"); sv.add_argument("--host", default="127.0.0.1"); sv.add_argument("--port", type=int, default=8000)
    sv.add_argument("--no-browser", action="store_true"); sv.add_argument("--pace", type=float, default=0.45, help="seconds to pause per cached model call so the pipeline is watchable (0 = instant)"); sv.set_defaults(fn=cmd_serve)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
