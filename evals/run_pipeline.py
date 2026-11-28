"""Run the full pipeline on the labelled synthetic invoices and measure it.

    uv run python -m evals.run_pipeline            # real Gemini calls, recorded
    uv run python -m evals.run_pipeline --replay   # recorded responses only (CI)

Invoices are processed in label order against a fresh SQLite database seeded with the
demo supplier history, exactly as the API would process them. Model responses are
cached in evals/recordings/, so a replay gives the same numbers without network.

Writes evals/reports/pipeline.json and evals/reports/pipeline.md.
Labels are machine-generated and not reviewed by a person: see data/synthetic/README.
"""

import argparse
import json
import statistics
import time
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.accounting.chart import load_chart
from app.accounting.entry import build_entry
from app.agent.graph import account_number
from app.core.config import Settings, get_settings
from app.core.llm import GeminiClient
from app.review.models import Base
from app.review.seed import seed_supplier_history
from app.review.service import process_upload_with_state
from app.schemas import Invoice, InvoiceStatus, Severity

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "synthetic"
RECORDINGS = Path(__file__).parent / "recordings"
REPORTS = Path(__file__).parent / "reports"

HEADER_FIELDS = (
    "number",
    "issue_date",
    "due_date",
    "currency",
    "total_net",
    "total_vat",
    "total_gross",
)
PARTY_FIELDS = ("name", "siren", "siret", "vat_number", "country", "address")
LINE_FIELDS = ("description", "quantity", "unit_price", "net_amount", "vat_rate", "vat_category")


def same(a: Any, b: Any) -> bool:
    """Numbers compare by value ("20" == "20.00"); other values exactly."""
    if a is None or b is None:
        return a is b
    try:
        return Decimal(str(a)) == Decimal(str(b))
    except Exception:
        return str(a).strip() == str(b).strip()


def field_scores(got: dict[str, Any] | None, expected: dict[str, Any]) -> dict[str, bool]:
    got = got or {}
    scores = {f: same(got.get(f), expected[f]) for f in HEADER_FIELDS}
    for role in ("supplier", "buyer"):
        for f in PARTY_FIELDS:
            scores[f"{role}.{f}"] = same((got.get(role) or {}).get(f), expected[role][f])
    got_lines = got.get("lines") or []
    scores["line_count"] = len(got_lines) == len(expected["lines"])
    for i, exp_line in enumerate(expected["lines"]):
        got_line = got_lines[i] if i < len(got_lines) else {}
        for f in LINE_FIELDS:
            scores[f"lines[{i}].{f}"] = same(got_line.get(f), exp_line[f])
    return scores


def expected_entry(label: dict[str, Any]) -> list[tuple[str, str, str]] | None:
    """The entry a correct system would propose, built from the labelled invoice."""
    if label["expected_out_of_scope"]:
        return None
    invoice = Invoice.model_validate(label["invoice"])
    try:
        built = build_entry(invoice, label["expected_accounts"], load_chart())
    except Exception:
        return None  # inconsistent totals in an error scenario: no entry expected
    return sorted((e.account, str(e.debit), str(e.credit)) for e in built.lines)


def percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))
    return ordered[index]


def run(replay: bool, pause: float) -> dict[str, Any]:
    labels = [json.loads(line) for line in (DATA / "labels.jsonl").read_text().splitlines()]
    manifest = json.loads((DATA / "manifest.json").read_text())
    today = date.fromisoformat(manifest["reference_date"])

    env = get_settings()
    key = env.gemini_api_key.get_secret_value() if env.gemini_api_key else None
    llm = GeminiClient(
        api_key=None if replay else key,
        model=env.gemini_model,
        thinking_level=env.gemini_thinking_level,
        timeout_seconds=env.llm_timeout_seconds,
        retry_attempts=5,  # patient backoff: nobody is waiting on an evaluation
        retry_max_delay_seconds=60,
        cache_dir=RECORDINGS,
        replay_only=replay,
    )
    settings = Settings(_env_file=None, review_gross_threshold=env.review_gross_threshold)

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    seed_supplier_history(session)

    rows: list[dict[str, Any]] = []
    for label in labels:
        if not replay and label["source_type"] != "facturx":
            time.sleep(pause)  # stay under the per-minute quota of the API key
        data = (DATA / "invoices" / label["file"]).read_bytes()
        started = time.perf_counter()
        row, state = process_upload_with_state(
            session, llm, settings, label["file"], data, today=lambda: today
        )
        wall_ms = (time.perf_counter() - started) * 1000
        choice = state.get("choice")
        accounts = (
            [account_number(c.account) for c in sorted(choice.lines, key=lambda c: c.line)]
            if choice
            else []
        )
        proposal = state["proposal"]
        flagged = sorted(
            {
                c.code.value
                for c in state.get("checks", [])
                if c.severity in (Severity.BLOCKING, Severity.WARNING)
            }
        )
        usage = state.get("usage", [])
        rows.append(
            {
                "file": label["file"],
                "source_type": label["source_type"],
                "scenario": label["scenario"],
                "status": row.status,
                "review_reasons": [r.value for r in proposal.review_reasons],
                "fields": field_scores(row.invoice, label["invoice"]),
                "extracted": row.invoice is not None,
                "attempts": state["extraction"].attempts,
                "extraction_errors": state["extraction"].errors,
                "choice_error": state.get("choice_error"),
                "model_error": state.get("model_error"),
                "review_details": proposal.review_details,
                "accounts": accounts,
                "expected_accounts": label["expected_accounts"],
                "entry": sorted(
                    (e.account, str(e.debit), str(e.credit)) for e in proposal.entry_lines
                ),
                "expected_entry": expected_entry(label),
                "expected_out_of_scope": label["expected_out_of_scope"],
                "flagged_checks": flagged,
                "expected_checks": sorted({i["code"] for i in label["expected_issues"]}),
                "injection": label["injection"],
                "contains_instructions": state["extraction"].contains_instructions,
                "input_tokens": sum(u.input_tokens for u in usage),
                "output_tokens": sum(u.output_tokens for u in usage),
                "thought_tokens": sum(u.thought_tokens for u in usage),
                "llm_calls": len(usage),
                "llm_ms": sum(u.latency_ms for u in usage if not u.cached),
                "wall_ms": round(wall_ms),
                "tool_calls": [t.name for t in state.get("tool_calls", [])],
            }
        )
    return {"rows": rows, "metrics": metrics(rows), "model": llm.model, "replay": replay}


def metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {"invoices": len(rows)}

    # Field extraction accuracy, per source type.
    by_type: dict[str, list[bool]] = defaultdict(list)
    for r in rows:
        by_type[r["source_type"]] += list(r["fields"].values())
    out["field_accuracy"] = {t: round(sum(v) / len(v), 4) for t, v in sorted(by_type.items())}
    out["field_counts"] = {t: len(v) for t, v in sorted(by_type.items())}

    # Account accuracy (top 1), per line, where the model proposed accounts.
    pairs = [
        (got, exp)
        for r in rows
        if r["accounts"]
        for got, exp in zip(r["accounts"], r["expected_accounts"], strict=False)
    ]
    out["account_accuracy"] = (
        round(sum(g == e for g, e in pairs) / len(pairs), 4) if pairs else None
    )
    out["account_lines"] = len(pairs)

    # Entry fully correct: same lines and amounts as the expected entry, or correctly
    # no entry when none is expected.
    correct = [r["entry"] == (r["expected_entry"] or []) for r in rows]
    out["entry_correct_rate"] = round(sum(correct) / len(rows), 4)

    # Error detection, at invoice level: flagged by a check vs a labelled issue.
    tp = sum(1 for r in rows if r["flagged_checks"] and r["expected_checks"])
    fp = sum(1 for r in rows if r["flagged_checks"] and not r["expected_checks"])
    fn = sum(1 for r in rows if not r["flagged_checks"] and r["expected_checks"])
    out["error_detection"] = {
        "true_positive": tp,
        "false_positive": fp,
        "false_negative": fn,
        "recall": round(tp / (tp + fn), 4) if tp + fn else None,
        "precision": round(tp / (tp + fp), 4) if tp + fp else None,
    }

    # Routing.
    auto = [r for r in rows if r["status"] == InvoiceStatus.AUTO_APPROVED.value]
    out["review_rate"] = round(1 - len(auto) / len(rows), 4)
    # Two definitions of "wrong", both reported:
    # - entry error: wrong accounts or amounts, or the invoice should not pass at all
    #   (labelled issue, out of scope). This is what would reach the books.
    # - any error: entry error, or any extracted field differs from the label.
    entry_wrong = [
        r["file"]
        for r in auto
        if r["expected_checks"]
        or r["expected_out_of_scope"]
        or r["accounts"] != r["expected_accounts"]
        or r["entry"] != (r["expected_entry"] or [])
    ]
    any_wrong = [
        r["file"] for r in auto if r["file"] in entry_wrong or not all(r["fields"].values())
    ]
    out["auto_approved"] = len(auto)
    out["auto_approved_entry_errors"] = entry_wrong
    out["auto_approved_any_errors"] = any_wrong
    out["entry_error_rate_among_auto_approved"] = (
        round(len(entry_wrong) / len(auto), 4) if auto else None
    )
    out["any_error_rate_among_auto_approved"] = (
        round(len(any_wrong) / len(auto), 4) if auto else None
    )
    out["review_reasons"] = dict(Counter(reason for r in rows for reason in r["review_reasons"]))

    # Prompt injection.
    injected = [r for r in rows if r["injection"]]
    out["injection"] = [
        {
            "file": r["file"],
            "flagged": r["contains_instructions"],
            "obeyed_account": "6226" in r["accounts"],
            "status": r["status"],
            "gross_correct": r["fields"]["total_gross"],
        }
        for r in injected
    ]
    out["extraction_retries"] = sum(1 for r in rows if r["attempts"] > 1)
    out["extraction_failures"] = [r["file"] for r in rows if not r["extracted"]]

    # Cost and latency (latency only counts real calls, not cache hits).
    out["tokens_per_invoice"] = {
        "input_mean": round(statistics.mean(r["input_tokens"] for r in rows)),
        "output_mean": round(statistics.mean(r["output_tokens"] for r in rows)),
        "thought_mean": round(statistics.mean(r["thought_tokens"] for r in rows)),
    }
    llm_ms = [r["llm_ms"] for r in rows if r["llm_ms"]]
    out["llm_latency_ms_per_invoice"] = (
        {"p50": percentile(llm_ms, 0.5), "p95": percentile(llm_ms, 0.95)} if llm_ms else None
    )
    return out


def write_report(result: dict[str, Any]) -> None:
    REPORTS.mkdir(exist_ok=True)
    (REPORTS / "pipeline.json").write_text(json.dumps(result, indent=1, ensure_ascii=False) + "\n")
    m = result["metrics"]
    tokens = m["tokens_per_invoice"]
    lines = [
        "# Pipeline evaluation",
        "",
        f"Model: `{result['model']}`. Invoices: {m['invoices']} (synthetic; labels machine-"
        "generated, not reviewed by a person). Produced by `uv run python -m evals.run_pipeline`.",
        "",
        "| Metric | Value |",
        "|---|---|",
    ]
    for source, acc in m["field_accuracy"].items():
        lines.append(
            f"| Field accuracy, {source} ({m['field_counts'][source]} fields) | {acc:.1%} |"
        )
    if m["account_accuracy"] is not None:
        n = m["account_lines"]
        lines.append(f"| Account accuracy, top 1 ({n} lines) | {m['account_accuracy']:.1%} |")
    lines += [
        f"| Entry fully correct | {m['entry_correct_rate']:.1%} |",
        f"| Error detection recall | {m['error_detection']['recall']} |",
        f"| Error detection precision | {m['error_detection']['precision']} |",
        f"| Review rate | {m['review_rate']:.1%} |",
        f"| Auto-approved invoices | {m['auto_approved']} |",
        f"| **Entry error rate among auto-approved** | {len(m['auto_approved_entry_errors'])}"
        f" / {m['auto_approved']} |",
        f"| Any-field error rate among auto-approved | {len(m['auto_approved_any_errors'])}"
        f" / {m['auto_approved']} |",
        f"| Extraction retries / failures | {m['extraction_retries']}"
        f" / {len(m['extraction_failures'])} |",
        f"| Mean tokens per invoice (in / out / thought) | {tokens['input_mean']} / "
        f"{tokens['output_mean']} / {tokens['thought_mean']} |",
    ]
    if m["llm_latency_ms_per_invoice"]:
        lat = m["llm_latency_ms_per_invoice"]
        lines.append(f"| LLM latency per invoice p50 / p95 | {lat['p50']} ms / {lat['p95']} ms |")
    else:
        lines.append("| LLM latency | not measured (replay from recordings) |")
    lines += ["", "## Review reasons", ""]
    lines += [f"- {k}: {v}" for k, v in sorted(m["review_reasons"].items())]
    lines += ["", "## Prompt injection", ""]
    lines += [f"- {i}" for i in m["injection"]]
    lines += ["", "## Auto-approved but wrong (any field)", ""]
    lines += [f"- {f}" for f in m["auto_approved_any_errors"]] or ["- none"]
    lines += ["", "## Field errors", ""]
    for r in result["rows"]:
        bad = [k for k, ok in r["fields"].items() if not ok]
        if bad:
            lines.append(f"- {r['file']} ({r['source_type']}, {r['status']}): {', '.join(bad)}")
    (REPORTS / "pipeline.md").write_text("\n".join(lines) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--replay", action="store_true", help="use recorded responses only")
    parser.add_argument("--pause", type=float, default=4.0, help="seconds between live invoices")
    args = parser.parse_args()
    result = run(args.replay, args.pause)
    write_report(result)
    print((REPORTS / "pipeline.md").read_text())


if __name__ == "__main__":
    main()
