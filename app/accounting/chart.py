"""Load the chart of accounts (data/reference/chart_of_accounts.csv)."""

import csv
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

CHART_PATH = Path(__file__).resolve().parents[2] / "data" / "reference" / "chart_of_accounts.csv"


@dataclass(frozen=True)
class Account:
    number: str
    label: str
    # supplier, vat_due, vat_deductible, vat_deductible_fixed_asset, expense, fixed_asset
    kind: str
    usage_hint: str
    vat_deduction: str  # "normal", "restricted" or "" for non-expense accounts
    vat_note: str

    @property
    def is_choosable(self) -> bool:
        """Accounts the model may pick for an invoice line."""
        return self.kind in ("expense", "fixed_asset")


@dataclass(frozen=True)
class Chart:
    accounts: dict[str, Account]

    def get(self, number: str) -> Account | None:
        return self.accounts.get(number)

    def choosable(self) -> list[Account]:
        return [a for a in self.accounts.values() if a.is_choosable]

    def search(self, query: str, limit: int = 5) -> list[Account]:
        """Keyword search over label and hint. Simple on purpose: the list is short."""
        words = [w for w in query.lower().split() if len(w) > 2]
        scored = []
        for account in self.choosable():
            text = f"{account.number} {account.label} {account.usage_hint}".lower()
            score = sum(1 for w in words if w in text)
            if score:
                scored.append((score, account.number, account))
        scored.sort(key=lambda t: (-t[0], t[1]))
        return [a for _, _, a in scored[:limit]]


@lru_cache
def load_chart(path: Path = CHART_PATH) -> Chart:
    with path.open(encoding="utf-8") as f:
        accounts = {
            row["account"]: Account(
                number=row["account"],
                label=row["label"],
                kind=row["kind"],
                usage_hint=row["usage_hint"],
                vat_deduction=row["vat_deduction"],
                vat_note=row["vat_note"],
            )
            for row in csv.DictReader(f)
        }
    return Chart(accounts)
