"""Gemini API prices, to turn token counts into a cost (CLAUDE.md section 14).

Paid tier ("Standard"), USD per 1M tokens, read on 2026-12-03 from
https://aistudio.google.com/docs/pricing (ai.google.dev/gemini-api/docs/pricing redirects
there). The project runs on the free tier, which costs nothing; these are the prices a
paying deployment would pay. Output price includes thinking tokens.
"""

from decimal import Decimal

SOURCE = "https://aistudio.google.com/docs/pricing (read 2026-12-03)"

PRICES_PER_MILLION = {
    "gemini-3.5-flash-lite": {"input": Decimal("0.30"), "output": Decimal("2.50")},
}
# gemini-embedding-001: $0.15 per 1M input tokens. Query embeddings are not in the cost
# per invoice (the embedder does not record tokens); the report counts tax searches.
EMBEDDING_PRICE_PER_MILLION = Decimal("0.15")


def cost_usd(model: str, input_tokens: int, output_tokens: int, thought_tokens: int) -> Decimal:
    """Cost of the tokens of one invoice; thinking tokens are billed as output."""
    price = PRICES_PER_MILLION[model]
    total = input_tokens * price["input"] + (output_tokens + thought_tokens) * price["output"]
    return total / Decimal(1_000_000)
