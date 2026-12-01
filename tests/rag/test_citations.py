"""A citation is kept only if it quotes, word for word, a passage that was retrieved."""

from datetime import date

from app.rag.chunking import Chunk
from app.rag.citations import MIN_QUOTE_CHARS, CitationClaim, check_claims, normalise

TEXT = (
    "Sont exclus du droit à déduction de la taxe sur la valeur ajoutée (TVA) les véhicules "
    "ou engins conçus pour transporter des personnes ou à usages mixtes, qui constituent "
    "une immobilisation. L\u2019exclusion est déterminée sur la base d\u2019un critère "
    "de conception."
)


def chunk(chunk_id: str = "BOI-TVA-DED-30-30-20 §10", text: str = TEXT) -> Chunk:
    return Chunk(
        chunk_id=chunk_id,
        source="BOFiP-Impôts",
        document_id="BOI-TVA-DED-30-30-20",
        title="TVA - Droits à déduction - Véhicules",
        section_path=["I. Règle générale"],
        paragraph="10",
        publication_date=date(2025, 7, 23),
        url="https://bofip.impots.gouv.fr/bofip/1192-PGP.html/identifiant=BOI-TVA-DED-30-30-20-20250723",
        text=text,
    )


RETRIEVED = {"BOI-TVA-DED-30-30-20 §10": chunk()}


def test_exact_quote_is_accepted_and_metadata_comes_from_the_chunk() -> None:
    quote = "les véhicules ou engins conçus pour transporter des personnes"
    accepted, rejected = check_claims(
        [CitationClaim(chunk_id="BOI-TVA-DED-30-30-20 §10", quote=quote)], RETRIEVED
    )
    assert rejected == []
    [citation] = accepted
    assert citation.quoted_passage == quote
    assert citation.source == "BOFiP-Impôts"
    assert citation.document_id == "BOI-TVA-DED-30-30-20"
    assert citation.paragraph == "10"
    assert citation.publication_date == "2025-07-23"
    assert citation.url.endswith("BOI-TVA-DED-30-30-20-20250723")


def test_typographic_differences_do_not_reject_a_true_quote() -> None:
    # Straight apostrophe, extra spaces and other case than the source's typographic one.
    quote = "l'exclusion est  déterminée sur la base d'un CRITÈRE de conception"
    accepted, rejected = check_claims(
        [CitationClaim(chunk_id="BOI-TVA-DED-30-30-20 §10", quote=quote)], RETRIEVED
    )
    assert rejected == [] and len(accepted) == 1


def test_quote_not_in_the_passage_is_rejected() -> None:
    quote = "les véhicules de tourisme ouvrent droit à déduction de la TVA"
    accepted, rejected = check_claims(
        [CitationClaim(chunk_id="BOI-TVA-DED-30-30-20 §10", quote=quote)], RETRIEVED
    )
    assert accepted == []
    assert rejected[0].reason == "quote not found in the passage"


def test_passage_that_was_not_retrieved_is_rejected() -> None:
    accepted, rejected = check_claims(
        [CitationClaim(chunk_id="BOI-TVA-LIQ-30-10-10 §1", quote=TEXT[:60])], RETRIEVED
    )
    assert accepted == []
    assert rejected[0].reason == "passage was not retrieved"


def test_too_short_quote_is_rejected() -> None:
    accepted, rejected = check_claims(
        [CitationClaim(chunk_id="BOI-TVA-DED-30-30-20 §10", quote="la taxe")], RETRIEVED
    )
    assert accepted == []
    assert str(MIN_QUOTE_CHARS) in rejected[0].reason


def test_duplicate_claims_give_one_citation() -> None:
    claim = CitationClaim(chunk_id="BOI-TVA-DED-30-30-20 §10", quote=TEXT[:80])
    accepted, _ = check_claims([claim, claim], RETRIEVED)
    assert len(accepted) == 1


def test_normalise_handles_french_typography() -> None:
    assert normalise("« Taux  réduit »\u00a0\u2013 l\u2019article") == normalise(
        '"taux réduit" - l\'article'
    )
