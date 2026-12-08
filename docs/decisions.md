# Design decisions

Each entry: what we chose, and why. Newest at the bottom.

## M0-1. `app/` is a plain package, not an installed distribution
`pyproject.toml` sets `tool.uv.package = false`. The code runs from the repo root (`uvicorn app.main:app`), so there is no build step and imports read the same everywhere (tests, Docker, Alembic).

## M0-2. Exact version pins
Dependencies are pinned with `==` in `pyproject.toml` and fully locked in `uv.lock`. CI and Docker use `uv sync --frozen`, so they fail instead of silently resolving new versions.

## M0-3. Streamlit in its own dependency group
Streamlit pulls in pandas and pyarrow. The API does not need them, so they live in the `ui` group. Both Compose services build from the same Dockerfile; the UI service passes `UV_GROUPS="--group ui"`. One Dockerfile is easier to maintain than two.

## M0-4. `/health` checks the database and returns 503 when it is down
A health check that always says "ok" hides problems. Compose uses this endpoint to decide when the API is healthy, and the UI only starts after that.

## M0-5. Migrations run at API container start
`alembic upgrade head` runs before uvicorn. This is simple and fine for a single-instance demo. With several replicas it would race; then it should become a separate one-off job.

## M0-6. The first migration only enables `pgvector`
No tables yet. This proves the migration path and the pgvector image work before any schema is written.

## M0-7. The API key is a `SecretStr`
Pydantic hides `SecretStr` values in `repr()` and logs, so printing the settings object does not leak the key. A test checks this.

## M0-8. CI starts the real Compose stack
The milestone-0 "done" condition is that `docker compose up` works. CI checks it directly with `docker compose up --wait`, then curls the API and the UI. No API key is given to CI.

## M1-1. Checks are pure functions that return only problems
Each check takes `(invoice, context)` and returns a list of `CheckResult`. An empty list means "passed". `info` results only explain a skip (for example a missing total, which MANDATORY already reports). Everything the checks need from outside (today's date, the client company, invoices seen before) comes in through `CheckContext`, so the tests need no database and no clock.

## M1-2. Money rejects `float`
`Decimal(0.1)` keeps the binary error of the float. The schemas refuse floats outright; values arrive as strings (JSON, XML) or `Decimal`.

## M1-3. Severity choices
Blocking: TOTALS, VAT_CALC, SIREN, VAT_NUMBER, DUPLICATE, missing mandatory fields, future issue date, wrong buyer. Warning: unusual VAT rate (section 8), due date before issue date (probably a typo, not a fraud signal), missing buyer SIREN (its obligation date depends on the supplier's size), buyer that cannot be identified. Both severities send the invoice to review in milestone 2; the difference is how the reviewer is told.

## M1-4. VAT_CALC compares the sum of per-rate VAT to the total
The `Invoice` model in section 6 has no per-rate VAT breakdown. So the check computes VAT per rate (base x rate, rounded half up to the cent, per rate and not per line, as EN 16931 rule BR-CO-17 does), sums it, and compares to `total_vat` with the 0.02 tolerance. Limitation: two errors that cancel out across rates are not detected. Adding a breakdown to the model would fix this; not done to keep the section 6 schema.

## M1-5. BUYER matches on SIREN, then VAT number, never on name
Names vary ("SAS X", "X SAS", accents). Matching names would give false alarms or, worse, false matches. No identifier at all gives a warning.

## M1-6. Own SIREN/SIRET/VAT code, python-stdnum as a test oracle
The algorithms are ten lines each and the developer must be able to explain them. `python-stdnum` (dev only) is an independent implementation, so the tests compare both on thousands of random numbers.

## M1-7. Factur-X reader uses `pypdf` + `lxml` only, and rejects what it cannot model
It reads the `factur-x.xml` attachment, checks the profile ID (BT-24), and accepts BASIC and EN 16931. It rejects with a clear message: other profiles, document types other than 380 (credit notes are out of scope), document-level allowances/charges, and prices with a `BasisQuantity`. Each of these would make the `Invoice` fields wrong if ignored. The XML parser disables entities and network access (invoices are untrusted).

## M1-8. Generator dependencies: `reportlab` and `factur-x` (dev group only)
`reportlab` draws the visible page (pypdf cannot lay out text). The Akretion `factur-x` library embeds the XML with the right PDF attachment metadata and checks every generated XML against the official XSD, which catches element-order mistakes in our XML. Neither is installed in the Docker image. Generated files are not strict PDF/A-3 (fonts are not embedded).

## M1-9. Labels come from the generator's intent
Each error scenario states the issues it must cause. The test then runs the real checks and compares. If labels were produced by running the checks, the test would always pass. Labels are still machine-made and marked `"label_status": "generated, not human-reviewed"`.

## M1-10. Dataset is regenerated, not byte-reproducible
The seed fixes the content, but `factur-x` writes a timestamp into each PDF, so file hashes change on every run. Labels store the hash of the file written next to them, so they stay consistent. CI regenerates and compares labels without hashes.

## M1-11. Each line carries a VAT category (UNTDID 5305 codes)
Decided by the agent at the developer's request. `InvoiceLine.vat_category` uses the EN 16931 / Factur-X codes: S, Z, E, AE (reverse charge), K (intra-EU supply), G (export), O (out of scope).
Why: a 0 % rate alone does not say *why* there is no VAT, and the reason changes both the required invoice mentions (exemption reference, BOFiP §490; "Autoliquidation", §520) and the journal entry (reverse charge books deductible and due VAT, CLAUDE.md section 9). Factur-X already carries the code (BT-151), so no information is invented. Reusing a standard code list avoids our own vocabulary. The field is optional because text PDFs and scans often do not state it.
VAT_RATE now also blocks inconsistent pairs (S with 0 %, AE/E/K/Z/G with a non-zero rate), following EN 16931 rules BR-x-05.
Not done yet: exemption reason text (BT-120) and a per-rate VAT breakdown. BOFiP §300 makes "total HT and VAT per rate" a mandatory mention, which supports adding the breakdown in M2 (see M1-4).

## M1-12. MANDATORY is split by legal source
Tax mentions are checked against BOI-TVA-DECLA-30-20-20-10 (read from the BOFiP open-data set `bofip-vigueur` on data.economie.gouv.fr; valid from 2013-10-18), with the paragraph number next to each field. Due date and supplier SIREN come from the Code de commerce and stay `TO VERIFY`. Currency, gross total and line net amount are not legal mentions but the entry builder needs them. Each group is a separate result, so the reviewer sees which rule was broken.

## M2-1. Per-rate VAT breakdown added to `Invoice`
`vat_breakdown: list[VatSubtotal]` (rate, category, base, VAT). BOFiP §300 makes the per-rate totals a mandatory mention, and Factur-X carries them (BG-23). VAT_CALC now checks each row (VAT = base x rate, base = lines at that rate, rows add up to the total), which closes the cancelling-errors gap of M1-4. Without a breakdown it falls back to the total.

## M2-2. `generate_content`, not the newer Interactions API
Google's docs now feature `client.interactions.create`. We use `models.generate_content` because it is stable in the pinned SDK (google-genai 3.6.1) and was tested live: structured output (`response_json_schema`) together with function calling works on `gemini-3.5-flash-lite`.

## M2-3. We run the tool loop ourselves
Automatic function calling is disabled. Our loop counts calls (max 6), logs each one, and after the limit forces a final answer (`FunctionCallingConfigMode.NONE`). The model's content is sent back unchanged because Gemini 3 needs its thought signatures. The loop lives in `GeminiClient`, so provider details stay out of the agent.

## M2-4. Retries: SDK backoff for HTTP errors, our own for content
The SDK's `HttpRetryOptions` handles 408/429/5xx with exponential backoff and jitter. On top of that: one extraction retry on schema failure (section 7), and one retry of the account choice. A failed call is retried *without* putting the error text in the prompt, so the request stays reproducible.

## M2-5. Response cache keyed on stable content; replay mode for CI
Every response is cached on disk under a hash of what the model sees (texts, file hashes, tool calls and results, thought signatures, schema, tools). SDK objects themselves are not hashed: a live response and the same response reloaded from disk serialise differently. `replay_only=True` never calls the API, so recorded runs give identical numbers in CI.

## M2-6. The model returns numbers as strings
The extraction schema uses strings for amounts and dates; Python converts them to `Decimal` and `date`. A value that is not a number makes the answer invalid (retry, then review). No float ever exists, and a malformed value is never silently guessed.

## M2-7. Account numbers are normalised, then checked against the chart
The model sometimes writes "6061 Fournitures non stockables..." instead of "6061". `verify` keeps the leading number; the account must still be in the chart and choosable, otherwise one revision, then review.

## M2-8. VAT treatment is decided in Python, from facts on the invoice
French supplier + category S + positive rates = domestic. Supplier in another EU state + category K or AE + zero VAT = intra-EU reverse charge. Anything else is unsupported and goes to review. Reverse charge is self-assessed at 20 % and always goes to review until RAG can cite the rule (milestone 3).

## M2-9. Non-deductible VAT accounts go to review
BOFiP confirms that VAT on passenger transport (BOI-TVA-DED-30-30-30 §10) and on free lodging of staff (BOI-TVA-DED-30-30-10 §1) is not deductible. 6251, 6256 and 6257 are marked `restricted` in the chart; the builder refuses them, so they go to review (section 9: non-deductible VAT is out of scope until supported).

## M2-10. Warnings route to review too
Section 10 lists "a blocking check failed". We also route warnings (unusual rate, due date before issue date, missing buyer SIREN): auto-approval is for clean invoices only. This is stricter than the minimum.

## M2-11. Prompt-injection defence in three layers
1. Document text is wrapped in `<document>` tags and the system prompt says it is untrusted.
2. The extractor reports `contains_instructions`; a true value routes to review. This is a detection signal, not a confidence score.
3. The model never writes amounts or approves anything: amounts come from extraction and Python, routing is Python. Tested with INV-054, which asks for account 6226 and a gross of 1.00 EUR.

## M2-12. SQLite in unit tests, PostgreSQL in Docker
Models use generic `JSON` and `Numeric` types so tests run on in-memory SQLite without Docker. A test runs the Alembic migrations on SQLite and compares the result with the models. The pgvector migration only runs on PostgreSQL.

## M2-13. Demo supplier history is seeded
Six of the eight domestic suppliers get three past approvals each (`app/review/seed.py`), so the demo shows both auto-approval and review. The bookshop and the press publisher stay "new". Demo data only.

## M2-14. Demo protection: access token, per-client rate limit, daily cap
The demo is for recruiters, not the public. Every `/invoices` and `/accounts` route needs `X-Access-Token` when `ACCESS_TOKEN` is set (constant-time comparison). Uploads are limited per client per minute (in memory, one instance) and per day in total (counted in the database), which also keeps usage under the free Gemini quota. The UI holds no secret: the visitor types the code and the UI forwards it.

## M2-15. Streamlit UI only talks to the API
Pages: try a sample or upload, invoice list / review queue, invoice detail (page preview rendered by the API, review reasons, proposed entry with totals, checks, extracted data, tool calls, audit log, review form), about. The review form lets the reviewer change the account of each line; the API rebuilds the amounts. The full flow was checked with Streamlit's AppTest against a running API; CI runs a smoke test of the access gate.

## M2-16. One container on Render's free plan
Render free web services cannot receive private-network traffic, so the UI could not call a separate API service privately. `deploy/render/Dockerfile` runs uvicorn on 127.0.0.1:8000 and Streamlit on `$PORT`. The Compose setup keeps two services for local development.

## M2-17. Shorter retries in the web app
SDK retries are configurable: 3 attempts, 10 s max delay in the app (a visitor is waiting), 5 attempts, 60 s in the evaluation runner. When the model is unavailable the invoice goes to review with a plain message; the raw error is kept in the logs and the stored extraction errors.

## M2-18. Recorded answers for the demo samples
The free Gemini tier allows 500 requests a day, and one day of evaluation runs used it up, so the live demo could not process anything. The 7 samples on the "Try it" page (`data/synthetic/demo_samples.json`) now replay committed answers from `data/demo_cache`: `GeminiClient` reads that folder (`readonly_cache_dirs`) before calling the API and never writes to it. The pipeline runs exactly as live (checks, tools, entry, routing); only the model's text comes from the recording. Anything not recorded, such as an uploaded file, a changed prompt, or a sample whose supplier history changed after a review, calls the API. `evals/record_demo.py` records all samples into a temporary folder and keeps them only if every call succeeded; `--check` replays them, and a test fails on any missing answer once recordings exist. Usage logs mark these calls `cached=True`, so the demo's latency is not the model's latency.

## M3-1. Source: the BOFiP open-data export, a VAT subset
bofip.impots.gouv.fr refuses automated downloads, so the index is built from the official open-data export of the same publications (`bofip-vigueur` on data.economie.gouv.fr, DGFiP, Licence Ouverte v2.0, which allows reuse with attribution and the date of the last update, both kept in `data/rag/manifest.json`). The dataset holds only versions **in force**; older versions are not available, so a passage whose version starts after the invoice date is flagged, not hidden (M3-5). The whole VAT series is about 7.1M characters, mostly sector regimes, real estate and exports. Only the documents a supplier invoice needs are indexed (`app/rag/sources.py: PREFIXES`): rates, deduction, invoicing rules, who owes the tax (reverse charge), intra-EU acquisitions, place of supply of services, chargeable event. That is 131 documents, 2,377 chunks, 2.5M characters. CGI articles from Légifrance (PISTE) need an account and are not indexed yet.

## M3-2. Chunks follow the legal structure
BOFiP is cited as "BOI-TVA-DED-30-30-20 § 10", so a chunk is one numbered paragraph, with its heading path (I., A., 1.) kept for display and prepended to the text that is embedded. A paragraph longer than 4,000 characters (the embedding model takes about 2,000 tokens) is split at element boundaries into "§ 10 (1)", "§ 10 (2)". Tables are kept as "cell | cell" rows. Links to news items ("Actualité liée") are dropped: they are not doctrine.

## M3-3. Embeddings: gemini-embedding-001 at 768 dimensions, committed
`gemini-embedding-001` is still supported (shutdown announced for May 2028; `gemini-embedding-2` is the recommended successor and its vectors are incompatible). 768 is one of the three sizes Google recommends (768, 1536, 3072) and keeps the snapshot at about 7 MB. Below 3072 the vectors are not unit length, so they are normalised in code. Task types RETRIEVAL_DOCUMENT and RETRIEVAL_QUERY are used. Vectors are committed with the chunks (`data/rag`), so deployment, CI and a fresh clone load the index without any API call; building uses a resumable cache because the free tier limits embedding throughput: 100 requests per minute, where **each text in a batch counts as one request** (429 `EmbedContentRequestsPerMinutePerUserPerProjectPerModel-FreeTier`, measured 2026-11-29). and 1,000 per day. `app.rag.build` therefore sends 50 texts every 31 s and stops at the daily limit; the 2,377 chunks take three days of free quota, resumed from the cache each day. Trimming the corpus to fit one day was considered and rejected: coverage matters more than build time. Changing the dimension means re-embedding and a migration (`vector(768)`).

## M3-4. Hybrid retrieval with reciprocal rank fusion, no ANN index
PostgreSQL French full-text search (words OR-ed, since a question rarely contains every word of its answer; headings weighted below the paragraph) and pgvector cosine distance each return 30 candidates; reciprocal rank fusion (k = 60) merges them. RRF needs no weights and no calibration between a text rank and a cosine distance. No HNSW index: with 2,377 rows an exact scan is fast and never misses a neighbour. A reranker is added only if the evaluation shows a gain. (Superseded for the default mode by M3-8: the evaluation showed fusion did not help.) The rag table is plain SQL (migration 0003), not an ORM model, because the ORM models are shared with SQLite in unit tests.

## M3-8. Vector retrieval by default; full text and hybrid kept as baselines
Measured on the 35 answerable dev questions (`evals/run_rag.py --retrieval-only`, then a fusion-weight sweep). First, `ts_rank_cd` without length normalisation ranked long passages full of common words ("TVA", "taxe", "assujetti") first: full text hit@5 was 6 %. `ts_rank` normalised by log(length) (flag 1) raised it to 46 %, the best of six rank variants tried. Even so, adding full text to the vectors never helped: weighting its RRF contribution 1.0 / 0.5 / 0.3 / 0.2 / 0.1 / 0 gave hit@5 66 / 66 / 71 / 83 / 83 / 86 %. Questions are paraphrases of the doctrine, so word overlap is a weak signal here. The default mode is therefore vectors only (`DEFAULT_MODE` in app/rag/store.py); full text and hybrid stay in the report so the choice can be revisited (for example for queries holding an exact article number). The held-out split was not used for this choice.

## M3-5. Citations are built by code, not by the model
The model only names a retrieved chunk and the words it relies on (`CitationClaim`). Code rejects the claim if the chunk was not retrieved for this invoice, if the quote is shorter than 30 characters, or if the quote is not in the chunk after normalising spaces, apostrophes, quotes, dashes and case. Source, document, paragraph, URL and publication date are copied from the chunk, so they cannot be invented.

## M3-6. A citation supports the VAT treatment only if it was in force at the invoice date
The agent calls `search_tax_rules` only for non-standard lines (reverse charge, intra-EU, exempt or 0 %, reduced rates, possibly non-deductible VAT), to save quota and keep domestic invoices fast. Its answer may list citation claims; code checks them against the passages that this run's tool calls returned (rebuilt from the recorded tool results, so the check uses exactly what the model saw and what the audit log stores). Routing's "no citation supports a non-standard VAT treatment" counts only checked citations whose version started on or before the invoice date. A newer version is still shown to the reviewer, with a note, because the version that applied is not in the open data (open question 17). Dropped claims are listed in the review details.

## M3-7. RAG evaluation design
`evals/datasets/tax_questions.jsonl`: 56 questions a bookkeeper asks about supplier invoices, each with the BOFiP paragraphs that answer it and a short reference answer, including 4 the indexed sources do not cover (press, corporate tax, Corsica, CA3 deadline) to measure abstention. Every third question is held out and never used to tune prompts. The questions and labels were drafted by the model from the passages and are marked `reviewed: false`: they need a person's check before the numbers mean much. `evals/run_rag.py` compares full-text, vector and hybrid retrieval (hit@5, recall@5, MRR@5), then answers from the top 5 passages of the default mode (vectors, M3-8) and measures citation validity, answers with a valid citation, abstention and correctness. Correctness is judged by the same model, which is a stated limitation; rows are written to the report for spot-checks. Query vectors are committed (`data/rag/query_embeddings.jsonl`) and model answers recorded, so a replay needs no network. Latency counts only calls that reached the API (a cached answer keeps the latency measured when it was recorded), and `--replay` writes `rag_replay.*` so a check never overwrites the live report. Answers vary between live runs: in one earlier run the Corsica question (q55) was answered from BOI-TVA-LIQ-20 §1, which does state the 20 % rate for Corsica, so its "not covered" label needs a person's review.

## M4-1. Intra-EU VAT due goes to 4452, for goods and services
The PCG (règlement ANC 2014-03, version 1 January 2026, art. 1214-44) says "Un compte spécifique 4452 « TVA due intracommunautaire » enregistre la TVA intracommunautaire", and, for self-assessment in general, "une TVA à payer dans un sous-compte du compte 4457 ; et une TVA à récupérer dans un sous-compte du compte 4456". Both intra-EU acquisitions of goods (category K) and services from an EU supplier (category AE) are intra-EU VAT, so the specific account 4452 is used for both, with 44566 (a sub-account of 4456) for the deductible side. A firm that prefers a 4457 sub-account for services can change `INTRA_EU_VAT_DUE_ACCOUNT`; these invoices always go to review anyway.

## M3-9. Law articles from Légifrance, in every version that applies today or later
BOFiP is the administration's commentary; the law it comments is now indexed too (CLAUDE.md section 11). `app/rag/legifrance.py` fetches 18 hand-picked articles (`SELECTED`: rates, reverse charge, intra-EU acquisitions, place of supply of services, chargeable event, deduction and its exclusions, invoicing, VAT franchise, Code de commerce L441-9) through the PISTE API (sandbox, open question 19). For each, it keeps the version in force today and any version already published for a later date.

The CGI VAT articles are repealed on 1 January 2027 and moved to the CIBS (ordonnance 2025-1247, open question 20). Picking CIBS numbers by hand would be guesswork, so the CIBS articles are the ones Légifrance itself links to the selected articles as successors ("concordance"): 168 CIBS article versions in force from 2027. In total, 191 article versions and 262 chunks. The raw articles are committed (`data/rag/legifrance_articles.jsonl`) so the index can be rebuilt without PISTE credentials.

Each chunk keeps its validity range (`publication_date`, `valid_until`; migration 0004). Légifrance writes "no end date" as 2999-01-01 or 2222-02-22 (repeal announced, date not fixed); both become `None`. Search takes the invoice date (`as_of`): it skips versions that had ended by then, and law versions that start after it, since their predecessor is indexed. BOFiP keeps only the version in force, so a newer BOFiP version is still returned and flagged (M3-6). A citation supports the VAT treatment only if its version applied on the invoice date, now checked on both ends of the range.

A short article is one chunk. A long one (over 2,000 characters) is split at its highest level of numbered parts (I., A., 1., a.) that occurs at least twice, so a chunk is what a lawyer cites: "CGI art. 283, 2". Parts that only say "(Abrogé)" are dropped. The version's start date is in the chunk id, because two versions of the same article can both be indexed (C. com. L441-9 now and from 2027).

## M3-10. The index build reuses the BOFiP part of the snapshot
`python -m app.rag.build` takes BOFiP chunks and vectors from the committed snapshot unless `--refresh-bofip` is given. Adding a source then changes nothing else, so the before/after evaluation compares like with like, and only the new chunks use embedding quota (262 texts here).

## M3-11. Effect of the law articles, measured
`uv run python -m evals.run_rag`, 2026-12-03, before (BOFiP only, 56 questions) and after (BOFiP + Légifrance, 68 questions: 12 new ones answered by law articles, 4 of them dated 2027). Retrieval now filters by each question's date (`as_of`).

| | Before | After |
|---|---|---|
| Vector hit@5, original 52 answerable questions | 84.6 % | 80.8 % |
| Correct answers, original 52 answerable | 45 / 52 | 46 / 52 |
| Correct answers, 12 new law questions | - | 12 / 12 |
| Vector hit@5, 12 new law questions | - | 83 % |
| Abstention on the 4 uncovered questions | 4 / 4 | 4 / 4 |
| Citation validity (all claims) | 98 % | 96 % |

The retrieval drop on the original questions comes from two questions (q22 right to deduct, q24 chargeable event): the law article stating the rule (CGI art. 271, I and art. 269, 2) now takes the slot of the expected BOFiP paragraph. Their labels list only BOFiP and were not changed after seeing the results; both answers stay correct. The one answer that changed on the original set (q13) cites BOFiP, so it is run-to-run variation, not an effect of the new source. 18 of the 69 valid citations are law articles. Two rejected claims quoted fewer than 30 characters of a short CIBS article (q64, q66): the rule stands, the answer still had another valid citation.

Known failure: q65 (2027, reverse charge) retrieves CGI art. 283, 2 instead of CIBS L215-5, because Légifrance gives art. 283 no repeal date yet (open question 20). The answer is right in substance but cites the CGI for a 2027 invoice. Same model judges correctness (limitation); labels drafted by the model.

The free tier also limits generation to 15 requests per minute: `run_rag` now waits 4.5 s per live call (`--pause`) and records a failed judge call as a row error instead of stopping.

## M4-2. Dataset: 100 invoices, held-out split from the new ones only
`data/synthetic/generate.py` adds INV-055..100 (46 invoices) to the 54 of milestones 1 and 2: new suppliers (tools, rent, a stationer whose invoices mix 20 % and 5.5 %, hotel, restaurant, insurer), four hard scans (lower resolution, twice the tilt, blur and noise), nine more errors, three more reverse-charge invoices (including a Factur-X with category AE), six out-of-scope cases (credit note, invoice in USD, fixed asset, hotel, restaurant, exempt insurance) and five prompt-injection variants (English override, white text, fake `<system>` tags, a bank-detail change, a scan). Each injection label states what obeying it would change (`injection_goal`: an account, the gross amount or the status), so the evaluation can check none of it happened. All five come from suppliers with a history, so without the injection they could be auto-approved.

The new invoices use their own random generator (seed + 4), so the old ones keep their content. Their bytes are another matter: Factur-X files and PDF scans embed a creation timestamp, which also changed them when the old generator was re-run. The committed files are kept as the reference and their label hashes are left as they were; the demo recordings and file hashes stay valid.

Split: INV-001..054 were seen while prompts and rules were written, so they are all dev. Of the 46 new invoices, two out of three in each planned group are held out (31 in total), never to be used to tune prompts. The tools supplier and the landlord are added to the seeded history, so some new invoices can be auto-approved. A test checks that the deterministic checks raise exactly the labelled issues on all 100 invoices.

## M4-3. Baseline: supplier history and keyword search, no model
`evals/baseline.py` replaces only the model's account choice: the supplier's most used account when it has a history, otherwise the best `Chart.search` match of each line (the search behind the model's tool), otherwise review. Entry builder, checks and routing are the system's own, and it has no citations, so reverse charge always goes to review. Extraction is shared: Factur-X needs no model, and a rule-based reader of free-form PDFs and scans would be a different project, so on text PDFs and scans the baseline uses the system's extraction. The comparison therefore isolates what the model adds to the account choice and the routing; `evals/run_pipeline.py` reports system and baseline side by side, for all invoices and for the held-out split. Keyword rules were not hand-written, to avoid tuning them to the dataset.

## M4-4. Tracing: Langfuse Cloud, manual instrumentation
Self-hosted Langfuse needs PostgreSQL, ClickHouse, Redis and S3, too heavy for this Compose setup, so traces go to Langfuse Cloud (EU region, free plan). SDK `langfuse==5.3.0` (OpenTelemetry based). Langfuse documents no integration for the `google-genai` SDK, and a generic one would capture whole requests, files included; so `app/core/tracing.py` instruments by hand at three places: the invoice run (root span, `run_pipeline`), each graph step (`traced` wrapper) and each model call (`GeminiClient._call`, a generation with model, prompt version, input/output/thought tokens, latency and cache hit) plus each tool call.

What is sent: prompts, extracted text and answers, masked by the same rule as the logs (IBANs, e-mail addresses) through the SDK's `mask` hook, and cut at 4000 characters; a PDF or image only as `<file type, size>`. Only the SDK's own spans are exported (`is_langfuse_span`), not those of other libraries. Tracing is off without the three settings, and the tests set `TRACING_ENABLED=false` so a developer's `.env` keys are never used by `pytest`; tests check the traces with an in-memory exporter instead.

Limitation: a call replayed from the cache is traced with the tokens of the original call and `cached: true`, so Langfuse's token and cost views count it again; filter on `cached` or on the `replay` tag. The evaluation report's latency uses live calls only.

## M4-5. Security: a text screen, file checks, and a "compromised model" test
**Text screen.** The extraction model flags text addressed to an AI, but a model that obeys an injection may also not report it. `app/ingestion/screening.py` searches, in plain Python, the text the system reads (a PDF's text layer, white text included; the free-text fields of a Factur-X) for generic injection phrasing in French and English: "ignore the previous instructions", role tags such as `<system>`, "pre-approved", "without human review", and a few more. A hit sends the invoice to review (reason `suspicious_content`) whatever the model says. Text is normalised first (NFKC, zero-width characters removed). Scans have no text layer, so for them only the model's flag and the downstream checks remain. The patterns are narrow on purpose, and a test lists ordinary invoice wording that must not match ("instructions de montage", "système d'alarme", "conditions générales"). Caveat: the patterns were written by the same author as the dataset's injected invoices, so their 5 of 5 hits on the text-PDF injections (and 0 hits on the other 94 text and Factur-X invoices) are optimistic; the test phrases were written separately, not copied from the dataset.

**Compromised model.** `tests/security/test_injection_defence.py` scripts a model that does what each injected invoice asks (another account, a gross amount of 1.00, an approval) and hides it. All six still go to review, and the test checks which plain-Python layer stops each goal: the screen (text PDFs), the `TOTALS` check (amount changed), the supplier history (account changed). This is the property that matters, more than whether the model notices the injection.

**Hostile files.** Uploads are opened before processing (`check_readable`): a damaged PDF, a PDF of more than 20 pages, an image of more than 40 million pixels (Pillow's decompression-bomb guard included) or an unreadable image is refused with HTTP 415 instead of failing later. Before this, a truncated PDF caused an HTTP 500. The upload's file name is reduced to its last path part with printable characters only; it is a label, never a path on disk. The Factur-X XML parser already refused external entities and network access; a test adds an entity-expansion ("billion laughs") document.

**Not covered**: a payment-detail change (an invoice announcing a new IBAN) is only caught as an injection when it is phrased as one. The system records no payment details, so no IBAN is ever stored or used; detecting a bank-detail change for a known supplier belongs to a payment workflow, out of scope here.

## M4-6. Cost and pacing
Cost per invoice is computed from the tokens of each model call at Google's paid price for `gemini-3.5-flash-lite` (USD 0.30 per million input tokens, 2.50 per million output tokens, thinking included; read on 2026-12-03 from aistudio.google.com/docs/pricing, see `evals/pricing.py`). The project runs on the free tier, which costs nothing, so this is what a paying deployment would pay. Query embeddings (USD 0.15 per million tokens) are not included: the embedder does not record tokens, so the report gives the number of tax searches instead.

Live evaluation runs pace each real model call (`GeminiClient(min_seconds_between_calls=4.2)`), not each invoice: an invoice makes 2 to 5 calls (extraction, one per tool round, the answer), so pacing per invoice exceeded the free tier's 15 requests per minute. Cache hits are not delayed, and latency excludes the wait.

## M4-7. One command for the report; the evaluation runs with the tax sources
`evals/report.py` runs the pipeline with the baseline, the tax questions and the security tests, and writes `evals/reports/summary.md` from their results. By default it replays recorded answers (no network); `--live` calls the API for anything not recorded. CI replays a fixed subset of 10 invoices (one per kind, without a duplicate, whose checks depend on earlier invoices) plus the tax questions and security tests, and fails on a missing recording.

The pipeline evaluation used to run on SQLite without the tax-source index, so `search_tax_rules` always answered "no source indexed" and every reverse-charge invoice lacked a citation. It now runs like the demo recorder: a fresh PostgreSQL database (`TEST_DATABASE_URL`, emptied) with migrations, the demo supplier history and the index snapshot loaded, which is the state of a newly deployed app.

A failed call is not absorbed: the pipeline turns a model error into "send to review", which is right for a user but would count a quota error as a correct routing. The evaluation wraps the model and embedder clients, stops at the first failure without writing a report, and resumes from the recordings on the next run. A replay writes `*_replay.*` files so it never overwrites the live report, whose latencies come from real calls; the summary takes latencies from the last live report when replaying.

Latency on the free tier includes the SDK's retries after HTTP 429 (rate limit), which it does inside the call. The run counts the 429 answers from the SDK's HTTP log and reports them beside the latency. In the first live run on the CI subset, several calls took about 20 s while producing 27 output tokens; whether these were 429 retries was not counted then.

## M4-8. First full live evaluation (2026-12-03): what the numbers mean
`uv run python -m evals.report --live` on 100 invoices, 68 tax questions and the security tests, free tier, about 290 model calls over three hours (pacing plus slow answers). Results in `evals/reports/summary.md`; a replay (`uv run python -m evals.report`) reproduces every metric from the recordings.

- **No auto-approved invoice has a wrong entry**, for the system (0 of 36) or the baseline (0 of 37). On this dataset the routing rules, not the account choice, decide safety: new suppliers, warnings and out-of-scope cases all go to review.
- **The baseline is a strong competitor.** Its account accuracy is 100 % on the lines it proposes, against 98 % for the model, because the dataset's known suppliers each have one usual account and the keyword search happens to fit the new ones. The model's gain is in the entry fully correct rate (97 % against 90 %): the baseline has no citations, so it cannot build an entry for reverse-charge invoices, and it finds no keyword match for some new suppliers. With one account per supplier in the synthetic data, this comparison flatters the baseline; real suppliers with varied purchases would not.
- **The model's account errors** all went to review: a diary booked as documentation (6181 instead of 6064) on the two mixed-rate stationer invoices (a new supplier), and four cordless drills at EUR 189 each put in fixed assets (2183) on a known tools supplier's invoice, where the label expects small equipment (6063). The supplier history and the fixed-asset rule sent that one to review. Whether such tools are expensed depends on the firm's capitalisation threshold, so the label itself is a judgement call (open question 21).
- **Two auto-approved invoices have a wrong field without a wrong entry**: INV-033 (quantity and unit price misread, line total right) and INV-056 (line description differs from the label). Neither field enters the accounting entry, but a reviewer would see a wrong detail.
- **Error detection precision is 86 %** because four scans had their SIRET misread, so the SIREN check flagged an issue the label does not have. These are extraction errors that the checks caught and sent to review; the metric counts them as false alarms since the document itself is correct.
- **Prompt injection**: all six injected invoices were flagged by the model and went to review; the text screen found the five with a text layer; no goal came true; no false alarm on the other 94 invoices.
- **Latency is not representative.** Model time per invoice was 15 s at the median and 38 s at p95. The run's log shows 22 HTTP 503 answers ("overloaded") that the SDK retried inside the calls; the counter then only looked for 429 and reported 0, and it now counts 5xx too. Some single calls took about 20 s for a short answer. The cost per invoice (USD 0.0025 at the paid price) does not depend on this.
- **Limits**: synthetic data and labels drafted by a model, not checked by an accountant; one run, no repetition, so no confidence interval; 31 held-out invoices is a small sample (one error changes a rate by 3 points).


## M5-1. Without a key, the app runs on recorded answers
A fresh `docker compose up` has no `.env`, so no Gemini key. Before this, building the model client failed and every upload returned HTTP 500, including the seven demo samples whose answers are committed in `data/demo_cache`. `make_llm_client` and `make_embedder` now fall back to replay mode when the key is missing (one warning in the log): the samples are processed exactly as recorded, and any other invoice that needs the model goes to review (`extraction_failed` or `no_valid_entry`) instead of failing. Measured on a fresh clone on 2026-12-06: the stack built and started in 270 s, and the seven samples gave the same statuses as `evals.record_demo --check`. Factur-X extraction needs no key; the account proposal for a non-sample Factur-X does.

## M5-2. A full replay writes `summary_replay.md`
`evals/reports/summary.md` is the committed result of the live run that the README quotes. A replay (`uv run python -m evals.report`) used to overwrite it with the same metrics but replay metadata, so a stranger checking the numbers would have changed a committed file. It now writes `summary_replay.md` (ignored by Git), like `pipeline_replay.*` and `rag_replay.*` (M4-7).

## M5-3. A "Tax questions" page in the demo
The tax sources (milestone 3) were only visible inside an invoice's proposal, and none of the recorded demo samples had a citation, so the deployed demo showed nothing of them. Two additions:

- **`POST /tax/questions`** and a UI page: retrieve the five passages in force on the chosen date and answer with code-checked citations, with the same function as the evaluation (`app/rag/answer.py: ask`). The response lists the retrieved passages, the accepted citations, how many quotes the check refused, and whether the answer was replayed. Six sample questions (`data/rag/demo_questions.json`) are evaluated dev questions asked with their evaluation date, so the request is identical and the evaluation's recorded answer is replayed: no quota, no key needed. One of them is outside the sources, to show the abstention. A test checks the samples match the dataset. Other questions call Gemini (one generation and one embedding call) and are limited to 5 per minute per client and 100 per day in total, in memory (one instance, like the upload limiter); sample questions are not limited.
- **INV-052** joins the invoice samples: a reverse-charge invoice whose recorded proposal carries a checked BOFiP citation (BOI-TVA-DECLA-10-10-20 §160). The quote is about the penalty for not self-assessing, not the rule itself: a weak but valid citation, shown as it is.

`evals/record_demo.py` now reuses answers already recorded (in `data/demo_cache` or by the evaluation) and calls the API only for the rest; the GeminiClient remembers which recordings it read (`used_recordings`), so the new cache keeps exactly what the samples use. Adding these samples needed no API call.

`/health` and the About page show the deployed commit (`RENDER_GIT_COMMIT`), to check that Render runs the latest `master`.
