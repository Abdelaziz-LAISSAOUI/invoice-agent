# Deploying the demo on Render (free plan)

The demo is meant for recruiters, behind an access code. It runs as **one free web
service** (API on localhost + Streamlit UI on the public port) and **one free PostgreSQL**.

Why one container: on Render's free plan, web services cannot *receive* private-network
traffic, so a separate UI service could not reach the API privately. One container also
means one cold start instead of two.

## Steps

1. Push the repository to GitHub (public or private).
2. On https://dashboard.render.com: **New → Blueprint**, pick the repository. Render reads
   `render.yaml` and creates `invoice-agent` (web) and `invoice-agent-db` (PostgreSQL).
3. When asked for the secret values:
   - `GEMINI_API_KEY`: your key.
   - `ACCESS_TOKEN`: the access code you will give to recruiters (long and random).
4. Wait for the first build (several minutes). Open `https://<service>.onrender.com`,
   enter the access code, process a sample invoice, and ask a sample question on the
   *Tax questions* page.

## Updating

Render redeploys the service on each push to `master` (auto-deploy, the default for a
Blueprint). To check which version runs, open the *About* page: it shows the deployed
commit, which must match `git log -1 --format=%h origin/master`. If it does not, use
**Manual Deploy → Deploy latest commit** in the dashboard.

Choose a long, random access code (for example `python -c "import secrets;
print(secrets.token_urlsafe(16))"`) and give it to recruiters privately; it is the only
thing that protects the API quota.

## What to know

- **Cold start**: a free service sleeps after 15 minutes without traffic; the next visit
  takes about a minute. Open the link yourself a minute before a call.
- **Database expiry**: the free PostgreSQL expires 30 days after creation (14-day grace
  period). Re-create it from the dashboard, or upgrade, before sharing the link later.
- **Limits** (`render.yaml`): 60 uploads per day in total, 5 per minute per visitor. The
  free Gemini tier allows 500 requests per day for the model; one upload uses 1 to 4.
- **Samples use no quota** once recorded: run `uv run python -m evals.record_demo`
  locally, commit `data/demo_cache`, and push. Uploads of other files and questions other
  than the samples still call Gemini (questions: 5 per minute per visitor, 100 per day).
- **Gemini terms**: for a *public* demo to users in the EEA, Switzerland or the UK,
  Google's terms require the paid tier. This demo is private (access code), which is why
  the free key is used. If you open it to the public, enable billing first and set a
  budget alert in Google Cloud (Billing → Budgets & alerts).
- **Data**: synthetic invoices only. Uploaded files are stored in the database.
- **pgvector**: the first migration tries to enable it and only warns if the database
  does not offer it. Milestone 3 (RAG) needs it: check the deploy log for the warning.
