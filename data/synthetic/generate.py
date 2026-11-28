"""Generate labelled synthetic Factur-X supplier invoices.

Run:  uv run python -m data.synthetic.generate

Writes:
  data/synthetic/invoices/INV-XXX.pdf   Factur-X PDFs (visible page + embedded CII XML)
  data/synthetic/labels.jsonl           one label per invoice: expected fields and issues
  data/synthetic/manifest.json          reference date and client company used for checks

All companies are fictional. SIRENs are random numbers with a valid Luhn key, so a
number may by chance belong to a real company; names and addresses are invented.

Labels come from the generator's intent (which error was injected), not from running
the checks, so the check tests are not circular. They are still machine-made: a person
must review them before they count as ground truth.
"""

import io
import json
import random
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from facturx import generate_from_binary
from lxml import etree
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from app.ingestion.facturx import (
    NS,
    PROFILE_BASIC,
    PROFILE_EN16931,
    SCHEME_SIREN,
    SCHEME_SIRET,
    sha256_of,
)
from app.schemas import CheckCode, Invoice, InvoiceLine, Party, Severity, VatCategory
from app.validation.identifiers import french_vat_number, luhn_is_valid

SEED = 20261128
# Fixed "today" for the checks, so DATES labels never change over time.
REFERENCE_DATE = date(2026, 11, 1)
OUT_DIR = Path(__file__).parent
CENT = Decimal("0.01")


# --- Fictional companies --------------------------------------------------------------


def random_siren(rng: random.Random) -> str:
    """8 random digits + the one check digit that makes the Luhn sum valid."""
    while True:
        base = f"{rng.randint(10_000_000, 99_999_999)}"
        for d in "0123456789":
            if luhn_is_valid(base + d):
                siren = base + d
                # Avoid the La Poste range, which has special SIRET rules.
                if not siren.startswith("356"):
                    return siren


def siret_for(siren: str, rng: random.Random) -> str:
    """SIREN + 4 random digits + a Luhn check digit."""
    base = siren + f"{rng.randint(0, 9999):04d}"
    return next(base + d for d in "0123456789" if luhn_is_valid(base + d))


@dataclass(frozen=True)
class Company:
    name: str
    siren: str
    siret: str
    street: str
    postcode: str
    city: str

    @property
    def vat_number(self) -> str:
        return french_vat_number(self.siren)

    @property
    def address(self) -> str:
        return f"{self.street}, {self.postcode} {self.city}"

    def to_party(self) -> Party:
        return Party(
            name=self.name,
            siren=self.siren,
            siret=self.siret,
            vat_number=self.vat_number,
            country="FR",
            address=self.address,
        )


@dataclass(frozen=True)
class SupplierProfile:
    company: Company
    vat_rate: Decimal
    items: tuple[tuple[str, Decimal], ...]  # (description, unit price)


def build_companies(rng: random.Random) -> tuple[Company, list[SupplierProfile]]:
    def company(name: str, street: str, postcode: str, city: str) -> Company:
        siren = random_siren(rng)
        return Company(name, siren, siret_for(siren, rng), street, postcode, city)

    client = company("Atelier Boréal SAS", "14 rue des Tanneurs", "69002", "Lyon")
    d = Decimal
    suppliers = [
        SupplierProfile(
            company("Papeterie du Rhône SARL", "3 quai Perrache", "69002", "Lyon"),
            d("20"),
            (
                ("Ramette papier A4 80g", d("4.90")),
                ("Classeur à levier", d("3.25")),
                ("Cartouche d'encre noire", d("38.00")),
            ),
        ),
        SupplierProfile(
            company("Énergie Vallée SAS", "8 avenue Jean Jaurès", "38000", "Grenoble"),
            d("20"),
            (("Fourniture électricité - mensualité", d("412.60")),),
        ),
        SupplierProfile(
            company("Maintenance Lumière SARL", "22 rue Garibaldi", "69003", "Lyon"),
            d("20"),
            (
                ("Contrat de maintenance climatisation", d("180.00")),
                ("Déplacement technicien", d("65.00")),
            ),
        ),
        SupplierProfile(
            company("Cabinet Vernet Conseil", "5 place Bellecour", "69002", "Lyon"),
            d("20"),
            (("Honoraires conseil juridique", d("950.00")),),
        ),
        SupplierProfile(
            company("Télécom Horizon SA", "41 boulevard Vivier Merle", "69003", "Lyon"),
            d("20"),
            (("Abonnement fibre professionnelle", d("59.90")), ("Forfait mobile", d("24.99"))),
        ),
        SupplierProfile(
            company("Taxis Confluence SAS", "2 cours Charlemagne", "69002", "Lyon"),
            d("10"),
            (("Course taxi professionnelle", d("32.73")),),
        ),
        SupplierProfile(
            company("Librairie Saint-Jean SARL", "9 rue Saint-Jean", "69005", "Lyon"),
            d("5.5"),
            (("Ouvrage de gestion", d("28.44")), ("Code fiscal annoté", d("85.31"))),
        ),
        SupplierProfile(
            company("Éditions Presse Pro SA", "17 rue de la République", "69001", "Lyon"),
            d("2.1"),
            (("Abonnement hebdomadaire économique", d("146.94")),),
        ),
    ]
    return client, suppliers


# --- Invoice construction -------------------------------------------------------------


def vat_total(lines: list[InvoiceLine]) -> Decimal:
    by_rate: dict[Decimal, Decimal] = {}
    for line in lines:
        assert line.vat_rate is not None and line.net_amount is not None
        by_rate[line.vat_rate] = by_rate.get(line.vat_rate, Decimal(0)) + line.net_amount
    return sum(
        (
            (base * rate / 100).quantize(CENT, rounding=ROUND_HALF_UP)
            for rate, base in by_rate.items()
        ),
        Decimal(0),
    )


def make_lines(rng: random.Random, supplier: SupplierProfile, rate: Decimal) -> list[InvoiceLine]:
    count = rng.randint(1, len(supplier.items))
    lines = []
    for description, unit_price in rng.sample(supplier.items, count):
        quantity = Decimal(rng.randint(1, 6))
        lines.append(
            InvoiceLine(
                description=description,
                quantity=quantity,
                unit_price=unit_price,
                net_amount=(quantity * unit_price).quantize(CENT, rounding=ROUND_HALF_UP),
                vat_rate=rate,
                vat_category=VatCategory.STANDARD,
            )
        )
    return lines


def make_invoice(
    rng: random.Random,
    number: str,
    supplier: SupplierProfile,
    client: Company,
    rate: Decimal | None = None,
) -> Invoice:
    lines = make_lines(rng, supplier, rate if rate is not None else supplier.vat_rate)
    total_net = sum((line.net_amount for line in lines if line.net_amount is not None), Decimal(0))
    total_vat = vat_total(lines)
    issue = REFERENCE_DATE - timedelta(days=rng.randint(5, 120))
    return Invoice(
        number=number,
        issue_date=issue,
        due_date=issue + timedelta(days=30),
        currency="EUR",
        supplier=supplier.company.to_party(),
        buyer=client.to_party(),
        lines=lines,
        total_net=total_net,
        total_vat=total_vat,
        total_gross=total_net + total_vat,
    )


# --- Error scenarios ------------------------------------------------------------------
# Each scenario changes a clean invoice and states which issues the checks must raise.

Issue = tuple[CheckCode, Severity]


@dataclass(frozen=True)
class Scenario:
    name: str
    mutate: Callable[[Invoice, random.Random], Invoice]
    expected: tuple[Issue, ...]


def _bad_line_sum(inv: Invoice, rng: random.Random) -> Invoice:
    # total_net no longer equals the lines; keep net + VAT = gross consistent.
    net = (inv.total_net or Decimal(0)) + Decimal("10.00")
    return inv.model_copy(update={"total_net": net, "total_gross": net + (inv.total_vat or 0)})


def _bad_gross(inv: Invoice, rng: random.Random) -> Invoice:
    return inv.model_copy(update={"total_gross": (inv.total_gross or Decimal(0)) + Decimal("5.00")})


def _bad_vat(inv: Invoice, rng: random.Random) -> Invoice:
    # VAT is wrong, and gross follows it, so only VAT_CALC fails.
    vat = (inv.total_vat or Decimal(0)) + Decimal("3.00")
    return inv.model_copy(update={"total_vat": vat, "total_gross": (inv.total_net or 0) + vat})


def _corrupt_siren(siren: str) -> str:
    last = (int(siren[-1]) + 1) % 10
    return siren[:-1] + str(last)  # changing one digit always breaks Luhn


def _bad_supplier_siren(inv: Invoice, rng: random.Random) -> Invoice:
    assert inv.supplier.siren is not None and inv.supplier.siret is not None
    bad = _corrupt_siren(inv.supplier.siren)
    # Keep the VAT number consistent with the bad SIREN, so only the SIREN check fails.
    supplier = inv.supplier.model_copy(
        update={
            "siren": bad,
            "siret": bad + inv.supplier.siret[9:],
            "vat_number": french_vat_number(bad),
        }
    )
    return inv.model_copy(update={"supplier": supplier})


def _bad_vat_key(inv: Invoice, rng: random.Random) -> Invoice:
    assert inv.supplier.vat_number is not None
    vat = inv.supplier.vat_number
    key = f"{(int(vat[2:4]) + 1) % 97:02d}"
    supplier = inv.supplier.model_copy(update={"vat_number": f"FR{key}{vat[4:]}"})
    return inv.model_copy(update={"supplier": supplier})


def _future_date(inv: Invoice, rng: random.Random) -> Invoice:
    issue = REFERENCE_DATE + timedelta(days=10)
    return inv.model_copy(update={"issue_date": issue, "due_date": issue + timedelta(days=30)})


def _due_before_issue(inv: Invoice, rng: random.Random) -> Invoice:
    assert inv.issue_date is not None
    return inv.model_copy(update={"due_date": inv.issue_date - timedelta(days=3)})


def _missing_due_date(inv: Invoice, rng: random.Random) -> Invoice:
    return inv.model_copy(update={"due_date": None})


def _odd_rate(inv: Invoice, rng: random.Random) -> Invoice:
    # 19.6% was the standard rate before 2014. Totals stay consistent at that rate.
    lines = [line.model_copy(update={"vat_rate": Decimal("19.6")}) for line in inv.lines]
    vat = vat_total(lines)
    return inv.model_copy(
        update={"lines": lines, "total_vat": vat, "total_gross": (inv.total_net or 0) + vat}
    )


B, W = Severity.BLOCKING, Severity.WARNING
SCENARIOS: dict[str, Scenario] = {
    s.name: s
    for s in (
        Scenario("bad_line_sum", _bad_line_sum, ((CheckCode.TOTALS, B),)),
        Scenario("bad_gross", _bad_gross, ((CheckCode.TOTALS, B),)),
        Scenario("bad_vat_amount", _bad_vat, ((CheckCode.VAT_CALC, B),)),
        Scenario("odd_vat_rate", _odd_rate, ((CheckCode.VAT_RATE, W),)),
        Scenario("bad_supplier_siren", _bad_supplier_siren, ((CheckCode.SIREN, B),)),
        Scenario("bad_vat_key", _bad_vat_key, ((CheckCode.VAT_NUMBER, B),)),
        Scenario("future_issue_date", _future_date, ((CheckCode.DATES, B),)),
        Scenario("due_before_issue", _due_before_issue, ((CheckCode.DATES, W),)),
        Scenario("missing_due_date", _missing_due_date, ((CheckCode.MANDATORY, B),)),
    )
}


# --- CII XML --------------------------------------------------------------------------


def _el(parent: etree._Element, tag: str, text: str | None = None, **attrs: str) -> etree._Element:
    prefix, local = tag.split(":")
    el = etree.SubElement(parent, f"{{{NS[prefix]}}}{local}", attrs)
    if text is not None:
        el.text = text
    return el


def _date_el(parent: etree._Element, tag: str, value: date) -> None:
    holder = _el(parent, tag)
    _el(holder, "udt:DateTimeString", value.strftime("%Y%m%d"), format="102")


def _party_el(
    parent: etree._Element, tag: str, party: Party, street: str, postcode: str, city: str
) -> None:
    node = _el(parent, tag)
    if party.siret:
        # BT-29 / BT-46 party identifier, scheme 0009 = SIRET.
        _el(node, "ram:GlobalID", party.siret, schemeID=SCHEME_SIRET)
    _el(node, "ram:Name", party.name)
    if party.siren:
        org = _el(node, "ram:SpecifiedLegalOrganization")
        _el(org, "ram:ID", party.siren, schemeID=SCHEME_SIREN)
    addr = _el(node, "ram:PostalTradeAddress")
    _el(addr, "ram:PostcodeCode", postcode)
    _el(addr, "ram:LineOne", street)
    _el(addr, "ram:CityName", city)
    _el(addr, "ram:CountryID", party.country or "FR")
    if party.vat_number:
        tax = _el(node, "ram:SpecifiedTaxRegistration")
        _el(tax, "ram:ID", party.vat_number, schemeID="VA")


def _amount(value: Decimal) -> str:
    return f"{value:.2f}"


def _rate(value: Decimal) -> str:
    return f"{value.normalize():f}"


def build_cii(inv: Invoice, profile_id: str, supplier: Company, buyer: Company) -> bytes:
    """Element order follows the CII XSD; generate_from_binary checks it against the XSD."""
    root = etree.Element(f"{{{NS['rsm']}}}CrossIndustryInvoice", nsmap=dict(NS))
    ctx = _el(root, "rsm:ExchangedDocumentContext")
    guideline = _el(ctx, "ram:GuidelineSpecifiedDocumentContextParameter")
    _el(guideline, "ram:ID", profile_id)

    doc = _el(root, "rsm:ExchangedDocument")
    _el(doc, "ram:ID", inv.number)
    _el(doc, "ram:TypeCode", "380")
    assert inv.issue_date is not None
    _date_el(doc, "ram:IssueDateTime", inv.issue_date)

    tx = _el(root, "rsm:SupplyChainTradeTransaction")
    for i, line in enumerate(inv.lines, start=1):
        assert line.unit_price is not None and line.quantity is not None
        assert line.net_amount is not None and line.vat_rate is not None
        item = _el(tx, "ram:IncludedSupplyChainTradeLineItem")
        _el(_el(item, "ram:AssociatedDocumentLineDocument"), "ram:LineID", str(i))
        _el(_el(item, "ram:SpecifiedTradeProduct"), "ram:Name", line.description)
        price = _el(_el(item, "ram:SpecifiedLineTradeAgreement"), "ram:NetPriceProductTradePrice")
        _el(price, "ram:ChargeAmount", _amount(line.unit_price))
        delivery = _el(item, "ram:SpecifiedLineTradeDelivery")
        _el(delivery, "ram:BilledQuantity", f"{line.quantity:f}", unitCode="C62")
        line_settlement = _el(item, "ram:SpecifiedLineTradeSettlement")
        tax = _el(line_settlement, "ram:ApplicableTradeTax")
        _el(tax, "ram:TypeCode", "VAT")
        _el(tax, "ram:CategoryCode", (line.vat_category or VatCategory.STANDARD).value)
        _el(tax, "ram:RateApplicablePercent", _rate(line.vat_rate))
        summ = _el(line_settlement, "ram:SpecifiedTradeSettlementLineMonetarySummation")
        _el(summ, "ram:LineTotalAmount", _amount(line.net_amount))

    agreement = _el(tx, "ram:ApplicableHeaderTradeAgreement")
    _party_el(
        agreement,
        "ram:SellerTradeParty",
        inv.supplier,
        supplier.street,
        supplier.postcode,
        supplier.city,
    )
    _party_el(agreement, "ram:BuyerTradeParty", inv.buyer, buyer.street, buyer.postcode, buyer.city)
    _el(tx, "ram:ApplicableHeaderTradeDelivery")

    settlement = _el(tx, "ram:ApplicableHeaderTradeSettlement")
    _el(settlement, "ram:InvoiceCurrencyCode", inv.currency)
    # One header tax breakdown per rate. The amount is the stated total VAT split by rate;
    # with a single rate per invoice (as generated) it is simply total_vat.
    rates = sorted({line.vat_rate for line in inv.lines if line.vat_rate is not None})
    assert len(rates) == 1, "generator emits one rate per invoice"
    header_tax = _el(settlement, "ram:ApplicableTradeTax")
    assert inv.total_vat is not None and inv.total_net is not None and inv.total_gross is not None
    _el(header_tax, "ram:CalculatedAmount", _amount(inv.total_vat))
    _el(header_tax, "ram:TypeCode", "VAT")
    _el(header_tax, "ram:BasisAmount", _amount(inv.total_net))
    _el(header_tax, "ram:CategoryCode", "S")
    _el(header_tax, "ram:RateApplicablePercent", _rate(rates[0]))
    if inv.due_date is not None:
        terms = _el(settlement, "ram:SpecifiedTradePaymentTerms")
        _date_el(terms, "ram:DueDateDateTime", inv.due_date)

    summary = _el(settlement, "ram:SpecifiedTradeSettlementHeaderMonetarySummation")
    lines_total = sum((line.net_amount or Decimal(0) for line in inv.lines), Decimal(0))
    _el(summary, "ram:LineTotalAmount", _amount(lines_total))
    _el(summary, "ram:TaxBasisTotalAmount", _amount(inv.total_net))
    _el(summary, "ram:TaxTotalAmount", _amount(inv.total_vat), currencyID=inv.currency or "EUR")
    _el(summary, "ram:GrandTotalAmount", _amount(inv.total_gross))
    _el(summary, "ram:DuePayableAmount", _amount(inv.total_gross))
    return bytes(etree.tostring(root, xml_declaration=True, encoding="UTF-8", pretty_print=True))


# --- Visible PDF ----------------------------------------------------------------------


def render_pdf(inv: Invoice) -> bytes:
    buf = io.BytesIO()
    # invariant=1: no timestamps or random IDs, so the base PDF is reproducible.
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    _, height = A4
    y = height - 50

    def line(text: str, x: float = 50, size: int = 10, bold: bool = False) -> None:
        nonlocal y
        c.setFont("Helvetica-Bold" if bold else "Helvetica", size)
        c.drawString(x, y, text)
        y -= size + 5

    line(f"FACTURE {inv.number}", size=16, bold=True)
    line(f"Date : {inv.issue_date:%d/%m/%Y}" if inv.issue_date else "Date : -")
    line(f"Échéance : {inv.due_date:%d/%m/%Y}" if inv.due_date else "Échéance : -")
    y -= 10
    for title, party in (("Fournisseur", inv.supplier), ("Client", inv.buyer)):
        line(title, bold=True)
        line(party.name or "")
        line(party.address or "")
        line(f"SIREN {party.siren}  -  TVA {party.vat_number}")
        y -= 5
    y -= 10
    line(
        "Désignation                                   Qté     PU HT    TVA %     Total HT",
        bold=True,
    )
    for item in inv.lines:
        c.setFont("Helvetica", 10)
        c.drawString(50, y, item.description or "")
        c.drawRightString(330, y, f"{item.quantity}")
        c.drawRightString(400, y, f"{item.unit_price}")
        c.drawRightString(460, y, f"{item.vat_rate}")
        c.drawRightString(540, y, f"{item.net_amount}")
        y -= 15
    y -= 15
    for label, value in (
        ("Total HT", inv.total_net),
        ("TVA", inv.total_vat),
        ("Total TTC", inv.total_gross),
    ):
        c.setFont("Helvetica-Bold", 10)
        c.drawString(380, y, label)
        c.drawRightString(540, y, f"{value} {inv.currency}")
        y -= 15
    c.setFont("Helvetica", 7)
    c.drawString(50, 30, "Document de démonstration - données fictives.")
    c.showPage()
    c.save()
    return buf.getvalue()


def to_facturx(inv: Invoice, profile_id: str, supplier: Company, buyer: Company) -> bytes:
    xml = build_cii(inv, profile_id, supplier, buyer)
    pdf: bytes = generate_from_binary(render_pdf(inv), xml, check_xsd=True, lang="fr-FR")
    return pdf


# --- Dataset plan ---------------------------------------------------------------------


def main() -> None:
    rng = random.Random(SEED)
    client, suppliers = build_companies(rng)
    other_buyer = replace(
        client,
        name="Société Tierce SARL",
        siren=random_siren(rng),
        street="1 rue Nationale",
        postcode="59000",
        city="Lille",
    )
    other_buyer = replace(other_buyer, siret=siret_for(other_buyer.siren, rng))

    # 19 clean invoices + 11 with one error each = 30.
    plan: list[str] = ["clean"] * 19 + [*SCENARIOS, "duplicate", "wrong_buyer"]
    rng.shuffle(plan)
    # A duplicate needs an earlier invoice to copy; move it away from the front.
    plan.remove("duplicate")
    plan.insert(len(plan) // 2, "duplicate")

    invoices_dir = OUT_DIR / "invoices"
    invoices_dir.mkdir(exist_ok=True)
    for old in invoices_dir.glob("*.pdf"):
        old.unlink()

    labels = []
    produced: list[tuple[Invoice, SupplierProfile]] = []
    for idx, scenario in enumerate(plan, start=1):
        number = f"F-{2026}-{idx:04d}"
        # BASIC for every third invoice, EN 16931 for the rest.
        profile_id = PROFILE_BASIC if idx % 3 == 0 else PROFILE_EN16931
        supplier = suppliers[idx % len(suppliers)]
        buyer_company = client
        expected: tuple[Issue, ...] = ()

        if scenario == "duplicate":
            # Same supplier, number and amount as an earlier clean invoice: a resend.
            original, supplier = next(p for p in produced if p[0].number is not None)
            inv = original
            expected = ((CheckCode.DUPLICATE, B),)
        else:
            inv = make_invoice(rng, number, supplier, client)
            if scenario == "wrong_buyer":
                buyer_company = other_buyer
                inv = inv.model_copy(update={"buyer": other_buyer.to_party()})
                expected = ((CheckCode.BUYER, B),)
            elif scenario in SCENARIOS:
                inv = SCENARIOS[scenario].mutate(inv, rng)
                expected = SCENARIOS[scenario].expected

        pdf = to_facturx(inv, profile_id, supplier.company, buyer_company)
        filename = f"INV-{idx:03d}.pdf"
        (invoices_dir / filename).write_bytes(pdf)
        if scenario == "clean":
            produced.append((inv, supplier))
        labels.append(
            {
                "file": filename,
                "scenario": scenario,
                "profile": "BASIC" if profile_id == PROFILE_BASIC else "EN 16931",
                "document_hash": sha256_of(pdf),
                "expected_issues": [{"code": c.value, "severity": s.value} for c, s in expected],
                "invoice": json.loads(
                    inv.model_dump_json(exclude={"source_type", "document_hash"})
                ),
                "label_status": "generated, not human-reviewed",
            }
        )

    with (OUT_DIR / "labels.jsonl").open("w", encoding="utf-8") as f:
        for label in labels:
            f.write(json.dumps(label, ensure_ascii=False) + "\n")

    manifest = {
        "seed": SEED,
        "reference_date": REFERENCE_DATE.isoformat(),
        "client": {"name": client.name, "siren": client.siren, "vat_number": client.vat_number},
        "count": len(labels),
    }
    (OUT_DIR / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    )
    print(f"wrote {len(labels)} invoices to {invoices_dir}")


if __name__ == "__main__":
    main()
