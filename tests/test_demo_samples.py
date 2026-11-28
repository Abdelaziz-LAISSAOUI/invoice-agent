"""The demo samples exist, and their recorded model answers cover every call."""

import json
from pathlib import Path

import pytest

from evals.record_demo import (
    DATA,
    DEMO_CACHE,
    FailureLog,
    demo_samples,
    make_client,
    process_samples,
)


def test_demo_samples_are_labelled_invoices() -> None:
    labelled = {
        json.loads(line)["file"] for line in (DATA / "labels.jsonl").read_text().splitlines()
    }
    samples = demo_samples()
    assert samples and len(samples) == len(set(samples))
    assert set(samples) <= labelled
    assert all((DATA / "invoices" / name).exists() for name in samples)


@pytest.mark.skipif(
    not any(Path(DEMO_CACHE).glob("*.json")),
    reason="no recorded answers yet: run `uv run python -m evals.record_demo`",
)
def test_recorded_answers_cover_every_sample() -> None:
    llm = FailureLog(make_client(DEMO_CACHE, replay=True))
    results = process_samples(llm)
    assert llm.failures == []
    assert [name for name, _ in results] == demo_samples()
