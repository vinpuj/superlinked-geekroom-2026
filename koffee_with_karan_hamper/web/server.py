"""Web UI backend. Same agent as the CLI; this just exposes it over HTTP and streams live SIE model calls.

    koffee-with-karan-hamper serve            # http://127.0.0.1:8000
"""
from __future__ import annotations

import json
import mimetypes
import os
import queue
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .. import sie
from ..agent import Agent, save_case
from ..store import OUT, ReviewQueue

ROOT = Path(__file__).resolve().parents[2]
INBOX = ROOT / "data" / "inbox"
STATIC = Path(__file__).resolve().parent / "static"
ALIASES = OUT / "learned_aliases.json"
UI_DELAY = float(os.environ.get("KOFFEE_HAMPER_UI_DELAY", "0.45"))  # pause per cached call so the pipeline is watchable; live calls are already slow
LOCK = threading.Lock()

KIND_BY_EXT = {".txt": "chat", ".wav": "voice", ".mp3": "voice", ".ogg": "voice", ".m4a": "voice", ".opus": "voice", ".flac": "voice",
               ".pdf": "pdf", ".png": "image", ".jpg": "image", ".jpeg": "image", ".webp": "image", ".csv": "table"}


class State:
    def __init__(self) -> None:
        self.agent: Agent | None = None
        self.cases: dict[str, dict[str, Any]] = {}
        self.engine = "starting"      # starting | ready | error
        self.error: str | None = None

    def warm(self) -> None:
        """Build the agent (embeds the masters on SIE) in the background so the page never blocks on it."""
        try:
            self.boot()
        except Exception as e:  # shown in the UI banner
            self.engine, self.error = "error", f"{type(e).__name__}: {e}"

    def boot(self) -> Agent:
        if self.agent is None:
            ReviewQueue().reset()
            self.engine, self.error = "starting", None
            self.agent = Agent()
            self._apply_aliases()
            self.engine = "ready"
        return self.agent

    def _apply_aliases(self) -> None:
        if ALIASES.exists():
            for a in json.loads(ALIASES.read_text(encoding="utf-8")):
                self._add_alias(a["store"], a["id"], a["alias"], rebuild=False)
            self.agent.matcher = type(self.agent.matcher)(self.agent.m)

    def _add_alias(self, store: str, rid: str, alias: str, rebuild: bool = True) -> None:
        m = self.agent.m
        rec = {"supplier": m.sup, "customer": m.cust, "product": m.sku}[store].get(rid)
        if rec is not None and alias.lower() not in [x.lower() for x in rec["aliases"]]:
            rec["aliases"].append(alias)
        if rebuild:
            self.agent.matcher = type(self.agent.matcher)(m)

    def reset(self) -> None:
        self.cases.clear()
        if ALIASES.exists():
            ALIASES.unlink()
        self.agent = None
        self.boot()


S = State()
app = FastAPI(title="Koffee-with-Karan-hamper")


def _safe(name: str) -> Path:
    p = (INBOX / name).resolve()
    if INBOX.resolve() not in p.parents or not p.is_file():
        raise HTTPException(404, "no such file")
    return p


def _inbox() -> list[Path]:
    return sorted(p for p in INBOX.iterdir() if p.is_file() and not p.name.endswith(".meta.json") and not p.name.startswith("."))


def _file_info(p: Path) -> dict[str, Any]:
    kind = KIND_BY_EXT.get(p.suffix.lower(), "file")
    info: dict[str, Any] = {"name": p.name, "id": p.stem, "kind": kind, "size": p.stat().st_size, "url": f"/api/file/{p.name}?v={p.stat().st_mtime_ns}"}
    meta = p.with_suffix(".meta.json")
    if meta.exists():
        info["meta"] = json.loads(meta.read_text(encoding="utf-8"))
    if kind in ("chat", "table"):
        info["text"] = p.read_text(encoding="utf-8")
    case = S.cases.get(p.stem)
    if case:
        info["status"] = case["decision"]["status"]
        info["summary"] = case["decision"]["summary"]
        info["doc_type"] = case["input"]["doc_type"]
    return info


def _state() -> dict[str, Any]:
    ag = S.agent
    cases = list(S.cases.values())
    by = lambda st: sum(1 for c in cases if c["decision"]["status"] == st)  # noqa: E731
    return {
        "inbox": [_file_info(p) for p in _inbox()],
        "engine": {"status": S.engine, "error": S.error},
        "review": ag.review.items if ag else [],
        "approvals": ag.approvals if ag else [],
        "stats": {"processed": len(cases), "total": len(_inbox()), "ready": by("ready_for_approval") + by("partial_ready_for_approval"),
                  "needs_review": by("needs_review"), "hold": by("hold"), "credits": round(sum(c.get("sie_credits", 0) for c in cases), 1),
                  "calls": sum(len(c.get("sie_calls", [])) for c in cases)},
    }


def _case_payload(case: dict[str, Any]) -> dict[str, Any]:
    ag = S.agent
    return {**case, "review_items": [i for i in (ag.review.items if ag else []) if i["case"] == case["case_id"]]}


@app.get("/api/state")
def state() -> dict[str, Any]:
    return _state()


@app.get("/api/case/{cid}")
def get_case(cid: str) -> dict[str, Any]:
    if cid not in S.cases:
        raise HTTPException(404, "not processed yet")
    return _case_payload(S.cases[cid])


@app.get("/api/file/{name}")
def get_file(name: str) -> FileResponse:
    p = _safe(name)
    return FileResponse(p, media_type=mimetypes.guess_type(p.name)[0] or "application/octet-stream", headers={"Cache-Control": "no-cache"})


@app.post("/api/upload")
async def upload(request: Request, name: str) -> dict[str, Any]:
    clean = Path(name).name
    if not clean or clean.endswith(".meta.json") or Path(clean).suffix.lower() not in KIND_BY_EXT:
        raise HTTPException(400, "unsupported file type")
    (INBOX / clean).write_bytes(await request.body())
    return {"ok": True, "name": clean}


@app.get("/api/process/{name}")
def process(name: str) -> StreamingResponse:
    path = _safe(name)
    q: queue.Queue = queue.Queue()

    def listener(call: dict[str, Any]) -> None:
        q.put({"type": "sie", **call})
        if "(cached)" in str(call["task"]):
            time.sleep(UI_DELAY)

    def work() -> None:
        with LOCK:
            sie.USAGE.listeners.append(listener)
            try:
                ag = S.boot()  # retries startup if the first attempt failed
                ag.review.items = [i for i in ag.review.items if i["case"] != path.stem]
                ag.review.save()
                ag.approvals[:] = [a for a in ag.approvals if a["case"] != path.stem]
                case = ag.process(path)
                save_case(case)
                S.cases[path.stem] = case
                q.put({"type": "done", "case": _case_payload(case)})
            except Exception as e:  # surfaced in the UI, not swallowed
                q.put({"type": "error", "message": f"{type(e).__name__}: {e}"})
            finally:
                sie.USAGE.listeners.remove(listener)
                q.put(None)

    threading.Thread(target=work, daemon=True).start()

    def gen():
        while True:
            ev = q.get()
            if ev is None:
                break
            yield f"data: {json.dumps(ev, ensure_ascii=False, default=str)}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/review/{rid}/resolve")
async def resolve(rid: str, request: Request) -> dict[str, Any]:
    body = await request.json()
    ag = S.agent
    if ag is None:
        raise HTTPException(503, "engine not ready")
    it = next((i for i in ag.review.items if i["id"] == rid), None)
    if not it:
        raise HTTPException(404, "no such review item")
    target = body.get("target")
    learned = None
    with LOCK:
        it["status"], it["resolved_to"] = "resolved", target
        ag.review.save()
        if it.get("reference") and it.get("store") and target:
            learned = {"store": it["store"], "id": target, "alias": it["reference"]}
            S._add_alias(learned["store"], learned["id"], learned["alias"])
            saved = json.loads(ALIASES.read_text(encoding="utf-8")) if ALIASES.exists() else []
            saved.append(learned)
            OUT.mkdir(exist_ok=True)
            ALIASES.write_text(json.dumps(saved, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "learned": learned, "case": it["case"]}


@app.post("/api/approvals/{aid}/approve")
def approve(aid: str) -> dict[str, Any]:
    ag = S.agent
    if ag is None:
        raise HTTPException(503, "engine not ready")
    a = next((x for x in ag.approvals if x["id"] == aid), None)
    if not a:
        raise HTTPException(404, "no such approval")
    a["status"] = "approved_by_human"
    a["mock_reference"] = f"MOCK-{int(time.time()) % 100000:05d}"
    (OUT / "approvals.json").write_text(json.dumps(ag.approvals, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "approval": a}


@app.post("/api/reset")
def reset() -> dict[str, Any]:
    with LOCK:
        ReviewQueue().reset()
        try:
            S.reset()
        except Exception as e:
            S.engine, S.error = "error", f"{type(e).__name__}: {e}"
    return {"ok": True}


@app.get("/api/eval")
def eval_results() -> JSONResponse:
    p = ROOT / "eval" / "results.json"
    if not p.exists():
        raise HTTPException(404, "run `koffee-with-karan-hamper eval` first")
    return JSONResponse(json.loads(p.read_text(encoding="utf-8")))


app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")


def run(host: str = "127.0.0.1", port: int = 8000, open_browser: bool = True) -> None:
    import uvicorn

    threading.Thread(target=S.warm, daemon=True).start()
    if open_browser:
        threading.Timer(1.2, lambda: __import__("webbrowser").open(f"http://{host}:{port}")).start()
    uvicorn.run(app, host=host, port=port, log_level="warning")
