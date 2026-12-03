"""Index and hybrid retrieval. Fusion is pure Python; the rest needs PostgreSQL + pgvector.

The PostgreSQL tests run when TEST_DATABASE_URL is set (CI sets it, with a pgvector
service); locally: `docker compose up -d db` and
TEST_DATABASE_URL=postgresql+psycopg://invoice:invoice@localhost:5432/invoice.
They run the real migrations, then load a small index embedded with HashEmbedder.
"""

import os
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, text

from app.rag.chunking import Chunk
from app.rag.embed import HashEmbedder
from app.rag.store import (
    DEFAULT_MODE,
    Hit,
    fetch_chunks,
    load_index,
    rrf,
    search,
    text_search,
)

ROOT = Path(__file__).parents[2]


def test_rrf_rewards_agreement_between_rankings() -> None:
    fused = rrf([["a", "b", "c"], ["b", "d"]])
    assert [item for item, _ in fused] == ["b", "a", "d", "c"]
    assert fused[0][1] == pytest.approx(1 / 62 + 1 / 61)


def test_rrf_of_one_ranking_keeps_its_order() -> None:
    assert [item for item, _ in rrf([["x", "y"]])] == ["x", "y"]


# --- PostgreSQL -----------------------------------------------------------------------

PG_URL = os.environ.get("TEST_DATABASE_URL")
pg = pytest.mark.skipif(not PG_URL, reason="TEST_DATABASE_URL not set (PostgreSQL tests)")


def chunk(cid: str, text_: str, published: date = date(2024, 1, 1)) -> Chunk:
    doc = cid.split(" §")[0]
    return Chunk(
        chunk_id=cid,
        source="BOFiP-Impôts",
        document_id=doc,
        title=f"TVA - {doc}",
        section_path=["I. Règle"],
        paragraph=cid.split("§")[-1],
        publication_date=published,
        url=f"https://bofip.impots.gouv.fr/{doc}",
        text=text_,
    )


CHUNKS = [
    chunk("BOI-TVA-LIQ-30-10-40 §1", "Les livres bénéficient du taux réduit de 5,5 %."),
    chunk(
        "BOI-TVA-DED-30-30-20 §10",
        "Les véhicules conçus pour transporter des personnes sont exclus du droit à déduction.",
    ),
    chunk(
        "BOI-TVA-DECLA-10-10-20 §50",
        "Le preneur assujetti autoliquide la taxe due sur les prestations de services "
        "fournies par un prestataire établi dans un autre État membre.",
        published=date(2026, 6, 1),
    ),
]


def law(cid: str, doc: str, text_: str, start: date, end: date | None) -> Chunk:
    return Chunk(
        chunk_id=cid,
        source="Légifrance",
        document_id=doc,
        title=f"Code - article {doc}",
        section_path=["Taux"],
        paragraph=None,
        publication_date=start,
        valid_until=end,
        url=f"https://www.legifrance.gouv.fr/codes/article_lc/{doc}",
        text=text_,
    )


# The same rule before and after the 2027 recodification (open question 20).
CGI_278 = law(
    "CGI art. 278 [2014-01-01]",
    "CGI art. 278",
    "Le taux normal de la taxe sur la valeur ajoutée est fixé à 20 %.",
    date(2014, 1, 1),
    date(2027, 1, 1),
)
CIBS_151 = law(
    "CIBS art. L213-151 [2027-01-01]",
    "CIBS art. L213-151",
    "Taux normal : niveau en métropole 20 %.",
    date(2027, 1, 1),
    None,
)
CHUNKS += [CGI_278, CIBS_151]


@pytest.fixture(scope="module")
def engine() -> Iterator[Engine]:
    assert PG_URL
    os.environ["DATABASE_URL"] = PG_URL
    from app.core.config import get_settings

    get_settings.cache_clear()
    config = Config(str(ROOT / "alembic.ini"))
    command.downgrade(config, "base")
    command.upgrade(config, "head")
    eng = create_engine(PG_URL)
    embedder = HashEmbedder()
    vectors = embedder.embed([c.text_for_embedding() for c in CHUNKS], "document")
    assert load_index(eng, CHUNKS, vectors, version="test-v1")
    yield eng
    eng.dispose()
    command.downgrade(config, "base")
    get_settings.cache_clear()


@pg
def test_loading_the_same_version_twice_is_a_no_op(engine: Engine) -> None:
    vectors = HashEmbedder().embed([c.text_for_embedding() for c in CHUNKS], "document")
    assert load_index(engine, CHUNKS, vectors, version="test-v1") is False
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM rag_chunks")).scalar() == len(CHUNKS)


@pg
def test_chunks_round_trip_through_the_table(engine: Engine) -> None:
    with engine.connect() as conn:
        stored = fetch_chunks(conn, [c.chunk_id for c in CHUNKS])
    assert [stored[c.chunk_id] for c in CHUNKS] == CHUNKS


@pg
def test_french_full_text_matches_inflected_words(engine: Engine) -> None:
    # "véhicule" (singular) and "exclu" must match "véhicules" and "exclus" (French stemming).
    with engine.connect() as conn:
        ids = text_search(conn, "véhicule exclu", limit=5)
    assert ids[0] == "BOI-TVA-DED-30-30-20 §10"


@pg
def test_full_text_ors_the_words_of_a_question(engine: Engine) -> None:
    with engine.connect() as conn:
        ids = text_search(conn, "quel taux pour les livres scolaires ?", limit=5)
    # "livres" and "taux" both match the books chunk; the law chunks only match "taux".
    assert ids[0] == "BOI-TVA-LIQ-30-10-40 §1"
    assert "BOI-TVA-DED-30-30-20 §10" not in ids  # shares no word with the question


@pg
def test_hybrid_search_returns_ranked_hits_with_both_ranks(engine: Engine) -> None:
    with engine.connect() as conn:
        hits = search(
            conn, HashEmbedder(), "autoliquide prestations de services", k=2, mode="hybrid"
        )
    assert hits[0].chunk.chunk_id == "BOI-TVA-DECLA-10-10-20 §50"
    assert hits[0].text_rank == 1 and hits[0].vector_rank == 1
    assert len(hits) == 2
    assert hits[0].score > hits[1].score


@pg
def test_modes_for_the_evaluation(engine: Engine) -> None:
    with engine.connect() as conn:
        text_only = search(conn, HashEmbedder(), "livres", k=3, mode="text")
        vector_only = search(conn, HashEmbedder(), "livres", k=3, mode="vector")
    assert all(h.vector_rank is None for h in text_only)
    assert all(h.text_rank is None for h in vector_only)
    assert len(vector_only) == 3  # vectors always return neighbours, words may not


@pg
def test_default_mode_is_vector_only(engine: Engine) -> None:
    with engine.connect() as conn:
        hits = search(conn, HashEmbedder(), "autoliquide prestations de services", k=3)
    assert DEFAULT_MODE == "vector"
    assert hits and all(h.text_rank is None for h in hits)


@pg
def test_in_force_flag_compares_the_version_date(engine: Engine) -> None:
    with engine.connect() as conn:
        [hit] = search(conn, HashEmbedder(), "autoliquide", k=1, mode="text")
    assert hit.in_force_at(date(2026, 11, 1))
    assert not hit.in_force_at(date(2025, 1, 1))


@pg
def test_law_versions_are_filtered_by_the_invoice_date(engine: Engine) -> None:
    def ids(as_of: date | None) -> set[str]:
        with engine.connect() as conn:
            hits = search(conn, HashEmbedder(), "taux normal", k=10, as_of=as_of)
        return {h.chunk.chunk_id for h in hits}

    assert CGI_278.chunk_id in ids(date(2026, 11, 1))
    assert CIBS_151.chunk_id not in ids(date(2026, 11, 1))  # not yet in force
    assert CIBS_151.chunk_id in ids(date(2027, 2, 1))
    assert CGI_278.chunk_id not in ids(date(2027, 2, 1))  # repealed on 2027-01-01
    assert {CGI_278.chunk_id, CIBS_151.chunk_id} <= ids(None)  # no date: everything


@pg
def test_a_newer_bofip_version_is_kept_and_flagged(engine: Engine) -> None:
    # BOFiP publishes only the version in force: the older one is not there to replace it.
    with engine.connect() as conn:
        hits = search(conn, HashEmbedder(), "autoliquide", k=10, as_of=date(2025, 1, 1))
    bofip = next(h for h in hits if h.chunk.chunk_id == "BOI-TVA-DECLA-10-10-20 §50")
    assert not bofip.in_force_at(date(2025, 1, 1))


def test_in_force_uses_both_ends_of_the_version() -> None:
    hit = Hit(CGI_278, 1.0, None, 1)
    assert hit.in_force_at(date(2026, 12, 31))
    assert not hit.in_force_at(date(2027, 1, 1))  # the end date is exclusive
    assert not hit.in_force_at(date(2013, 12, 31))
