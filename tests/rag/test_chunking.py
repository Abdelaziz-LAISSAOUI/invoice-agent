"""Chunking follows BOFiP's legal structure: one chunk per numbered paragraph."""

from datetime import date

from app.rag.chunking import MAX_CHARS, chunk_document
from app.rag.sources import BofipDocument, selection_filter

# Shaped like the open-data export, including its doubled attribute quotes.
HTML = (
    '<p id=""actualite-liee-1"" class=""commentaire-de-tableau-western"">Actualité liée</p>'
    '<p class=""paragraphe-western"">Texte introductif.</p>'
    "<h1>I. Règle générale</h1>"
    '<p class=""numero-de-paragraphe-western"">1</p>'
    '<p class=""paragraphe-western"">Premier paragraphe,\u00a0avec une espace insécable.</p>'
    '<ul><li class=""paragraphe-western"">un point d\'une liste ;</li></ul>'
    "<h2>A. Précisions</h2>"
    '<p class=""numero-de-paragraphe-western"">10</p>'
    '<p class=""paragraphe-western"">Deuxième paragraphe.</p>'
    "<table><tr><th>Taux</th><th>Opérations</th></tr><tr><td>5,5 %</td><td>Livres</td></tr></table>"
    "<h1>II. Exceptions</h1>"
    '<p class=""numero-de-paragraphe-western"">20</p>'
    '<p class=""paragraphe-western"">Troisième paragraphe.</p>'
)


def doc(html: str = HTML) -> BofipDocument:
    return BofipDocument(
        document_id="BOI-TVA-TEST-10",
        title="TVA - Test",
        publication_date=date(2025, 7, 23),
        url="https://bofip.impots.gouv.fr/bofip/1-PGP.html/identifiant=BOI-TVA-TEST-10-20250723",
        html=html,
    )


def test_one_chunk_per_numbered_paragraph_with_heading_path() -> None:
    chunks = chunk_document(doc())
    by_id = {c.chunk_id: c for c in chunks}
    assert list(by_id) == [
        "BOI-TVA-TEST-10 intro",
        "BOI-TVA-TEST-10 §1",
        "BOI-TVA-TEST-10 §10",
        "BOI-TVA-TEST-10 §20",
    ]
    assert by_id["BOI-TVA-TEST-10 §1"].section_path == ["I. Règle générale"]
    assert by_id["BOI-TVA-TEST-10 §10"].section_path == ["I. Règle générale", "A. Précisions"]
    # A new h1 replaces the whole path.
    assert by_id["BOI-TVA-TEST-10 §20"].section_path == ["II. Exceptions"]
    assert by_id["BOI-TVA-TEST-10 §10"].paragraph == "10"


def test_text_is_cleaned_and_news_links_are_dropped() -> None:
    by_id = {c.chunk_id: c for c in chunk_document(doc())}
    assert by_id["BOI-TVA-TEST-10 intro"].text == "Texte introductif."
    first = by_id["BOI-TVA-TEST-10 §1"].text
    assert "avec une espace insécable" in first and "\u00a0" not in first
    assert "un point d'une liste" in first
    assert "Taux | Opérations\n5,5 % | Livres" in by_id["BOI-TVA-TEST-10 §10"].text


def test_metadata_is_kept_on_every_chunk() -> None:
    for chunk in chunk_document(doc()):
        assert chunk.source == "BOFiP-Impôts"
        assert chunk.document_id == "BOI-TVA-TEST-10"
        assert chunk.publication_date == date(2025, 7, 23)
        assert chunk.url.startswith("https://bofip.impots.gouv.fr/")
        assert chunk.text_for_embedding().startswith("TVA - Test\n")


def test_long_paragraph_is_split_at_element_boundaries() -> None:
    long_text = "mot " * 600  # about 2,400 characters per element
    html = '<p class=""numero-de-paragraphe-western"">1</p>' + "".join(
        f'<p class=""paragraphe-western"">{i} {long_text}</p>' for i in range(3)
    )
    chunks = chunk_document(doc(html))
    assert [c.chunk_id for c in chunks] == [
        "BOI-TVA-TEST-10 §1 (1)",
        "BOI-TVA-TEST-10 §1 (2)",
        "BOI-TVA-TEST-10 §1 (3)",
    ]
    assert all(len(c.text) <= MAX_CHARS for c in chunks)
    assert all(c.paragraph == "1" for c in chunks)


def test_repeated_number_keeps_ids_unique() -> None:
    html = (
        '<p class=""numero-de-paragraphe-western"">1</p><p>a</p>'
        '<p class=""numero-de-paragraphe-western"">1</p><p>b</p>'
    )
    ids = [c.chunk_id for c in chunk_document(doc(html))]
    assert len(ids) == len(set(ids)) == 2


def test_empty_document_gives_no_chunk() -> None:
    assert chunk_document(doc("")) == []


def test_selection_filter_keeps_content_of_the_listed_prefixes() -> None:
    where = selection_filter(("BOI-TVA-LIQ", "BOI-TVA-DED"))
    assert where == (
        'serie="TVA" and type="Contenu" and (startswith(identifiant_juridique,"BOI-TVA-LIQ")'
        ' or startswith(identifiant_juridique,"BOI-TVA-DED"))'
    )
