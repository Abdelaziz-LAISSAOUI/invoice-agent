"""Download BOFiP-Impôts VAT publications in force (CLAUDE.md section 11).

The bofip.impots.gouv.fr pages refuse automated downloads, so the source is the official
open-data export of the same publications: dataset `bofip-vigueur` on
data.economie.gouv.fr (DGFiP, Licence Ouverte v2.0). Attribution: "BOFiP-Impôts, DGFiP".

Only the documents that matter for supplier invoices are kept (`PREFIXES`); the whole VAT
series is about 1.8M tokens, too much for the free embedding quota and mostly irrelevant
(sector regimes, real estate, exports).
"""

from datetime import date

import httpx
from pydantic import BaseModel

DATASET = "bofip-vigueur"
EXPORT_URL = (
    f"https://data.economie.gouv.fr/api/explore/v2.1/catalog/datasets/{DATASET}/exports/json"
)
DATASET_URL = f"https://data.economie.gouv.fr/api/explore/v2.1/catalog/datasets/{DATASET}"
SOURCE_NAME = "BOFiP-Impôts"
LICENCE = "Licence Ouverte v2.0 (Etalab)"

# Each prefix also selects its sub-documents (BOI-TVA-LIQ selects BOI-TVA-LIQ-30-10-10).
PREFIXES = (
    "BOI-TVA-LIQ",  # rates: standard, reduced, special
    "BOI-TVA-DED",  # right to deduct, exclusions, formal conditions
    "BOI-TVA-DECLA-30-20",  # invoicing rules and mandatory mentions
    "BOI-TVA-DECLA-10-10-20",  # who owes the tax: reverse charge, non-established sellers
    "BOI-TVA-DECLA-10-20",  # who owes the tax on intra-EU acquisitions
    "BOI-TVA-CHAMP-10-10-40-20",  # intra-EU acquisitions of goods
    "BOI-TVA-CHAMP-20-30",  # place of intra-EU acquisitions
    "BOI-TVA-CHAMP-20-50",  # place of supply of services (B2B general rule)
    "BOI-TVA-BASE-20",  # chargeable event and when VAT becomes due
)


class BofipDocument(BaseModel):
    document_id: str  # identifiant_juridique, e.g. BOI-TVA-LIQ-30-10-10
    title: str
    publication_date: date  # debut_de_validite: start of validity of this version
    url: str  # permalien
    html: str


def selection_filter(prefixes: tuple[str, ...] = PREFIXES) -> str:
    """ODSQL `where` clause for the selected documents (content only, no news items)."""
    starts = " or ".join(f'startswith(identifiant_juridique,"{p}")' for p in prefixes)
    return f'serie="TVA" and type="Contenu" and ({starts})'


def download(prefixes: tuple[str, ...] = PREFIXES, timeout: float = 120) -> list[BofipDocument]:
    params = {
        "where": selection_filter(prefixes),
        "select": "identifiant_juridique,titre,debut_de_validite,permalien,contenu_html",
    }
    response = httpx.get(EXPORT_URL, params=params, timeout=timeout)
    response.raise_for_status()
    docs = [
        BofipDocument(
            document_id=r["identifiant_juridique"],
            title=r["titre"],
            publication_date=r["debut_de_validite"],
            url=r["permalien"],
            html=r["contenu_html"] or "",
        )
        for r in response.json()
    ]
    return sorted(docs, key=lambda d: d.document_id)


def dataset_modified(timeout: float = 30) -> str:
    """Last update of the dataset, for attribution (Licence Ouverte asks for it)."""
    response = httpx.get(DATASET_URL, timeout=timeout)
    response.raise_for_status()
    return str(response.json()["metas"]["default"]["modified"])
