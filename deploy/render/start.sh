#!/bin/sh
# Start the API on localhost, wait for it, then serve the UI on Render's $PORT.
set -e
alembic upgrade head
python -m app.review.seed
python -m app.rag.load
uvicorn app.main:app --host 127.0.0.1 --port 8000 &
for _ in $(seq 1 30); do
  python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health')" 2>/dev/null && break
  sleep 1
done
exec streamlit run ui/streamlit_app.py \
  --server.address 0.0.0.0 --server.port "${PORT:-10000}" \
  --server.headless true --browser.gatherUsageStats false
