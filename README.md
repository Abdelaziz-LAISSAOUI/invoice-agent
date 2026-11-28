# French Supplier Invoice Agent

> **Demo project. Not tax or accounting advice.** Uses synthetic data only.

Reads French supplier invoices, validates them with deterministic checks, proposes a PCG journal entry, and sends doubtful cases to a human. Work in progress: milestones 0 and 1 are done; milestone 2a (extraction, entry builder, agent, API) is built and tested; 2b (UI, deployment) is next.

## Run locally

```bash
cp .env.example .env          # add your GEMINI_API_KEY (not needed yet)
docker compose up --build
```

- API health: http://localhost:8000/health
- API docs: http://localhost:8000/docs
- UI: http://localhost:8501

## Develop

```bash
uv sync --all-groups
uv run ruff check . && uv run ruff format --check .
uv run mypy app tests data evals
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

```bash
uv run python -m evals.run_pipeline            # real calls, responses recorded in evals/recordings
uv run python -m evals.run_pipeline --replay   # same numbers from the recordings, no network
```

No results are published yet: see `docs/open_questions.md` (API quota).

## Synthetic data

```bash
uv run python -m data.synthetic.generate
```

Writes 54 invoices: 30 Factur-X (19 clean, 11 with one known error each), 10 text PDFs, 10 scans, 2 intra-EU reverse charge, 1 fixed asset and 1 prompt-injection invoice, to `data/synthetic/invoices/`, with labels in `data/synthetic/labels.jsonl`. All companies are fictional. Labels are machine-generated and not yet reviewed by a person.
