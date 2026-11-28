"""Upload -> review end to end through the HTTP API, with SQLite and a scripted model."""

from collections.abc import Iterator
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.api.invoices import get_llm
from app.api.security import SlidingWindowLimiter, upload_limiter
from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.llm import FakeLLMClient
from app.main import app
from app.review.models import AuditEventRow, LLMCallRow, SupplierAccountRow
from app.review.seed import seed_supplier_history
from tests.conftest import LABELS, extraction_answer, invoice_file, propose_turns


@pytest.fixture
def fake() -> FakeLLMClient:
    return FakeLLMClient({})


@pytest.fixture
def client(session_factory: sessionmaker[Session], fake: FakeLLMClient) -> Iterator[TestClient]:
    def session_override() -> Iterator[Session]:
        with session_factory() as s:
            yield s

    upload_limiter.events.clear()
    app.dependency_overrides[get_session] = session_override
    app.dependency_overrides[get_llm] = lambda: fake
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None, max_upload_bytes=200_000
    )
    yield TestClient(app)
    app.dependency_overrides.clear()


def script(fake: FakeLLMClient, name: str) -> None:
    label = LABELS[name]
    supplier = label["invoice"]["supplier"]
    key = supplier["siren"] or supplier["vat_number"]
    scripts = fake._scripts
    if label["source_type"] != "facturx":
        scripts.setdefault(f"extract-{label['source_type']}", []).append(
            propose_turns_extract(label)
        )
    scripts.setdefault("propose-accounts", []).append(
        propose_turns(key, label["expected_accounts"])
    )


def propose_turns_extract(label: dict) -> list:  # type: ignore[type-arg]
    from app.core.llm import ScriptedTurn

    return [ScriptedTurn(answer=extraction_answer(label))]


def upload(client: TestClient, name: str) -> dict:  # type: ignore[type-arg]
    response = client.post(
        "/invoices", files={"file": (name, invoice_file(name), "application/pdf")}
    )
    assert response.status_code == 201, response.text
    return response.json()  # type: ignore[no-any-return]


def test_upload_then_approve_with_correction(
    client: TestClient, fake: FakeLLMClient, session: Session
) -> None:
    script(fake, "INV-031.pdf")  # text PDF, bookshop: new supplier -> review
    body = upload(client, "INV-031.pdf")
    assert body["status"] == "needs_review"
    assert "new_supplier" in body["review_reasons"]
    assert body["source_type"] == "text_pdf"
    assert [e["action"] for e in body["events"]] == ["extracted", "proposed"]

    queue = client.get("/invoices", params={"status_filter": "needs_review"}).json()
    assert [i["id"] for i in queue] == [body["id"]]

    n_lines = len(body["invoice"]["lines"])
    review = client.post(
        f"/invoices/{body['id']}/review",
        json={
            "action": "approve",
            "reviewer": "comptable",
            "accounts": ["6064"] * n_lines,
            "comment": "fournitures",
        },
    )
    assert review.status_code == 200, review.text
    approved = review.json()
    assert approved["status"] == "approved"
    entry = approved["proposal"]["entry_lines"]
    assert {e["account"] for e in entry} == {"6064", "44566", "401"}
    assert sum(Decimal(e["debit"]) for e in entry) == sum(Decimal(e["credit"]) for e in entry)
    assert approved["events"][-1]["actor"] == "comptable"
    assert approved["events"][-1]["before"]["status"] == "needs_review"

    # The approval becomes supplier history; every model call was logged.
    assert session.query(SupplierAccountRow).filter_by(account="6064").count() == 1
    assert session.query(LLMCallRow).count() == 2
    assert session.query(AuditEventRow).count() == 3

    again = client.post(
        f"/invoices/{body['id']}/review", json={"action": "reject", "reviewer": "x"}
    )
    assert again.status_code == 409


def test_seeded_supplier_is_auto_approved(
    client: TestClient, fake: FakeLLMClient, session: Session
) -> None:
    seed_supplier_history(session)
    name = next(
        n
        for n, label in LABELS.items()
        if label["source_type"] == "facturx"
        and label["scenario"] == "clean"
        and label["invoice"]["supplier"]["name"] == "Papeterie du Rhône SARL"
    )
    script(fake, name)
    body = upload(client, name)
    assert body["status"] == "auto_approved", body["proposal"]["review_details"]


def test_duplicate_upload_is_caught(client: TestClient, fake: FakeLLMClient) -> None:
    script(fake, "INV-001.pdf")
    script(fake, "INV-001.pdf")
    upload(client, "INV-001.pdf")
    second = upload(client, "INV-001.pdf")
    assert any(c["code"] == "DUPLICATE" for c in second["checks"])
    assert second["status"] == "needs_review"


def test_reject(client: TestClient, fake: FakeLLMClient) -> None:
    script(fake, "INV-001.pdf")
    body = upload(client, "INV-001.pdf")
    response = client.post(
        f"/invoices/{body['id']}/review", json={"action": "reject", "reviewer": "r"}
    )
    assert response.json()["status"] == "rejected"


def test_approve_with_bad_account_is_refused(client: TestClient, fake: FakeLLMClient) -> None:
    script(fake, "INV-001.pdf")
    body = upload(client, "INV-001.pdf")
    n_lines = len(body["invoice"]["lines"])
    response = client.post(
        f"/invoices/{body['id']}/review",
        json={"action": "approve", "reviewer": "r", "accounts": ["2183"] * n_lines},
    )
    assert response.status_code == 409
    assert "fixed asset" in response.json()["detail"]


def test_file_is_served_back(client: TestClient, fake: FakeLLMClient) -> None:
    script(fake, "INV-001.pdf")
    body = upload(client, "INV-001.pdf")
    response = client.get(f"/invoices/{body['id']}/file")
    assert response.content == invoice_file("INV-001.pdf")
    assert response.headers["content-type"] == "application/pdf"


def test_too_large_file_is_refused(client: TestClient) -> None:
    response = client.post("/invoices", files={"file": ("big.pdf", b"%PDF-" + b"0" * 300_000)})
    assert response.status_code == 413


def test_wrong_type_is_refused_by_content(client: TestClient) -> None:
    # Named .pdf, but the content is not a PDF.
    response = client.post("/invoices", files={"file": ("x.pdf", b"MZ\x90\x00 an executable")})
    assert response.status_code == 415


def test_unknown_invoice_is_404(client: TestClient) -> None:
    assert client.get("/invoices/nope").status_code == 404


def test_accounts_lists_only_choosable_accounts(client: TestClient) -> None:
    accounts = {a["account"] for a in client.get("/accounts").json()}
    assert "6064" in accounts and "2183" in accounts
    assert "401" not in accounts and "44566" not in accounts


def test_preview_is_an_image(client: TestClient, fake: FakeLLMClient) -> None:
    script(fake, "INV-001.pdf")
    body = upload(client, "INV-001.pdf")
    response = client.get(f"/invoices/{body['id']}/preview.png")
    assert response.headers["content-type"] == "image/png"
    assert response.content.startswith(b"\x89PNG")


def test_access_token_is_required_when_set(session_factory: sessionmaker[Session]) -> None:
    def session_override() -> Iterator[Session]:
        with session_factory() as s:
            yield s

    app.dependency_overrides[get_session] = session_override
    app.dependency_overrides[get_settings] = lambda: Settings(_env_file=None, access_token="s3cret")
    try:
        client = TestClient(app)
        assert client.get("/invoices").status_code == 401
        assert client.get("/invoices", headers={"X-Access-Token": "wrong"}).status_code == 401
        assert client.get("/invoices", headers={"X-Access-Token": "s3cret"}).status_code == 200
        assert client.get("/health").status_code in (200, 503)  # health stays open
    finally:
        app.dependency_overrides.clear()


def test_daily_upload_cap(session_factory: sessionmaker[Session], fake: FakeLLMClient) -> None:
    def session_override() -> Iterator[Session]:
        with session_factory() as s:
            yield s

    upload_limiter.events.clear()
    app.dependency_overrides[get_session] = session_override
    app.dependency_overrides[get_llm] = lambda: fake
    app.dependency_overrides[get_settings] = lambda: Settings(_env_file=None, uploads_per_day=1)
    try:
        client = TestClient(app)
        script(fake, "INV-001.pdf")
        upload(client, "INV-001.pdf")
        response = client.post(
            "/invoices", files={"file": ("x.pdf", invoice_file("INV-001.pdf"), "application/pdf")}
        )
        assert response.status_code == 429
        assert "daily" in response.json()["detail"]
    finally:
        app.dependency_overrides.clear()


def test_sliding_window_limiter() -> None:
    limiter = SlidingWindowLimiter(window=60)
    assert all(limiter.allow("a", 2, now=t) for t in (0, 1))
    assert not limiter.allow("a", 2, now=2)
    assert limiter.allow("b", 2, now=2)  # other clients are not affected
    assert limiter.allow("a", 2, now=61)  # the first event left the window
