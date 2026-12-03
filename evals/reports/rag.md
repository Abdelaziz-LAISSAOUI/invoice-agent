# RAG evaluation

Command: `uv run python -m evals.run_rag`. Dataset: `evals/datasets/tax_questions.jsonl` (68 questions). Labels drafted by a model, **not yet reviewed by a person**. Answer correctness is judged by the same model (not independent).

## Retrieval (answerable questions)

| Split | Mode | hit@5 | recall@5 | MRR@5 |
|---|---|---|---|---|
| all | text | 39 % | 34 % | 0.264 |
| all | vector | 80 % | 73 % | 0.552 |
| all | hybrid | 61 % | 52 % | 0.404 |
| dev | text | 42 % | 39 % | 0.292 |
| dev | vector | 79 % | 72 % | 0.503 |
| dev | hybrid | 58 % | 50 % | 0.358 |
| heldout | text | 33 % | 24 % | 0.206 |
| heldout | vector | 81 % | 76 % | 0.651 |
| heldout | hybrid | 67 % | 57 % | 0.499 |

## Answers (top 5 passages, vector retrieval)

| Split | Citation validity | Supported with a valid citation | Correct (answerable) | Abstained (not covered) | p50 / p95 latency |
|---|---|---|---|---|---|
| all | 96 % (72 claims) | 98 % | 91 % | 100 % | 1443 / 6457 ms |
| dev | 98 % (48 claims) | 98 % | 93 % | 100 % | 1561 / 6015 ms |
| heldout | 92 % (24 claims) | 100 % | 86 % | 100 % | 1374 / 6457 ms |

## Retrieval misses (vector): 13

- q13: top 5 = BOI-TVA-DED-30-30-20 §310, BOI-TVA-DED-30-30-20 §60, BOI-TVA-DED-30-30-70 §20, BOI-TVA-DED-30-30-20 §240, BOI-TVA-DED-30-30-20 §250
- q22: top 5 = BOI-TVA-DED-10-30 §10, BOI-TVA-DED-40-20 §20, BOI-TVA-DED-10-30 §70, BOI-TVA-BASE-20-40 §80, CGI art. 271, I [2026-02-21]
- q24: top 5 = CGI art. 269, 2 [2023-01-01], BOI-TVA-BASE-20-20 §100, BOI-TVA-BASE-20-50-10 §1, BOI-TVA-BASE-20-20 §110, BOI-TVA-BASE-20-50 §1
- q29: top 5 = BOI-TVA-DECLA-10-10-20 §80, BOI-TVA-DECLA-10-10-20 §40, BOI-TVA-DECLA-10-10-20 §50, BOI-TVA-DECLA-10-10-20 §90, BOI-TVA-DECLA-10-20 §70
- q33: top 5 = BOI-TVA-DECLA-30-20-10-20 §90, BOI-TVA-CHAMP-20-50-20 §70, BOI-TVA-CHAMP-20-50-50 §190, BOI-TVA-CHAMP-20-50-50 §180, BOI-TVA-DECLA-30-20-20-30 §100
- q35: top 5 = BOI-TVA-DECLA-10-10-20 §531, BOI-TVA-DECLA-10-10-20 §430, BOI-TVA-DECLA-10-10-20 §450, BOI-TVA-DECLA-10-10-20 §536, BOI-TVA-DECLA-10-10-20 §160
- q37: top 5 = BOI-TVA-DECLA-30-20-20-30 §330, BOI-TVA-DECLA-30-20-20-30 §320, BOI-TVA-DECLA-10-10-20 §370, BOI-TVA-DECLA-10-10-20 §446, BOI-TVA-DECLA-30-20-20-30 §105
- q39: top 5 = BOI-TVA-DECLA-10-10-20 §510, BOI-TVA-DECLA-30-20-20-10 §540, BOI-TVA-DECLA-30-20-20-30 §50, BOI-TVA-DECLA-30-20-20-10 §520, BOI-TVA-DECLA-30-20-20-10 §530
- q51: top 5 = BOI-TVA-DED-10-20 §160, BOI-TVA-DED-10-20 §180, BOI-TVA-DED-50-20-30-40 §110, BOI-TVA-DED-50-20-30-40 §1, BOI-TVA-DED-10-20 §170
- q53: top 5 = BOI-TVA-LIQ-40-10 §50, BOI-TVA-LIQ-40-10 §120, BOI-TVA-LIQ-40-10 §40, BOI-TVA-LIQ-40-10 §310, BOI-TVA-LIQ-40-10 §280
- q61: top 5 = BOI-TVA-DED-40-10-10 §60, BOI-TVA-DECLA-30-20-20-30 §430, BOI-TVA-DECLA-30-20-20-30 §370, BOI-TVA-DECLA-30-20-10-30 §190, BOI-TVA-DECLA-30-20-20-30 §350
- q62: top 5 = BOI-TVA-LIQ-40-10 §50, BOI-TVA-LIQ-40-10 §120, BOI-TVA-LIQ-40-10 §40, BOI-TVA-LIQ-40-10 §280, BOI-TVA-LIQ-40-10 §310
- q65: top 5 = BOI-TVA-DECLA-10-10-20 §180, BOI-TVA-DECLA-10-10-20 §130, CGI art. 283, 2 [2026-03-14], BOI-TVA-DECLA-10-10-20 §160, BOI-TVA-DECLA-10-10-20 §10
