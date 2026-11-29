# Single-container image for the Render free plan: API (internal) + Streamlit (public).
# Free web services cannot receive private-network traffic, so the UI reaches the API
# on localhost inside the same container. See docs/deploy.md.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.12.18 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    API_URL=http://127.0.0.1:8000 \
    LLM_CACHE_DIR="" \
    EMBEDDING_CACHE_PATH=""

WORKDIR /srv
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --group ui

COPY app ./app
COPY data ./data
COPY ui ./ui
COPY migrations ./migrations
COPY alembic.ini ./
COPY deploy/render/start.sh ./start.sh

RUN useradd --create-home appuser && chmod +x start.sh
USER appuser

CMD ["./start.sh"]
