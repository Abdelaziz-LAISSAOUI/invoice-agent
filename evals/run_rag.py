"""Evaluate retrieval and cited answers on the VAT questions (evals/datasets).

    uv run python -m evals.run_rag                    # live calls, cached
    uv run python -m evals.run_rag --retrieval-only   # no generation call
    uv run python -m evals.run_rag --replay           # recorded calls only, no network

Needs PostgreSQL with the index loaded (`alembic upgrade head`, `python -m app.rag.load`).

Measured, per split (dev, heldout) and overall:
- retrieval, for full-text only, vectors only and hybrid: hit@5 (an expected passage is
  in the top 5), recall@5 (share of expected passages in the top 5) and MRR@5;
- answers from the top 5 passages of the default mode (vectors, decisions M3-8):
  citation validity (share of the model's citation claims that pass the code check),
  answers with at least one valid citation, abstention on questions the sources do not
  cover, and answer correctness;
- tokens and latency.

Answer correctness is judged by the same model against the expected answer (a known
limitation: it is not an independent judge), and the labels are drafted by a model and
not yet reviewed by a person (`reviewed: false` in the dataset). Spot-check by hand.

Writes evals/reports/rag.json and rag.md; a --replay run writes rag_replay.json and
rag_replay.md instead, so checking the recordings never overwrites the live report (whose
latencies come from real calls).
"""

import argparse
import json
import statistics
import time
from datetime import date
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from app.core import tracing
from app.core.config import get_settings
from app.core.db import get_engine
from app.core.llm import GeminiClient, LLMClient, LLMError
from app.rag.answer import ANSWER_PROMPT_VERSION, answer_question
from app.rag.embed import GeminiEmbedder
from app.rag.store import DEFAULT_MODE, Hit, search

ROOT = Path(__file__).resolve().parents[1]
DATASET = Path(__file__).parent / "datasets" / "tax_questions.jsonl"
RECORDINGS = Path(__file__).parent / "recordings" / "rag"
REPORTS = Path(__file__).parent / "reports"
QUERY_VECTORS = ROOT / "data" / "rag" / "query_embeddings.jsonl"
K = 5
MODES = ("text", "vector", "hybrid")

JUDGE_PROMPT_VERSION = "tax-judge-v1"
JUDGE_SYSTEM = """\
You grade answers to French VAT questions. Compare the answer with the reference
answer. It is correct if it states the same rule or value as the reference, even in
other words or with more detail. It is wrong if it contradicts the reference, gives
another value, or misses the point of the question. Reply in JSON.
"""


class Judgement(BaseModel):
    correct: bool
    reason: str


def load_questions(split: str) -> list[dict[str, Any]]:
    rows = [json.loads(line) for line in DATASET.read_text(encoding="utf-8").splitlines()]
    return [r for r in rows if split == "all" or r["split"] == split]


def retrieval_scores(hits: list[Hit], expected: list[str]) -> dict[str, float]:
    ids = [h.chunk.chunk_id for h in hits[:K]]
    found = [e for e in expected if e in ids]
    first = min((ids.index(e) + 1 for e in found), default=None)
    return {
        "hit": float(bool(found)),
        "recall": len(found) / len(expected),
        "rr": 1 / first if first else 0.0,
    }


def percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(q * (len(ordered) - 1)))]


def judge(llm: LLMClient, question: str, reference: str, answer: str) -> tuple[Judgement, bool]:
    """The verdict, and whether the call reached the API (for pacing)."""
    result = llm.generate(
        task="tax-judge",
        prompt_version=JUDGE_PROMPT_VERSION,
        system=JUDGE_SYSTEM,
        parts=[
            f"<question>{question}</question>\n<reference>{reference}</reference>\n"
            f"<answer>{answer}</answer>"
        ],
        schema=Judgement,
    )
    return result.value, not any(u.cached for u in result.usage)


def pace(live_calls: int, seconds_per_call: float) -> None:
    """Stay under the free tier's 15 requests per minute: a cached call costs nothing."""
    if live_calls:
        time.sleep(live_calls * seconds_per_call)


def previous_rows() -> dict[str, dict[str, Any]]:
    """Rows of the last live report, by question id (to keep measured latencies)."""
    path = REPORTS / "rag.json"
    if not path.exists():
        return {}
    return {r["id"]: r for r in json.loads(path.read_text(encoding="utf-8"))["rows"]}


def run(split: str, replay: bool, retrieval_only: bool, pause: float = 0.0) -> list[dict[str, Any]]:
    s = get_settings()
    key = None if replay else (s.gemini_api_key.get_secret_value() if s.gemini_api_key else None)
    embedder = GeminiEmbedder(
        api_key=key,
        model=s.gemini_embedding_model,
        dim=s.gemini_embedding_dim,
        cache_path=QUERY_VECTORS,  # committed, so a replay needs no embedding call
        replay_only=replay,
    )
    llm: LLMClient | None = None
    if not retrieval_only:
        llm = GeminiClient(
            api_key=key,
            model=s.gemini_model,
            thinking_level=s.gemini_thinking_level,
            timeout_seconds=s.llm_timeout_seconds,
            retry_attempts=5,
            retry_max_delay_seconds=60,
            cache_dir=RECORDINGS,
            replay_only=replay,
        )
    previous = previous_rows()
    rows = []
    with get_engine().connect() as conn:
        for q in load_questions(split):
            row: dict[str, Any] = {k: q[k] for k in ("id", "split", "answerable")}
            as_of = date.fromisoformat(q["as_of"])  # the law in force on that day
            hits_by_mode = {
                m: search(conn, embedder, q["question"], k=K, mode=m, as_of=as_of) for m in MODES
            }
            if q["answerable"]:
                row["retrieval"] = {
                    m: retrieval_scores(h, q["expected_chunks"]) for m, h in hits_by_mode.items()
                }
            row["top5"] = [h.chunk.chunk_id for h in hits_by_mode[DEFAULT_MODE]]
            if llm is not None:
                started = time.perf_counter()
                try:
                    answer = answer_question(llm, q["question"], hits_by_mode[DEFAULT_MODE])
                except LLMError as exc:
                    row["error"] = str(exc)[:200]
                    rows.append(row)
                    continue
                # Latency is measured only on calls that reached the API: a cache read
                # takes milliseconds. A cached answer keeps the latency measured when it
                # was recorded (previous live report), if that run gave the same answer.
                if not any(u.cached for u in answer.usage):
                    row["latency_ms"] = int((time.perf_counter() - started) * 1000)
                else:
                    old = previous.get(q["id"], {})
                    if old.get("answer") == answer.answer and "latency_ms" in old:
                        row["latency_ms"] = old["latency_ms"]
                row["supported"] = answer.supported
                row["answer"] = answer.answer
                row["citations"] = [
                    f"{c.document_id} §{c.paragraph}" if c.paragraph else c.document_id
                    for c in answer.citations
                ]
                row["rejected"] = [f"{r.claim.chunk_id}: {r.reason}" for r in answer.rejected]
                row["tokens_in"] = sum(u.input_tokens for u in answer.usage)
                row["tokens_out"] = sum(u.output_tokens for u in answer.usage)
                live = sum(1 for u in answer.usage if not u.cached)
                if q["answerable"] and answer.supported:
                    try:
                        verdict, judged_live = judge(
                            llm, q["question"], q["expected_answer"], answer.answer
                        )
                    except LLMError as exc:
                        row["error"] = f"judge: {str(exc)[:200]}"
                        rows.append(row)
                        continue
                    live += judged_live
                    row["correct"], row["judge_reason"] = verdict.correct, verdict.reason
                elif q["answerable"]:
                    row["correct"], row["judge_reason"] = False, "abstained"
                else:
                    row["correct"] = not answer.supported
                    row["judge_reason"] = "abstained" if row["correct"] else "answered"
                pace(live, pause)
            rows.append(row)
    return rows


def mean(values: list[float]) -> float | None:
    return round(statistics.fmean(values), 3) if values else None


def summarise(rows: list[dict[str, Any]]) -> dict[str, Any]:
    answerable = [r for r in rows if r["answerable"]]
    out: dict[str, Any] = {"questions": len(rows), "answerable": len(answerable)}
    out["retrieval"] = {
        m: {
            f"{metric}@{K}": mean([r["retrieval"][m][metric] for r in answerable])
            for metric in ("hit", "recall", "rr")
        }
        for m in MODES
    }
    answered = [r for r in rows if "supported" in r]
    if answered:
        claims_ok = sum(len(r["citations"]) for r in answered)
        claims_all = claims_ok + sum(len(r["rejected"]) for r in answered)
        supported = [r for r in answered if r["supported"]]
        unanswerable = [r for r in answered if not r["answerable"]]
        timed = [r["latency_ms"] for r in answered if "latency_ms" in r]
        out["answers"] = {
            "answered": len(answered),
            "errors": sum(1 for r in rows if "error" in r),
            "citation_validity": round(claims_ok / claims_all, 3) if claims_all else None,
            "citation_claims": claims_all,
            "supported_with_valid_citation": mean([float(bool(r["citations"])) for r in supported]),
            "correct_answerable": mean([float(r["correct"]) for r in answered if r["answerable"]]),
            "abstained_unanswerable": mean([float(not r["supported"]) for r in unanswerable]),
            "tokens_in_mean": mean([r["tokens_in"] for r in answered]),
            "tokens_out_mean": mean([r["tokens_out"] for r in answered]),
            "latency_measured": len(timed),
            "latency_ms_p50": percentile(timed, 0.5) if timed else None,
            "latency_ms_p95": percentile(timed, 0.95) if timed else None,
        }
    return out


def write_report(rows: list[dict[str, Any]], replay: bool) -> dict[str, Any]:
    splits = sorted({r["split"] for r in rows})
    result: dict[str, Any] = {
        "dataset": str(DATASET.relative_to(ROOT)),
        "labels_reviewed_by_a_person": False,
        "k": K,
        "retrieval_mode": DEFAULT_MODE,
        "answer_prompt": ANSWER_PROMPT_VERSION,
        "judge_prompt": JUDGE_PROMPT_VERSION,
        "replay": replay,
        "overall": summarise(rows),
        "by_split": {s: summarise([r for r in rows if r["split"] == s]) for s in splits},
        "rows": rows,
    }
    stem = "rag_replay" if replay else "rag"
    REPORTS.mkdir(exist_ok=True)
    (REPORTS / f"{stem}.json").write_text(json.dumps(result, indent=1, ensure_ascii=False) + "\n")

    def pct(value: float | None) -> str:
        return "n/a" if value is None else f"{value * 100:.0f} %"

    def latency(a: dict[str, Any]) -> str:
        if not a["latency_measured"]:
            return "n/a (cached)"
        return f"{a['latency_ms_p50']} / {a['latency_ms_p95']} ms"

    lines = [
        "# RAG evaluation",
        "",
        f"Command: `uv run python -m evals.run_rag{' --replay' if replay else ''}`. "
        f"Dataset: `{result['dataset']}` ({len(rows)} questions). Labels drafted by a "
        "model, **not yet reviewed by a person**. Answer correctness is judged by the same "
        "model (not independent).",
        "",
        "## Retrieval (answerable questions)",
        "",
        "| Split | Mode | hit@5 | recall@5 | MRR@5 |",
        "|---|---|---|---|---|",
    ]
    for name, summary in [("all", result["overall"]), *result["by_split"].items()]:
        for m in MODES:
            r = summary["retrieval"][m]
            lines.append(
                f"| {name} | {m} | {pct(r['hit@5'])} | {pct(r['recall@5'])} | "
                f"{r['rr@5'] if r['rr@5'] is not None else 'n/a'} |"
            )
    if "answers" in result["overall"]:
        lines += [
            "",
            f"## Answers (top 5 passages, {DEFAULT_MODE} retrieval)",
            "",
            "| Split | Citation validity | Supported with a valid citation | Correct "
            "(answerable) | Abstained (not covered) | p50 / p95 latency |",
            "|---|---|---|---|---|---|",
        ]
        for name, summary in [("all", result["overall"]), *result["by_split"].items()]:
            a = summary.get("answers")
            if a:
                lines.append(
                    f"| {name} | {pct(a['citation_validity'])} ({a['citation_claims']} claims) | "
                    f"{pct(a['supported_with_valid_citation'])} | {pct(a['correct_answerable'])} "
                    f"| {pct(a['abstained_unanswerable'])} | "
                    f"{latency(a)} |"
                )
    misses = [r for r in rows if r["answerable"] and not r["retrieval"][DEFAULT_MODE]["hit"]]
    lines += ["", f"## Retrieval misses ({DEFAULT_MODE}): {len(misses)}", ""]
    lines += [f"- {r['id']}: top 5 = {', '.join(r['top5'])}" for r in misses]
    (REPORTS / f"{stem}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--split", choices=("dev", "heldout", "all"), default="all")
    parser.add_argument("--replay", action="store_true", help="recorded calls only")
    parser.add_argument("--retrieval-only", action="store_true", help="no generation call")
    # Free tier: 15 generation requests per minute (429 measured 2026-12-03).
    parser.add_argument("--pause", type=float, default=4.5, help="seconds per live call")
    args = parser.parse_args()
    rows = run(args.split, args.replay, args.retrieval_only, 0.0 if args.replay else args.pause)
    tracing.flush()
    result = write_report(rows, args.replay)
    print(json.dumps(result["overall"], indent=1))


if __name__ == "__main__":
    main()
