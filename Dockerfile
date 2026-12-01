# One image for the API and the UI; the UI build adds the `ui` dependency group.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.12.18 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1

WORKDIR /srv

ARG UV_GROUPS=""
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev ${UV_GROUPS}

COPY app ./app
COPY data ./data
COPY ui ./ui
COPY migrations ./migrations
COPY alembic.ini ./

RUN useradd --create-home appuser
USER appuser

EXPOSE 8000
# Demo: seed supplier history and load the tax-source index (both idempotent).
CMD ["sh", "-c", "alembic upgrade head && python -m app.review.seed && python -m app.rag.load && uvicorn app.main:app --host 0.0.0.0 --port 8000"]
