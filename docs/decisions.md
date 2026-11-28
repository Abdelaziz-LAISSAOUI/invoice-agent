# Design decisions

Each entry: what we chose, and why. Newest at the bottom.

## M0-1. `app/` is a plain package, not an installed distribution
`pyproject.toml` sets `tool.uv.package = false`. The code runs from the repo root (`uvicorn app.main:app`), so there is no build step and imports read the same everywhere (tests, Docker, Alembic).

## M0-2. Exact version pins
Dependencies are pinned with `==` in `pyproject.toml` and fully locked in `uv.lock`. CI and Docker use `uv sync --frozen`, so they fail instead of silently resolving new versions.

## M0-3. Streamlit in its own dependency group
Streamlit pulls in pandas and pyarrow. The API does not need them, so they live in the `ui` group. Both Compose services build from the same Dockerfile; the UI service passes `UV_GROUPS="--group ui"`. One Dockerfile is easier to maintain than two.

## M0-4. `/health` checks the database and returns 503 when it is down
A health check that always says "ok" hides problems. Compose uses this endpoint to decide when the API is healthy, and the UI only starts after that.

## M0-5. Migrations run at API container start
`alembic upgrade head` runs before uvicorn. This is simple and fine for a single-instance demo. With several replicas it would race; then it should become a separate one-off job.

## M0-6. The first migration only enables `pgvector`
No tables yet. This proves the migration path and the pgvector image work before any schema is written.

## M0-7. The API key is a `SecretStr`
Pydantic hides `SecretStr` values in `repr()` and logs, so printing the settings object does not leak the key. A test checks this.

## M0-8. CI starts the real Compose stack
The milestone-0 "done" condition is that `docker compose up` works. CI checks it directly with `docker compose up --wait`, then curls the API and the UI. No API key is given to CI.
