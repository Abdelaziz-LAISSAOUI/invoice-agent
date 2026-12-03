"""Shared fixtures: an in-memory SQLite database and helpers to script the fake LLM."""

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

# Tests never send traces, even with Langfuse keys in .env (set before settings load).
os.environ["TRACING_ENABLED"] = "false"

from app.core.llm import ScriptedTurn
from app.review.models import Base

DATA = Path(__file__).parent.parent / "data" / "synthetic"
LABELS = {
    json.loads(line)["file"]: json.loads(line)
    for line in (DATA / "labels.jsonl").read_text(encoding="utf-8").splitlines()
}


@pytest.fixture
def session_factory() -> sessionmaker[Session]:
    # StaticPool + check_same_thread=False: one in-memory DB shared with TestClient's thread.
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


@pytest.fixture
def session(session_factory: sessionmaker[Session]) -> Iterator[Session]:
    with session_factory() as s:
        yield s


def invoice_file(name: str) -> bytes:
    return (DATA / "invoices" / name).read_bytes()


def extraction_answer(label: dict[str, Any], **overrides: Any) -> str:
    """The JSON a perfect extractor would return for a labelled invoice."""
    inv = label["invoice"]

    def party(p: dict[str, Any]) -> dict[str, Any]:
        return {k: p.get(k) for k in ("name", "siren", "siret", "vat_number", "country", "address")}

    answer = {
        "document_type": "invoice",
        "number": inv["number"],
        "issue_date": inv["issue_date"],
        "due_date": inv["due_date"],
        "currency": inv["currency"],
        "supplier": party(inv["supplier"]),
        "buyer": party(inv["buyer"]),
        "lines": [
            {
                k: line[k]
                for k in (
                    "description",
                    "quantity",
                    "unit_price",
                    "net_amount",
                    "vat_rate",
                    "vat_category",
                )
            }
            for line in inv["lines"]
        ],
        "vat_breakdown": [
            {k: row[k] for k in ("rate", "category", "base", "vat")} for row in inv["vat_breakdown"]
        ],
        "total_net": inv["total_net"],
        "total_vat": inv["total_vat"],
        "total_gross": inv["total_gross"],
        "contains_instructions": False,
    }
    answer.update(overrides)
    return json.dumps(answer)


def account_answer(accounts: list[str], justification: str = "Fournitures de bureau.") -> str:
    return json.dumps(
        {
            "lines": [{"line": i, "account": a} for i, a in enumerate(accounts, start=1)],
            "justification": justification,
        }
    )


def propose_turns(supplier_id: str, accounts: list[str]) -> list[ScriptedTurn]:
    """A typical model conversation: check history, then answer."""
    return [
        ScriptedTurn(tool_calls=[("get_supplier_history", {"siren": supplier_id})]),
        ScriptedTurn(answer=account_answer(accounts)),
    ]
