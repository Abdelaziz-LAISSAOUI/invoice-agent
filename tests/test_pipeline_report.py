"""The pipeline report: metrics, cost and per-split tables from hand-made rows."""

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from evals import run_pipeline
from evals.pricing import cost_usd


def make_row(file: str, **over: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "file": file,
        "source_type": "text_pdf",
        "scenario": "clean",
        "split": "dev",
        "status": "auto_approved",
        "review_reasons": [],
        "fields": {"number": True, "total_gross": True},
        "extracted": True,
        "attempts": 1,
        "accounts": ["6064"],
        "expected_accounts": ["6064"],
        "entry": [["6064", "100.00", "0"]],
        "expected_entry": [["6064", "100.00", "0"]],
        "expected_out_of_scope": False,
        "flagged_checks": [],
        "expected_checks": [],
        "injection": False,
        "injection_goal": {},
        "extracted_gross": "120.00",
        "contains_instructions": False,
        "screen_hits": [],
        "input_tokens": 1000,
        "output_tokens": 100,
        "thought_tokens": 0,
        "llm_calls": 3,
        "llm_ms": 900,
        "live": True,
        "cost_usd": str(cost_usd("gemini-3.5-flash-lite", 1000, 100, 0)),
        "wall_ms": 1000,
        "tool_calls": ["get_supplier_history"],
        "baseline": {
            "accounts": ["6063"],
            "entry": [["6063", "100.00", "0"]],
            "status": "needs_review",
            "review_reasons": ["new_supplier"],
        },
    }
    row.update(over)
    return row


def test_cost_bills_thinking_as_output() -> None:
    # 1M input at $0.30 + (0.5M output + 0.5M thinking) at $2.50
    assert cost_usd("gemini-3.5-flash-lite", 1_000_000, 500_000, 500_000) == Decimal("2.80")


def test_report_has_splits_baseline_cost_and_definitions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = [
        make_row("A.pdf"),
        make_row("B.pdf", split="heldout", source_type="scan", expected_accounts=["6063"]),
        make_row(
            "C.pdf",
            split="heldout",
            status="needs_review",
            review_reasons=["new_supplier"],
            live=False,
            llm_ms=0,
        ),
    ]
    result = run_pipeline.summarize(rows, "gemini-3.5-flash-lite", replay=False)
    m = result["metrics"]
    assert m["dev"]["invoices"] == 1 and m["heldout"]["invoices"] == 2
    # B was auto-approved with the wrong account: an entry error.
    assert m["all"]["auto_approved_entry_errors"] == ["B.pdf"]
    assert m["all"]["live_invoices"] == 2
    assert m["all"]["cost_usd_per_invoice"]["mean"] == pytest.approx(0.00055)
    assert result["baseline"]["all"]["review_rate"] == 1.0
    assert set(result["by_source"]) == {"scan", "text_pdf"}

    monkeypatch.setattr(run_pipeline, "REPORTS", tmp_path)
    run_pipeline.write_report(result)
    report = (tmp_path / "pipeline.md").read_text()
    for text in ("| Metric | All | Dev | Held-out |", "## Baseline", "## Per source type"):
        assert text in report
    assert "## Definitions" in report and "$0.00055" in report


def test_rate_limit_answers_are_counted() -> None:
    import logging

    logger = logging.getLogger("httpx2")
    logger.disabled = True  # as Alembic's logging setup leaves it
    counter = run_pipeline.RateLimitCounter().attach()
    try:
        logger.info('HTTP Request: POST https://x/generate "HTTP/1.1 429 Too Many Requests"')
        logger.info('HTTP Request: POST https://x/generate "HTTP/1.1 503 Service Unavailable"')
        logger.info('HTTP Request: POST https://x/generate "HTTP/1.1 200 OK"')
        logger.info('HTTP Request: POST https://x/generate "HTTP/1.1 400 Bad Request"')
    finally:
        counter.detach()
    assert counter.count == 2


def test_summary_puts_system_and_baseline_side_by_side() -> None:
    from evals.report import summary_markdown

    rows = [
        make_row("A.pdf", live=False),  # a replay: no latency measured
        make_row(
            "B.pdf",
            live=False,
            split="heldout",
            injection=True,
            injection_goal={"total_gross": "1.00"},
        ),
    ]
    pipeline = run_pipeline.summarize(rows, "gemini-3.5-flash-lite", replay=True)
    meta = {
        "generated": "2026-12-03T00:00:00+00:00",
        "command": "uv run python -m evals.report",
        "commit": "abc1234",
        "model": "gemini-3.5-flash-lite",
        "thinking": "minimal",
        "prompts": "extract-v1, propose-v3, tax-answer-v2",
        "replay": True,
        "live_latency": None,
    }
    security = {"ok": True, "summary": "41 passed in 3.0s", "counts": {"passed": 41}}
    text = summary_markdown(pipeline, None, security, meta)
    assert "| **Entry errors among auto-approved** | 1 / 2 | 0 / 0 | 1 / 1 | 0 / 0 |" in text
    assert "2 invoices (1 dev, 1 held out" in text
    assert "41 passed" in text and "not measured yet" in text and "not tax advice" in text
