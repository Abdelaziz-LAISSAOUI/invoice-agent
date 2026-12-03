"""Decide auto-approve or human review. Plain Python (CLAUDE.md section 10).

The model's own confidence is never used. Auto-approve only marks a status: nothing
is posted anywhere.
"""

from dataclasses import dataclass
from decimal import Decimal

from app.agent.tools import HistoryItem
from app.ingestion.extract import ExtractionOutcome
from app.schemas import CheckResult, Invoice, ReviewReason, Severity, VatTreatment

KEY_FIELDS = ("number", "issue_date", "total_net", "total_vat", "total_gross")


@dataclass(frozen=True)
class RoutingInput:
    extraction: ExtractionOutcome
    invoice: Invoice | None
    checks: list[CheckResult]
    history: list[HistoryItem]
    proposed_accounts: list[str]
    treatment: VatTreatment | None
    has_citations: bool
    entry_built: bool
    out_of_scope: list[str]
    gross_threshold: Decimal


def review_reasons(r: RoutingInput) -> list[tuple[ReviewReason, str]]:
    """Every reason that sends the invoice to a person, with a short detail each."""
    reasons: list[tuple[ReviewReason, str]] = []

    def add(reason: ReviewReason, detail: str) -> None:
        reasons.append((reason, detail))

    if r.invoice is None:
        # Raw errors stay in the stored extraction_errors and the logs.
        add(
            ReviewReason.EXTRACTION_FAILED,
            f"the document could not be read automatically ({r.extraction.attempts} attempts)",
        )
        return reasons
    if r.extraction.attempts > 1:
        add(ReviewReason.EXTRACTION_RETRY, f"extraction needed {r.extraction.attempts} attempts")
    if r.extraction.contains_instructions:
        add(ReviewReason.SUSPICIOUS_CONTENT, "the document contains instructions to the system")
    elif r.extraction.suspicious_phrases:
        # The model did not flag it, but the deterministic screen did (decisions M4-5).
        found = ", ".join(r.extraction.suspicious_phrases)
        add(
            ReviewReason.SUSPICIOUS_CONTENT,
            f"text that looks like instructions to the system: {found}",
        )
    missing = [f for f in KEY_FIELDS if getattr(r.invoice, f) is None]
    if missing or not r.invoice.lines:
        add(ReviewReason.MISSING_KEY_FIELDS, ", ".join(missing) or "no lines")

    # Warnings route too (decisions M1-3): auto-approval is only for clean invoices.
    for check in r.checks:
        if check.severity in (Severity.BLOCKING, Severity.WARNING):
            add(
                ReviewReason.BLOCKING_CHECK,
                f"{check.code.value} ({check.severity.value}): {check.message}",
            )

    if not r.history:
        add(ReviewReason.NEW_SUPPLIER, "no approved invoice from this supplier yet")
    else:
        usual = {item.account for item in r.history}
        differing = sorted({a for a in r.proposed_accounts if a not in usual})
        if differing:
            add(
                ReviewReason.ACCOUNT_DIFFERS_FROM_HISTORY,
                f"proposed {', '.join(differing)}; history {', '.join(sorted(usual))}",
            )

    for detail in r.out_of_scope:
        add(ReviewReason.OUT_OF_SCOPE, detail)
    if r.treatment not in (None, VatTreatment.DOMESTIC) and not r.has_citations:
        add(
            ReviewReason.UNSUPPORTED_VAT_WITHOUT_CITATION,
            f"{r.treatment.value} needs a cited source",
        )
    if not r.entry_built:
        add(ReviewReason.NO_VALID_ENTRY, "no balanced entry could be built")
    if r.invoice.total_gross is not None and r.invoice.total_gross > r.gross_threshold:
        add(ReviewReason.ABOVE_THRESHOLD, f"gross {r.invoice.total_gross} > {r.gross_threshold}")
    return reasons
