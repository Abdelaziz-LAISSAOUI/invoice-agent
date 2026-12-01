# RAG evaluation

Command: `uv run python -m evals.run_rag`. Dataset: `evals/datasets/tax_questions.jsonl` (56 questions). Labels drafted by a model, **not yet reviewed by a person**. Answer correctness is judged by the same model (not independent).

## Retrieval (answerable questions)

| Split | Mode | hit@5 | recall@5 | MRR@5 |
|---|---|---|---|---|
| all | text | 42 % | 38 % | 0.291 |
| all | vector | 85 % | 77 % | 0.582 |
| all | hybrid | 65 % | 56 % | 0.451 |
| dev | text | 46 % | 43 % | 0.322 |
| dev | vector | 86 % | 78 % | 0.569 |
| dev | hybrid | 66 % | 55 % | 0.434 |
| heldout | text | 35 % | 27 % | 0.225 |
| heldout | vector | 82 % | 76 % | 0.61 |
| heldout | hybrid | 65 % | 56 % | 0.487 |

## Answers (top 5 passages, vector retrieval)

| Split | Citation validity | Supported with a valid citation | Correct (answerable) | Abstained (not covered) | p50 / p95 latency |
|---|---|---|---|---|---|
| all | 98 % (57 claims) | 100 % | 86 % | 100 % | 1118 / 5011 ms |
| dev | 100 % (38 claims) | 100 % | 89 % | 100 % | 1108 / 3947 ms |
| heldout | 95 % (19 claims) | 100 % | 82 % | 100 % | 1125 / 8794 ms |

## Retrieval misses (vector): 8

- q13: top 5 = BOI-TVA-DED-30-30-20 §310, BOI-TVA-DED-30-30-20 §60, BOI-TVA-DED-30-30-70 §20, BOI-TVA-DED-30-30-20 §240, BOI-TVA-DED-30-30-20 §250
- q29: top 5 = BOI-TVA-DECLA-10-10-20 §80, BOI-TVA-DECLA-10-10-20 §40, BOI-TVA-DECLA-10-10-20 §50, BOI-TVA-DECLA-10-10-20 §90, BOI-TVA-DECLA-10-20 §70
- q33: top 5 = BOI-TVA-DECLA-30-20-10-20 §90, BOI-TVA-CHAMP-20-50-20 §70, BOI-TVA-CHAMP-20-50-50 §190, BOI-TVA-CHAMP-20-50-50 §180, BOI-TVA-DECLA-30-20-20-30 §100
- q35: top 5 = BOI-TVA-DECLA-10-10-20 §531, BOI-TVA-DECLA-10-10-20 §430, BOI-TVA-DECLA-10-10-20 §450, BOI-TVA-DECLA-10-10-20 §536, BOI-TVA-DECLA-10-10-20 §160
- q37: top 5 = BOI-TVA-DECLA-30-20-20-30 §330, BOI-TVA-DECLA-30-20-20-30 §320, BOI-TVA-DECLA-10-10-20 §370, BOI-TVA-DECLA-10-10-20 §446, BOI-TVA-DECLA-30-20-20-30 §105
- q39: top 5 = BOI-TVA-DECLA-10-10-20 §510, BOI-TVA-DECLA-30-20-20-10 §540, BOI-TVA-DECLA-30-20-20-30 §50, BOI-TVA-DECLA-30-20-20-10 §520, BOI-TVA-DECLA-30-20-20-10 §530
- q51: top 5 = BOI-TVA-DED-10-20 §160, BOI-TVA-DED-10-20 §180, BOI-TVA-DED-50-20-30-40 §110, BOI-TVA-DED-50-20-30-40 §1, BOI-TVA-DED-10-20 §170
- q53: top 5 = BOI-TVA-LIQ-40-10 §50, BOI-TVA-LIQ-40-10 §120, BOI-TVA-LIQ-40-10 §40, BOI-TVA-LIQ-40-10 §310, BOI-TVA-LIQ-40-10 §280
