# Video script (2 minutes)

Screen recording of the local stack (`docker compose up --build`, no API key needed for the samples) and of the repository. Target: 2:00. Numbers come from `evals/reports/summary.md`; do not quote others.

| Time | Screen | Say |
|---|---|---|
| 0:00-0:15 | README top | "Accounting firms receive supplier invoices as e-invoices, PDFs and photos. This agent reads them, checks them, proposes the journal entry with cited VAT rules, and sends every doubtful case to a person. Synthetic data, not tax advice." |
| 0:15-0:35 | Architecture diagram | "It is a fixed pipeline, not a free agent. The model reads unstructured invoices and picks accounts from the chart; Python does the arithmetic, the identifier checks, the amounts and the routing." |
| 0:35-0:55 | UI: sample INV-016 (Factur-X), then the entry | "A Factur-X is read from its XML, no model. Known supplier, all checks pass, balanced entry: auto-approved, with the audit trail." |
| 0:55-1:10 | UI: sample INV-041 (scan) | "A phone photo: Gemini reads it into the same schema, the same checks run." |
| 1:10-1:25 | UI: sample INV-054 (prompt injection) | "This invoice hides instructions for the AI. A plain-Python screen and the checks send it to review whatever the model says." |
| 1:25-1:35 | UI: Tax questions page, sample "mention autoliquidation", then the corporate tax sample | "The same sources answer VAT questions. Each quote is checked in code against the passage it cites, and when the sources do not cover a question, it says so." |
| 1:35-1:55 | README results table | "On 100 invoices, nothing wrong was auto-approved, 0 of 36. A no-model baseline is close on this synthetic data; the model's gain is entries the baseline cannot build. 64% still go to review. Here are three real failures, including a quantity misread that was auto-approved." |
| 1:55-2:00 | Terminal: `uv run python -m evals.report` | "Every number comes from one command. Code and limits are in the repository." |
