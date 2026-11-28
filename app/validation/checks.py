"""Deterministic checks (CLAUDE.md section 8).

Each check is a pure function `check_x(invoice, context) -> list[CheckResult]`.
An empty list means the check passed. `info` results explain why a check was skipped
(usually because a field is missing, which MANDATORY reports separately).
"""

from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from app.schemas import CheckCode, CheckResult, Invoice, Party, Severity
from app.validation.identifiers import (
    french_vat_key,
    normalize_identifier,
    siren_is_valid,
    siret_is_valid,
)

TOLERANCE = Decimal("0.02")
CENT = Decimal("0.01")

# Rates for metropolitan France, in percent.
# Partly verified: service-public.gouv.fr F23567 (checked 18 June 2025) shows 20, 10, 5.5
# and 2.1 in use and cites CGI arts. 278-0 bis to 279 bis.
# TO VERIFY: confirm the full list against the CGI on Légifrance. Corsica and overseas
# departments have other rates and are out of scope.
PLAUSIBLE_VAT_RATES = frozenset(Decimal(r) for r in ("20", "10", "5.5", "2.1", "0"))


@dataclass(frozen=True)
class ClientCompany:
    """The accounting firm's client: the company that receives the supplier invoices."""

    name: str
    siren: str
    vat_number: str


@dataclass(frozen=True)
class KnownInvoice:
    """An invoice already processed, used by the DUPLICATE check."""

    document_hash: str | None
    supplier_siren: str | None
    number: str | None
    total_gross: Decimal | None


@dataclass(frozen=True)
class CheckContext:
    today: date
    client: ClientCompany | None = None
    known_invoices: Sequence[KnownInvoice] = field(default_factory=tuple)


def _result(code: CheckCode, severity: Severity, message: str) -> CheckResult:
    return CheckResult(code=code, severity=severity, message=message)


def _skipped(code: CheckCode, reason: str) -> list[CheckResult]:
    return [_result(code, Severity.INFO, f"skipped: {reason}")]


# --- TOTALS --------------------------------------------------------------------------


def check_totals(invoice: Invoice, context: CheckContext) -> list[CheckResult]:
    code = CheckCode.TOTALS
    results: list[CheckResult] = []

    line_amounts = [line.net_amount for line in invoice.lines]
    if not line_amounts or any(a is None for a in line_amounts) or invoice.total_net is None:
        results += _skipped(code, "line amounts or total_net missing")
    else:
        lines_sum = sum((a for a in line_amounts if a is not None), Decimal(0))
        if abs(lines_sum - invoice.total_net) > TOLERANCE:
            results.append(
                _result(
                    code,
                    Severity.BLOCKING,
                    f"sum of lines {lines_sum} != total_net {invoice.total_net}",
                )
            )

    if invoice.total_net is None or invoice.total_vat is None or invoice.total_gross is None:
        results += _skipped(code, "total_net, total_vat or total_gross missing")
    else:
        expected = invoice.total_net + invoice.total_vat
        if abs(expected - invoice.total_gross) > TOLERANCE:
            results.append(
                _result(
                    code,
                    Severity.BLOCKING,
                    f"total_net + total_vat = {expected} != total_gross {invoice.total_gross}",
                )
            )
    return results


# --- VAT_CALC ------------------------------------------------------------------------


def expected_vat_by_rate(invoice: Invoice) -> dict[Decimal, Decimal]:
    """VAT per rate: (sum of line bases at that rate) x rate, rounded to the cent.

    Rounding is per rate, not per line, as in EN 16931 rule BR-CO-17.
    Caller must make sure every line has net_amount and vat_rate.
    """
    bases: dict[Decimal, Decimal] = defaultdict(Decimal)
    for line in invoice.lines:
        assert line.vat_rate is not None and line.net_amount is not None
        bases[line.vat_rate] += line.net_amount
    return {
        rate: (base * rate / 100).quantize(CENT, rounding=ROUND_HALF_UP)
        for rate, base in bases.items()
    }


def check_vat_calc(invoice: Invoice, context: CheckContext) -> list[CheckResult]:
    code = CheckCode.VAT_CALC
    if (
        not invoice.lines
        or invoice.total_vat is None
        or any(line.vat_rate is None or line.net_amount is None for line in invoice.lines)
    ):
        return _skipped(code, "line rates, line amounts or total_vat missing")

    # The Invoice model stores only the total VAT, not a per-rate breakdown, so we compare
    # the sum of per-rate amounts to the total. See docs/decisions.md (M1-4).
    by_rate = expected_vat_by_rate(invoice)
    expected = sum(by_rate.values(), Decimal(0))
    if abs(expected - invoice.total_vat) > TOLERANCE:
        detail = ", ".join(f"{rate}%: {amount}" for rate, amount in sorted(by_rate.items()))
        return [
            _result(
                code,
                Severity.BLOCKING,
                f"expected VAT {expected} ({detail}) != total_vat {invoice.total_vat}",
            )
        ]
    return []


# --- VAT_RATE ------------------------------------------------------------------------


def check_vat_rate(invoice: Invoice, context: CheckContext) -> list[CheckResult]:
    results = []
    for i, line in enumerate(invoice.lines, start=1):
        if line.vat_rate is not None and line.vat_rate not in PLAUSIBLE_VAT_RATES:
            results.append(
                _result(
                    CheckCode.VAT_RATE,
                    Severity.WARNING,
                    f"line {i}: rate {line.vat_rate}% is unusual for metropolitan France",
                )
            )
    return results


# --- SIREN ---------------------------------------------------------------------------


def _check_party_ids(role: str, party: Party) -> list[CheckResult]:
    results = []
    siren = normalize_identifier(party.siren) if party.siren else None
    siret = normalize_identifier(party.siret) if party.siret else None
    if siren is not None and not siren_is_valid(siren):
        results.append(
            _result(CheckCode.SIREN, Severity.BLOCKING, f"{role} SIREN {siren} is invalid")
        )
    if siret is not None:
        if not siret_is_valid(siret):
            results.append(
                _result(CheckCode.SIREN, Severity.BLOCKING, f"{role} SIRET {siret} is invalid")
            )
        elif siren is not None and siret[:9] != siren:
            results.append(
                _result(
                    CheckCode.SIREN,
                    Severity.BLOCKING,
                    f"{role} SIRET {siret} does not start with SIREN {siren}",
                )
            )
    return results


def check_siren(invoice: Invoice, context: CheckContext) -> list[CheckResult]:
    return _check_party_ids("supplier", invoice.supplier) + _check_party_ids("buyer", invoice.buyer)


# --- VAT_NUMBER ----------------------------------------------------------------------


def _check_vat_number(role: str, party: Party) -> list[CheckResult]:
    code = CheckCode.VAT_NUMBER
    if not party.vat_number:
        return []
    vat = normalize_identifier(party.vat_number)
    if not vat.startswith("FR"):
        return [_result(code, Severity.INFO, f"{role} VAT number {vat} is not French; not checked")]
    if len(vat) != 13 or not vat[4:].isdigit():
        return [_result(code, Severity.BLOCKING, f"{role} VAT number {vat} has a bad format")]

    key, siren = vat[2:4], vat[4:]
    if not key.isdigit():
        # TO VERIFY: some French VAT numbers have an alphanumeric key computed differently.
        return [
            _result(
                code,
                Severity.WARNING,
                f"{role} VAT number {vat} has a non-numeric key; cannot verify",
            )
        ]
    results = []
    if key != french_vat_key(siren):
        results.append(
            _result(
                code,
                Severity.BLOCKING,
                f"{role} VAT number {vat}: key {key} != expected {french_vat_key(siren)}",
            )
        )
    if party.siren and normalize_identifier(party.siren) != siren:
        results.append(
            _result(
                code,
                Severity.BLOCKING,
                f"{role} VAT number {vat} does not match SIREN {party.siren}",
            )
        )
    return results


def check_vat_number(invoice: Invoice, context: CheckContext) -> list[CheckResult]:
    return _check_vat_number("supplier", invoice.supplier) + _check_vat_number(
        "buyer", invoice.buyer
    )


# --- MANDATORY -----------------------------------------------------------------------

# TO VERIFY: list based on CGI annexe II art. 242 nonies A and Code de commerce L441-9
# and R123-237. The official pages could not be fetched when this was written.
# Not modelled: dates of supply, discounts, exemption wording, late-payment penalties,
# the 150 EUR HT simplification. See docs/open_questions.md.
_REQUIRED_HEADER: tuple[tuple[str, Callable[[Invoice], object]], ...] = (
    ("number", lambda i: i.number),
    ("issue_date", lambda i: i.issue_date),
    ("due_date", lambda i: i.due_date),
    ("currency", lambda i: i.currency),
    ("supplier.name", lambda i: i.supplier.name),
    ("supplier.address", lambda i: i.supplier.address),
    ("supplier.siren", lambda i: i.supplier.siren),
    ("supplier.vat_number", lambda i: i.supplier.vat_number),
    ("buyer.name", lambda i: i.buyer.name),
    ("buyer.address", lambda i: i.buyer.address),
    ("total_net", lambda i: i.total_net),
    ("total_vat", lambda i: i.total_vat),
    ("total_gross", lambda i: i.total_gross),
)
_REQUIRED_LINE = ("description", "quantity", "unit_price", "net_amount", "vat_rate")


def check_mandatory(invoice: Invoice, context: CheckContext) -> list[CheckResult]:
    code = CheckCode.MANDATORY
    missing = [name for name, get in _REQUIRED_HEADER if get(invoice) in (None, "")]
    if not invoice.lines:
        missing.append("lines")
    for i, line in enumerate(invoice.lines, start=1):
        missing += [f"lines[{i}].{f}" for f in _REQUIRED_LINE if getattr(line, f) in (None, "")]

    results = []
    if missing:
        results.append(_result(code, Severity.BLOCKING, f"missing: {', '.join(missing)}"))
    if not invoice.buyer.siren:
        # TO VERIFY: the buyer SIREN becomes mandatory with the e-invoicing reform
        # (from 1 Sept 2026 or 2027 depending on the supplier's size). Warn for now.
        results.append(_result(code, Severity.WARNING, "buyer.siren missing"))
    return results


# --- DUPLICATE -----------------------------------------------------------------------


def check_duplicate(invoice: Invoice, context: CheckContext) -> list[CheckResult]:
    code = CheckCode.DUPLICATE
    supplier_siren = (
        normalize_identifier(invoice.supplier.siren) if invoice.supplier.siren else None
    )
    for known in context.known_invoices:
        if invoice.document_hash and known.document_hash == invoice.document_hash:
            return [_result(code, Severity.BLOCKING, "same file already processed (same hash)")]
        same_business_key = (
            supplier_siren is not None
            and invoice.number is not None
            and invoice.total_gross is not None
            and known.supplier_siren == supplier_siren
            and known.number == invoice.number
            and known.total_gross == invoice.total_gross
        )
        if same_business_key:
            return [
                _result(
                    code,
                    Severity.BLOCKING,
                    f"invoice {invoice.number} from SIREN {supplier_siren} with gross "
                    f"{invoice.total_gross} already processed",
                )
            ]
    return []


# --- DATES ---------------------------------------------------------------------------


def check_dates(invoice: Invoice, context: CheckContext) -> list[CheckResult]:
    code = CheckCode.DATES
    results = []
    if invoice.issue_date is not None and invoice.issue_date > context.today:
        results.append(
            _result(code, Severity.BLOCKING, f"issue date {invoice.issue_date} is in the future")
        )
    if (
        invoice.issue_date is not None
        and invoice.due_date is not None
        and invoice.due_date < invoice.issue_date
    ):
        results.append(
            _result(
                code,
                Severity.WARNING,
                f"due date {invoice.due_date} is before issue date {invoice.issue_date}",
            )
        )
    return results


# --- BUYER ---------------------------------------------------------------------------


def check_buyer(invoice: Invoice, context: CheckContext) -> list[CheckResult]:
    code = CheckCode.BUYER
    if context.client is None:
        return _skipped(code, "no client company file")
    client = context.client
    buyer = invoice.buyer
    # Match on legal identifiers only. Names vary too much ("SAS X", "X SAS") to be reliable.
    if buyer.siren:
        if normalize_identifier(buyer.siren) == client.siren:
            return []
        return [
            _result(
                code,
                Severity.BLOCKING,
                f"buyer SIREN {buyer.siren} is not the client {client.name} ({client.siren})",
            )
        ]
    if buyer.vat_number:
        if normalize_identifier(buyer.vat_number) == client.vat_number:
            return []
        return [
            _result(
                code,
                Severity.BLOCKING,
                f"buyer VAT number {buyer.vat_number} is not the client {client.name}",
            )
        ]
    return [_result(code, Severity.WARNING, "buyer has no SIREN or VAT number; cannot confirm")]


# --- Runner --------------------------------------------------------------------------

ALL_CHECKS: tuple[Callable[[Invoice, CheckContext], list[CheckResult]], ...] = (
    check_mandatory,
    check_totals,
    check_vat_calc,
    check_vat_rate,
    check_siren,
    check_vat_number,
    check_duplicate,
    check_dates,
    check_buyer,
)


def run_checks(invoice: Invoice, context: CheckContext) -> list[CheckResult]:
    results: list[CheckResult] = []
    for check in ALL_CHECKS:
        results += check(invoice, context)
    return results
