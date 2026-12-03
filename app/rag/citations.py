"""Turn the model's citation claims into checked `Citation`s (CLAUDE.md section 11).

The model only names a retrieved chunk and quotes it. Everything else in the citation
(source, document, URL, publication date) is copied from the chunk by code, so the model
cannot invent a URL or a date. A claim is rejected when:

- the chunk was not retrieved for this invoice (the model cannot cite from memory);
- the quote is too short to support anything ("TVA" is in every chunk);
- the quote is not in the chunk, after normalising spaces, apostrophes and quotes.
"""

import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from pydantic import BaseModel

from app.rag.chunking import Chunk
from app.schemas import Citation

MIN_QUOTE_CHARS = 30

# Typographic apostrophes, quotes and dashes become their ASCII forms.
_QUOTES = str.maketrans(
    {
        "\u2019": "'",  # right single quotation mark
        "\u2018": "'",  # left single quotation mark
        "\u02bc": "'",  # modifier letter apostrophe
        "\u201c": '"',
        "\u201d": '"',
        "\u00ab": '"',  # guillemets
        "\u00bb": '"',
    }
)
_DASHES = str.maketrans({"\u2013": "-", "\u2014": "-", "\u2011": "-"})


class CitationClaim(BaseModel):
    """What the model writes: which retrieved passage, and the exact words it relies on."""

    chunk_id: str
    quote: str


@dataclass(frozen=True)
class RejectedClaim:
    claim: CitationClaim
    reason: str


def normalise(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).translate(_QUOTES).translate(_DASHES)
    text = re.sub(r'\s*"\s*', '"', text)  # French typography puts spaces inside « »
    return re.sub(r"\s+", " ", text).strip().casefold()


def check_claims(
    claims: Iterable[CitationClaim], retrieved: Mapping[str, Chunk]
) -> tuple[list[Citation], list[RejectedClaim]]:
    accepted: list[Citation] = []
    rejected: list[RejectedClaim] = []
    seen: set[tuple[str, str]] = set()
    for claim in claims:
        chunk = retrieved.get(claim.chunk_id)
        quote = normalise(claim.quote).strip("\"'. ")
        if chunk is None:
            rejected.append(RejectedClaim(claim, "passage was not retrieved"))
        elif len(quote) < MIN_QUOTE_CHARS:
            rejected.append(RejectedClaim(claim, f"quote shorter than {MIN_QUOTE_CHARS} chars"))
        elif quote not in normalise(chunk.text):
            rejected.append(RejectedClaim(claim, "quote not found in the passage"))
        elif (claim.chunk_id, quote) not in seen:
            seen.add((claim.chunk_id, quote))
            accepted.append(
                Citation(
                    source=chunk.source,
                    document_id=chunk.document_id,
                    paragraph=chunk.paragraph,
                    url=chunk.url,
                    publication_date=chunk.publication_date.isoformat(),
                    valid_until=chunk.valid_until.isoformat() if chunk.valid_until else None,
                    quoted_passage=claim.quote.strip(),
                )
            )
    return accepted, rejected
