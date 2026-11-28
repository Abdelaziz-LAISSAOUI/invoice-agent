# French Supplier Invoice Agent

> **Demo project. Not tax or accounting advice.** Uses synthetic data only.

Reads French supplier invoices, validates them with deterministic checks, proposes a PCG journal entry, and sends doubtful cases to a human. Work in progress: milestone 0 (skeleton) is done.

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
uv run mypy app tests
uv run pytest
```
