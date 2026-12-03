"""Build a balanced journal entry from an invoice and the accounts chosen per line.

The model only chooses an expense account per line. Every amount here comes from the
invoice, computed in Python with Decimal. If anything is out of scope (CLAUDE.md
section 9) or the entry does not balance, no entry is returned: the invoice goes to review.
"""

from collections import defaultdict
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from app.accounting.chart import Chart
from app.schemas import EntryLine, Invoice, VatCategory, VatTreatment

CENT = Decimal("0.01")
ZERO = Decimal("0.00")

SUPPLIER_ACCOUNT = "401"
DEDUCTIBLE_VAT_ACCOUNT = "44566"
INTRA_EU_VAT_DUE_ACCOUNT = "4452"

# Self-assessed rate for intra-EU reverse charge. The supplier's invoice shows 0 %; the
# buyer applies the French rate of the goods or service. Only the standard rate is
# supported: the line goes to review anyway until RAG can cite the rule (milestone 3).
# 20 % is the standard rate (CGI art. 278, BOI-TVA-LIQ-20 §1).
# TO VERIFY: reduced-rate goods or services bought intra-EU need another rate (open question 12).
REVERSE_CHARGE_RATE = Decimal("20")

# EU member states (ISO 3166 alpha-2), France excluded: intra-EU means another member state.
# fmt: off
OTHER_EU_COUNTRIES = frozenset({
    "AT", "BE", "BG", "CY", "CZ", "DE", "DK", "EE", "ES", "FI", "GR", "HR", "HU",
    "IE", "IT", "LT", "LU", "LV", "MT", "NL", "PL", "PT", "RO", "SE", "SI", "SK",
})
# fmt: on


class OutOfScopeError(Exception):
    """The invoice needs a treatment the builder does not support yet."""


class UnbalancedEntryError(Exception):
    """Debit and credit differ: a bug or inconsistent invoice totals."""


@dataclass(frozen=True)
class BuiltEntry:
    lines: list[EntryLine]
    treatment: VatTreatment
    notes: list[str]


def vat_treatment(invoice: Invoice) -> VatTreatment:
    """Decide the VAT treatment from facts on the invoice. No model involved."""
    categories = {line.vat_category for line in invoice.lines}
    country = (invoice.supplier.country or "FR").upper()
    if (
        country == "FR"
        and categories <= {VatCategory.STANDARD, None}
        and all(line.vat_rate and line.vat_rate > 0 for line in invoice.lines)
    ):
        return VatTreatment.DOMESTIC
    if (
        country in OTHER_EU_COUNTRIES
        and categories <= {VatCategory.INTRA_EU_SUPPLY, VatCategory.REVERSE_CHARGE}
        and invoice.total_vat == 0
    ):
        return VatTreatment.INTRA_EU_REVERSE_CHARGE
    return VatTreatment.UNSUPPORTED


def _require(value: Decimal | None, name: str) -> Decimal:
    if value is None:
        raise OutOfScopeError(f"{name} is missing")
    return value


def build_entry(invoice: Invoice, line_accounts: list[str], chart: Chart) -> BuiltEntry:
    if len(line_accounts) != len(invoice.lines) or not invoice.lines:
        raise OutOfScopeError("one account per invoice line is required")
    if (invoice.currency or "").upper() != "EUR":
        raise OutOfScopeError(f"currency {invoice.currency!r}: only EUR is supported")

    notes: list[str] = []
    for number in line_accounts:
        account = chart.get(number)
        if account is None or not account.is_choosable:
            raise OutOfScopeError(f"account {number} is not an expense account of the chart")
        if account.kind == "fixed_asset":
            raise OutOfScopeError(f"account {number}: possible fixed asset")
        if account.vat_deduction == "restricted":
            raise OutOfScopeError(
                f"account {number}: VAT not (fully) deductible. {account.vat_note}"
            )

    treatment = vat_treatment(invoice)
    if treatment == VatTreatment.UNSUPPORTED:
        raise OutOfScopeError("VAT treatment not supported (only domestic and intra-EU)")

    total_net = _require(invoice.total_net, "total_net")
    total_vat = _require(invoice.total_vat, "total_vat")
    total_gross = _require(invoice.total_gross, "total_gross")

    expense_by_account: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for line, number in zip(invoice.lines, line_accounts, strict=True):
        expense_by_account[number] += _require(line.net_amount, "line net_amount")

    label = f"{invoice.supplier.name or 'Fournisseur'} {invoice.number or ''}".strip()
    lines = [
        EntryLine(account=number, label=label, debit=amount)
        for number, amount in sorted(expense_by_account.items())
    ]

    if treatment == VatTreatment.DOMESTIC:
        lines.append(
            EntryLine(account=DEDUCTIBLE_VAT_ACCOUNT, label=f"TVA {label}", debit=total_vat)
        )
        lines.append(EntryLine(account=SUPPLIER_ACCOUNT, label=label, credit=total_gross))
    else:
        # Reverse charge: two VAT amounts of the same value, one due and one deductible
        # (PCG, règlement ANC 2014-03, version 1er janvier 2026, art. 1214-44: "Un compte
        # spécifique 4452 « TVA due intracommunautaire » enregistre la TVA
        # intracommunautaire"; for reverse charge in general it names "un sous-compte du
        # compte 4457"). We use 4452 for both intra-EU goods (K) and services (AE), since
        # both are intra-EU VAT. Decision M4-1; always reviewed.
        self_vat = (total_net * REVERSE_CHARGE_RATE / 100).quantize(CENT, rounding=ROUND_HALF_UP)
        notes.append(f"VAT self-assessed at {REVERSE_CHARGE_RATE}% on {total_net}: {self_vat}")
        lines += [
            EntryLine(
                account=DEDUCTIBLE_VAT_ACCOUNT, label=f"TVA autoliquidée {label}", debit=self_vat
            ),
            EntryLine(account=INTRA_EU_VAT_DUE_ACCOUNT, label=f"TVA due {label}", credit=self_vat),
            EntryLine(account=SUPPLIER_ACCOUNT, label=label, credit=total_gross),
        ]

    debit = sum((line.debit for line in lines), ZERO)
    credit = sum((line.credit for line in lines), ZERO)
    if debit != credit:
        raise UnbalancedEntryError(f"debit {debit} != credit {credit}")
    return BuiltEntry(lines=lines, treatment=treatment, notes=notes)
