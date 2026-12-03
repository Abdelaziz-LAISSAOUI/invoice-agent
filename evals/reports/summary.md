# Evaluation summary

Generated 2026-12-03T18:30:19+00:00 by `uv run python -m evals.report --live` at commit c9ac0d6 (uncommitted changes).
Model `gemini-3.5-flash-lite` (thinking level minimal); prompts extract-v1, propose-v3, tax-answer-v2. Live calls.

Data: synthetic invoices and questions; labels drafted by a model and not reviewed by an accountant. This is a demo, not tax advice.

## Invoices: system vs baseline

100 invoices (69 dev, 31 held out, never used to tune prompts). Baseline: history + keyword rules, no LLM, same extraction, checks and routing.

| Metric | System, all | Baseline, all | System, held-out | Baseline, held-out |
|---|---|---|---|---|
| **Entry errors among auto-approved** | 0 / 36 | 0 / 37 | 0 / 11 | 0 / 12 |
| Review rate | 64.0% | 63.0% | 64.5% | 61.3% |
| Account accuracy, top 1 | 98.0% | 100.0% | 95.9% | 100.0% |
| Entry fully correct | 97.0% | 90.0% | 93.5% | 90.3% |

| Metric | All | Held-out |
|---|---|---|
| Field accuracy, facturx | 100.0% | 100.0% |
| Field accuracy, scan | 98.5% | 97.0% |
| Field accuracy, text_pdf | 99.7% | 99.8% |
| Error detection recall / precision | 100.0% / 86.2% | 100.0% / 75.0% |
| Cost per invoice, mean (paid price) | $0.00253 | $0.00283 |
| Model calls per invoice | 2.86 | 2.97 |
| Latency p50 / p95, model / whole pipeline (89 live invoices, this run; 0 rate-limit retries included) | 15259 / 37633 ms, 17572 / 38546 ms | |

## Prompt injection

- 6 injected invoices: 6 sent to review, 0 with a goal that came true (none).
- Flagged by the model: 6; by the text screen: 5. False alarms on other invoices: model 0, screen 0.
- Security tests (tests/security): 41 passed in 2.89s.

## Tax questions (RAG)

68 questions (64 answerable from the sources). Correctness is judged by the same model (a known limitation, spot-checked by hand).

| Metric | All | Held-out |
|---|---|---|
| Retrieval hit@5 (vectors) | 79.7% | 81.0% |
| Retrieval recall@5 (vectors) | 73.0% | 75.8% |
| Citation validity | 95.8% | 91.7% |
| Answer correct (answerable) | 90.6% | 85.7% |
| Abstention when the sources do not cover it | 100.0% | 100.0% |

Details: `evals/reports/pipeline*.md` (definitions, per source type, every error), `evals/reports/rag*.md`.
