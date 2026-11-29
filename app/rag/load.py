"""Load the committed index snapshot (data/rag) into PostgreSQL. No API call.

    uv run python -m app.rag.load

Run after `alembic upgrade head`, at every start: it does nothing when the database
already holds this snapshot's version.
"""

import sys

from app.core.db import get_engine
from app.rag import snapshot
from app.rag.store import load_index


def main() -> int:
    try:
        chunks, vectors, manifest = snapshot.load()
    except snapshot.SnapshotError as exc:
        # The app still works without tax sources: search_tax_rules says none are indexed.
        print(f"tax sources not loaded: {exc}", file=sys.stderr)
        return 0
    loaded = load_index(get_engine(), chunks, vectors, manifest["version"])
    state = "loaded" if loaded else "already loaded"
    print(f"tax sources {state}: {len(chunks)} chunks ({manifest['version'][:12]})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
