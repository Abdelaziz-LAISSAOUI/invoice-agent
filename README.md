# French Supplier Invoice Agent

> **Demo project. Not tax or accounting advice.** Uses synthetic data only.

Reads French supplier invoices, validates them with deterministic checks, proposes a PCG journal entry, and sends doubtful cases to a human. Work in progress: milestones 0 (skeleton) and 1 (schemas, checks, Factur-X reader, synthetic data) are done.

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
uv run mypy app tests data
uv run pytest
```

## Synthetic data

```bash
uv run python -m data.synthetic.generate
```

Writes 30 Factur-X invoices (19 clean, 11 with one known error each) to `data/synthetic/invoices/`, with labels in `data/synthetic/labels.jsonl`. All companies are fictional. Labels are machine-generated and not yet reviewed by a person.
