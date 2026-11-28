from decimal import Decimal
from pathlib import Path

import pytest
from lxml import etree

from app.ingestion.facturx import (
    NS,
    PROFILE_BASIC,
    PROFILE_EN16931,
    FacturXError,
    extract_xml,
    parse_cii,
    read_facturx,
    sha256_of,
)
from app.schemas import Invoice, SourceType
from data.synthetic.generate import Company, build_cii, render_pdf, to_facturx
from tests.factories import make_invoice

SUPPLIER = Company(
    "Fournisseur Test SARL", "123456782", "12345678200010", "1 rue A", "75001", "Paris"
)
BUYER = Company("Client Test SAS", "987654324", "98765432400019", "2 rue B", "69001", "Lyon")


def single_rate_invoice() -> Invoice:
    invoice = make_invoice()
    lines = [invoice.lines[0]]
    return invoice.model_copy(
        update={
            "lines": lines,
            "total_net": Decimal("100.00"),
            "total_vat": Decimal("20.00"),
            "total_gross": Decimal("120.00"),
        }
    )


def xml_with_profile(profile_id: str) -> bytes:
    return build_cii(single_rate_invoice(), profile_id, SUPPLIER, BUYER)


@pytest.mark.parametrize("profile_id", [PROFILE_BASIC, PROFILE_EN16931])
def test_round_trip_supported_profiles(profile_id: str) -> None:
    expected = single_rate_invoice()
    pdf = to_facturx(expected, profile_id, SUPPLIER, BUYER)
    invoice = read_facturx(pdf)
    assert invoice.source_type == SourceType.FACTURX
    assert invoice.document_hash == sha256_of(pdf)
    # The address is rebuilt from XML parts; compare the rest field by field.
    assert invoice.model_dump(exclude={"source_type", "document_hash", "supplier", "buyer"}) == (
        expected.model_dump(exclude={"source_type", "document_hash", "supplier", "buyer"})
    )
    assert invoice.supplier.siren == SUPPLIER.siren
    assert invoice.supplier.vat_number == expected.supplier.vat_number
    assert invoice.supplier.address == "1 rue A, 75001 Paris"
    assert invoice.buyer.siren == BUYER.siren


@pytest.mark.parametrize(
    "profile_id",
    [
        "urn:factur-x.eu:1p0:minimum",
        "urn:factur-x.eu:1p0:basicwl",
        "urn:cen.eu:en16931:2017#conformant#urn:factur-x.eu:1p0:extended",
    ],
)
def test_unsupported_profiles_are_rejected(profile_id: str) -> None:
    with pytest.raises(FacturXError, match="unsupported Factur-X profile"):
        parse_cii(xml_with_profile(profile_id))


def test_credit_note_is_rejected() -> None:
    root = etree.fromstring(xml_with_profile(PROFILE_EN16931))
    root.find("rsm:ExchangedDocument/ram:TypeCode", NS).text = "381"  # type: ignore[union-attr]
    with pytest.raises(FacturXError, match="381"):
        parse_cii(etree.tostring(root))


def test_document_level_allowance_is_rejected() -> None:
    root = etree.fromstring(xml_with_profile(PROFILE_EN16931))
    settlement = root.find(
        "rsm:SupplyChainTradeTransaction/ram:ApplicableHeaderTradeSettlement", NS
    )
    etree.SubElement(settlement, f"{{{NS['ram']}}}SpecifiedTradeAllowanceCharge")  # type: ignore[arg-type]
    with pytest.raises(FacturXError, match="allowances"):
        parse_cii(etree.tostring(root))


def test_plain_pdf_without_xml_is_rejected() -> None:
    pdf = render_pdf(single_rate_invoice())
    with pytest.raises(FacturXError, match=r"no factur-x\.xml attachment"):
        extract_xml(pdf)


def test_non_pdf_is_rejected() -> None:
    with pytest.raises(FacturXError, match="not a readable PDF"):
        extract_xml(b"definitely not a pdf")


def test_malformed_xml_is_rejected() -> None:
    with pytest.raises(FacturXError, match="malformed"):
        parse_cii(b"<rsm:CrossIndustryInvoice")


def test_external_entities_are_not_resolved(tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET")
    xml = xml_with_profile(PROFILE_EN16931).decode()
    xml = xml.replace(
        "<?xml version='1.0' encoding='UTF-8'?>",
        f'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "file://{secret}">]>',
    ).replace("Fournisseur Test SARL", "&x;", 1)
    try:
        invoice = parse_cii(xml.encode())
    except FacturXError:
        return  # rejecting the document is also safe
    assert invoice.supplier.name != "TOP-SECRET"


def test_unknown_vat_category_is_rejected() -> None:
    xml = xml_with_profile(PROFILE_EN16931).replace(
        b"<ram:CategoryCode>S</ram:CategoryCode>", b"<ram:CategoryCode>XX</ram:CategoryCode>", 1
    )
    with pytest.raises(FacturXError, match="VAT category"):
        parse_cii(xml)


def test_missing_optional_field_is_none() -> None:
    invoice = single_rate_invoice().model_copy(update={"due_date": None})
    parsed = parse_cii(build_cii(invoice, PROFILE_EN16931, SUPPLIER, BUYER))
    assert parsed.due_date is None
