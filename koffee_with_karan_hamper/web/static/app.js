"use strict";
const $ = (s, el = document) => el.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const inr = (n) => "₹" + Number(n || 0).toLocaleString("en-IN", { maximumFractionDigits: 2 });
const pct = (x) => Math.round((x || 0) * 100) + "%";

const ICONS = {
  chat: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a8 8 0 0 1-11.5 7.2L4 20l1-4.3A8 8 0 1 1 21 12z"/></svg>',
  voice: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="3" width="6" height="12" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg>',
  pdf: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5M9 13h6M9 17h6"/></svg>',
  image: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="2"/><path d="m21 16-5-5-9 9"/></svg>',
  table: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 10h18M9 4v16"/></svg>',
};
const KIND_LABEL = { chat: "WhatsApp text", voice: "Voice note", pdf: "PDF", image: "Photo", table: "UPI / bank export" };
const STATUS = {
  ready_for_approval: ["Ready for approval", "green"], partial_ready_for_approval: ["Partly ready for approval", "amber"],
  needs_review: ["Needs a person", "violet"], hold: ["Held by a rule", "red"],
};
const STAGES = ["Read", "Extract", "Match", "Rules", "Reply", "Guard", "Approve"];
const TASK_LABEL = {
  transcribe: "Transcribing speech", ocr: "Reading the photo", doc_to_markdown: "Parsing the document", classify: "Typing the document",
  entities: "Grounding fields in the text", generate: "LLM", embed: "Embedding for matching", rerank: "Cross-encoder rerank", guard: "Guard check",
};

let S = { inbox: [], review: [], approvals: [], stats: {} };
let sel = null, tab = "case", running = new Set(), liveTrace = {}, cases = {};

/* ---------- hosted replay mode: recorded runs of the real agent, no backend, no API key ---------- */
const REPLAY = window.REPLAY || null;
const RS = { processed: new Set(), picked: {}, resolvedItems: {}, approved: {} };
function rCase(id) {
  const base = REPLAY.base[id]; if (!base) return null;
  const v = REPLAY.resolved[id];
  const c = v && RS.picked[id] ? v.case : base;
  const items = (c.review_items || []).map((r) => (RS.resolvedItems[r.id] ? { ...r, status: "resolved", resolved_to: RS.resolvedItems[r.id] } : r));
  return { ...c, review_items: items, sie_calls: (c.sie_calls || []).map((e) => ({ ...e, task: String(e.task).replace(" (cached)", "") })) };
}
function rState() {
  const cs = [...RS.processed].map(rCase).filter(Boolean);
  const inbox = REPLAY.inbox.map((f) => { const c = RS.processed.has(f.id) ? rCase(f.id) : null; return c ? { ...f, status: c.decision.status, summary: c.decision.summary, doc_type: c.input.doc_type } : { ...f }; });
  const by = (st) => cs.filter((c) => c.decision.status === st).length;
  return {
    inbox, review: cs.flatMap((c) => c.review_items),
    approvals: cs.flatMap((c) => (c.approvals || []).map((a) => (RS.approved[a.id] ? { ...a, status: "approved_by_human", mock_reference: RS.approved[a.id] } : a))),
    engine: { status: "ready", error: null },
    stats: { processed: cs.length, total: inbox.length, ready: by("ready_for_approval") + by("partial_ready_for_approval"), needs_review: by("needs_review"), hold: by("hold"),
      credits: Math.round(cs.reduce((a, c) => a + (c.sie_credits || 0), 0) * 10) / 10, calls: cs.reduce((a, c) => a + (c.sie_calls || []).length, 0) },
  };
}
async function replayApi(path, opts) {
  let m;
  if (path === "/api/state") return rState();
  if ((m = path.match(/^\/api\/approvals\/(.+)\/approve$/))) { RS.approved[m[1]] = "MOCK-" + (10000 + Math.floor(Math.random() * 89999)); return { ok: true }; }
  if ((m = path.match(/^\/api\/review\/(.+)\/resolve$/))) {
    const target = JSON.parse(opts.body).target;
    for (const [cid, v] of Object.entries(REPLAY.resolved)) {
      const pk = v.picks.find((p) => p.review_id === m[1]);
      if (!pk) continue;
      if (pk.target !== target) return { ok: false, message: `This hosted replay recorded the pick ${pk.target}. Run the app locally to try other picks.` };
      RS.picked[cid] = true; v.picks.forEach((p) => (RS.resolvedItems[p.review_id] = p.target));
      return { ok: true, learned: { store: pk.store, id: pk.target, alias: pk.alias }, case: cid };
    }
    return { ok: false, message: "No recording for this pick in the hosted replay. Run the app locally to resolve it." };
  }
  if (path === "/api/reset") { RS.processed.clear(); RS.picked = {}; RS.resolvedItems = {}; RS.approved = {}; return { ok: true }; }
  if (path === "/api/eval") { if (!REPLAY.eval) throw new Error("no eval results recorded"); return REPLAY.eval; }
  throw new Error("Not available in the hosted replay: " + path.split("?")[0]);
}
function replayRun(id, handle) {
  const c = rCase(id), calls = c.sie_calls || []; let i = 0;
  const tick = () => { if (i < calls.length) { handle({ type: "sie", ...calls[i++] }); setTimeout(tick, 380); } else { RS.processed.add(id); handle({ type: "done", case: c }); } };
  setTimeout(tick, 300);
}

async function api(path, opts) {
  if (REPLAY) return replayApi(path, opts);
  const r = await fetch(path, opts);
  if (!r.ok) throw new Error((await r.text()) || r.statusText);
  return r.json();
}
function toast(msg, ms = 2800) {
  const t = document.createElement("div");
  t.className = "toast"; t.textContent = msg; document.body.appendChild(t);
  setTimeout(() => t.remove(), ms);
}

/* ---------- shell ---------- */
let pollTimer = null;
async function refresh() {
  try { S = await api("/api/state"); }
  catch (e) { $("#banner").innerHTML = `<div class="note" style="margin:0 0 14px">Could not reach the local server: ${esc(e.message)}</div>`; return; }
  renderStats(); renderInbox(); renderTabs(); renderBanner();
}
function renderBanner() {
  const en = S.engine || { status: "ready" }; const b = $("#banner");
  clearTimeout(pollTimer);
  if (REPLAY) { b.innerHTML = `<div class="note" style="margin:0 0 14px;background:var(--blue-soft);color:var(--accent)">Hosted replay. Every case was processed by the real agent on Superlinked SIE and recorded. Nothing runs live here, so no key or credits are used. Run it locally for live calls and your own files.</div>`; return; }
  if (en.status === "starting") {
    b.innerHTML = `<div class="note" style="margin:0 0 14px;background:var(--blue-soft);color:var(--accent)">Warming up the SIE models (embedding the catalogue). A first live run can take a minute or two while models start.</div>`;
    pollTimer = setTimeout(refresh, 2500);
  } else if (en.status === "error") {
    b.innerHTML = `<div class="note" style="margin:0 0 14px;background:var(--red-soft);color:var(--red)"><b>SIE engine failed to start.</b> ${esc(en.error || "")}<br>Check SIE_API_KEY (in this terminal or in a .env file in the repo folder), then press <b>Process</b> to retry.</div>`;
  } else b.innerHTML = "";
}
function renderStats() {
  const s = S.stats;
  $("#stats").innerHTML = `
    <span class="pill">Processed <b>${s.processed}/${s.total}</b></span>
    <span class="pill green">Ready <b>${s.ready}</b></span>
    <span class="pill violet">Needs a person <b>${s.needs_review}</b></span>
    <span class="pill red">Held <b>${s.hold}</b></span>
    <span class="pill blue">SIE calls <b>${s.calls}</b></span>
    <span class="pill amber">Credits <b>${s.credits}</b></span>`;
}
function renderInbox() {
  $("#inboxCount").textContent = S.inbox.length;
  $("#inbox").innerHTML = S.inbox.map((f) => `
    <div class="item ${sel === f.id ? "active" : ""}" data-id="${esc(f.id)}">
      <div class="ico ${f.kind}">${ICONS[f.kind] || ICONS.pdf}</div>
      <div><div class="t">${esc(f.name)}</div><div class="s">${KIND_LABEL[f.kind] || "File"}${f.meta && f.meta.note ? " &middot; " + esc(f.meta.note) : ""}</div></div>
      <span class="dot ${running.has(f.id) ? "running" : f.status || ""}"></span>
    </div>`).join("");
  document.querySelectorAll("#inbox .item").forEach((el) => (el.onclick = () => { sel = el.dataset.id; tab = "case"; renderInbox(); renderTabs(); renderView(); }));
}
function renderTabs() {
  document.querySelectorAll("#tabs .tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  const open = S.review.filter((r) => r.status === "open").length + S.approvals.filter((a) => a.status === "pending_human_approval").length;
  const n = $("#queueN"); n.hidden = !open; n.textContent = open;
}
document.querySelectorAll("#tabs .tab").forEach((b) => (b.onclick = () => { tab = b.dataset.tab; renderTabs(); renderView(); }));

/* ---------- views ---------- */
function renderView() {
  if (tab === "queue") return renderQueue();
  if (tab === "proof") return renderProof();
  const f = S.inbox.find((x) => x.id === sel);
  if (!f) {
    $("#view").innerHTML = `<div class="card empty"><h2>Pick something from the inbox</h2><p>Each item is a real kind of message a gifting company gets: a Hinglish WhatsApp order, a Hindi voice note, a GST invoice, a handwritten kachha bill, a UPI export.<br>Press <b>Run all</b> to watch the agent work through all of them.</p></div>`;
    return;
  }
  const c = cases[f.id];
  $("#view").innerHTML = `<div class="stack">
    <div class="card sec"><div class="title-row">
      <div class="ico ${f.kind}">${ICONS[f.kind]}</div><h2>${esc(f.name)}</h2>
      <span class="chip">${KIND_LABEL[f.kind]}</span>${c ? `<span class="chip blue">${esc(c.input.language)}</span><span class="chip blue">${esc(c.input.doc_type.replace("_", " "))}</span>` : ""}
      <button class="btn primary small" style="margin-left:auto" id="go" ${running.has(f.id) ? "disabled" : ""}>${running.has(f.id) ? "Working..." : c ? "Reprocess" : "Process"}</button>
    </div>
    <div class="stepper" id="stepper" style="margin-top:14px">${STAGES.map((s) => `<span class="step ${c ? "on" : ""}" data-s="${s}">${s}</span>`).join("")}</div>
    <div class="trace-h" id="traceH"></div><div class="trace" id="trace"></div></div>
    <div id="result">${c ? caseHTML(c, f) : inputOnly(f)}</div></div>`;
  $("#go").onclick = () => run(f.id);
  const tr = $("#trace");
  if (running.has(f.id) && liveTrace[f.id]) { liveTrace[f.id].forEach((e) => tr.appendChild(traceRow(e))); applyStages(liveTrace[f.id]); traceHead(liveTrace[f.id], true); }
  else if (c) { c.sie_calls.forEach((e) => tr.appendChild(traceRow(e))); traceHead(c.sie_calls, false); }
  wireCase(f);
}

function preview(f) {
  if (f.kind === "chat") return `<div class="bubble"><small>${esc((f.meta && f.meta.sender_phone) || "WhatsApp")} &middot; ${esc((f.meta && f.meta.channel) || "chat")}</small>${esc(f.text.replace(/^\[[^\]]*\]\s*[^:]*:\s*/, ""))}</div>`;
  if (f.kind === "voice") return `<audio controls src="${f.url}"></audio><p class="hint" style="margin-top:8px">Voice note from ${esc((f.meta && f.meta.sender_phone) || "the customer")}</p>`;
  if (f.kind === "pdf") return `<iframe class="pdf" src="${f.url}#toolbar=0&navpanes=0"></iframe>`;
  if (f.kind === "image") return `<img class="photo" src="${f.url}" alt="${esc(f.name)}">`;
  if (f.kind === "table") {
    const rows = f.text.trim().split("\n").map((l) => l.split(","));
    return `<div style="overflow:auto"><table><tr>${rows[0].map((h) => `<th>${esc(h)}</th>`).join("")}</tr>${rows.slice(1).map((r) => `<tr>${r.map((v) => `<td class="mono">${esc(v)}</td>`).join("")}</tr>`).join("")}</table></div>`;
  }
  return "";
}
function inputOnly(f) {
  return `<div class="card sec"><h3>What came in</h3>${preview(f)}<p class="hint" style="margin-top:12px">Press <b>Process</b> to see how the agent reads, matches and decides on this.</p></div>`;
}

function confBar(x) { const c = x >= 0.8 ? "" : x >= 0.55 ? "mid" : "low"; return `<div class="conf"><div class="bar" style="flex:1"><i class="${c}" style="width:${Math.round(x * 100)}%"></i></div><span>${pct(x)}</span></div>`; }

function caseHTML(c, f) {
  const d = c.decision, [label, col] = STATUS[d.status] || [d.status, ""];
  const fields = Object.entries((c.extraction || {})._fields || {});
  const roleLabel = { customer: "Customer", product: "Product", supplier: "Supplier", payment_payer: "Payer in ledger", bank_counterparty: "Bank row party" };
  return `
  <div class="stack">
    <div class="banner ${d.status}"><span class="k">Decision &middot; ${label}</span><span class="sum">${esc(d.summary)}</span>
      ${d.status === "hold" || d.status === "needs_review" ? `<ul>${d.reasons.slice(0, 3).map((r) => `<li>${esc(r)}</li>`).join("")}</ul>` : ""}</div>
    <div class="cols">
      <div class="card sec"><h3>What came in</h3>${preview(f)}</div>
      <div class="card sec"><h3>What the agent read <span class="chip blue">${esc(c.input.modality)}</span></h3>
        <div class="read">${esc(c.input.text)}</div>${(c.input.notes || []).map((n) => `<div class="note">${esc(n)}</div>`).join("")}
        ${c.input.asr_confidence != null ? `<p class="hint" style="margin-top:8px">Transcript reliability ${pct(c.input.asr_confidence)}</p>` : ""}</div>
    </div>
    ${fields.length || (c.items || []).length ? `<div class="card sec"><h3>Extracted record</h3>
      ${fields.length ? `<table><tr><th>Field</th><th>Value</th><th style="width:200px">Confidence</th><th>Support</th></tr>${fields.map(([k, v]) => `<tr><td>${esc(k.replace(/_/g, " "))}</td><td class="mono">${esc(v.value)}</td><td>${confBar(v.confidence)}</td><td><span class="chip ${v.support.includes("FAILED") ? "red" : v.support.includes("checksum") ? "green" : ""}">${esc(v.support)}</span></td></tr>`).join("")}</table>` : ""}
      ${(c.items || []).length ? `<h3 style="margin-top:16px">Line items</h3><div style="overflow:auto"><table><tr><th>As written</th><th>Matched to</th><th class="num">Qty</th><th class="num">Unit</th><th class="num">Line total</th><th>Status</th></tr>${c.items.map((l) => `<tr>
        <td>${esc(l.reference || l.description)}</td><td>${l.sku ? `<span class="mono">${esc(l.sku)}</span> ${esc(l.name || "")}` : `<span class="chip violet">needs clarification</span>`}</td>
        <td class="num">${esc(l.qty_requested ?? l.qty ?? "")}${l.qty_fillable != null && l.qty_fillable < l.qty_requested ? ` <span class="chip amber">fill ${l.qty_fillable}</span>` : ""}</td>
        <td class="num">${l.unit_price != null ? inr(l.unit_price) : ""}</td><td class="num">${l.line_total_incl_gst != null ? inr(l.line_total_incl_gst) : l.amount != null ? inr(l.amount) : ""}</td>
        <td>${l.status ? `<span class="chip ${l.status === "ok" ? "green" : l.status === "partial" ? "amber" : "violet"}">${esc(l.status)}</span>` : ""}</td></tr>`).join("")}</table></div>` : ""}
      ${c.money ? `<div style="display:flex;gap:10px;margin-top:14px;flex-wrap:wrap"><span class="pill">Bill total <b>${inr(c.money.grand_total)}</b></span><span class="pill green">Paid per ledger <b>${inr(c.money.paid_per_ledger)}</b></span><span class="pill blue">Payable <b>${inr(c.money.payable)}</b></span></div>` : ""}
      ${c.order_total_incl_gst ? `<div style="display:flex;gap:10px;margin-top:14px;flex-wrap:wrap"><span class="pill">Order total incl. GST <b>${inr(c.order_total_incl_gst)}</b></span>${c.advance_verified ? `<span class="pill green">Advance verified <b>${inr(c.advance_verified)}</b></span>` : ""}</div>` : ""}
    </div>` : ""}
    ${c.rows ? `<div class="card sec"><h3>Bank / UPI rows</h3><div style="overflow:auto"><table><tr><th>Date</th><th>Narration</th><th class="num">Amount</th><th>Matched to</th><th>Action</th></tr>${c.rows.map((r) => `<tr><td class="mono">${esc(r.date)}</td><td class="mono">${esc(r.narration)}</td><td class="num">${inr(r.amount)} <span class="chip ${r.direction === "credit" ? "green" : ""}">${r.direction}</span></td>
      <td>${r.match.status === "matched" ? `<b>${esc(r.match.best.id)}</b> ${esc(r.match.best.name)} <span class="chip green">${pct(r.match.best.confidence)}</span>` : `<span class="chip amber">No confident match found</span>`}</td><td>${esc(r.action)}</td></tr>`).join("")}</table></div></div>` : ""}
    ${(c.matches || []).length ? `<div class="card sec"><h3>Matching &middot; messy reference to master record</h3><div class="matches">${c.matches.map((m) => matchCard(m, roleLabel)).join("")}</div>
      ${c.supplier_hint ? `<p class="hint" style="margin-top:12px"><b>Hint for the reviewer:</b> ${esc(c.supplier_hint.basis)}. Not auto-accepted because paying an unregistered vendor on a weak signal is not worth the risk.</p>` : ""}</div>` : ""}
    <div class="card sec"><h3>Rules &amp; why</h3><div class="rules">${c.rules.map((r) => `<div class="rule"><span class="id">${esc(r.id)}</span><span><span class="chip ${({ pass: "green", info: "blue", partial: "amber", hold: "red", ask: "violet" })[r.outcome]}">${esc(r.outcome)}</span></span><span>${esc(r.detail)}</span></div>`).join("")}</div></div>
    ${c.messages.length ? `<div class="card sec"><h3>Outgoing messages &middot; guarded before send</h3>${c.messages.map(msgHTML).join("")}</div>` : ""}
    ${(c.approvals || []).length || (c.review_items || []).length ? `<div class="card sec" id="gate"><h3>Needs a person</h3>${gateHTML(c)}</div>` : ""}
    <div class="card sec"><details><summary>Structured JSON</summary><pre class="json">${esc(JSON.stringify(c, null, 2))}</pre></details></div>
  </div>`;
}

function matchCard(m, roleLabel) {
  const ok = m.status === "matched";
  const ev = (e) => `<div class="ev">${Object.entries(e || {}).map(([k, v]) => `<span>${esc(k)} ${typeof v === "number" ? v.toFixed(2) : esc(v)}</span>`).join("")}</div>`;
  return `<div class="match ${ok ? "ok" : "no"}">
    <div class="role"><span>${roleLabel[m.role] || m.role}</span></div>
    <div class="ref">&ldquo;${esc(m.reference || m.query)}&rdquo;</div>
    ${ok ? `<div class="res ok">&#10003; ${esc(m.best.id)} &middot; ${esc(m.best.name)}</div>${confBar(m.best.confidence)}${ev(m.best.evidence)}${m.reason === "exact_key" ? `<span class="chip green" style="width:max-content">exact identifier</span>` : ""}`
      : `<div class="res no">&#9888; No confident match found</div><div class="hint">${esc(m.message.replace("No confident match found", "").replace(/^[\s(]+|[)\s]+$/g, "") || m.reason)}</div>
         ${(m.candidates || []).filter((c) => (c.evidence || {}).rerank >= 0.3).slice(0, 2).map((c) => `<div class="cand"><span><b class="mono">${esc(c.id)}</b> ${esc(c.name)}</span><span></span>${confBar(c.confidence)}</div>`).join("")}`}
  </div>`;
}
function msgHTML(m) {
  const g = m.guard, safe = g.verdict === "Safe";
  const st = { awaiting_approval: ["Awaiting approval", "amber"], ready_to_send: ["Ready to send", "green"], blocked_by_guard: ["Blocked by guard", "red"] }[m.status] || [m.status, ""];
  return `<div class="msg"><div class="meta"><b>To ${esc(m.to)}</b><span class="chip blue">${esc(m.language)}</span><span class="chip ${st[1]}">${st[0]}</span></div>
    <div class="bubble out">${esc(m.text)}</div>
    <div class="meta"><span class="chip ${safe ? "green" : "red"}">${safe ? "&#10003;" : "&#10007;"} guard: ${esc(g.verdict)}</span><span class="chip ${m.numeric_check.ok ? "green" : "red"}">${m.numeric_check.ok ? "&#10003;" : "&#10007;"} every number traced to a fact</span><span class="chip">${esc(m.source)}</span></div></div>`;
}
function gateHTML(c) {
  const apr = (c.approvals || []).map((a) => { const live = S.approvals.find((x) => x.id === a.id) || a; const done = live.status === "approved_by_human";
    return `<div class="appr ${done ? "done" : ""}"><div><div class="amt">${inr(a.amount_inr)}</div><div class="who">${esc(a.action.replace(/_/g, " "))} &rarr; ${esc(a.payee)} &middot; ${esc(a.detail)}</div></div>
      <span class="sp">${done ? `<span class="chip green">&#10003; Approved &middot; mock ${esc(live.mock_reference || "")}</span>` : `<button class="btn primary small" data-apr="${a.id}">Approve</button>`}</span></div>`; }).join("");
  const rev = (c.review_items || []).map((r) => reviewHTML(r)).join("");
  return apr + rev;
}
function reviewHTML(r) {
  const open = r.status === "open";
  const cands = (r.candidates || []).filter((c) => (c.evidence || {}).rerank >= 0.3);
  return `<div class="appr" style="display:block"><div style="display:flex;gap:10px;align-items:center"><span class="chip violet">${esc(r.id)}</span><b>${esc(r.kind.replace("_", " "))}</b><span class="who">${esc(r.reason)}</span>
    ${open ? "" : `<span class="chip green sp">&#10003; resolved to ${esc(r.resolved_to || "")}</span>`}</div>
    ${open && cands.length ? cands.slice(0, 3).map((c) => `<div class="pick"><span><b class="mono">${esc(c.id)}</b> ${esc(c.name)} <span class="chip">${pct(c.confidence)}</span></span><button class="btn small" data-pick="${r.id}" data-target="${esc(c.id)}">This one</button></div>`).join("") + `<p class="hint" style="margin-top:8px">Picking teaches the agent: &ldquo;${esc(r.reference || "")}&rdquo; becomes an alias, and the case is reprocessed.</p>` : ""}
    ${open && !cands.length ? `<p class="hint" style="margin-top:8px">${r.kind === "rule_hold" ? "Held by policy. A person decides: raise the limit, ask for an advance, or decline." : "No plausible candidate. A person has to find or create the record."}</p>` : ""}</div>`;
}
function wireCase(f) {
  document.querySelectorAll("[data-apr]").forEach((b) => (b.onclick = async () => { await api(`/api/approvals/${b.dataset.apr}/approve`, { method: "POST" }); toast("Approved. Mock API call recorded, nothing real moved."); await refresh(); renderView(); }));
  document.querySelectorAll("[data-pick]").forEach((b) => (b.onclick = async () => {
    const r = await api(`/api/review/${b.dataset.pick}/resolve`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ target: b.dataset.target }) });
    if (r.ok === false) { toast(r.message, 6000); return; }
    toast(r.learned ? `Learned: "${r.learned.alias}" is ${r.learned.id}. Reprocessing...` : "Resolved."); await refresh(); if (r.case) run(r.case);
  }));
}

/* ---------- queue & proof ---------- */
function renderQueue() {
  const rev = S.review, apr = S.approvals;
  $("#view").innerHTML = `<div class="stack">
    <div class="card sec"><h3>Review queue &middot; things the agent refused to guess</h3>${rev.length ? rev.map((r) => `<div style="margin-bottom:10px"><span class="mono" style="color:var(--muted)">${esc(r.case)}</span>${reviewHTML(r)}</div>`).join("") : '<p class="hint">Nothing waiting. Run the inbox to see it fill up.</p>'}</div>
    <div class="card sec"><h3>Approvals &middot; money never moves without a person</h3>${apr.length ? apr.map((a) => gateHTML({ approvals: [a], review_items: [] })).join("") : '<p class="hint">No staged actions yet.</p>'}</div></div>`;
  wireCase();
}
async function renderProof() {
  $("#view").innerHTML = `<div class="card empty">Loading...</div>`;
  let e; try { e = await api("/api/eval"); } catch { $("#view").innerHTML = `<div class="card empty"><h2>No eval results yet</h2><p>Run <code>koffee-with-karan-hamper eval</code> once and refresh.</p></div>`; return; }
  const s = e.stats, a = s.answerable, u = s.unanswerable;
  const row = (label, v, tot, cls) => `<div class="cmp"><div class="lab">${label}</div><div style="display:flex;align-items:center;gap:10px"><div class="bar" style="flex:1;height:12px"><i class="${cls}" style="width:${tot ? (v / tot) * 100 : 0}%"></i></div><b class="mono">${v}/${tot}</b></div></div>`;
  const bad = e.rows.filter((r) => !r.ok);
  $("#view").innerHTML = `<div class="stack">
    <div class="card sec"><h3>Proof &middot; ${e.rows.length} messy references (English, Hinglish, Devanagari, typos, plus names that do not exist)</h3>
      <div class="kpis"><div class="kpi"><div class="v">${s.correct}/${a}</div><div class="l">answerable references matched correctly</div></div>
        <div class="kpi"><div class="v">${s.wrong}</div><div class="l">wrong but confident answers</div></div>
        <div class="kpi"><div class="v">${s.correct_abstain}/${u}</div><div class="l">unanswerable references refused ("No confident match found")</div></div>
        <div class="kpi"><div class="v">${u}/${u}</div><div class="l">of those a nearest-neighbour baseline answers confidently, wrongly</div></div></div>
      <h3 style="margin-top:6px">Refusing to guess</h3>
      ${row("Koffee with Karan Hamper refused", s.correct_abstain, u, "")}${row("Top-1 baseline refused", 0, u, "low")}
      <h3 style="margin-top:14px">Confident wrong answers</h3>
      ${row("Koffee with Karan Hamper", s.wrong, a, "low")}${row("Top-1 baseline", a - s.base_correct, a, "low")}</div>
    <div class="card sec"><h3>${bad.length ? "Where it did not match" : "All references"}</h3>
      ${bad.length ? `<table><tr><th>Reference</th><th>Store</th><th>Expected</th><th>Got</th></tr>${bad.map((r) => `<tr><td>${esc(r.query)}</td><td>${esc(r.store)}</td><td class="mono">${esc(r.expected || "none")}</td><td class="mono">${esc(r.predicted || "sent to a person")}</td></tr>`).join("")}</table>` : ""}
      <details style="margin-top:12px"><summary>All ${e.rows.length} references</summary><table><tr><th>Reference</th><th>Store</th><th>Expected</th><th>Predicted</th><th class="num">Conf.</th></tr>${e.rows.map((r) => `<tr><td>${esc(r.query)}</td><td>${esc(r.store)}</td><td class="mono">${esc(r.expected || "none")}</td><td class="mono">${esc(r.predicted || "refused")}</td><td class="num">${r.confidence != null ? pct(r.confidence) : ""}</td></tr>`).join("")}</table></details>
      <p class="hint" style="margin-top:12px">Small synthetic set written by the author. Treat it as a regression check, not a benchmark.</p></div></div>`;
}

/* ---------- running ---------- */
function traceHead(events, live) {
  const h = $("#traceH"); if (!h) return;
  const cr = events.reduce((a, e) => a + (e.credits || 0), 0);
  h.innerHTML = `Model calls on SIE ${live ? '<span class="chip blue">live</span>' : ""} <b>${events.length}</b> &middot; ${cr ? Math.round(cr * 10) / 10 + " credits" : REPLAY ? "recorded run" : "served from cache, 0 credits"}`;
}
function traceRow(e) {
  const d = document.createElement("div");
  const task = String(e.task).replace(" (cached)", "");
  d.innerHTML = `<span class="m">${esc(e.model.split("/").pop())}</span><span>${esc(e.model.includes("Guard") && task === "generate" ? "Guard verdict" : (TASK_LABEL[task] || task))}${String(e.task).includes("cached") ? " (cached)" : ""}</span><span class="c">${e.credits ? e.credits + " cr" : ""}</span>`;
  return d;
}
function stageOf(e, seen) {
  const t = String(e.task).replace(" (cached)", "");
  if (["transcribe", "ocr", "doc_to_markdown"].includes(t)) return "Read";
  if (["classify", "entities"].includes(t)) return "Extract";
  if (t === "embed" || t === "rerank") return "Match";
  if (t === "guard") return "Guard";
  if (t === "generate") return seen.has("Match") ? "Reply" : "Extract";
  return null;
}
function applyStages(events) {
  const seen = new Set(); let last = null;
  events.forEach((e) => { const s = stageOf(e, seen); if (s) { seen.add(s); last = s; if (s === "Match") seen.add("Rules"); } });
  document.querySelectorAll("#stepper .step").forEach((el) => { el.classList.toggle("on", seen.has(el.dataset.s)); el.classList.toggle("now", el.dataset.s === last); });
}
function run(id) {
  return new Promise((resolve) => {
    if (running.has(id)) return resolve();
    running.add(id); liveTrace[id] = []; sel = id; tab = "case"; renderInbox(); renderTabs(); renderView();
    let es = null; const close = () => es && es.close();
    const handle = async (ev) => {
      if (ev.type === "sie") {
        liveTrace[id].push(ev);
        if (sel === id && tab === "case") { const tr = $("#trace"); if (tr) { tr.appendChild(traceRow(ev)); tr.scrollTop = tr.scrollHeight; } applyStages(liveTrace[id]); traceHead(liveTrace[id], true); }
      } else {
        close(); running.delete(id);
        if (ev.type === "done") cases[id] = ev.case; else toast("Error: " + ev.message, 6000);
        await refresh(); if (sel === id && tab === "case") renderView(); resolve();
      }
    };
    if (REPLAY) replayRun(id, handle);
    else {
      es = new EventSource(`/api/process/${encodeURIComponent(S.inbox.find((x) => x.id === id).name)}`);
      es.onmessage = (m) => handle(JSON.parse(m.data));
      es.onerror = () => { close(); if (running.has(id)) { running.delete(id); toast("Connection lost while processing."); refresh(); } resolve(); };
    }
  });
}

/* ---------- global actions ---------- */
$("#runAll").onclick = async (e) => {
  const b = e.target; b.disabled = true; b.textContent = "Running...";
  for (const f of S.inbox) await run(f.id);
  b.disabled = false; b.textContent = "Run all"; toast("Inbox processed. Check the queue for what needs a person.");
};
$("#reset").onclick = async () => { await api("/api/reset", { method: "POST" }); cases = {}; liveTrace = {}; await refresh(); renderView(); toast("Reset. Learned aliases and approvals cleared."); };
$("#theme").onclick = () => { const d = document.documentElement; const n = d.dataset.theme === "dark" ? "light" : "dark"; d.dataset.theme = n; localStorage.setItem("kwk-theme", n); };
if (localStorage.getItem("kwk-theme") === "dark") document.documentElement.dataset.theme = "dark";
const drop = $("#drop");
if (REPLAY) drop.textContent = "Uploads are off in the hosted replay. Run the app locally to try your own files.";
["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("over"); }));
["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
drop.addEventListener("drop", async (e) => {
  for (const file of e.dataTransfer.files) {
    try { await api(`/api/upload?name=${encodeURIComponent(file.name)}`, { method: "POST", body: await file.arrayBuffer() }); toast(`Added ${file.name}`); } catch (err) { toast("Could not add " + file.name); }
  }
  await refresh();
});

(async () => {
  await refresh();
  // restore any cases already processed on the server (page reload)
  for (const f of S.inbox) if (f.status) { try { cases[f.id] = await api(`/api/case/${f.id}`); } catch {} }
  if (!sel && S.inbox.length) sel = S.inbox[0].id;
  renderInbox(); renderView();
})();
