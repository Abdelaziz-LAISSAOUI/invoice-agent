"""Law articles: Légifrance records become dated versions, split by their numbered parts."""

from datetime import date
from typing import Any

from app.rag.chunking import ARTICLE_WHOLE_CHARS, article_parts, chunk_article
from app.rag.legifrance import CGI, LegalArticle, kept_versions, to_article

MS_2014 = 1388534400000  # 2014-01-01
MS_2027 = 1798761600000  # 2027-01-01
MS_2999 = 32472144000000  # Légifrance's "no end date"
DASH = "\u2013"  # Légifrance writes "I. - Règle" with an en dash


def raw(**over: Any) -> dict[str, Any]:
    base = {
        "id": "LEGIARTI000026950057",
        "num": "278",
        "etat": "ABROGE_DIFF",
        "dateDebut": MS_2014,
        "dateFin": MS_2027,
        "fullSectionsTitre": (
            "Livre premier &gt; Section V : Calcul de la taxe &gt; A : Taux normal"
        ),
        "texteHtml": "<p>Le taux normal de la taxe sur la valeur ajoutée est fixé à 20 %.</p>",
    }
    return {**base, **over}


def article(html: str, num: str = "283", end: date | None = None) -> LegalArticle:
    return LegalArticle(
        article_id="LEGIARTI000000000001",
        code=CGI,
        num=num,
        document_id=f"CGI art. {num}",
        section_path=["Section VI : Redevables de la taxe"],
        start=date(2026, 3, 14),
        end=end,
        state="ABROGE_DIFF",
        url="https://www.legifrance.gouv.fr/codes/article_lc/LEGIARTI000000000001",
        html=html,
    )


def test_a_record_becomes_a_dated_article() -> None:
    a = to_article(raw(), CGI)
    assert a.document_id == "CGI art. 278"
    assert (a.start, a.end) == (date(2014, 1, 1), date(2027, 1, 1))
    assert a.section_path == ["Livre premier", "Section V : Calcul de la taxe", "A : Taux normal"]
    assert a.url.endswith("/codes/article_lc/LEGIARTI000026950057")


def test_far_future_end_dates_mean_no_known_end() -> None:
    assert to_article(raw(dateFin=MS_2999), CGI).end is None
    assert to_article(raw(dateFin=7956915200000), CGI).end is None  # 2222-02-22


def test_short_article_is_one_chunk_with_its_dates() -> None:
    [chunk] = chunk_article(to_article(raw(), CGI))
    assert chunk.chunk_id == "CGI art. 278 [2014-01-01]"
    assert chunk.source == "Légifrance" and chunk.paragraph is None
    assert (chunk.publication_date, chunk.valid_until) == (date(2014, 1, 1), date(2027, 1, 1))
    assert chunk.text == "Le taux normal de la taxe sur la valeur ajoutée est fixé à 20 %."


def test_long_article_is_split_at_its_numbered_parts() -> None:
    filler = "texte " * 120
    html = (
        f"<p>1. La taxe est acquittée par le fournisseur. {filler}</p>"
        "<p>Toutefois, une exception.</p>"
        f"<p>2. Lorsque le prestataire est établi hors de France, le preneur. {filler}</p>"
        f"<p>2 bis. Pour les acquisitions intracommunautaires. {filler}</p>"
        "<p>3. (Abrogé) ;</p>"
        f"<p>4 bis L'assujetti en faveur duquel. {filler}</p>"
    )
    assert len(html) > ARTICLE_WHOLE_CHARS
    chunks = chunk_article(article(html))
    assert [c.paragraph for c in chunks] == ["1", "2", "2 bis", "4 bis"]  # 3 is repealed
    assert chunks[0].text.endswith("Toutefois, une exception.")  # stays with its part
    assert chunks[2].chunk_id == "CGI art. 283, 2 bis [2026-03-14]"


def test_the_highest_repeated_level_wins() -> None:
    blocks = [f"I. {DASH} Règle.", "1° Un point.", "2° Un autre.", f"II. {DASH} Exc.", "a) Cas."]
    parts = article_parts(blocks)
    assert [m for m, _ in parts] == ["I", "II"]
    assert parts[0][1] == blocks[:3]


def test_text_before_the_first_part_is_the_intro() -> None:
    blocks = ["La taxe est perçue au taux réduit :", f"A. {DASH} Livraisons.", f"B. {DASH} Abo."]
    assert [m for m, _ in article_parts(blocks)] == [None, "A", "B"]


class FakeClient:
    """Answers getArticle from a dict of versions."""

    def __init__(self, versions: dict[str, dict[str, Any]]) -> None:
        self.versions = versions

    def article(self, article_id: str) -> dict[str, Any]:
        listing = [{"id": k, "etat": v["etat"]} for k, v in self.versions.items()]
        return {**self.versions[article_id], "articleVersions": listing}


def test_kept_versions_are_the_current_one_and_any_later_one() -> None:
    client = FakeClient(
        {
            "old": raw(id="old", etat="MODIFIE"),
            "dead": raw(id="dead", etat="MODIFIE_MORT_NE"),
            "now": raw(id="now", etat="ABROGE_DIFF"),
            "next": raw(id="next", etat="VIGUEUR_DIFF"),
        }
    )
    kept = kept_versions(client, "old", CGI)  # type: ignore[arg-type]
    assert [v["id"] for v in kept] == ["now", "next"]
