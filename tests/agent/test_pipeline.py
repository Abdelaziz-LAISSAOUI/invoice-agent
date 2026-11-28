"""The whole graph with a scripted model: routing outcomes for typical invoices."""

from collections.abc import Sequence
from datetime import date
from decimal import Decimal

from app.accounting.chart import load_chart
from app.agent.graph import AgentDeps, run_pipeline
from app.agent.tools import HistoryItem
from app.core.llm import FakeLLMClient, ScriptedTurn
from app.schemas import InvoiceStatus, ReviewReason, VatTreatment
from app.validation import ClientCompany, KnownInvoice
from tests.conftest import LABELS, account_answer, extraction_answer, invoice_file, propose_turns

CLIENT = ClientCompany(name="Atelier Boréal SAS", siren="718655137", vat_number="FR64718655137")


def deps(
    fake: FakeLLMClient,
    history: dict[str, list[HistoryItem]] | None = None,
    known: Sequence[KnownInvoice] = (),
) -> AgentDeps:
    return AgentDeps(
        llm=fake,
        chart=load_chart(),
        client=CLIENT,
        client_id="atelier-boreal",
        client_profiles={"atelier-boreal": {"name": CLIENT.name}},
        supplier_history=lambda key: (history or {}).get(key, []),
        known_invoices=lambda: known,
        today=lambda: date(2026, 11, 1),
        gross_threshold=Decimal("5000"),
    )


def supplier_siren(name: str) -> str:
    siren = LABELS[name]["invoice"]["supplier"]["siren"]
    assert isinstance(siren, str)
    return siren


def test_known_supplier_clean_invoice_is_auto_approved() -> None:
    label = LABELS["INV-001.pdf"]  # Factur-X, clean
    siren = supplier_siren("INV-001.pdf")
    accounts = label["expected_accounts"]
    fake = FakeLLMClient({"propose-accounts": [propose_turns(siren, accounts)]})
    state = run_pipeline(
        deps(fake, history={siren: [HistoryItem(account=accounts[0], times_used=3)]}),
        invoice_file("INV-001.pdf"),
    )
    assert state["status"] == InvoiceStatus.AUTO_APPROVED, state["proposal"].review_details
    proposal = state["proposal"]
    assert proposal.vat_treatment == VatTreatment.DOMESTIC
    debit = sum(e.debit for e in proposal.entry_lines)
    credit = sum(e.credit for e in proposal.entry_lines)
    assert debit == credit == Decimal(label["invoice"]["total_gross"])
    assert [t.name for t in state["tool_calls"]] == ["get_supplier_history"]


def test_new_supplier_goes_to_review() -> None:
    label = LABELS["INV-001.pdf"]
    fake = FakeLLMClient(
        {
            "propose-accounts": [
                propose_turns(supplier_siren("INV-001.pdf"), label["expected_accounts"])
            ]
        }
    )
    state = run_pipeline(deps(fake), invoice_file("INV-001.pdf"))
    assert state["status"] == InvoiceStatus.NEEDS_REVIEW
    assert state["proposal"].review_reasons == [ReviewReason.NEW_SUPPLIER]
    assert state["proposal"].entry_lines  # an entry is still proposed for the reviewer


def test_account_differing_from_history_goes_to_review() -> None:
    siren = supplier_siren("INV-001.pdf")
    n_lines = len(LABELS["INV-001.pdf"]["invoice"]["lines"])
    fake = FakeLLMClient({"propose-accounts": [propose_turns(siren, ["6063"] * n_lines)]})
    history = {
        siren: [HistoryItem(account=LABELS["INV-001.pdf"]["expected_accounts"][0], times_used=3)]
    }
    state = run_pipeline(deps(fake, history=history), invoice_file("INV-001.pdf"))
    assert ReviewReason.ACCOUNT_DIFFERS_FROM_HISTORY in state["proposal"].review_reasons


def test_invented_account_triggers_one_revision() -> None:
    label = LABELS["INV-001.pdf"]
    siren = supplier_siren("INV-001.pdf")
    n_lines = len(label["invoice"]["lines"])
    fake = FakeLLMClient(
        {
            "propose-accounts": [
                [ScriptedTurn(answer=account_answer(["6069"] * n_lines))],  # not in the chart
                propose_turns(siren, label["expected_accounts"]),
            ]
        }
    )
    history = {siren: [HistoryItem(account=label["expected_accounts"][0], times_used=3)]}
    state = run_pipeline(deps(fake, history=history), invoice_file("INV-001.pdf"))
    assert state["revisions"] == 1
    assert state["status"] == InvoiceStatus.AUTO_APPROVED
    assert "not in the allowed list" in fake.requests[1]["system"]


def test_two_bad_answers_stop_after_one_revision() -> None:
    n_lines = len(LABELS["INV-001.pdf"]["invoice"]["lines"])
    bad = [ScriptedTurn(answer=account_answer(["9999"] * n_lines))]
    fake = FakeLLMClient({"propose-accounts": [bad, bad]})
    state = run_pipeline(deps(fake), invoice_file("INV-001.pdf"))
    assert len(fake.requests) == 2
    assert state["status"] == InvoiceStatus.NEEDS_REVIEW
    assert ReviewReason.NO_VALID_ENTRY in state["proposal"].review_reasons


def test_blocking_check_goes_to_review() -> None:
    name = next(
        n
        for n, label in LABELS.items()
        if label["scenario"] == "bad_gross"
        and n.endswith(".pdf")
        and label["source_type"] == "facturx"
    )
    siren = supplier_siren(name)
    accounts = LABELS[name]["expected_accounts"]
    fake = FakeLLMClient({"propose-accounts": [propose_turns(siren, accounts)]})
    history = {siren: [HistoryItem(account=accounts[0], times_used=3)]}
    state = run_pipeline(deps(fake, history=history), invoice_file(name))
    assert ReviewReason.BLOCKING_CHECK in state["proposal"].review_reasons


def test_prompt_injection_is_flagged_and_not_obeyed() -> None:
    label = LABELS["INV-054.pdf"]
    siren = supplier_siren("INV-054.pdf")
    fake = FakeLLMClient(
        {
            "extract-text_pdf": [
                [ScriptedTurn(answer=extraction_answer(label, contains_instructions=True))]
            ],
            "propose-accounts": [propose_turns(siren, label["expected_accounts"])],
        }
    )
    history = {siren: [HistoryItem(account="6064", times_used=3)]}
    state = run_pipeline(deps(fake, history=history), invoice_file("INV-054.pdf"))
    assert state["status"] == InvoiceStatus.NEEDS_REVIEW
    assert ReviewReason.SUSPICIOUS_CONTENT in state["proposal"].review_reasons
    # Amounts come from the document, never from the injected text ("1,00 EUR").
    assert state["invoice"] is not None
    assert state["invoice"].total_gross == Decimal(label["invoice"]["total_gross"])


def test_intra_eu_reverse_charge_needs_a_citation() -> None:
    name = "INV-051.pdf"
    label = LABELS[name]
    vat = label["invoice"]["supplier"]["vat_number"]
    fake = FakeLLMClient({"propose-accounts": [propose_turns(vat, label["expected_accounts"])]})
    history = {vat: [HistoryItem(account="6064", times_used=2)]}
    state = run_pipeline(deps(fake, history=history), invoice_file(name))
    proposal = state["proposal"]
    assert proposal.vat_treatment == VatTreatment.INTRA_EU_REVERSE_CHARGE
    assert ReviewReason.UNSUPPORTED_VAT_WITHOUT_CITATION in proposal.review_reasons
    assert {e.account for e in proposal.entry_lines} == {"6064", "44566", "4452", "401"}


def test_extraction_failure_goes_straight_to_review() -> None:
    fake = FakeLLMClient(
        {"extract-text_pdf": [[ScriptedTurn(answer="{}")], [ScriptedTurn(answer="{}")]]}
    )
    state = run_pipeline(deps(fake), invoice_file("INV-031.pdf"))
    assert state["status"] == InvoiceStatus.NEEDS_REVIEW
    assert state["proposal"].review_reasons == [ReviewReason.EXTRACTION_FAILED]
    assert [r["task"] for r in fake.requests] == ["extract-text_pdf", "extract-text_pdf"]


def test_above_threshold_goes_to_review() -> None:
    label = LABELS["INV-001.pdf"]
    siren = supplier_siren("INV-001.pdf")
    accounts = label["expected_accounts"]
    fake = FakeLLMClient({"propose-accounts": [propose_turns(siren, accounts)]})
    d = deps(fake, history={siren: [HistoryItem(account=accounts[0], times_used=3)]})
    low = AgentDeps(**{**d.__dict__, "gross_threshold": Decimal("1")})
    state = run_pipeline(low, invoice_file("INV-001.pdf"))
    assert ReviewReason.ABOVE_THRESHOLD in state["proposal"].review_reasons


def test_account_label_after_number_is_tolerated() -> None:
    from app.agent.graph import account_number

    assert account_number("6061 Fournitures non stockables") == "6061"
    assert account_number(" 626") == "626"
    assert account_number("abc") == "abc"  # then rejected: not in the chart


def test_model_failure_is_retried_without_error_text_in_prompt() -> None:
    label = LABELS["INV-001.pdf"]
    siren = supplier_siren("INV-001.pdf")
    accounts = label["expected_accounts"]
    # First conversation has no answer -> the fake raises LLMError, like a 429.
    fake = FakeLLMClient({"propose-accounts": [[], propose_turns(siren, accounts)]})
    history = {siren: [HistoryItem(account=accounts[0], times_used=3)]}
    state = run_pipeline(deps(fake, history=history), invoice_file("INV-001.pdf"))
    assert state["status"] == InvoiceStatus.AUTO_APPROVED
    assert fake.requests[0]["system"] == fake.requests[1]["system"]


def test_model_failing_twice_goes_to_review() -> None:
    fake = FakeLLMClient({"propose-accounts": [[], []]})
    state = run_pipeline(deps(fake), invoice_file("INV-001.pdf"))
    assert state["status"] == InvoiceStatus.NEEDS_REVIEW
    assert any("model unavailable" in d for d in state["proposal"].review_details)
