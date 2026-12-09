"""Thin wrapper over Superlinked SIE (Serverless). Every model call in Koffee-with-Karan-hamper goes through here.

Keeps a per-run ledger of which SIE model did what and how many credits it cost, so the
CLI can show "SIE calls" next to every decision.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import httpx
from sie_sdk import Item, SIEClient

BASE_URL = os.environ.get("SIE_BASE_URL", "https://api.superlinked.com")

# Model choices (all served on SIE Serverless).
M_ASR = "openai/whisper-large-v3-turbo"
M_OCR = "zai-org/GLM-OCR"            # photos / handwriting: best price, clean markdown
M_OCR_DOC = "lightonai/LightOnOCR-3-4B:markdown"  # scanned multi-column pages (fallback)
M_DOC = "docling"
M_NER = "fastino/gliner2-large-v1"
M_DECIDE = "fastino/GLiNER2.5-Decide"
M_GUARD = "fastino/gliguard-LLMGuardrails-300M"
M_EMBED = "BAAI/bge-m3"
M_RERANK = "Qwen/Qwen3-Reranker-4B"
M_LLM = "Qwen/Qwen3.8-27B-FP8"       # extraction + reply drafting
M_LLM_FAST = "Qwen/Qwen3.5-4B"
M_GUARD_LLM = "Qwen/Qwen3Guard-Gen-4B"  # output guard (best ToxicChat F1 of the guard models on SIE)
M_TRANSLATE = "tencent/Hy-MT2-1.8B"


class Usage:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.listeners: list[Any] = []  # the web UI subscribes here to stream live model calls

    def add(self, model: str, task: str, credits: float, ms: float) -> None:
        call = {"model": model, "task": task, "credits": credits, "ms": round(ms)}
        self.calls.append(call)
        for fn in list(self.listeners):
            fn(call)

    def summary(self) -> dict[str, Any]:
        by_model: dict[str, dict[str, float]] = defaultdict(lambda: {"calls": 0, "credits": 0.0})
        for c in self.calls:
            by_model[c["model"]]["calls"] += 1
            by_model[c["model"]]["credits"] += c["credits"]
        return {
            "total_calls": len(self.calls),
            "total_credits": round(sum(c["credits"] for c in self.calls), 2),
            "by_model": dict(by_model),
        }


USAGE = Usage()
_client: SIEClient | None = None


def _load_dotenv() -> None:
    """Read KEY=VALUE lines from <repo>/.env (git-ignored) so the key survives new terminals."""
    env = Path(__file__).resolve().parent.parent / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def api_key() -> str:
    _load_dotenv()
    key = os.environ.get("SIE_API_KEY", "").strip()
    if key:
        return key
    if os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy"):
        return "proxy-injected"  # sandboxed environments inject the real key at the proxy
    raise RuntimeError("SIE_API_KEY is not set. Create a key at console.superlinked.com, then either run "
                       "`export SIE_API_KEY=sk-sie-...` in this terminal or put SIE_API_KEY=sk-sie-... in a file named .env in the repo folder.")


def client() -> SIEClient:
    global _client
    if _client is None:
        os.environ["SIE_API_KEY"] = api_key()
        _client = SIEClient()
    return _client


def _credits(res: Any) -> float:
    try:
        r = res["request"] if isinstance(res, dict) else res.get("request", {})
        return float(r.get("credits_debited_decimal", r.get("credits_debited", 0)))
    except Exception:
        return 0.0


CACHE_DIR = Path(os.environ.get("KOFFEE_HAMPER_CACHE", Path(__file__).resolve().parent.parent / ".cache" / "sie"))


def _key(model: str, task: str, payload: Any) -> Path:
    h = hashlib.sha1()
    h.update(f"{model}|{task}|".encode())
    h.update(payload if isinstance(payload, bytes) else json.dumps(payload, sort_keys=True, default=str, ensure_ascii=False).encode())
    return CACHE_DIR / f"{h.hexdigest()}.json"


def _timed(model: str, task: str, fn, payload: Any = None):
    """Run an SIE call. Results are cached on disk by (model, task, input) so dev reruns and demos are free;
    set KOFFEE_HAMPER_NOCACHE=1 to force live calls. Cached hits are recorded with 0 credits."""
    use_cache = payload is not None and not os.environ.get("KOFFEE_HAMPER_NOCACHE")
    path = _key(model, task, payload) if use_cache else None
    if path and path.exists():
        res = json.loads(path.read_text(encoding="utf-8"))
        USAGE.add(model, task + " (cached)", 0.0, 0)
        return res
    t = time.time()
    res = fn()
    USAGE.add(model, task, _credits(res), (time.time() - t) * 1000)
    if path:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(res, default=str, ensure_ascii=False), encoding="utf-8")
    return res


# ---------------------------------------------------------------- speech / vision / docs
def transcribe(audio: bytes, language: str | None = None) -> dict[str, Any]:
    opts = {"language": language} if language else None
    res = _timed(M_ASR, "transcribe", lambda: client().extract(M_ASR, Item(audio=audio), options=opts), audio + str(language).encode())
    d = res.get("data", {})
    return {"text": (d.get("text") or "").strip(), "language": d.get("language"), "duration_ms": d.get("duration_ms")}


def ocr_image(img: bytes, fmt: str = "png") -> str:
    res = _timed(M_OCR, "ocr", lambda: client().extract(M_OCR, Item(images=[{"data": img, "format": fmt}])), img)
    ents = res.get("entities", [])
    return "\n".join(e["text"] for e in ents).strip()


def parse_document(path: str) -> str:
    """PDF/DOCX -> markdown via docling (multi-page)."""
    with open(path, "rb") as f:
        data = f.read()
    ext = path.rsplit(".", 1)[-1].lower()
    res = _timed(M_DOC, "doc_to_markdown", lambda: client().extract(M_DOC, Item(document=data, format=ext)), data)
    d = res.get("data") or {}
    for key in ("markdown", "text", "content"):
        if d.get(key):
            return str(d[key]).strip()
    ents = res.get("entities", [])
    return "\n".join(e["text"] for e in ents).strip()


# ---------------------------------------------------------------- understanding
def entities(text: str, labels: list[str], model: str = M_NER) -> list[dict[str, Any]]:
    res = _timed(model, "entities", lambda: client().extract(model, Item(text=text), labels=labels), [text, labels])
    return res.get("entities", [])


def classify(text: str, labels: list[str], model: str = M_DECIDE) -> list[dict[str, Any]]:
    res = _timed(model, "classify", lambda: client().extract(model, Item(text=text), labels=labels), [text, labels])
    return sorted(res.get("classifications", []), key=lambda c: -c["score"])


def guard(text: str) -> dict[str, Any]:
    """Two-stage output guard. Stage 1: GLiGuard (300M, milliseconds). Stage 2: Qwen3Guard-Gen-4B verdict + categories.
    Blocks on 'Unsafe' or 'Controversial' (e.g. a draft that asks the customer for an OTP or bank password)."""
    res = _timed(M_GUARD, "guard", lambda: client().extract(M_GUARD, Item(text=text), labels=["safe", "unsafe"]), text)
    scores = {c["label"]: c["score"] for c in res.get("classifications", [])}
    verdict = chat([{"role": "user", "content": text}], model=M_GUARD_LLM, max_tokens=40)
    m = re.search(r"Safety:\s*(\w+)", verdict)
    cat = re.search(r"Categories:\s*(.+)", verdict)
    label = (m.group(1) if m else "Unknown")
    return {"unsafe_score": scores.get("unsafe", 0.0), "verdict": label, "categories": (cat.group(1).strip() if cat else "None"),
            "blocked": label.lower() != "safe" or scores.get("unsafe", 0.0) > 0.5}


def translate(text: str, target: str = "Hindi") -> str | None:
    """Hy-MT2 translation (best chrF++ among SIE translation models). Returns None if the model is cold or unavailable."""
    try:
        return chat([{"role": "user", "content": f"Translate the following text into {target}. Output only the translation.\n\n{text}"}],
                    model=M_TRANSLATE, max_tokens=500, retries=2).strip()
    except Exception:
        return None


# ---------------------------------------------------------------- retrieval
def _plain(x):
    if hasattr(x, "tolist"):
        return x.tolist()
    if isinstance(x, dict):
        return {k: _plain(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_plain(v) for v in x]
    return x


def embed(texts: list[str]) -> list[dict[str, Any]]:
    """Dense + sparse bge-m3 vectors as plain lists: [{'dense': [...], 'sparse': {'indices': [...], 'values': [...]}}]."""
    def call():
        res = client().encode(M_EMBED, [Item(text=t) for t in texts], output_types=["dense", "sparse"])
        res = res if isinstance(res, list) else [res]
        return {"items": [_plain({"dense": r["dense"], "sparse": r["sparse"]}) for r in res],
                "request": {"credits_debited_decimal": 0}}
    out = _timed(M_EMBED, "embed", call, texts)
    return out["items"]


def rerank(query: str, docs: list[str]) -> list[float]:
    res = _timed(M_RERANK, "rerank", lambda: client().score(M_RERANK, Item(text=query), [Item(text=d) for d in docs]), [query, docs])
    scores = [0.0] * len(docs)
    for s in res["scores"]:
        idx = int(str(s["item_id"]).split("-")[-1])
        scores[idx] = float(s["score"])
    return scores


# ---------------------------------------------------------------- generation (OpenAI-compatible route)
def chat(messages: list[dict[str, Any]], *, model: str = M_LLM, max_tokens: int = 700, json_mode: bool = False, retries: int = 6) -> str:
    body: dict[str, Any] = {"model": model, "messages": messages, "max_tokens": max_tokens, "temperature": 0,
                            "chat_template_kwargs": {"enable_thinking": False}}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    headers = {"Authorization": f"Bearer {api_key()}"}
    cpath = _key(model, "chat", body) if not os.environ.get("KOFFEE_HAMPER_NOCACHE") else None
    if cpath and cpath.exists():
        USAGE.add(model, "generate (cached)", 0.0, 0)
        return json.loads(cpath.read_text(encoding="utf-8"))["content"]
    t = time.time()
    for attempt in range(retries):
        r = httpx.post(f"{BASE_URL}/v1/chat/completions", headers=headers, json=body, timeout=300)
        if r.status_code in (429, 503):
            time.sleep(min(float(r.headers.get("Retry-After", 5)), 30))
            continue
        r.raise_for_status()
        j = r.json()
        credits = float(j.get("usage", {}).get("credits_charged_decimal", 0) or 0)
        USAGE.add(model, "generate", credits, (time.time() - t) * 1000)
        content = j["choices"][0]["message"]["content"] or ""
        if cpath:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            cpath.write_text(json.dumps({"content": content}, ensure_ascii=False), encoding="utf-8")
        return content
    raise RuntimeError("SIE chat completion unavailable after retries")


def chat_json(messages: list[dict[str, Any]], **kw) -> dict[str, Any]:
    out = chat(messages, json_mode=False, **kw)
    m = re.search(r"\{.*\}", out, re.S)
    if not m:
        raise ValueError(f"no JSON in model output: {out[:200]}")
    return json.loads(m.group(0))


def vision_transcribe_unused(img: bytes, mime: str = "image/png") -> str:
    """Handwritten bills: ask the vision LLM to transcribe literally. LightOnOCR handles print; this handles pen."""
    import base64

    b64 = base64.b64encode(img).decode()
    msgs = [{"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
        {"type": "text", "text": "Transcribe every word and number in this image exactly as written, line by line. "
                                 "Keep Hindi in Devanagari. Do not summarise or correct anything."}]}]
    return chat(msgs, max_tokens=800)
