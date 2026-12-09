# Koffee-with-Karan-hamper: WhatsApp, voice, bills and UPI exports to approved transactions

Superlinked has permission to republish this project as an example.

- **Workflow:** The ops desk of a corporate gifting company takes customer orders over WhatsApp, buys from local suppliers, and pays them. Today someone retypes each order, squints at the bills and checks UPI statements by hand.
- **Input:** Hinglish and English WhatsApp text, a Hindi voice note, a structured GST invoice PDF, an unstructured flower-shop bill PDF (Hindi + English), a photo of a handwritten kachha bill, and a UPI/bank export CSV.
- **Action:** Typed JSON records with per-field confidence, every messy reference matched to a catalogue / supplier / customer / ledger entry with a confidence score (or an explicit `No confident match found` routed to a review queue), a decision with reasons, a reply in the sender's language checked by a guard model, and a staged action (confirm order, pay supplier) that waits for a person to approve.
- **Proof:** `koffee-with-karan-hamper eval` runs 86 messy references: 69/70 correct, 0 wrong confident answers, 16/16 unanswerable references refused. A nearest-neighbour baseline on the same set confidently answers all 16 of those wrongly. Details below.

Built on [Superlinked SIE](https://github.com/superlinked/sie) (Serverless). Track 1: Agentic Businesses in India.

## What the agent does with each input

| Case | Input | Language | What happens |
|---|---|---|---|
| 01 | Voice note (placeholder TTS audio, see below) | Hindi | Transcribed, noisy words go through the matcher; unmatched items trigger a clarification instead of a guess |
| 02 | WhatsApp text, "50 Premium Diwali Box ... UTR 6281..." | Hinglish | "Premium Diwali Box" matched to `GFT-1001` (91%), customer found from the sender's phone, advance verified against the UPI ledger, credit checked, order staged for approval, confirmation drafted in Hinglish |
| 03 | GST invoice PDF from the keyboard supplier | English | Extracted, GSTIN checksum validated, three-way matched to `PO-7741`, ledger advance deducted, `SUP-238` matched (96-99%), payout of ₹42,482 staged for approval |
| 04 | Unstructured flower bill PDF ("flower wala bill") | Hindi + English | Free-text lines turned into items, matched to `SUP-117` and to catalogue items, three-way matched to `PO-7752`, payout staged |
| 05 | Photo of a handwritten kachha bill, "graffiti vendor" | Hinglish | Two vendors fit equally well: **`No confident match found (ambiguous between SUP-311 and SUP-310)`**. Review item created, reviewer hint shown, no payment staged |
| 06 | UPI/bank export CSV | English | 5 of 6 rows matched to parties; `G DECOR PUNE` is ambiguous so it goes to review |
| 07 | English order for 200 Royal Hampers on credit | English | **Held by rule**: outstanding ₹185,000 + order ₹322,560 exceeds the ₹200,000 credit limit; stock covers only 60. Nothing committed |

Every decision lists the rule that caused it, for example `R-CREDIT hold  Aarav Fintech Solutions: outstanding ₹185,000 + this order ₹322,560 = ₹507,560, above the ₹200,000 credit limit.`

## How it works and which SIE models do what

```
input file -> ingest -> type -> extract -> match -> rules -> reply -> guard -> approval gate
```

| Step | SIE model | Why this one |
|---|---|---|
| Voice note to text | `openai/whisper-large-v3-turbo` | Hindi support; a repetition check flags looping transcripts for a human |
| Photo / handwriting OCR | `zai-org/GLM-OCR` | Clean markdown on the handwritten bill at the lowest price in the OCR group |
| PDF to markdown | `docling` | Layout-aware tables for GST invoices |
| Document typing | `fastino/GLiNER2.5-Decide` | 13 ms zero-shot classifier |
| Field extraction | `Qwen/Qwen3.8-27B-FP8` (JSON schema prompt) + `fastino/gliner2-large-v1` spans | The LLM fills the schema, GLiNER2 spans ground each value in the source text for the confidence score |
| Matching: retrieval | `BAAI/bge-m3` dense + sparse, plus a trigram signal for spelling noise | Hinglish, Devanagari and OCR typos |
| Matching: rerank | `Qwen/Qwen3-Reranker-4B` | Cross-encoder over the union of every retriever's top hits, following SIE's [retrieval ablation](https://superlinked.com/docs/examples/benchmark) (pool recall first, then cross-encoder) |
| Reply drafting | `Qwen/Qwen3.8-27B-FP8` | Facts-only prompt, then a numeric faithfulness check |
| Output guard | `fastino/gliguard-LLMGuardrails-300M` then `Qwen/Qwen3Guard-Gen-4B` | Fast pre-filter, then the stronger verdict. A draft that fails is replaced by a template |

Confidence for a match is: the cross-encoder says the candidate is plausible, and the hybrid score separates it from the runner-up. Accept only if confidence is at least 80% and the margin to the second plausible candidate is at least 0.15. Everything else returns `No confident match found`, with the top candidates, to `out/review_queue.json`. Thresholds and business rules (credit, stock, lead time, GST registration, PO tolerance, payout limits) are in `koffee_with_karan_hamper/store.py` and `koffee_with_karan_hamper/rules.py`.

Money safety: nothing is ever executed by the agent. Order confirmations and supplier payouts are staged as `APR-xxx` approvals; `koffee-with-karan-hamper approve APR-001` is the human step (mock API, nothing real moves).

## Web UI

```bash
koffee-with-karan-hamper serve
```

Opens http://127.0.0.1:8000. Pick an inbox item (or press **Run all**) and watch the pipeline run: each SIE model call streams in live, then the case opens up as what came in, what the agent read, the extracted record with per-field confidence, every match with its evidence, the rules and why, the guarded replies, and the approval gate. The **Review & approvals** tab holds what the agent refused to guess; picking a candidate teaches it an alias and reprocesses the case. The **Proof** tab shows the eval. Drag any voice note, PDF, photo, CSV or chat export onto the inbox to try your own. **Reset** clears learned aliases and approvals so the demo is repeatable. The CLI below does the same work without the browser.

## Hosting on Vercel (static replay)

The live app keeps state in memory, writes files and calls SIE with your key, so it does not fit Vercel's serverless functions, and a public link would spend your credits. Host a recorded replay instead: the same UI, driven by saved runs of the real agent, with no backend and no key.

```bash
koffee-with-karan-hamper --no-cache build-static
```

This runs every inbox file through the agent live (about 600 credits, so the recorded credits and calls are real), also records what happens after a person picks a candidate, and writes a plain static site to `site/`. Commit `site/`, then either:

- **Vercel dashboard:** import the GitHub repo, set **Root Directory** to `site`, Framework Preset to **Other**, leave Build Command and Install Command empty, deploy.
- **CLI:** `cd site && npx vercel --prod`.

Rebuild and recommit `site/` whenever you change inbox files. Visitors can run all cases, watch the model calls, pick a vendor (the recorded pick), approve staged actions (mock) and open the Proof tab. Uploads and picks other than the recorded one need the local app.

## Run it (CLI)

Needs Python 3.12+ and a SIE Serverless key from console.superlinked.com.

```bash
pip install -e .
export SIE_API_KEY=sk-sie-...   # or put SIE_API_KEY=sk-sie-... in a file named .env in the repo folder (git-ignored)
python tools/make_data.py      # regenerate synthetic masters and inbox (optional, already committed)
koffee-with-karan-hamper demo                  # all inbox items, with decisions, messages and JSON in out/
koffee-with-karan-hamper run data/inbox/03_techmart_gst_invoice.pdf --json
koffee-with-karan-hamper review                # the human review queue
koffee-with-karan-hamper approve APR-002       # a person approves a staged payout
koffee-with-karan-hamper eval                  # matching accuracy and abstention vs a top-1 baseline
```

SIE responses are cached on disk in `.cache/` so reruns are free; pass `--no-cache` for live calls. A full `demo` run costs roughly 600 credits on a cold cache.

Use your own files: drop any `.txt` (WhatsApp export line), `.wav/.ogg/.mp3`, `.pdf`, `.png/.jpg` or `.csv` into `data/inbox/`. An optional `name.meta.json` next to it can carry `sender_phone` and a forwarding note.

## Evidence

`koffee-with-karan-hamper eval` (86 references: product, supplier and customer names in English, Hinglish, Devanagari and with typos; 16 have no right answer):

| | Koffee-with-Karan-hamper | Always pick nearest neighbour |
|---|---|---|
| Correct on the 70 answerable | 69 | 69 |
| Wrong but confident | 0 | 1 |
| Sent to a person instead of guessing | 1 (a heavily misspelled "premiyum diwali bax") | 0 |
| Refused the 16 with no right answer | 16 | 0 |

The set and labels are in `eval/match_set.json`. Two labels were corrected after the first run (a generic "hamper" with a single hamper SKU, and "grafitti wala", which is an exact alias of one supplier); the first run is why the set grew by 12 harder cases.

Other proof points built into every case JSON in `out/`: per-field extraction confidence, GSTIN checksum validity, arithmetic reconciliation of line items and totals, ledger verification of advances claimed in messages and bills, guard verdicts per message, and per-case SIE calls and credits.

## What exists already, and what this adds

The closest products I know of are accounting suites with receipt capture and a WhatsApp channel, such as Zoho Books (its WhatsApp integration documents outbound notifications for invoices, orders and receipts) and invoice-capture tools like Dext. I have not verified their current feature sets in depth, so check before you rely on this comparison. What Koffee-with-Karan-hamper handles that those do not document: inbound orders in Hinglish and voice, handwritten kachha bills, resolving references like "flower wala bill" against a supplier master, and explicit abstention with a review queue instead of a silent pick.

## Limits, stated plainly

- All data is synthetic (names, GSTINs with valid checksums, amounts). No real WhatsApp or UPI API is connected; WhatsApp messages are exported text, payments are a CSV.
- The Hindi voice note in `data/inbox/01_zenith_voice.wav` is robotic TTS, so the transcript is rough and the agent asks for clarification. Replace it with a real recording for a fair test.
- The kachha bill is a synthetic handwriting-style image. A real photo may need a vision model fallback.
- Matching thresholds were set on this small catalogue (18 SKUs, 10 suppliers, 4 customers). A larger master needs recalibration.
- The eval set was written by the author, so treat the numbers as a regression check, not a benchmark.
- AI-generated replies and extracted figures should be reviewed by a person before use with customers or in accounts. The agent is built around that: money actions wait for approval.

## Layout

```
koffee_with_karan_hamper/   sie.py (all model calls, cache, credit ledger)  extract.py  match.py  rules.py  reply.py  agent.py  cli.py
data/       masters/ (catalogue, suppliers, customers, POs, ledger)   inbox/ (the 7 demo inputs)
eval/       match_set.json  run_eval.py  results.json
out/        case JSON, review queue, approvals, demo log
tools/      make_data.py
```

MIT licensed.
