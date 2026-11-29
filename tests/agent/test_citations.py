"""search_tax_rules and citations through the whole graph, with a scripted model.

INV-051 is an intra-EU purchase under reverse charge: routing asks for a cited source.
The citation counts only if code finds the quote in a passage the tool returned, and if
that version of the passage was in force at the invoice date (2026-07-16).
"""

import json
from dataclasses import replace
from datetime import date

from app.agent.graph import AgentState, run_pipeline
from app.agent.tools import HistoryItem
from app.core.llm import FakeLLMClient, ScriptedTurn
from app.rag.chunking import Chunk
from app.rag.store import Hit
from app.schemas import ReviewReason
from tests.agent.test_pipeline import deps
from tests.conftest import LABELS, invoice_file

NAME = "INV-051.pdf"
VAT = LABELS[NAME]["invoice"]["supplier"]["vat_number"]
ACCOUNTS = LABELS[NAME]["expected_accounts"]
QUOTE = "le preneur assujetti est redevable de la taxe due au titre de ces acquisitions"


def passage(published: date = date(2025, 3, 1)) -> Chunk:
    return Chunk(
        chunk_id="BOI-TVA-DECLA-10-20 §10",
        source="BOFiP-Impôts",
        document_id="BOI-TVA-DECLA-10-20",
        title="TVA - Redevable de la taxe - Acquisitions intracommunautaires",
        section_path=["I. Principe"],
        paragraph="10",
        publication_date=published,
        url="https://bofip.impots.gouv.fr/bofip/x/identifiant=BOI-TVA-DECLA-10-20",
        text=f"En application de l'article 283 du CGI, {QUOTE}, réalisées en France.",
    )


def run(
    citations: list[dict[str, str]], published: date = date(2025, 3, 1), indexed: bool = True
) -> AgentState:
    queries: list[tuple[str, date]] = []

    def tax_search(query: str, as_of: date) -> list[Hit] | None:
        queries.append((query, as_of))
        return [Hit(passage(published), 0.03, 1, 1)] if indexed else None

    answer = {
        "lines": [{"line": i, "account": a} for i, a in enumerate(ACCOUNTS, start=1)],
        "justification": "Achat intracommunautaire : autoliquidation.",
        "citations": citations,
    }
    fake = FakeLLMClient(
        {
            "propose-accounts": [
                [
                    ScriptedTurn(tool_calls=[("get_supplier_history", {"siren": VAT})]),
                    ScriptedTurn(
                        tool_calls=[
                            (
                                "search_tax_rules",
                                {
                                    "query": "autoliquidation acquisition UE",
                                    "as_of_date": "2026-07-16",
                                },
                            )
                        ]
                    ),
                    ScriptedTurn(answer=json.dumps(answer)),
                ]
            ]
        }
    )
    d = replace(
        deps(fake, history={VAT: [HistoryItem(account="6064", times_used=2)]}),
        tax_search=tax_search,
    )
    state = run_pipeline(d, invoice_file(NAME))
    assert queries == ([("autoliquidation acquisition UE", date(2026, 7, 16))])
    return state


def test_valid_citation_supports_the_reverse_charge() -> None:
    state = run([{"chunk_id": "BOI-TVA-DECLA-10-20 §10", "quote": QUOTE}])
    proposal = state["proposal"]
    [citation] = proposal.citations
    assert citation.document_id == "BOI-TVA-DECLA-10-20"
    assert citation.paragraph == "10"
    assert citation.publication_date == "2025-03-01"
    assert citation.url.startswith("https://bofip.impots.gouv.fr/")
    assert ReviewReason.UNSUPPORTED_VAT_WITHOUT_CITATION not in proposal.review_reasons


def test_invented_quote_is_dropped_and_the_invoice_is_reviewed() -> None:
    state = run(
        [{"chunk_id": "BOI-TVA-DECLA-10-20 §10", "quote": "aucune TVA n'est due sur les achats"}]
    )
    proposal = state["proposal"]
    assert proposal.citations == []
    assert ReviewReason.UNSUPPORTED_VAT_WITHOUT_CITATION in proposal.review_reasons
    assert any("quote not found" in d for d in proposal.review_details)


def test_citation_of_a_passage_that_was_not_returned_is_dropped() -> None:
    state = run([{"chunk_id": "BOI-TVA-CHAMP-20-50-20 §1", "quote": QUOTE}])
    proposal = state["proposal"]
    assert proposal.citations == []
    assert any("not retrieved" in d for d in proposal.review_details)


def test_version_newer_than_the_invoice_is_shown_but_does_not_support() -> None:
    state = run(
        [{"chunk_id": "BOI-TVA-DECLA-10-20 §10", "quote": QUOTE}], published=date(2026, 9, 1)
    )
    proposal = state["proposal"]
    assert len(proposal.citations) == 1  # shown to the reviewer
    assert ReviewReason.UNSUPPORTED_VAT_WITHOUT_CITATION in proposal.review_reasons
    assert any("after the invoice date" in d for d in proposal.review_details)


def test_tool_says_when_no_source_is_indexed() -> None:
    state = run([], indexed=False)
    [search] = [t for t in state["tool_calls"] if t.name == "search_tax_rules"]
    assert search.result["passages"] == []
    assert "No tax sources are indexed" in search.result["note"]


def test_tool_returns_passages_with_in_force_flag() -> None:
    state = run([], published=date(2026, 9, 1))
    [search] = [t for t in state["tool_calls"] if t.name == "search_tax_rules"]
    [returned] = search.result["passages"]
    assert returned["chunk_id"] == "BOI-TVA-DECLA-10-20 §10"
    assert returned["in_force_at_date"] is False
    assert QUOTE in returned["text"]
