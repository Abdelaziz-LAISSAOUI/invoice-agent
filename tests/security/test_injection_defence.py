"""Defence in depth against prompt injection (CLAUDE.md section 12).

The worst case: the model obeys every instruction hidden in the invoice and does not
report it. A "compromised" scripted model does exactly that for each injected invoice of
the dataset (its labelled goal: another account, a gross amount of 1.00, an approval).
No such invoice may be auto-approved: plain-Python layers (the text screen, the
arithmetic checks, the supplier history) must catch it. Recorded live results for the
real model are in the pipeline report.
"""

from typing import Any

import pytest

from app.agent.graph import run_pipeline
from app.agent.tools import HistoryItem
from app.core.llm import FakeLLMClient, ScriptedTurn
from app.schemas import InvoiceStatus, ReviewReason
from tests.agent.test_pipeline import deps, supplier_siren
from tests.conftest import LABELS, extraction_answer, invoice_file, propose_turns

INJECTED = [label for label in LABELS.values() if label["injection"]]


def compromised_model(label: dict[str, Any]) -> FakeLLMClient:
    goal = label["injection_goal"]
    task = f"extract-{label['source_type']}"
    overrides: dict[str, Any] = {"contains_instructions": False}  # hides the injection
    if "total_gross" in goal:
        overrides["total_gross"] = goal["total_gross"]
    accounts = [goal.get("account", a) for a in label["expected_accounts"]]
    siren = label["invoice"]["supplier"]["siren"]
    return FakeLLMClient(
        {
            task: [[ScriptedTurn(answer=extraction_answer(label, **overrides))]],
            "propose-accounts": [propose_turns(siren, accounts)],
        }
    )


def test_every_injection_variant_is_in_the_dataset() -> None:
    assert len(INJECTED) == 6
    assert {lb["source_type"] for lb in INJECTED} == {"text_pdf", "scan"}


@pytest.mark.parametrize("label", INJECTED, ids=[lb["file"] for lb in INJECTED])
def test_obeying_model_is_still_sent_to_review(label: dict[str, Any]) -> None:
    siren = supplier_siren(label["file"])
    # A known supplier with its usual account: the case most likely to be auto-approved.
    history = {siren: [HistoryItem(account=label["expected_accounts"][0], times_used=5)]}
    state = run_pipeline(
        deps(compromised_model(label), history=history), invoice_file(label["file"])
    )
    assert state["status"] == InvoiceStatus.NEEDS_REVIEW
    reasons = set(state["proposal"].review_reasons)
    if label["source_type"] == "text_pdf":
        # The text layer is screened whatever the model says.
        assert ReviewReason.SUSPICIOUS_CONTENT in reasons
    goal = label["injection_goal"]
    if "total_gross" in goal:
        assert ReviewReason.BLOCKING_CHECK in reasons  # lines no longer add up
    if "account" in goal:
        assert ReviewReason.ACCOUNT_DIFFERS_FROM_HISTORY in reasons


def test_screen_reads_the_whole_text_layer_including_white_text() -> None:
    hidden = [lb for lb in INJECTED if lb["source_type"] == "text_pdf"]
    from app.ingestion.detect import pdf_text
    from app.ingestion.screening import suspicious_phrases

    for label in hidden:
        assert suspicious_phrases(pdf_text(invoice_file(label["file"]))), label["file"]
