"""Read a Factur-X PDF: extract the embedded CII XML and map it to `Invoice`. No LLM.

Supported profiles: BASIC and EN 16931. Everything else is rejected with a clear message.
"""

import hashlib
import io
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from lxml import etree
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from app.schemas import Invoice, InvoiceLine, Party, SourceType, VatCategory, VatSubtotal

FACTURX_FILENAME = "factur-x.xml"

NS = {
    "rsm": "urn:un:unece:uncefact:data:standard:CrossIndustryInvoice:100",
    "ram": "urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100",
    "udt": "urn:un:unece:uncefact:data:standard:UnqualifiedDataType:100",
}

# Guideline IDs (BT-24), as listed in the Factur-X spec and the factur-x library.
PROFILE_BASIC = "urn:cen.eu:en16931:2017#compliant#urn:factur-x.eu:1p0:basic"
PROFILE_EN16931 = "urn:cen.eu:en16931:2017"
SUPPORTED_PROFILES = {PROFILE_BASIC: "BASIC", PROFILE_EN16931: "EN 16931"}

# UNTDID 1001: 380 = commercial invoice. Credit notes (381) etc. are out of scope for now.
SUPPORTED_TYPE_CODES = {"380"}

# Scheme IDs (ISO 6523 ICD) used for French legal identifiers.
SCHEME_SIREN = "0002"
SCHEME_SIRET = "0009"


class FacturXError(ValueError):
    """The file is not a Factur-X invoice we can read."""


def sha256_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def extract_xml(pdf_bytes: bytes) -> bytes:
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
        attachments = reader.attachments
    except PdfReadError as exc:
        raise FacturXError(f"not a readable PDF: {exc}") from exc
    if FACTURX_FILENAME not in attachments:
        found = ", ".join(attachments) or "none"
        raise FacturXError(f"no {FACTURX_FILENAME} attachment (attachments: {found})")
    return attachments[FACTURX_FILENAME][0]


def _parse_xml(xml_bytes: bytes) -> etree._Element:
    # Invoice files are untrusted: no network access, no entity expansion.
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
    try:
        return etree.fromstring(xml_bytes, parser=parser)
    except etree.XMLSyntaxError as exc:
        raise FacturXError(f"embedded XML is malformed: {exc}") from exc


def _text(node: etree._Element, path: str) -> str | None:
    # ElementPath (find) supports the simple paths and [@attr='value'] filters we need.
    found = node.find(path, NS)
    if found is None or found.text is None:
        return None
    return found.text.strip() or None


def _decimal(node: etree._Element, path: str) -> Decimal | None:
    raw = _text(node, path)
    if raw is None:
        return None
    try:
        return Decimal(raw)
    except InvalidOperation as exc:
        raise FacturXError(f"not a number at {path}: {raw!r}") from exc


def _date(node: etree._Element, path: str) -> date | None:
    # CII dates use format 102 = YYYYMMDD.
    raw = _text(node, path)
    if raw is None:
        return None
    try:
        return datetime.strptime(raw, "%Y%m%d").date()
    except ValueError as exc:
        raise FacturXError(f"bad date at {path}: {raw!r}") from exc


def get_profile(root: etree._Element) -> str:
    profile_id = _text(
        root,
        "rsm:ExchangedDocumentContext/ram:GuidelineSpecifiedDocumentContextParameter/ram:ID",
    )
    if profile_id is None:
        raise FacturXError("missing Factur-X profile (GuidelineSpecifiedDocumentContextParameter)")
    if profile_id not in SUPPORTED_PROFILES:
        supported = ", ".join(SUPPORTED_PROFILES.values())
        raise FacturXError(f"unsupported Factur-X profile {profile_id!r}; supported: {supported}")
    return SUPPORTED_PROFILES[profile_id]


def _party(node: etree._Element | None) -> Party:
    if node is None:
        return Party()
    addr = node.find("ram:PostalTradeAddress", NS)
    address = None
    country = None
    if addr is not None:
        street = [_text(addr, f"ram:{tag}") for tag in ("LineOne", "LineTwo", "LineThree")]
        city = " ".join(
            p for p in (_text(addr, "ram:PostcodeCode"), _text(addr, "ram:CityName")) if p
        )
        address = ", ".join(p for p in [*street, city] if p) or None
        country = _text(addr, "ram:CountryID")
    return Party(
        name=_text(node, "ram:Name"),
        siren=_text(node, f"ram:SpecifiedLegalOrganization/ram:ID[@schemeID='{SCHEME_SIREN}']"),
        # SIRET can be the party identifier (GlobalID) or the legal registration ID.
        siret=_text(node, f"ram:GlobalID[@schemeID='{SCHEME_SIRET}']")
        or _text(node, f"ram:SpecifiedLegalOrganization/ram:ID[@schemeID='{SCHEME_SIRET}']"),
        vat_number=_text(node, "ram:SpecifiedTaxRegistration/ram:ID[@schemeID='VA']"),
        country=country,
        address=address,
    )


def _category(node: etree._Element, path: str) -> VatCategory | None:
    raw = _text(node, path)
    if raw is None:
        return None
    try:
        return VatCategory(raw)
    except ValueError as exc:
        raise FacturXError(f"unsupported VAT category code {raw!r}") from exc


def _line(node: etree._Element) -> InvoiceLine:
    if (
        node.find(
            "ram:SpecifiedLineTradeAgreement/ram:NetPriceProductTradePrice/ram:BasisQuantity", NS
        )
        is not None
    ):
        # A price per 100 units etc. would need conversion. Not supported yet.
        raise FacturXError("line price with BasisQuantity is not supported")
    return InvoiceLine(
        description=_text(node, "ram:SpecifiedTradeProduct/ram:Name"),
        quantity=_decimal(node, "ram:SpecifiedLineTradeDelivery/ram:BilledQuantity"),
        unit_price=_decimal(
            node, "ram:SpecifiedLineTradeAgreement/ram:NetPriceProductTradePrice/ram:ChargeAmount"
        ),
        net_amount=_decimal(
            node,
            "ram:SpecifiedLineTradeSettlement/"
            "ram:SpecifiedTradeSettlementLineMonetarySummation/ram:LineTotalAmount",
        ),
        vat_rate=_decimal(
            node,
            "ram:SpecifiedLineTradeSettlement/ram:ApplicableTradeTax/ram:RateApplicablePercent",
        ),
        vat_category=_category(
            node, "ram:SpecifiedLineTradeSettlement/ram:ApplicableTradeTax/ram:CategoryCode"
        ),
    )


def parse_cii(xml_bytes: bytes) -> Invoice:
    """Map CII XML to `Invoice` (without hash or source type)."""
    root = _parse_xml(xml_bytes)
    if etree.QName(root).localname != "CrossIndustryInvoice":
        raise FacturXError("embedded XML is not a CII CrossIndustryInvoice")
    get_profile(root)

    doc = root.find("rsm:ExchangedDocument", NS)
    tx = root.find("rsm:SupplyChainTradeTransaction", NS)
    if doc is None or tx is None:
        raise FacturXError("missing ExchangedDocument or SupplyChainTradeTransaction")

    type_code = _text(doc, "ram:TypeCode")
    if type_code not in SUPPORTED_TYPE_CODES:
        raise FacturXError(f"document type {type_code!r} not supported (only 380, invoice)")

    agreement = tx.find("ram:ApplicableHeaderTradeAgreement", NS)
    settlement = tx.find("ram:ApplicableHeaderTradeSettlement", NS)
    if agreement is None or settlement is None:
        raise FacturXError("missing header trade agreement or settlement")
    if settlement.find("ram:SpecifiedTradeAllowanceCharge", NS) is not None:
        # Document-level discounts/charges change total_net; not modelled yet.
        raise FacturXError("document-level allowances or charges are not supported")

    currency = _text(settlement, "ram:InvoiceCurrencyCode")
    summary = "ram:SpecifiedTradeSettlementHeaderMonetarySummation"
    # TaxTotalAmount may appear twice (invoice and accounting currency); take the invoice one.
    total_vat_path = f"{summary}/ram:TaxTotalAmount[@currencyID='{currency}']"

    return Invoice(
        number=_text(doc, "ram:ID"),
        issue_date=_date(doc, "ram:IssueDateTime/udt:DateTimeString"),
        due_date=_date(
            settlement, "ram:SpecifiedTradePaymentTerms/ram:DueDateDateTime/udt:DateTimeString"
        ),
        currency=currency,
        supplier=_party(agreement.find("ram:SellerTradeParty", NS)),
        buyer=_party(agreement.find("ram:BuyerTradeParty", NS)),
        lines=[_line(n) for n in tx.findall("ram:IncludedSupplyChainTradeLineItem", NS)],
        vat_breakdown=[
            VatSubtotal(
                rate=_decimal(n, "ram:RateApplicablePercent"),
                category=_category(n, "ram:CategoryCode"),
                base=_decimal(n, "ram:BasisAmount"),
                vat=_decimal(n, "ram:CalculatedAmount"),
            )
            for n in settlement.findall("ram:ApplicableTradeTax", NS)
        ],
        total_net=_decimal(settlement, f"{summary}/ram:TaxBasisTotalAmount"),
        total_vat=_decimal(settlement, total_vat_path),
        total_gross=_decimal(settlement, f"{summary}/ram:GrandTotalAmount"),
    )


def read_facturx(pdf_bytes: bytes) -> Invoice:
    invoice = parse_cii(extract_xml(pdf_bytes))
    return invoice.model_copy(
        update={"source_type": SourceType.FACTURX, "document_hash": sha256_of(pdf_bytes)}
    )
