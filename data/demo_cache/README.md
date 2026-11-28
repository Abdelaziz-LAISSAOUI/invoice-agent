# Recorded model answers for the demo samples

One JSON file per Gemini request, named by the hash of the request (see
`GeminiClient._cache_key`). The app reads them but never writes here
(`LLM_DEMO_CACHE_DIR`), so clicking a sample in the UI uses no API quota.

Synthetic invoices only: these answers contain no real data.

Re-record after changing a prompt, the schemas, the tools, the chart of accounts, the
seeded supplier history or the sample files themselves:

    uv run python -m evals.record_demo           # live calls for the samples only
    uv run python -m evals.record_demo --check   # replay only: fails on any miss

A request that is not recorded (for example after a reviewer approves a sample, which
changes the supplier history the tools return) simply goes to the live API.
