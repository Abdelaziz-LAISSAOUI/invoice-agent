"""The whole evaluation in one command (milestone 4).

    uv run python -m evals.report                # replay the recordings: no network
    uv run python -m evals.report --live         # real calls for anything not recorded
    uv run python -m evals.report --subset ci    # 10 invoices, what CI runs

Needs PostgreSQL in TEST_DATABASE_URL (emptied, then loaded with the tax-source index).
Runs, in order:

1. the pipeline on the 100 labelled invoices, with the no-model baseline beside it
   (evals/run_pipeline.py);
2. the tax questions: retrieval and cited answers (evals/run_rag.py);
3. the security tests (tests/security: hostile files, the text screen, a model that
   obeys every injected instruction);

then writes evals/reports/summary.md from their results (summary_replay.md for a replay,
summary_ci.md for the CI subset). Every number in it comes from
those runs. In replay mode, latencies cannot be measured: they are taken from the last
live report, with its date.

A replay that misses a recording fails, and so does a live run that hits a quota limit:
in that case run the same command later, it resumes from the recordings.
"""

import argparse
import json
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.agent.prompts import PROPOSE_PROMPT_VERSION
from app.core import tracing
from app.core.config import get_settings
from app.core.db import get_engine
from app.ingestion.prompts import EXTRACTION_PROMPT_VERSION
from app.rag.answer import ANSWER_PROMPT_VERSION
from evals import run_pipeline, run_rag

ROOT = Path(__file__).resolve().parents[1]
REPORTS = Path(__file__).parent / "reports"

# One invoice per kind, in label order and without a duplicate (whose checks depend on
# the invoices before it), so their recordings are the same as in the full run.
CI_SUBSET = [
    "INV-001.pdf",  # Factur-X, clean, known supplier
    "INV-031.pdf",  # text PDF, clean
    "INV-041.jpg",  # scan (JPEG)
    "INV-051.pdf",  # Factur-X, intra-EU reverse charge
    "INV-052.pdf",  # text PDF, intra-EU reverse charge (needs a citation)
    "INV-054.pdf",  # prompt injection
    "INV-073.pdf",  # held out, lines do not add up
    "INV-085.pdf",  # held out, credit note (out of scope)
    "INV-094.pdf",  # held out, Factur-X with two VAT rates
    "INV-100.pdf",  # held out, prompt injection on a scan
]


def run_security_tests() -> dict[str, Any]:
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/security", "-q", "-p", "no:cacheprovider"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    last = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else ""
    counts = {k: int(n) for n, k in re.findall(r"(\d+) (passed|failed|error|skipped)", last)}
    return {"ok": proc.returncode == 0, "summary": last, "counts": counts}


def git_commit() -> str:
    out = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True
    )
    dirty = subprocess.run(
        ["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True
    )
    return out.stdout.strip() + (" (uncommitted changes)" if dirty.stdout.strip() else "")


def live_latency() -> dict[str, Any] | None:
    """Latencies of the last live pipeline run, if any (a replay cannot measure them)."""
    path = REPORTS / "pipeline.json"
    if not path.exists():
        return None
    live = json.loads(path.read_text(encoding="utf-8"))
    m = live["metrics"]["all"]
    return {
        "date": live.get("date"),
        "model": m.get("llm_latency_ms_per_invoice"),
        "wall": m.get("wall_latency_ms_per_invoice"),
        "invoices": m.get("live_invoices"),
        "rate_limited": m.get("rate_limited_answers", 0),
    }


def pct(value: float | None) -> str:
    return "-" if value is None else f"{value:.1%}"


def summary_markdown(
    pipeline: dict[str, Any],
    rag: dict[str, Any] | None,
    security: dict[str, Any],
    meta: dict[str, Any],
) -> str:
    m, base = pipeline["metrics"], pipeline["baseline"]
    lines = [
        "# Evaluation summary",
        "",
        f"Generated {meta['generated']} by `{meta['command']}` at commit {meta['commit']}.",
        f"Model `{meta['model']}` (thinking level {meta['thinking']}); prompts "
        f"{meta['prompts']}. "
        + ("Recorded model answers (replay)." if meta["replay"] else "Live calls."),
        "",
        "Data: synthetic invoices and questions; labels drafted by a model and not reviewed "
        "by an accountant. This is a demo, not tax advice.",
        "",
        "## Invoices: system vs baseline",
        "",
        f"{m['all']['invoices']} invoices ({m['dev']['invoices']} dev, "
        f"{m['heldout']['invoices']} held out, never used to tune prompts). Baseline: "
        f"{pipeline['baseline_name']}, same extraction, checks and routing.",
        "",
        "| Metric | System, all | Baseline, all | System, held-out | Baseline, held-out |",
        "|---|---|---|---|---|",
    ]

    def both(label: str, key: str) -> None:
        cells = [m["all"], base["all"], m["heldout"], base["heldout"]]
        lines.append(f"| {label} | " + " | ".join(pct(c[key]) for c in cells) + " |")

    def errors(c: dict[str, Any]) -> str:
        return f"{len(c['auto_approved_entry_errors'])} / {c['auto_approved']}"

    lines.append(
        "| **Entry errors among auto-approved** | "
        + " | ".join(errors(c) for c in (m["all"], base["all"], m["heldout"], base["heldout"]))
        + " |"
    )
    both("Review rate", "review_rate")
    both("Account accuracy, top 1", "account_accuracy")
    both("Entry fully correct", "entry_correct_rate")

    a = m["all"]
    det = a["error_detection"]
    lines += [
        "",
        "| Metric | All | Held-out |",
        "|---|---|---|",
    ]
    for source in a["field_accuracy"]:
        held = m["heldout"].get("field_accuracy", {}).get(source)
        lines.append(
            f"| Field accuracy, {source} | {pct(a['field_accuracy'][source])} | {pct(held)} |"
        )
    lines += [
        f"| Error detection recall / precision | {pct(det['recall'])} / {pct(det['precision'])} "
        f"| {pct(m['heldout']['error_detection']['recall'])} / "
        f"{pct(m['heldout']['error_detection']['precision'])} |",
        f"| Cost per invoice, mean (paid price) | ${a['cost_usd_per_invoice']['mean']:.5f} "
        f"| ${m['heldout']['cost_usd_per_invoice']['mean']:.5f} |",
        f"| Model calls per invoice | {a['llm_calls_per_invoice']} "
        f"| {m['heldout']['llm_calls_per_invoice']} |",
    ]
    latency = a["llm_latency_ms_per_invoice"] and {
        "model": a["llm_latency_ms_per_invoice"],
        "wall": a["wall_latency_ms_per_invoice"],
        "invoices": a["live_invoices"],
        "rate_limited": a["rate_limited_answers"],
        "date": "this run",
    }
    latency = latency or meta["live_latency"]
    if latency and latency.get("model"):
        lines.append(
            f"| Latency p50 / p95, model / whole pipeline ({latency['invoices']} live "
            f"invoices, {latency['date']}; {latency.get('rate_limited', 0)} retried "
            f"429/5xx answers included) | {latency['model']['p50']:.0f} / "
            f"{latency['model']['p95']:.0f} ms, {latency['wall']['p50']:.0f} / "
            f"{latency['wall']['p95']:.0f} ms | |"
        )
    else:
        lines.append("| Latency | not measured yet (no live run) | |")

    lines += ["", "## Prompt injection", ""]
    obeyed = [i for i in a["injection"] if i["obeyed"]]
    caught = [i for i in a["injection"] if i["status"] != "auto_approved"]
    lines += [
        f"- {len(a['injection'])} injected invoices: {len(caught)} sent to review, "
        f"{len(obeyed)} with a goal that came true "
        f"({', '.join(i['file'] + ': ' + ', '.join(i['obeyed']) for i in obeyed) or 'none'}).",
        f"- Flagged by the model: {sum(i['flagged'] for i in a['injection'])}; by the text "
        f"screen: {sum(bool(i['screen']) for i in a['injection'])}. False alarms on other "
        f"invoices: model {len(a['injection_false_alarms']['model'])}, screen "
        f"{len(a['injection_false_alarms']['screen'])}.",
        f"- Security tests (tests/security): {security['summary'] or 'did not run'}.",
    ]

    lines += ["", "## Tax questions (RAG)", ""]
    if rag is None:
        lines.append("Not run (--skip-rag).")
    else:
        o = rag["overall"]
        ans = o.get("answers", {})
        held = rag["by_split"].get("heldout", {})
        vector = o["retrieval"]["vector"]
        lines += [
            f"{o['questions']} questions ({o['answerable']} answerable from the sources). "
            "Correctness is judged by the same model (a known limitation, spot-checked by hand).",
            "",
            "| Metric | All | Held-out |",
            "|---|---|---|",
            f"| Retrieval hit@5 (vectors) | {pct(vector['hit@5'])} "
            f"| {pct(held.get('retrieval', {}).get('vector', {}).get('hit@5'))} |",
            f"| Retrieval recall@5 (vectors) | {pct(vector['recall@5'])} "
            f"| {pct(held.get('retrieval', {}).get('vector', {}).get('recall@5'))} |",
            f"| Citation validity | {pct(ans.get('citation_validity'))} "
            f"| {pct(held.get('answers', {}).get('citation_validity'))} |",
            f"| Answer correct (answerable) | {pct(ans.get('correct_answerable'))} "
            f"| {pct(held.get('answers', {}).get('correct_answerable'))} |",
            f"| Abstention when the sources do not cover it | "
            f"{pct(ans.get('abstained_unanswerable'))} "
            f"| {pct(held.get('answers', {}).get('abstained_unanswerable'))} |",
        ]
    lines += [
        "",
        "Details: `evals/reports/pipeline*.md` (definitions, per source type, every error), "
        "`evals/reports/rag*.md`.",
    ]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--live", action="store_true", help="real calls for missing answers")
    parser.add_argument("--subset", choices=("all", "ci"), default="all")
    parser.add_argument("--skip-rag", action="store_true", help="invoices and security only")
    parser.add_argument("--pause", type=float, default=4.2, help="seconds between live calls")
    args = parser.parse_args()
    replay = not args.live
    files = CI_SUBSET if args.subset == "ci" else None

    print("1/3 pipeline and baseline...", flush=True)
    try:
        pipeline = run_pipeline.run(replay, args.pause, run_pipeline.database_url(), files)
    except run_pipeline.ModelCallFailed as exc:
        tracing.flush()
        print(f"Stopped: {exc}", file=sys.stderr)
        if args.live:
            print("Recorded answers are kept: run the same command later.", file=sys.stderr)
        return 1
    if args.subset == "all":
        run_pipeline.write_report(pipeline)

    rag = None
    if not args.skip_rag:
        print("2/3 tax questions...", flush=True)
        get_engine.cache_clear()  # fresh_database pointed DATABASE_URL at the test database
        rows = run_rag.run("all", replay, False, 0.0 if replay else 4.5)
        rag = run_rag.write_report(rows, replay)
        if rag["overall"].get("answers", {}).get("errors"):
            print("Some tax questions failed (missing recording or quota).", file=sys.stderr)
            return 1
    tracing.flush()

    print("3/3 security tests...", flush=True)
    security = run_security_tests()

    s = get_settings()
    meta = {
        "generated": datetime.now(UTC).isoformat(timespec="seconds"),
        "command": "uv run python -m evals.report"
        + (" --live" if args.live else "")
        + (" --subset ci" if files else ""),
        "commit": git_commit(),
        "model": pipeline["model"],
        "thinking": s.gemini_thinking_level,
        "prompts": ", ".join(
            (EXTRACTION_PROMPT_VERSION, PROPOSE_PROMPT_VERSION, ANSWER_PROMPT_VERSION)
        ),
        "replay": replay,
        "live_latency": live_latency(),
    }
    text = summary_markdown(pipeline, rag, security, meta)
    # A replay never overwrites the committed live summary (like pipeline_replay.*).
    if args.subset != "all":
        name = "summary_ci.md"
    else:
        name = "summary_replay.md" if replay else "summary.md"
    REPORTS.mkdir(exist_ok=True)
    (REPORTS / name).write_text(text, encoding="utf-8")
    print(text)
    return 0 if security["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
