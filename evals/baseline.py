"""A baseline without a language model for the account choice (CLAUDE.md section 14).

What it replaces: only the model's step, choosing one account per line (with its
justification and citations). Everything else is the system's own code, run on the same
inputs, so the comparison measures what the model adds:

- accounts: the supplier's usual account when it has an approved history (the most used
  one, for every line); otherwise the best keyword match of the line description in the
  chart of accounts (`Chart.search`, the same search the model's tool uses); otherwise
  nothing, and the invoice goes to review;
- entry: `build_entry`, the same Python builder;
- routing: `review_reasons`, the same rules. The baseline has no citations, so a
  non-domestic VAT treatment always goes to review.

Extraction is not replaced: Factur-X needs no model, but text PDFs and scans do, and a
rule-based reader of free-form PDFs would be a different project. The baseline therefore
uses the invoice the system extracted, and its field accuracy is the system's.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal

from app.accounting.chart import Chart
from app.accounting.entry import OutOfScopeError, UnbalancedEntryError, build_entry, vat_treatment
from app.agent.routing import RoutingInput, review_reasons
from app.agent.tools import HistoryItem
from app.ingestion.extract import ExtractionOutcome
from app.schemas import CheckResult, EntryLine, Invoice, InvoiceStatus

NAME = "history + keyword rules, no LLM"


@dataclass
class BaselineResult:
    accounts: list[str]
    entry_lines: list[EntryLine]
    status: str
    review_reasons: list[str] = field(default_factory=list)


def choose_accounts(
    invoice: Invoice, history: Sequence[HistoryItem], chart: Chart
) -> list[str] | None:
    """One account per line, or None when a line has no candidate."""
    if history:
        usual = max(history, key=lambda h: h.times_used).account
        return [usual for _ in invoice.lines]
    accounts = []
    for line in invoice.lines:
        hits = chart.search(line.description or "")
        if not hits:
            return None
        accounts.append(hits[0].number)
    return accounts


def run_baseline(
    invoice: Invoice | None,
    extraction: ExtractionOutcome,
    checks: list[CheckResult],
    history: Sequence[HistoryItem],
    chart: Chart,
    gross_threshold: Decimal,
) -> BaselineResult:
    out_of_scope: list[str] = []
    if extraction.document_type != "invoice":
        out_of_scope.append(f"document type {extraction.document_type}: only invoices")
    accounts = choose_accounts(invoice, history, chart) if invoice and invoice.lines else None
    entry = None
    if invoice is not None and accounts is None:
        out_of_scope.append("no account found for every line")
    elif invoice is not None and accounts is not None and not out_of_scope:
        try:
            entry = build_entry(invoice, accounts, chart)
        except OutOfScopeError as exc:
            out_of_scope.append(str(exc))
        except UnbalancedEntryError as exc:
            out_of_scope.append(f"entry: {exc}")
    reasons = review_reasons(
        RoutingInput(
            extraction=extraction,
            invoice=invoice,
            checks=checks,
            history=list(history),
            proposed_accounts=accounts or [],
            treatment=entry.treatment if entry else (vat_treatment(invoice) if invoice else None),
            has_citations=False,
            entry_built=entry is not None,
            out_of_scope=out_of_scope,
            gross_threshold=gross_threshold,
        )
    )
    status = InvoiceStatus.NEEDS_REVIEW if reasons else InvoiceStatus.AUTO_APPROVED
    return BaselineResult(
        accounts=accounts or [],
        entry_lines=entry.lines if entry else [],
        status=status.value,
        review_reasons=[reason.value for reason, _ in reasons],
    )
