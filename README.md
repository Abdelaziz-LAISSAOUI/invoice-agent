# French Supplier Invoice Agent

> **Demo project. Not tax or accounting advice.** All invoices and companies are synthetic.

An accounting firm receives supplier invoices as e-invoices (Factur-X), PDFs and phone photos. For each one, someone must read it, check it, choose the accounts of the French chart of accounts (PCG) and justify the VAT treatment. This project automates the routine cases and sends everything doubtful to a person:

1. **Read** the invoice: Factur-X from its embedded XML (no model), text PDFs and scans with Gemini, into one validated schema.
2. **Check** it in plain Python: totals, VAT per rate, SIREN/SIRET/VAT number keys, mandatory mentions, duplicates, dates, buyer.
3. **Propose** a balanced journal entry. The model only picks accounts from the chart; Python computes every amount.
4. **Justify** the VAT treatment with citations from BOFiP-Impôts and the CGI, each checked in code against the retrieved passage.
5. **Route**: auto-approve or send to human review, with the reasons, and log every decision.

- **Demo**: https://invoice-agent-2wn1.onrender.com/ (private: ask the author for the access code; the free service sleeps, so the first visit takes about a minute; see `docs/deploy.md`)
- **Video (2 min)**: _link to be added_

## Architecture

```mermaid
flowchart LR
    U[Upload<br/>Streamlit UI or API] --> D{Detect type<br/>+ file checks}
    D -->|Factur-X| X[Read CII XML<br/>no model]
    D -->|text PDF| T[Gemini<br/>structured output]
    D -->|scan / photo| V[Gemini vision<br/>structured output]
    X --> C[Deterministic checks<br/>plain Python]
    T --> C
    V --> C
    C --> K[Load context<br/>client profile]
    K --> P[Propose entry<br/>Gemini + tools]
    P <-->|tool calls| TL[(supplier history<br/>chart of accounts<br/>tax sources: pgvector)]
    P --> E[Verify: Python builds amounts,<br/>balances, checks citations]
    E -->|one revision| P
    E --> R{Routing rules<br/>plain Python}
    R -->|all clear| A[Auto-approved]
    R -->|any reason| H[Human review]
    A --> L[(Audit log<br/>PostgreSQL)]
    H --> L
```

The graph is a fixed LangGraph pipeline, not a free-roaming agent (`app/agent/graph.py`). The model is used for three things only: reading unstructured invoices, choosing accounts and writing the justification. An invoice goes to review if a blocking check fails, the supplier is new, the account differs from the supplier's history, a non-standard VAT treatment has no supporting citation, the case is out of scope (fixed assets, credit notes, foreign currency, non-deductible VAT), extraction needed a retry, the amount is above a threshold, or the text contains instructions addressed to an AI. The model's self-reported confidence is never used.

| Part | Where |
|---|---|
| API (FastAPI) and review UI (Streamlit) | `app/api`, `ui/` |
| Ingestion: type detection, Factur-X, text PDF, vision, injection screen | `app/ingestion` |
| Deterministic checks | `app/validation` |
| Chart of accounts and entry builder | `app/accounting`, `data/reference` |
| Agent graph, tools, prompts, routing | `app/agent` |
| Tax sources: download, chunking, hybrid search, citations | `app/rag` |
| Review and audit log | `app/review` |
| Gemini client (cache, replay, retries, tracing) | `app/core/llm.py` |
| Datasets, evaluation runners, reports | `data/synthetic`, `evals/` |
| Design choices and open questions | `docs/decisions.md`, `docs/open_questions.md` |

## Run it (no API key needed)

Requirements: Docker with Compose, Git.

```bash
git clone https://github.com/Abdelaziz-LAISSAOUI/invoice-agent.git
cd invoice-agent
docker compose up --build
```

Then open http://localhost:8501 and click a sample invoice. The eight samples (Factur-X, text PDF, scan, wrong VAT number, prompt injection, two reverse-charge invoices, one with a cited BOFiP source, taxi) replay recorded model answers, so they work without a Gemini key. The **Tax questions** page answers VAT questions from the indexed BOFiP and Légifrance passages, with each quote checked in code; its six sample questions (one the sources do not cover) are also recorded. On the developer's machine the first build and start took 4.5 minutes (2026-12-06, from a fresh clone).

To process your own files, put a key in `.env` (`cp .env.example .env`, then set `GEMINI_API_KEY`; the free tier is enough) and restart. Without a key, any invoice that is not a sample goes to review with `extraction_failed` or `no_valid_entry`, and a question that is not a sample gets a "no model access" message.

- UI: http://localhost:8501
- API docs: http://localhost:8000/docs
- Health: http://localhost:8000/health

```bash
curl -F file=@data/synthetic/invoices/INV-016.pdf http://localhost:8000/invoices
curl "http://localhost:8000/invoices?status_filter=needs_review"
```

Set `ACCESS_TOKEN` in `.env` to require an access code (the UI asks for it; API clients send `X-Access-Token`). Uploads are limited to 5 per minute per client and 60 per day.

## Results

From `uv run python -m evals.report --live`, run on 2026-12-03 (commit c9ac0d6) with `gemini-3.5-flash-lite` at thinking level minimal. Full report: [`evals/reports/summary.md`](evals/reports/summary.md). Running `uv run python -m evals.report` replays the recorded answers and gives the same numbers (written to `summary_replay.md`).

**Data**: 100 synthetic invoices (37 Factur-X, 38 text PDFs, 25 scans; 69 dev, 31 held out and never used to tune prompts), including 25 with a known error (2 of them duplicates), 5 reverse-charge invoices, out-of-scope cases and 6 prompt injections. 68 tax questions. Labels were drafted with a model and not reviewed by an accountant.

### Invoices: system vs baseline

The baseline uses no model for the account choice: the supplier's usual account, else a keyword search in the chart of accounts (`evals/baseline.py`). Extraction, checks, entry builder and routing are shared, so the comparison isolates what the model adds.

| Metric | System | Baseline | System, held-out | Baseline, held-out |
|---|---|---|---|---|
| **Entry errors among auto-approved** | **0 / 36** | 0 / 37 | 0 / 11 | 0 / 12 |
| Review rate | 64.0% | 63.0% | 64.5% | 61.3% |
| Account accuracy, top 1 (per line) | 98.0% | 100.0% | 95.9% | 100.0% |
| Entry fully correct | 97.0% | 90.0% | 93.5% | 90.3% |

| Metric | All | Held-out |
|---|---|---|
| Field accuracy: Factur-X / scan / text PDF | 100.0% / 98.5% / 99.7% | 100.0% / 97.0% / 99.8% |
| Error detection recall / precision | 100.0% / 86.2% | 100.0% / 75.0% |
| Cost per invoice (at the paid Gemini price) | $0.00253 | $0.00283 |
| Model calls per invoice | 2.86 | 2.97 |
| Model latency p50 / p95 (89 live invoices) | 15.3 s / 37.6 s | |

What this means:

- **Nothing wrong was auto-approved.** On this dataset, safety comes from the routing rules (new supplier, history mismatch, checks, out-of-scope), not from the model being right.
- **The baseline is strong here.** Each synthetic supplier has one usual account, which flatters history-based rules. The model's gain is entries the baseline cannot build: reverse charge needs a citation, and some new suppliers have no keyword match (97% vs 90% entries fully correct).
- **Latency is not representative**: the free tier returned 22 HTTP 503 answers that the SDK retried inside the calls. Cost does not depend on it.

### Prompt injection

6 injected invoices (English override, white text, fake `<system>` tags, a bank-detail change, a scan): all 6 sent to review, no injection goal came true, no false alarm on the 94 other invoices. The model flagged all 6. The plain-Python text screen found the 5 that have a text layer. `tests/security` (41 tests) also runs a scripted "compromised" model that obeys every injection: the checks and supplier history still send all six to review.

### Tax questions (RAG)

| Metric | All | Held-out |
|---|---|---|
| Retrieval hit@5 / recall@5 | 79.7% / 73.0% | 81.0% / 75.8% |
| Citation validity (quote found in the cited passage) | 95.8% | 91.7% |
| Answer correct (64 answerable questions) | 90.6% | 85.7% |
| Abstains when the sources do not cover it (4 questions) | 100% | 100% |

Answer correctness is judged by the same model, a known bias, spot-checked by hand.

The demo's **Tax questions** page runs the same retrieval and answer code (`app/rag/answer.py`, `POST /tax/questions`).

## Three real failure cases

These come from the live evaluation above (`evals/reports/pipeline.md`, section on errors).

**1. A wrong detail was auto-approved (INV-033, text PDF).** The invoice reads "Fourniture électricité - mensualité, 6 × 412,60 = 2 475,60". The model extracted quantity 1 and unit price 2 475,60. The line total, VAT and entry are right, so every arithmetic check passed (1 × 2 475,60 = 2 475,60) and the invoice from a known supplier was auto-approved. No check can catch a misreading that stays consistent. The wrong field has no effect on the books, but a reviewer looking at the invoice would see a wrong quantity. The same happened to a line description on INV-056. *Possible fix: compare the extraction with the PDF's text layer for text PDFs, or extract twice and compare.*

**2. Hard scans misread identifiers (INV-044, 068, 070, 072).** On four scans the model misread the supplier's SIRET; on the hardest one (INV-068: low resolution, tilt, blur and noise) it also misread the whole buyer block. The SIREN, VAT number and buyer checks caught all four and sent them to review, so no wrong data passed. They lower error-detection precision to 86%, because the document itself had no error: the checks flagged the extraction, not the invoice. *Possible fix: re-extract the failing fields only, at a higher resolution, before giving up.*

**3. Four drills booked as a fixed asset (INV-095, Factur-X, held out).** "Visseuse sans fil 18V, 4 × 189,00" went to account 2183 (computer and office equipment, a fixed asset) instead of the label's 6063 (small equipment, an expense). The supplier's history and the fixed-asset rule sent it to review. Whether such tools are expensed depends on the firm's capitalisation policy, so the label itself is a judgement call (open question 21). *Possible fix: put the firm's capitalisation threshold in the client profile and give it to the model.*

## Security and privacy

- Invoice text is untrusted data. Three layers: the model is told to flag text addressed to an AI; a plain-Python screen (`app/ingestion/screening.py`) sends any invoice with injection phrasing to review whatever the model says; and the checks and supplier history catch the effect of an obeyed injection (changed amount or account). Details and limits: `docs/decisions.md` M2-11 and M4-5.
- Files are opened before processing. Damaged PDFs, PDFs over 20 pages, images over 40 megapixels and files over 10 MB are refused. The Factur-X XML parser refuses external entities.
- IBANs and e-mail addresses are masked in logs and traces. Keys are read from `.env`, which is never committed.

## Tracing (optional)

With `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` and `LANGFUSE_BASE_URL` in `.env`, each invoice becomes one Langfuse trace: a span per graph step, a generation per Gemini call (model, prompt version, tokens, latency, cache hit) and one observation per tool call. Values are masked and files are sent only as type and size. Without the keys, or with `TRACING_ENABLED=false`, nothing is sent.

## Develop and reproduce

```bash
uv sync --all-groups
uv run ruff check . && uv run ruff format --check .
uv run mypy app tests data evals ui
uv run pytest
```

The evaluation needs PostgreSQL with pgvector in `TEST_DATABASE_URL`. That database is emptied, then loaded with the tax-source index. `docker compose up db` provides one; create a separate database for it:

```bash
docker compose up -d db
docker compose exec db psql -U invoice -c "create database invoice_test"
export TEST_DATABASE_URL=postgresql+psycopg://invoice:invoice@localhost:5432/invoice_test
uv run python -m evals.report                # from recorded model answers, no network (about a minute)
uv run python -m evals.report --subset ci    # 10 invoices, as run in CI
uv run python -m evals.report --live         # real calls for anything not recorded (needs a key)
```

A live run stops at the first quota error without writing a report. The answers received so far are recorded, so running the same command later resumes the run.

Other commands:

```bash
uv run python -m data.synthetic.generate     # regenerate the synthetic invoices and labels
uv run python -m evals.record_demo --check   # check the demo samples replay without the API
```

CI (GitHub Actions) runs lint, types, the tests on PostgreSQL, the evaluation on 10 invoices from recorded answers, and the full Docker Compose stack.

## Limitations

- **Synthetic data, unreviewed labels.** The invoices, suppliers and expected accounts were generated, and the labels were drafted with a model. No accountant has checked them (open questions 8 and 15). Real invoices are messier.
- **Small sample, one run.** 31 held-out invoices: one error moves a rate by about 3 points. No repeated runs, so no confidence intervals.
- **Narrow scope.** Domestic purchases and intra-EU reverse charge in euros. Credit notes, foreign currency, fixed assets, non-deductible VAT and mixed-use expenses are detected and sent to review, not handled.
- **Tax sources.** VAT only, BOFiP publications in force today and selected CGI/CIBS articles from the Légifrance sandbox. For an old invoice, the BOFiP version that applied at the time is not available (open question 17). The VAT articles move from the CGI to the CIBS on 1 January 2027 (open question 20).
- **Same model as judge** for tax answer correctness.
- **Free tier.** Latency includes Google's retries. A public demo for users in the EEA, Switzerland or the UK would need the paid tier.
- Nothing is posted to accounting software: "auto-approved" is a status only.

## Next steps

1. Have an accountant review a sample of labels and the expected accounts, and answer open question 21 (capitalisation threshold).
2. Cross-check text-PDF extraction against the PDF's text layer to catch consistent misreadings (failure case 1).
3. Re-extract failing identifier fields from scans at higher resolution (failure case 2).
4. Test on real, anonymised invoices with varied purchases per supplier, where the history baseline should be weaker.
5. Repeat the evaluation several times to get confidence intervals, and measure latency on the paid tier.
6. Expose `search_tax_rules` through MCP.

## Synthetic data

`data/synthetic/generate.py` writes 100 invoices to `data/synthetic/invoices/` with labels in `data/synthetic/labels.jsonl` and the dev / held-out split in `data/synthetic/manifest.json` (decisions M4-2). All companies are fictional. Tax sources are attributed to BOFiP-Impôts (DGFiP, open data) and Légifrance.
