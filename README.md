# French Supplier Invoice Agent

> **Demo project. Not tax or accounting advice.** Uses synthetic data only.

Reads French supplier invoices, validates them with deterministic checks, proposes a PCG journal entry, and sends doubtful cases to a human. Work in progress: milestones 0 to 2 are built (Factur-X, text PDF and scan extraction, checks, entry builder, agent, API, UI). Deployment: see `docs/deploy.md`.

## Run locally

```bash
cp .env.example .env          # add your GEMINI_API_KEY (not needed yet)
docker compose up --build
```

- API health: http://localhost:8000/health
- API docs: http://localhost:8000/docs
- UI: http://localhost:8501

Set `ACCESS_TOKEN` in `.env` to require an access code (the UI asks for it; API clients send `X-Access-Token`).

## Develop

```bash
uv sync --all-groups
uv run ruff check . && uv run ruff format --check .
uv run mypy app tests data evals ui
uv run pytest
```

## Try the API

```bash
docker compose up --build
curl -F file=@data/synthetic/invoices/INV-031.pdf http://localhost:8000/invoices
curl "http://localhost:8000/invoices?status_filter=needs_review"
```

Text PDFs and scans call Gemini (`GEMINI_API_KEY` in `.env`). Factur-X invoices are read without any model for extraction.

## Evaluation

One command runs the whole evaluation (invoices with the baseline, tax questions, security tests) and writes `evals/reports/summary.md`. It needs PostgreSQL in `TEST_DATABASE_URL` (emptied, then loaded with the tax-source index):

```bash
export TEST_DATABASE_URL=postgresql+psycopg://invoice:invoice@localhost:5432/invoice_test
uv run python -m evals.report                # from recorded model answers, no network
uv run python -m evals.report --live         # real calls for anything not yet recorded
uv run python -m evals.report --subset ci    # 10 invoices, as run in CI
```

A live run stops at the first quota error without writing a report; the answers so far are recorded, so the same command resumes later.

No results are published yet: see `docs/open_questions.md` (API quota).

The pipeline report compares the system with a baseline that uses no model for the account choice (supplier history, then keyword search in the chart of accounts; `evals/baseline.py`), and gives each metric for the dev and the held-out invoices.

## Security

Invoice content is treated as untrusted data. Besides the model's own flag, a plain-Python screen looks for instructions in the text it reads (`app/ingestion/screening.py`), and the arithmetic checks and supplier history catch an injection's effect even if the model obeys it: `tests/security` runs a scripted "compromised" model on every injected invoice and checks none is auto-approved. Damaged, oversized or too-long files are refused before processing. Details and limits: `docs/decisions.md` (M4-5).

## Tracing

With `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` and `LANGFUSE_BASE_URL` in `.env`, each processed invoice becomes one Langfuse trace: a span per graph step, a generation per Gemini call (model, prompt version, tokens, latency, cache hit) and one observation per tool call. Values are masked (IBANs, e-mail addresses) and files are never sent, only their type and size. Without the keys, or with `TRACING_ENABLED=false` (as in the tests), nothing is sent.

## Synthetic data

```bash
uv run python -m data.synthetic.generate
```

Writes 54 invoices: 30 Factur-X (19 clean, 11 with one known error each), 10 text PDFs, 10 scans, 2 intra-EU reverse charge, 1 fixed asset and 1 prompt-injection invoice, to `data/synthetic/invoices/`, with labels in `data/synthetic/labels.jsonl`. All companies are fictional. Labels are machine-generated and not yet reviewed by a person.
