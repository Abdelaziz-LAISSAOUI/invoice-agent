"""Seed demo supplier history: past approved accounts for 8 of the 14 domestic suppliers.

Without history every supplier is new, so every invoice would go to review. The others
(bookshop, press publisher, the mixed-rate stationer, hotel, restaurant, insurer) stay
new on purpose.
Demo data only, built from the synthetic labels. Idempotent.

Run:  uv run python -m app.review.seed
"""

import json
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.review import repository
from app.review.models import SupplierAccountRow

LABELS = Path(__file__).resolve().parents[2] / "data" / "synthetic" / "labels.jsonl"
SEEDED_SUPPLIERS = (
    "Papeterie du Rhône SARL",
    "Énergie Vallée SAS",
    "Maintenance Lumière SARL",
    "Cabinet Vernet Conseil",
    "Télécom Horizon SA",
    "Taxis Confluence SAS",
    # Milestone 4 suppliers (INV-055..100).
    "Outillage Pro Lyonnais SARL",
    "SCI Les Pentes",
)


def seed_supplier_history(session: Session) -> int:
    if session.scalar(select(func.count()).select_from(SupplierAccountRow)):
        return 0
    seeded: dict[str, tuple[str, str]] = {}
    for raw in LABELS.read_text(encoding="utf-8").splitlines():
        label = json.loads(raw)
        supplier = label["invoice"]["supplier"]
        wanted = supplier["name"] in SEEDED_SUPPLIERS and label["scenario"] == "clean"
        if wanted and supplier["siren"]:
            seeded.setdefault(supplier["siren"], (supplier["name"], label["expected_accounts"][0]))
    for siren, (name, account) in seeded.items():
        # Three past approvals each, so history looks like an established supplier.
        for _ in range(3):
            repository.record_supplier_accounts(session, siren, name, [account])
    session.commit()
    return len(seeded)


def main() -> None:
    from app.core.db import get_sessionmaker

    with get_sessionmaker()() as session:
        print(f"seeded history for {seed_supplier_history(session)} suppliers")


if __name__ == "__main__":
    main()
