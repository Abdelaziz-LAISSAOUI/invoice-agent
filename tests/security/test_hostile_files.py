"""Hostile files through the upload API: refused cleanly or sent to review, never a crash
and never a file written or read on the server's disk."""

import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.core.llm import FakeLLMClient
from app.ingestion.facturx import PROFILE_EN16931, FacturXError, parse_cii
from tests.conftest import invoice_file
from tests.ingestion.test_facturx import xml_with_profile


def post(api: TestClient, name: str, data: bytes) -> tuple[int, dict]:  # type: ignore[type-arg]
    response = api.post("/invoices", files={"file": (name, data, "application/pdf")})
    return response.status_code, response.json()


def test_pdf_with_too_many_pages_is_refused(client: TestClient) -> None:
    from pypdf import PdfWriter

    writer = PdfWriter()
    for _ in range(25):
        writer.add_blank_page(width=595, height=842)
    buf = io.BytesIO()
    writer.write(buf)
    code, body = post(client, "long.pdf", buf.getvalue())
    assert code == 415 and "pages" in body["detail"], body


def test_empty_file_is_refused(client: TestClient) -> None:
    assert post(client, "empty.pdf", b"")[0] == 415


def test_truncated_pdf_is_refused(client: TestClient) -> None:
    broken = invoice_file("INV-031.pdf")[:400]  # PDF header, then nothing usable
    code, body = post(client, "broken.pdf", broken)
    assert code == 415 and "damaged" in body["detail"], body


def test_garbage_after_pdf_header_is_refused(client: TestClient) -> None:
    code, body = post(client, "junk.pdf", b"%PDF-1.7\n" + bytes(range(256)) * 50)
    assert code == 415, body


def test_path_in_file_name_is_only_a_label(
    client: TestClient,
    fake: FakeLLMClient,
    tmp_path: Path,
) -> None:
    from tests.api.test_invoices import script

    script(fake, "INV-001.pdf")
    name = "../../../etc/passwd\x00.pdf"
    code, body = post(client, name, invoice_file("INV-001.pdf"))
    assert code == 201, body
    assert "/" not in body["filename"] and "\x00" not in body["filename"]
    assert not (tmp_path / "etc").exists()


def test_image_bomb_is_refused(client: TestClient) -> None:
    # Small file, huge declared size: Pillow's decompression-bomb guard must stop it.
    buf = io.BytesIO()
    Image.new("1", (20_000, 20_000)).save(buf, format="PNG")
    code, body = post(client, "bomb.png", buf.getvalue())
    assert code == 415 and "too large" in body["detail"], body


def test_entity_expansion_bomb_is_not_expanded() -> None:
    lol = "".join(f'<!ENTITY l{i} "{"&l" + str(i - 1) + ";" * 10}">' for i in range(1, 9))
    xml = xml_with_profile(PROFILE_EN16931).decode()
    xml = xml.replace(
        "<?xml version='1.0' encoding='UTF-8'?>",
        f'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY l0 "lol">{lol}]>',
    ).replace("Fournisseur Test SARL", "&l8;", 1)
    try:
        invoice = parse_cii(xml.encode())
    except FacturXError:
        return  # refusing the document is safe
    assert len(invoice.supplier.name or "") < 1000


@pytest.mark.parametrize("header", ["X-Access-Token", None])
def test_routes_need_the_token_when_one_is_set(header: str | None) -> None:
    from app.core.config import Settings, get_settings
    from app.main import app

    app.dependency_overrides[get_settings] = lambda: Settings(_env_file=None, access_token="s3cret")
    try:
        headers = {header: "wrong"} if header else {}
        response = TestClient(app).get("/invoices", headers=headers)
        assert response.status_code == 401
    finally:
        app.dependency_overrides.clear()
