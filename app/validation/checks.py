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

from app.schemas import CheckCode, CheckResult, Invoice, Party, Severity, VatCategory
from app.validation.identifiers import (
    french_vat_key,
    normalize_identifier,
    siren_is_valid,
    siret_is_valid,
)

TOLERANCE = Decimal("0.02")
CENT = Decimal("0.01")

# Rates for metropolitan France, in percent. Verified 2026-12-03 against BOFiP (open data,
# indexed in data/rag): BOI-TVA-LIQ-10 §1 (five main rates: normal, two reduced, particular,
# zero), BOI-TVA-LIQ-20 §1 (20 %, CGI art. 278), BOI-TVA-LIQ-30 §1 (5.5 % for CGI art.
# 278-0 bis, other reduced-rate items at 10 %), BOI-TVA-LIQ-40 §1 (2.10 % is the only
# particular rate in mainland France). Same rates in the law: CGI arts. 278, 278 bis,
# 278-0 bis, 281 octies until 31 Dec 2026, then CIBS art. L213-151 from 1 Jan 2027
# (ordonnance 2025-1247), read on Légifrance 2026-12-03. Corsica and overseas
# departments have other rates (BOI-TVA-GEO) and are out of scope.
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
    return {rate: _vat_of(base, rate) for rate, base in bases.items()}


def _vat_of(base: Decimal, rate: Decimal) -> Decimal:
    return (base * rate / 100).quantize(CENT, rounding=ROUND_HALF_UP)


def check_vat_calc(invoice: Invoice, context: CheckContext) -> list[CheckResult]:
    """Check VAT for each rate, using the invoice's VAT breakdown when it has one.

    With a breakdown (BOFiP §300, per-rate totals), three things are checked:
    each row's VAT = base x rate, each row's base = the lines at that rate, and the rows
    add up to total_vat. Without one, only the sum over rates is compared (decisions M1-4).
    """
    code = CheckCode.VAT_CALC
    if (
        not invoice.lines
        or invoice.total_vat is None
        or any(line.vat_rate is None or line.net_amount is None for line in invoice.lines)
    ):
        return _skipped(code, "line rates, line amounts or total_vat missing")

    by_rate = expected_vat_by_rate(invoice)
    if not invoice.vat_breakdown:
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
        return [_result(code, Severity.INFO, "no VAT breakdown; checked the total only")]

    results = []
    line_bases: dict[Decimal, Decimal] = defaultdict(Decimal)
    for line in invoice.lines:
        assert line.vat_rate is not None and line.net_amount is not None
        line_bases[line.vat_rate] += line.net_amount

    seen_rates = set()
    for row in invoice.vat_breakdown:
        if row.rate is None or row.base is None or row.vat is None:
            results.append(_result(code, Severity.BLOCKING, "VAT breakdown row is incomplete"))
            continue
        seen_rates.add(row.rate)
        if abs(_vat_of(row.base, row.rate) - row.vat) > TOLERANCE:
            results.append(
                _result(
                    code,
                    Severity.BLOCKING,
                    f"{row.rate}%: VAT {row.vat} != base {row.base} x rate "
                    f"= {_vat_of(row.base, row.rate)}",
                )
            )
        if abs(line_bases.get(row.rate, Decimal(0)) - row.base) > TOLERANCE:
            results.append(
                _result(
                    code,
                    Severity.BLOCKING,
                    f"{row.rate}%: base {row.base} != sum of lines at that rate "
                    f"{line_bases.get(row.rate, Decimal(0))}",
                )
            )
    for rate in sorted(set(line_bases) - seen_rates):
        results.append(
            _result(code, Severity.BLOCKING, f"lines at {rate}% have no VAT breakdown row")
        )

    breakdown_vat = sum(
        (row.vat for row in invoice.vat_breakdown if row.vat is not None), Decimal(0)
    )
    if abs(breakdown_vat - invoice.total_vat) > TOLERANCE:
        results.append(
            _result(
                code,
                Severity.BLOCKING,
                f"VAT breakdown sums to {breakdown_vat} != total_vat {invoice.total_vat}",
            )
        )
    return results


# --- VAT_RATE ------------------------------------------------------------------------


# EN 16931 business rules: standard rate must be > 0 (BR-S-05); these categories must
# have a 0 rate (BR-Z-05, BR-E-05, BR-AE-05, BR-IC-05, BR-G-05).
# TO VERIFY: rule numbers against the EN 16931-1 text.
_ZERO_RATE_CATEGORIES = frozenset(
    {
        VatCategory.ZERO_RATED,
        VatCategory.EXEMPT,
        VatCategory.REVERSE_CHARGE,
        VatCategory.INTRA_EU_SUPPLY,
        VatCategory.EXPORT,
    }
)


def check_vat_rate(invoice: Invoice, context: CheckContext) -> list[CheckResult]:
    code = CheckCode.VAT_RATE
    results = []
    for i, line in enumerate(invoice.lines, start=1):
        rate, category = line.vat_rate, line.vat_category
        if rate is not None and rate not in PLAUSIBLE_VAT_RATES:
            results.append(
                _result(
                    code,
                    Severity.WARNING,
                    f"line {i}: rate {rate}% is unusual for metropolitan France",
                )
            )
        if rate is None or category is None:
            continue
        if category == VatCategory.STANDARD and rate == 0:
            results.append(_result(code, Severity.BLOCKING, f"line {i}: category S with a 0% rate"))
        elif category in _ZERO_RATE_CATEGORIES and rate != 0:
            results.append(
                _result(
                    code,
                    Severity.BLOCKING,
                    f"line {i}: category {category.value} must have a 0% rate, not {rate}%",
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

# Tax mentions, verified against BOI-TVA-DECLA-30-20-20-10 (in force, valid from
# 2013-10-18), which comments CGI ann. II art. 242 nonies A, I. Paragraph numbers in comments.
_TAX_HEADER: tuple[tuple[str, Callable[[Invoice], object]], ...] = (
    ("number", lambda i: i.number),  # §70, 7°
    ("issue_date", lambda i: i.issue_date),  # §140, 6°
    ("supplier.name", lambda i: i.supplier.name),  # §10, 1°
    ("supplier.address", lambda i: i.supplier.address),  # §10, 1°
    # §30, 2°. §40: a taxpayer with no VAT number (only exempt operations) is excused.
    # Not modelled: such suppliers are rare in purchases and go to review anyway.
    ("supplier.vat_number", lambda i: i.supplier.vat_number),
    ("buyer.name", lambda i: i.buyer.name),  # §10, 1°
    ("buyer.address", lambda i: i.buyer.address),  # §10, 1°
    ("total_net", lambda i: i.total_net),  # §300, 11°: total HT per rate
    ("total_vat", lambda i: i.total_vat),  # §300, 11°: VAT to pay
)
# §180 quantity, §190 precise description, §210 unit price HT, §260 rate (8°).
_TAX_LINE = ("description", "quantity", "unit_price", "vat_rate")

# Commercial-law mentions, not covered by the BOI above.
# Verified on Légifrance 2026-12-03: Code de commerce L441-9 I ("La facture mentionne la
# date à laquelle le règlement doit intervenir", also in the version in force from
# 2027-01-01) and R123-237 1° (registered companies show their SIREN on invoices).
_COMMERCIAL_HEADER: tuple[tuple[str, Callable[[Invoice], object]], ...] = (
    ("due_date", lambda i: i.due_date),
    ("supplier.siren", lambda i: i.supplier.siren),
)

# Not legal mentions, but the pipeline cannot build an entry without them.
_PIPELINE_HEADER: tuple[tuple[str, Callable[[Invoice], object]], ...] = (
    ("currency", lambda i: i.currency),
    ("total_gross", lambda i: i.total_gross),
)
_PIPELINE_LINE = ("net_amount",)

# Not modelled yet (see docs/open_questions.md): date of the operation when it differs
# from the invoice date (§160), discounts (§240, §480), exemption reference (§490),
# "Autoliquidation" mention (§520), the 150 EUR HT simplification
# (BOI-TVA-DECLA-30-20-20-20), and the mentions added by the e-invoicing reform.


def _missing(
    invoice: Invoice,
    header: tuple[tuple[str, Callable[[Invoice], object]], ...],
    line_fields: tuple[str, ...],
) -> list[str]:
    missing = [name for name, get in header if get(invoice) in (None, "")]
    for i, line in enumerate(invoice.lines, start=1):
        missing += [f"lines[{i}].{f}" for f in line_fields if getattr(line, f) in (None, "")]
    return missing


def _is_french(party: Party) -> bool:
    return party.country in (None, "", "FR")


def check_mandatory(invoice: Invoice, context: CheckContext) -> list[CheckResult]:
    code = CheckCode.MANDATORY
    commercial = _missing(invoice, _COMMERCIAL_HEADER, ())
    if not _is_french(invoice.supplier):
        # The SIREN is a French register number; a supplier established elsewhere has none.
        commercial = [f for f in commercial if f != "supplier.siren"]
    groups = (
        ("tax mentions (BOI-TVA-DECLA-30-20-20-10)", _missing(invoice, _TAX_HEADER, _TAX_LINE)),
        ("commercial mentions", commercial),
        ("data needed for the entry", _missing(invoice, _PIPELINE_HEADER, _PIPELINE_LINE)),
    )
    results = [
        _result(code, Severity.BLOCKING, f"missing {label}: {', '.join(fields)}")
        for label, fields in groups
        if fields
    ]
    if not invoice.lines:
        results.append(_result(code, Severity.BLOCKING, "missing: lines"))
    if not invoice.buyer.siren:
        # Mandatory for invoices issued from 1 Sept 2026 by large companies and ETI, and
        # from 1 Sept 2027 by PME and micro-enterprises (CGI ann. II art. 242 nonies A;
        # décret 2022-1299 art. 3 as amended by décret 2024-266). The supplier's size is
        # not on the invoice, so this stays a warning (routes to review). See
        # docs/open_questions.md #5.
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
