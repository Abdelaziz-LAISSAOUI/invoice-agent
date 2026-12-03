"""Cited answers with a scripted model, and the evaluation's scoring helpers."""

import json
from datetime import date

from app.core.llm import FakeLLMClient, ScriptedTurn
from app.rag.answer import answer_question, passages_for_prompt
from app.rag.chunking import Chunk
from app.rag.store import Hit
from evals.run_rag import DATASET, load_questions, retrieval_scores, summarise

TEXT = "Les ventes à consommer sur place bénéficient du taux réduit de 10 % de la TVA."


def hit(cid: str, text: str = TEXT) -> Hit:
    chunk = Chunk(
        chunk_id=cid,
        source="BOFiP-Impôts",
        document_id=cid.split(" §")[0],
        title="TVA - Restauration",
        section_path=[],
        paragraph=cid.split("§")[-1],
        publication_date=date(2025, 1, 1),
        url="https://bofip.impots.gouv.fr/x",
        text=text,
    )
    return Hit(chunk, 0.03, 1, 1)


def scripted(answer: dict[str, object]) -> FakeLLMClient:
    return FakeLLMClient({"tax-answer": [[ScriptedTurn(answer=json.dumps(answer))]]})


def test_supported_answer_keeps_only_checked_citations() -> None:
    fake = scripted(
        {
            "supported": True,
            "answer": "10 %.",
            "citations": [
                {"chunk_id": "BOI-TVA-LIQ-30-20-10-20 §10", "quote": TEXT[:60]},
                {
                    "chunk_id": "BOI-TVA-LIQ-30-20-10-20 §10",
                    "quote": "les ventes sur place relèvent du taux de 5,5 %",
                },
            ],
        }
    )
    result = answer_question(fake, "Quel taux ?", [hit("BOI-TVA-LIQ-30-20-10-20 §10")])
    assert result.supported
    assert len(result.citations) == 1
    assert [r.reason for r in result.rejected] == ["quote not found in the passage"]


def test_passages_are_shown_with_their_id_and_version() -> None:
    prompt = passages_for_prompt([hit("BOI-TVA-LIQ-30-20-10-20 §10")])
    assert (
        '<passage chunk_id="BOI-TVA-LIQ-30-20-10-20 §10" source="BOFiP-Impôts" '
        'valid_from="2025-01-01" valid_until="">'
    ) in prompt
    assert TEXT in prompt


def test_question_text_is_sent_after_the_passages() -> None:
    fake = scripted({"supported": False, "answer": "Non couvert.", "citations": []})
    answer_question(fake, "Taux en Corse ?", [hit("A §1")])
    parts = fake.requests[0]["parts"]
    assert parts[0].startswith("<passages>") and parts[1] == "<question>Taux en Corse ?</question>"


def test_retrieval_scores() -> None:
    hits = [hit("A §1"), hit("B §2"), hit("C §3")]
    assert retrieval_scores(hits, ["B §2", "Z §9"]) == {"hit": 1.0, "recall": 0.5, "rr": 0.5}
    assert retrieval_scores(hits, ["Z §9"]) == {"hit": 0.0, "recall": 0.0, "rr": 0.0}


def test_summary_counts_citation_validity_and_abstention() -> None:
    scores = {"hit": 1.0, "recall": 1.0, "rr": 1.0}
    base = {"retrieval": dict.fromkeys(("text", "vector", "hybrid"), scores)}
    rows = [
        {**base, "answerable": True, "supported": True, "citations": ["a"], "rejected": ["x"],
         "correct": True, "tokens_in": 10, "tokens_out": 5, "latency_ms": 100},
        {"answerable": False, "supported": False, "citations": [], "rejected": [],
         "correct": True, "tokens_in": 8, "tokens_out": 3, "latency_ms": 200},
    ]  # fmt: skip
    summary = summarise(rows)
    answers = summary["answers"]
    assert answers["citation_validity"] == 0.5
    assert answers["correct_answerable"] == 1.0
    assert answers["abstained_unanswerable"] == 1.0
    assert answers["latency_ms_p95"] == 200
    assert summary["retrieval"]["hybrid"]["hit@5"] == 1.0


def test_dataset_is_well_formed() -> None:
    questions = load_questions("all")
    assert len(questions) >= 50
    assert len({q["id"] for q in questions}) == len(questions)
    assert {q["split"] for q in questions} == {"dev", "heldout"}
    for q in questions:
        assert q["answerable"] == bool(q["expected_chunks"])
        assert all(
            c.startswith(("BOI-TVA-", "CGI ", "CIBS ", "C. com. ")) for c in q["expected_chunks"]
        )
    assert DATASET.name == "tax_questions.jsonl"


def test_expected_passages_exist_in_the_committed_index() -> None:
    from app.rag import snapshot

    try:
        chunks, _, _ = snapshot.load()
    except snapshot.SnapshotError:
        return  # index not built yet; enforced once data/rag exists
    ids = {c.chunk_id for c in chunks}
    missing = [c for q in load_questions("all") for c in q["expected_chunks"] if c not in ids]
    assert missing == []


def test_cached_answers_report_no_latency() -> None:
    row = {"answerable": False, "supported": False, "citations": [], "rejected": [],
           "correct": True, "tokens_in": 8, "tokens_out": 3}  # fmt: skip
    answers = summarise([row])["answers"]
    assert answers["latency_measured"] == 0
    assert answers["latency_ms_p50"] is None
