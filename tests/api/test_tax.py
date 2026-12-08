"""Tax questions through the HTTP API: limits, errors, and a checked answer on PostgreSQL."""

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.api import tax
from app.api.security import DailyCounter, question_day, question_limiter
from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.llm import FakeLLMClient, GeminiClient, LLMClient, ScriptedTurn
from app.main import app
from app.rag.embed import HashEmbedder
from tests.rag.test_store import engine, pg  # noqa: F401  (PostgreSQL fixture)

ROOT = Path(__file__).parents[2]
QUESTION = "La TVA sur une voiture de tourisme est-elle déductible ?"


def make_client(sessions: sessionmaker[Session], llm: LLMClient, per_minute: int = 5) -> TestClient:
    def session_override() -> Iterator[Session]:
        with sessions() as s:
            yield s

    question_limiter.events.clear()
    question_day.count = 0
    app.dependency_overrides[get_session] = session_override
    app.dependency_overrides[tax.get_llm] = lambda: llm
    app.dependency_overrides[tax.get_embedder] = HashEmbedder
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None, questions_per_minute_per_client=per_minute
    )
    return TestClient(app)


@pytest.fixture(autouse=True)
def clear_overrides() -> Iterator[None]:
    yield
    app.dependency_overrides.clear()


def test_sample_questions_are_evaluated_questions() -> None:
    # Same text and date as in the evaluation, so the recorded answer is replayed.
    dataset = {
        q["id"]: q
        for q in map(
            json.loads, (ROOT / "evals/datasets/tax_questions.jsonl").read_text().splitlines()
        )
    }
    samples = tax.load_samples()
    assert len(samples) >= 5
    for s in samples:
        assert s.question == dataset[s.id]["question"]
        assert s.as_of.isoformat() == dataset[s.id]["as_of"]
    assert any(not dataset[s.id]["answerable"] for s in samples)  # shows an abstention


def test_without_an_index_the_answer_is_503(session_factory: sessionmaker[Session]) -> None:
    client = make_client(session_factory, FakeLLMClient({}))
    assert client.get("/tax/samples").status_code == 200
    response = client.post("/tax/questions", json={"question": QUESTION})
    assert response.status_code == 503
    assert "not loaded" in response.json()["detail"]


def test_questions_are_rate_limited(session_factory: sessionmaker[Session]) -> None:
    client = make_client(session_factory, FakeLLMClient({}), per_minute=2)
    codes = [client.post("/tax/questions", json={"question": QUESTION}).status_code for _ in "abc"]
    assert codes == [503, 503, 429]
    question_limiter.events.clear()
    assert client.post("/tax/questions", json={"question": "x"}).status_code == 422  # too short


def test_sample_questions_are_not_limited(session_factory: sessionmaker[Session]) -> None:
    client = make_client(session_factory, FakeLLMClient({}), per_minute=1)
    sample = tax.load_samples()[0]
    body = {"question": sample.question, "as_of": sample.as_of.isoformat()}
    codes = [client.post("/tax/questions", json=body).status_code for _ in "abc"]
    assert codes == [503, 503, 503]  # no index in SQLite, but never 429


def test_daily_counter_resets_each_day() -> None:
    counter = DailyCounter()
    assert counter.allow(1, today="2026-12-08")
    assert not counter.allow(1, today="2026-12-08")
    assert counter.allow(1, today="2026-12-09")


def test_the_access_token_is_required(session_factory: sessionmaker[Session]) -> None:
    client = make_client(session_factory, FakeLLMClient({}))
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None, access_token="secret-code"
    )
    assert client.get("/tax/samples").status_code == 401
    assert client.get("/tax/samples", headers={"X-Access-Token": "secret-code"}).status_code == 200


@pg
def test_answer_keeps_only_checked_quotes(engine: Engine) -> None:  # noqa: F811
    answer = {
        "supported": True,
        "answer": "Non, la TVA sur une voiture de tourisme n'est pas déductible.",
        "citations": [
            {
                "chunk_id": "BOI-TVA-DED-30-30-20 §10",
                "quote": "Les véhicules conçus pour transporter des personnes sont exclus "
                "du droit à déduction.",
            },
            {"chunk_id": "BOI-TVA-DED-30-30-20 §10", "quote": "Une phrase inventée."},
        ],
    }
    fake = FakeLLMClient({"tax-answer": [[ScriptedTurn(answer=json.dumps(answer))]]})
    client = make_client(sessionmaker(bind=engine), fake)
    response = client.post("/tax/questions", json={"question": QUESTION, "as_of": "2026-11-01"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["supported"] and body["as_of"] == "2026-11-01"
    assert [c["document_id"] for c in body["citations"]] == ["BOI-TVA-DED-30-30-20"]
    assert body["rejected_citations"] == 1
    assert 0 < len(body["passages"]) <= 5
    # Texts not yet in force on that date are never shown (the 2027 CIBS article).
    assert all(not p["chunk_id"].startswith("CIBS") for p in body["passages"])


@pg
def test_without_a_key_only_recorded_questions_work(engine: Engine, tmp_path: Path) -> None:  # noqa: F811
    keyless = GeminiClient(api_key=None, model="m", cache_dir=tmp_path, replay_only=True)
    client = make_client(sessionmaker(bind=engine), keyless)
    response = client.post("/tax/questions", json={"question": QUESTION})
    assert response.status_code == 503
    assert "only the sample questions" in response.json()["detail"]
