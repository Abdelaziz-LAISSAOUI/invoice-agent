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
