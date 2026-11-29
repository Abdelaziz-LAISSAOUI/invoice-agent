"""The demo samples exist, and their recorded model answers cover every call."""

import json
import os
from pathlib import Path

import pytest

from app.rag.snapshot import MANIFEST_FILE, RAG_DIR
from evals.record_demo import (
    DATA,
    DEMO_CACHE,
    FailureLog,
    demo_samples,
    fresh_database,
    make_client,
    make_embedder,
    process_samples,
)

PG_URL = os.environ.get("TEST_DATABASE_URL", "")


def test_demo_samples_are_labelled_invoices() -> None:
    labelled = {
        json.loads(line)["file"] for line in (DATA / "labels.jsonl").read_text().splitlines()
    }
    samples = demo_samples()
    assert samples and len(samples) == len(set(samples))
    assert set(samples) <= labelled
    assert all((DATA / "invoices" / name).exists() for name in samples)


# The demo runs with the tax-source index loaded, so the replay needs PostgreSQL and the
# committed index snapshot.
@pytest.mark.skipif(
    not any(Path(DEMO_CACHE).glob("*.json")),
    reason="no recorded answers yet: run `uv run python -m evals.record_demo`",
)
@pytest.mark.skipif(
    not PG_URL.startswith("postgresql") or not (RAG_DIR / MANIFEST_FILE).exists(),
    reason="demo replay needs PostgreSQL and the index snapshot (data/rag)",
)
def test_recorded_answers_cover_every_sample() -> None:
    engine = fresh_database(PG_URL)
    llm = FailureLog(make_client(DEMO_CACHE, replay=True))
    results = process_samples(llm, make_embedder(replay=True), engine)
    engine.dispose()
    assert llm.failures == []
    assert [name for name, _ in results] == demo_samples()
