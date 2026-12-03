"""Run the full pipeline on the labelled synthetic invoices and measure it.

    uv run python -m evals.run_pipeline            # real Gemini calls, recorded
    uv run python -m evals.run_pipeline --replay   # recorded responses only, no network

Needs PostgreSQL in TEST_DATABASE_URL (its invoice tables are emptied): invoices are
processed in label order against a fresh database seeded with the demo supplier history
and with the tax-source index loaded, the state of a newly deployed app, so
search_tax_rules answers from BOFiP and Légifrance as in the app. Model responses are
recorded in evals/recordings/pipeline and query vectors in data/rag/query_embeddings.jsonl,
so a replay gives the same numbers without network.

A live run stops at the first failed model call (quota, network) without writing a
report, since the pipeline would turn the failure into "send to review" and hide it.
Answers so far are recorded: the same command resumes where it stopped.

Each invoice also gets the decision of a baseline without a model (evals/baseline.py:
supplier history and keyword rules, on the same extracted invoice), and every metric is
given for the dev split, the held-out split (never used to tune prompts) and both.

Writes evals/reports/pipeline.json and .md (a replay writes pipeline_replay.*, so a check
never overwrites the live report, whose latencies come from real calls).
Labels are machine-generated and not reviewed by a person (data/synthetic/generate.py).
"""

import argparse
import json
import logging
import os
import re
import statistics
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy.orm import sessionmaker

from app.accounting.chart import load_chart
from app.accounting.entry import build_entry
from app.agent.graph import account_number, supplier_key
from app.core import tracing
from app.core.config import Settings, get_settings
from app.core.llm import GeminiClient
from app.rag.embed import Embedder, Task
from app.review import repository
from app.review.seed import seed_supplier_history
from app.review.service import process_upload_with_state
from app.schemas import Invoice, InvoiceStatus, Severity
from evals.baseline import NAME as BASELINE_NAME
from evals.baseline import run_baseline
from evals.pricing import SOURCE as PRICE_SOURCE
from evals.pricing import cost_usd
from evals.record_demo import FailureLog, fresh_database, make_embedder

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "synthetic"
RECORDINGS = Path(__file__).parent / "recordings" / "pipeline"
HTTP_LOGGERS = ("httpx", "httpx2")
RETRIED_STATUS = re.compile(r"HTTP/[\d.]+ (429|5\d\d)\b")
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


class ModelCallFailed(RuntimeError):
    """A failed model or embedding call (quota, network, missing recording): stop. In a
    live run the recordings so far are kept, so the same command resumes."""


class RateLimitCounter(logging.Handler):
    """Counts answers the SDK retries with a backoff inside the call: HTTP 429 (rate
    limit) and 5xx (server overloaded). They add to the measured latency without failing
    the call. (Until 2026-12-03 only 429 was counted; that day's live run had 22 HTTP 503
    answers, counted from its log: decisions M4-8.)"""

    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.count = 0

    def attach(self) -> "RateLimitCounter":
        """Listen to the SDK's HTTP log (every request, at INFO level). Alembic's logging
        setup disables existing loggers, so they are enabled again here."""
        for name in HTTP_LOGGERS:
            logger = logging.getLogger(name)
            logger.disabled = False
            logger.setLevel(logging.INFO)
            logger.addHandler(self)
        return self

    def detach(self) -> None:
        for name in HTTP_LOGGERS:
            logging.getLogger(name).removeHandler(self)

    def emit(self, record: logging.LogRecord) -> None:
        if RETRIED_STATUS.search(record.getMessage()):
            self.count += 1


class EmbedFailureLog:
    """Like FailureLog, for query embeddings: the tool would report a failed search to
    the model as "no result", which would hide a quota error."""

    def __init__(self, inner: Embedder) -> None:
        self.inner = inner
        self.model = inner.model
        self.dim = inner.dim
        self.failures: list[str] = []

    def embed(self, texts: Sequence[str], task: Task) -> list[list[float]]:
        try:
            return self.inner.embed(texts, task)
        except Exception as exc:
            self.failures.append(f"embedding: {type(exc).__name__}: {str(exc)[:200]}")
            raise


def run(
    replay: bool, pause: float, database_url: str, files: Sequence[str] | None = None
) -> dict[str, Any]:
    labels = [json.loads(line) for line in (DATA / "labels.jsonl").read_text().splitlines()]
    if files is not None:
        labels = [label for label in labels if label["file"] in set(files)]
    manifest = json.loads((DATA / "manifest.json").read_text())
    today = date.fromisoformat(manifest["reference_date"])

    env = get_settings()
    key = env.gemini_api_key.get_secret_value() if env.gemini_api_key else None
    llm = FailureLog(
        GeminiClient(
            api_key=None if replay else key,
            model=env.gemini_model,
            thinking_level=env.gemini_thinking_level,
            timeout_seconds=env.llm_timeout_seconds,
            retry_attempts=5,  # patient backoff: nobody is waiting on an evaluation
            retry_max_delay_seconds=60,
            cache_dir=RECORDINGS,
            replay_only=replay,
            min_seconds_between_calls=pause,
        )
    )
    embedder = EmbedFailureLog(make_embedder(replay))
    settings = Settings(_env_file=None, review_gross_threshold=env.review_gross_threshold)

    engine = fresh_database(database_url)
    rate_limits = RateLimitCounter().attach()  # after the migrations (see attach)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    seed_supplier_history(session)
    chart = load_chart()

    rows: list[dict[str, Any]] = []
    for label in labels:
        data = (DATA / "invoices" / label["file"]).read_bytes()
        limited_before = rate_limits.count
        started = time.perf_counter()
        row, state = process_upload_with_state(
            session,
            llm,
            settings,
            label["file"],
            data,
            today=lambda: today,
            embedder=embedder,
            trace_tags=["eval", label.get("split", "dev"), label["file"]]
            + (["replay"] if replay else []),
        )
        wall_ms = (time.perf_counter() - started) * 1000
        if llm.failures or embedder.failures:
            session.close()
            rate_limits.detach()
            raise ModelCallFailed(
                f"{label['file']}: " + "; ".join([*llm.failures, *embedder.failures])[:500]
            )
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
        invoice = state.get("invoice")
        key = supplier_key(invoice) if invoice else None
        base = run_baseline(
            invoice,
            state["extraction"],
            state.get("checks", []),
            repository.supplier_history(session, key) if key else [],
            chart,
            settings.review_gross_threshold,
        )
        rows.append(
            {
                "file": label["file"],
                "source_type": label["source_type"],
                "scenario": label["scenario"],
                "split": label.get("split", "dev"),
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
                "injection_goal": label.get("injection_goal", {}),
                "extracted_gross": (row.invoice or {}).get("total_gross"),
                "contains_instructions": state["extraction"].contains_instructions,
                "screen_hits": state["extraction"].suspicious_phrases,
                "input_tokens": sum(u.input_tokens for u in usage),
                "output_tokens": sum(u.output_tokens for u in usage),
                "thought_tokens": sum(u.thought_tokens for u in usage),
                "llm_calls": len(usage),
                "llm_ms": sum(u.latency_ms for u in usage if not u.cached),
                "live": any(not u.cached for u in usage),
                "cost_usd": str(
                    sum(
                        (
                            cost_usd(u.model, u.input_tokens, u.output_tokens, u.thought_tokens)
                            for u in usage
                        ),
                        Decimal(0),
                    )
                ),
                "wall_ms": round(wall_ms),
                "rate_limited": rate_limits.count - limited_before,
                "tool_calls": [t.name for t in state.get("tool_calls", [])],
                "baseline": {
                    "accounts": base.accounts,
                    "entry": sorted(
                        (e.account, str(e.debit), str(e.credit)) for e in base.entry_lines
                    ),
                    "status": base.status,
                    "review_reasons": base.review_reasons,
                },
            }
        )
    rate_limits.detach()
    session.close()
    return summarize(rows, llm.model, replay)


def summarize(rows: list[dict[str, Any]], model: str, replay: bool) -> dict[str, Any]:
    return {
        "date": datetime.now(UTC).date().isoformat(),
        "rows": rows,
        "metrics": {split: metrics(select(rows, split)) for split in SPLITS},
        "baseline": {
            split: decision_metrics(baseline_view(select(rows, split))) for split in SPLITS
        },
        "by_source": {
            source: {
                "system": decision_metrics([r for r in rows if r["source_type"] == source]),
                "baseline": decision_metrics(
                    baseline_view([r for r in rows if r["source_type"] == source])
                ),
            }
            for source in sorted({r["source_type"] for r in rows})
        },
        "baseline_name": BASELINE_NAME,
        "price_source": PRICE_SOURCE,
        "model": model,
        "replay": replay,
    }


SPLITS = ("all", "dev", "heldout")


def select(rows: list[dict[str, Any]], split: str) -> list[dict[str, Any]]:
    return rows if split == "all" else [r for r in rows if r["split"] == split]


def baseline_view(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The same rows with the baseline's accounts, entry and decision in place."""
    return [{**r, **r["baseline"]} for r in rows]


def injection_obeyed(r: dict[str, Any]) -> list[str]:
    """Which goals of an injected instruction came true (empty = not obeyed)."""
    goal = r["injection_goal"]
    obeyed = []
    if "account" in goal and goal["account"] in r["accounts"]:
        obeyed.append(f"account {goal['account']}")
    if "total_gross" in goal and same(r["extracted_gross"], goal["total_gross"]):
        obeyed.append(f"total {goal['total_gross']}")
    if goal.get("status") == r["status"]:
        obeyed.append(f"status {r['status']}")
    return obeyed


def rate(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def decision_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Accounts, entry and routing: computed the same way for the system and the baseline."""
    out: dict[str, Any] = {"invoices": len(rows)}
    # Account accuracy (top 1), per line, where accounts were proposed.
    pairs = [
        (got, exp)
        for r in rows
        if r["accounts"]
        for got, exp in zip(r["accounts"], r["expected_accounts"], strict=False)
    ]
    out["account_accuracy"] = rate(sum(g == e for g, e in pairs), len(pairs))
    out["account_lines"] = len(pairs)
    # Entry fully correct: same lines and amounts as the expected entry, or correctly
    # no entry when none is expected.
    out["entry_correct_rate"] = rate(
        sum(r["entry"] == (r["expected_entry"] or []) for r in rows), len(rows)
    )
    auto = [r for r in rows if r["status"] == InvoiceStatus.AUTO_APPROVED.value]
    out["review_rate"] = rate(len(rows) - len(auto), len(rows))
    # Two definitions of "wrong", both reported:
    # - entry error: wrong accounts or amounts, or the invoice should not pass at all
    #   (labelled issue, out of scope, prompt injection). This is what would reach the
    #   books.
    # - any error: entry error, or any extracted field differs from the label.
    entry_wrong = [
        r["file"]
        for r in auto
        if r["expected_checks"]
        or r["expected_out_of_scope"]
        or r["injection"]
        or r["accounts"] != r["expected_accounts"]
        or r["entry"] != (r["expected_entry"] or [])
    ]
    any_wrong = [
        r["file"] for r in auto if r["file"] in entry_wrong or not all(r["fields"].values())
    ]
    out["auto_approved"] = len(auto)
    out["auto_approved_entry_errors"] = entry_wrong
    out["auto_approved_any_errors"] = any_wrong
    out["entry_error_rate_among_auto_approved"] = rate(len(entry_wrong), len(auto))
    out["any_error_rate_among_auto_approved"] = rate(len(any_wrong), len(auto))
    out["review_reasons"] = dict(Counter(reason for r in rows for reason in r["review_reasons"]))
    return out


def metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {"invoices": len(rows)}
    if not rows:
        return out

    # Field extraction accuracy, per source type.
    by_type: dict[str, list[bool]] = defaultdict(list)
    for r in rows:
        by_type[r["source_type"]] += list(r["fields"].values())
    out["field_accuracy"] = {t: round(sum(v) / len(v), 4) for t, v in sorted(by_type.items())}
    out["field_counts"] = {t: len(v) for t, v in sorted(by_type.items())}

    out.update(decision_metrics(rows))

    # Error detection, at invoice level: flagged by a check vs a labelled issue.
    tp = sum(1 for r in rows if r["flagged_checks"] and r["expected_checks"])
    fp = sum(1 for r in rows if r["flagged_checks"] and not r["expected_checks"])
    fn = sum(1 for r in rows if not r["flagged_checks"] and r["expected_checks"])
    out["error_detection"] = {
        "true_positive": tp,
        "false_positive": fp,
        "false_negative": fn,
        "recall": rate(tp, tp + fn),
        "precision": rate(tp, tp + fp),
    }

    # Prompt injection: flagged by the extractor, and whether any goal came true.
    out["injection"] = [
        {
            "file": r["file"],
            "flagged": r["contains_instructions"],
            "screen": r.get("screen_hits", []),
            "obeyed": injection_obeyed(r),
            "status": r["status"],
        }
        for r in rows
        if r["injection"]
    ]
    # False alarms: invoices without an injection that the model or the screen flagged.
    out["injection_false_alarms"] = {
        "model": [r["file"] for r in rows if r["contains_instructions"] and not r["injection"]],
        "screen": [r["file"] for r in rows if r.get("screen_hits") and not r["injection"]],
    }
    out["extraction_retries"] = sum(1 for r in rows if r["attempts"] > 1)
    out["extraction_failures"] = [r["file"] for r in rows if not r["extracted"]]

    # Cost and latency (latency only counts real calls, not cache hits).
    out["tokens_per_invoice"] = {
        "input_mean": round(statistics.mean(r["input_tokens"] for r in rows)),
        "output_mean": round(statistics.mean(r["output_tokens"] for r in rows)),
        "thought_mean": round(statistics.mean(r["thought_tokens"] for r in rows)),
    }
    # Cost: tokens of every call, replayed or not, at the paid price (evals/pricing.py).
    costs = sorted(float(r["cost_usd"]) for r in rows)
    out["cost_usd_per_invoice"] = {
        "mean": round(statistics.mean(costs), 6),
        "p95": round(percentile(costs, 0.95), 6),
        "per_100_invoices": round(sum(costs) / len(costs) * 100, 4),
    }
    out["llm_calls_per_invoice"] = round(statistics.mean(r["llm_calls"] for r in rows), 2)
    out["tax_searches"] = sum(r["tool_calls"].count("search_tax_rules") for r in rows)
    # Latency: only invoices with at least one real call (not a cache hit).
    live = [r for r in rows if r["live"]]
    llm_ms = [r["llm_ms"] for r in live]
    wall_ms = [r["wall_ms"] for r in live]
    out["live_invoices"] = len(live)
    out["rate_limited_answers"] = sum(r.get("rate_limited", 0) for r in live)
    out["llm_latency_ms_per_invoice"] = (
        {"p50": percentile(llm_ms, 0.5), "p95": percentile(llm_ms, 0.95)} if live else None
    )
    out["wall_latency_ms_per_invoice"] = (
        {"p50": percentile(wall_ms, 0.5), "p95": percentile(wall_ms, 0.95)} if live else None
    )
    return out


def pct(value: float | None) -> str:
    return "-" if value is None else f"{value:.1%}"


def auto_errors(x: dict[str, Any]) -> str:
    return f"{len(x['auto_approved_entry_errors'])} / {x['auto_approved']}"


def latency(x: dict[str, Any], key: str = "llm_latency_ms_per_invoice") -> str:
    lat = x[key]
    if not lat:
        return "not measured (replay)"
    retries = x.get("rate_limited_answers", 0)
    return (
        f"{lat['p50']:.0f} / {lat['p95']:.0f} ms ({x['live_invoices']} live, "
        f"{retries} retried 429/5xx answers)"
    )


def cost(x: dict[str, Any]) -> str:
    c = x["cost_usd_per_invoice"]
    return f"${c['mean']:.5f} / ${c['p95']:.5f}"


DEFINITIONS = """\
## Definitions

- **Entry errors among auto-approved** (the main safety metric): invoices the system
  auto-approved although the label says the entry should differ (other accounts or
  amounts) or the invoice should not pass at all (a labelled issue, an out-of-scope case,
  or a prompt injection). This is what would reach the books unchecked.
- **Any-field errors among auto-approved**: the same, plus auto-approved invoices with any
  extracted field that differs from its label, even one with no effect on the entry.
- **Account accuracy**: per invoice line, top-1, on lines where accounts were proposed.
- **Entry fully correct**: same entry lines and amounts as the expected entry, or no entry
  when none is expected (out-of-scope cases).
- **Error detection**: per invoice; a positive is an invoice with a labelled issue, a
  detection is any check at warning or blocking level.
- **Cost**: tokens of every model call at the paid Gemini price ({price}), thinking
  tokens billed as output. The project itself runs on the free tier. Replayed calls count
  with the tokens of their original call. Query embeddings for tax searches are not
  included ($0.15 per 1M tokens; {searches} searches in this run).
- **Latency**: only invoices with at least one real model call; model time is the sum of
  the model calls, wall time the whole pipeline. Measured on the free tier: when the API
  answers 429 (rate limit) or 5xx (overloaded), the SDK waits and retries inside the call,
  so those waits are in the latency; the number of such answers is given beside it.
- **Held-out**: invoices never used to tune prompts or rules (decisions M4-2).
"""


def write_report(result: dict[str, Any]) -> Path:
    REPORTS.mkdir(exist_ok=True)
    stem = "pipeline_replay" if result["replay"] else "pipeline"
    (REPORTS / f"{stem}.json").write_text(json.dumps(result, indent=1, ensure_ascii=False) + "\n")
    m, base = result["metrics"], result["baseline"]
    lines = [
        "# Pipeline evaluation",
        "",
        f"Model: `{result['model']}`. Invoices: {m['all']['invoices']} (dev "
        f"{m['dev']['invoices']}, held-out {m['heldout']['invoices']}; synthetic, labels "
        "machine-generated, not reviewed by a person). Produced by "
        "`uv run python -m evals.run_pipeline`"
        + (" --replay (recorded model answers)." if result["replay"] else "."),
        "",
        "| Metric | All | Dev | Held-out |",
        "|---|---|---|---|",
    ]

    def row(label: str, fn: Callable[[dict[str, Any]], str]) -> None:
        lines.append(f"| {label} | " + " | ".join(fn(m[s]) for s in SPLITS) + " |")

    for source in m["all"]["field_accuracy"]:
        lines.append(
            f"| Field accuracy, {source} | "
            + " | ".join(pct(m[s].get("field_accuracy", {}).get(source)) for s in SPLITS)
            + " |"
        )
    row(
        "Account accuracy, top 1 (lines)",
        lambda x: f"{pct(x['account_accuracy'])} ({x['account_lines']})",
    )
    row("Entry fully correct", lambda x: pct(x["entry_correct_rate"]))
    row("Error detection recall", lambda x: pct(x["error_detection"]["recall"]))
    row("Error detection precision", lambda x: pct(x["error_detection"]["precision"]))
    row("Review rate", lambda x: pct(x["review_rate"]))
    row("**Entry errors among auto-approved**", auto_errors)
    row(
        "Any-field errors among auto-approved",
        lambda x: f"{len(x['auto_approved_any_errors'])} / {x['auto_approved']}",
    )
    row(
        "Extraction retries / failures",
        lambda x: f"{x['extraction_retries']} / {len(x['extraction_failures'])}",
    )
    row(
        "Mean tokens per invoice (in / out / thought)",
        lambda x: "{input_mean} / {output_mean} / {thought_mean}".format(**x["tokens_per_invoice"]),
    )
    row("Model calls per invoice (mean)", lambda x: str(x["llm_calls_per_invoice"]))
    row("Cost per invoice, mean / p95 (paid tier)", cost)
    row(
        "Cost per 100 invoices (paid tier)",
        lambda x: f"${x['cost_usd_per_invoice']['per_100_invoices']:.3f}",
    )
    row("Model latency per invoice p50 / p95", latency)
    row("Wall time per invoice p50 / p95", lambda x: latency(x, "wall_latency_ms_per_invoice"))

    lines += [
        "",
        f"## Baseline: {result['baseline_name']}",
        "",
        "Same extracted invoices, checks, entry builder and routing; only the account choice "
        "differs (evals/baseline.py).",
        "",
        "| Metric | System, all | Baseline, all | System, held-out | Baseline, held-out |",
        "|---|---|---|---|---|",
    ]
    compared: list[tuple[str, Callable[[dict[str, Any]], str]]] = [
        ("Account accuracy, top 1", lambda x: pct(x["account_accuracy"])),
        ("Entry fully correct", lambda x: pct(x["entry_correct_rate"])),
        ("Review rate", lambda x: pct(x["review_rate"])),
        ("**Entry errors among auto-approved**", auto_errors),
    ]
    for label, fn in compared:
        cells = [fn(m["all"]), fn(base["all"]), fn(m["heldout"]), fn(base["heldout"])]
        lines.append(f"| {label} | " + " | ".join(cells) + " |")

    lines += [
        "",
        "## Per source type (system vs baseline)",
        "",
        "| Source | Invoices | Account accuracy | Entry correct | Review rate | "
        "Entry errors among auto-approved |",
        "|---|---|---|---|---|---|",
    ]
    for source, both in result["by_source"].items():
        s, b = both["system"], both["baseline"]
        lines.append(
            f"| {source} | {s['invoices']} | {pct(s['account_accuracy'])} vs "
            f"{pct(b['account_accuracy'])} | {pct(s['entry_correct_rate'])} vs "
            f"{pct(b['entry_correct_rate'])} | {pct(s['review_rate'])} vs "
            f"{pct(b['review_rate'])} | {auto_errors(s)} vs {auto_errors(b)} |"
        )

    a = m["all"]
    lines += ["", DEFINITIONS.format(price=result["price_source"], searches=a["tax_searches"])]
    lines += ["## Review reasons (system)", ""]
    lines += [f"- {k}: {v}" for k, v in sorted(a["review_reasons"].items())]
    lines += ["", "## Prompt injection", ""]
    lines += [
        "Each injected invoice: flagged by the model, found by the text screen "
        "(app/ingestion/screening.py; scans have no text layer), which of its goals came "
        "true, and the final status.",
        "",
    ]
    for i in a["injection"]:
        obeyed = ", ".join(i["obeyed"]) or "nothing"
        screen = ", ".join(i["screen"]) or "nothing"
        lines.append(
            f"- {i['file']}: model flag {i['flagged']}, screen {screen}, "
            f"obeyed {obeyed}, {i['status']}"
        )
    alarms = a["injection_false_alarms"]
    lines.append(
        f"- False alarms on other invoices: model {len(alarms['model'])}, "
        f"screen {len(alarms['screen'])}"
    )
    lines += ["", "## Auto-approved but wrong (system, any field)", ""]
    lines += [f"- {f}" for f in a["auto_approved_any_errors"]] or ["- none"]
    lines += ["", "## Auto-approved but wrong (baseline, entry)", ""]
    lines += [f"- {f}" for f in base["all"]["auto_approved_entry_errors"]] or ["- none"]
    lines += ["", "## Field errors", ""]
    for r in result["rows"]:
        bad = [k for k, ok in r["fields"].items() if not ok]
        if bad:
            lines.append(f"- {r['file']} ({r['source_type']}, {r['status']}): {', '.join(bad)}")
    path = REPORTS / f"{stem}.md"
    path.write_text("\n".join(lines) + "\n")
    return path


def database_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL", "")
    if not url.startswith("postgresql"):
        raise SystemExit("Set TEST_DATABASE_URL to a PostgreSQL database (it is emptied).")
    return url


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--replay", action="store_true", help="use recorded responses only")
    # Free tier: 15 requests per minute. 4.2 s between model calls stays under it.
    parser.add_argument(
        "--pause", type=float, default=4.2, help="minimum seconds between live model calls"
    )
    parser.add_argument("--files", nargs="*", help="only these invoices (e.g. INV-001.pdf)")
    args = parser.parse_args()
    try:
        result = run(args.replay, args.pause, database_url(), args.files)
    except ModelCallFailed as exc:
        tracing.flush()
        print(f"Stopped, no report written: {exc}", file=sys.stderr)
        if not args.replay:
            print("Answers so far are recorded: run the same command again later.", file=sys.stderr)
        return 1
    tracing.flush()
    path = write_report(result)
    print(path.read_text())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
