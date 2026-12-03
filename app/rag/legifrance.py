"""Download selected law articles from Légifrance (PISTE API), CLAUDE.md section 11.

    uv run python -m app.rag.legifrance     # needs OAUTH_CRED_CLIENT_ID / _SECRET_KEY

BOFiP is the administration's commentary; these are the texts it comments. The
selection (`SELECTED`) covers what a supplier invoice needs: rates, who owes the tax
(reverse charge), intra-EU acquisitions, place of supply of services, chargeable event,
deduction and its exclusions, invoicing and mandatory mentions.

On 1 January 2027 most CGI VAT articles are repealed and their content moves to the
code des impositions sur les biens et services (CIBS), by ordonnance n° 2025-1247
(open question 20). So for each selected article we keep:
- the version in force today, and any version already published for a later date;
- every CIBS article that Légifrance itself links to it as its successor
  ("concordance"), in the versions in force today or later.
Nobody picks CIBS numbers by hand, and invoices dated before or after the switch each
find the text that applied to them (decisions M3-9).

The raw articles are written to `data/rag/legifrance_articles.jsonl` and committed, so
the index can be rebuilt without PISTE credentials. Licence: Légifrance data (DILA) is
reusable under the Licence Ouverte v2.0, with attribution and date.
"""

import json
import logging
import sys
import time
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel

from app.core.config import get_settings

log = logging.getLogger(__name__)

SOURCE_NAME = "Légifrance"
LICENCE = "Licence Ouverte v2.0 (Etalab), DILA"
RAW_FILE = Path(__file__).resolve().parents[2] / "data" / "rag" / "legifrance_articles.jsonl"
META_FILE = RAW_FILE.with_name("legifrance_meta.json")

HOSTS = {
    "sandbox": ("https://sandbox-oauth.piste.gouv.fr", "https://sandbox-api.piste.gouv.fr"),
    "production": ("https://oauth.piste.gouv.fr", "https://api.piste.gouv.fr"),
}
API_PATH = "/dila/legifrance/lf-engine-app/"
PAUSE_SECONDS = 0.5  # between calls: PISTE answers 429 to fast clients
MAX_ATTEMPTS = 6

CGI = "Code général des impôts"
CGI_ANNEX_II = "Code général des impôts, annexe II"
COMMERCE = "Code de commerce"

# (code as Légifrance names it, article number, why it is here)
SELECTED: tuple[tuple[str, str, str], ...] = (
    (CGI, "256 bis", "intra-EU acquisitions of goods"),
    (CGI, "258 C", "place of intra-EU acquisitions"),
    (CGI, "259", "place of supply of services, B2B general rule"),
    (CGI, "269", "chargeable event and when VAT becomes due"),
    (CGI, "271", "right to deduct"),
    (CGI, "278", "standard rate"),
    (CGI, "278-0 bis", "reduced rate 5.5 %"),
    (CGI, "278 bis", "intermediate rate 10 % (goods)"),
    (CGI, "278 quater", "10 % on some medicines"),
    (CGI, "279", "intermediate rate 10 % (services)"),
    (CGI, "281 octies", "special rate 2.1 %"),
    (CGI, "283", "who owes the tax: reverse charge"),
    (CGI, "289", "invoicing obligations"),
    (CGI, "289 bis", "electronic invoicing"),
    (CGI, "293 B", "VAT franchise (small businesses)"),
    (CGI_ANNEX_II, "206", "deduction exclusions (passenger transport, lodging, gifts)"),
    (CGI_ANNEX_II, "242 nonies A", "mandatory invoice mentions"),
    (COMMERCE, "L441-9", "commercial invoice mentions, payment date"),
)

# Short names used in document ids, as lawyers write them.
SHORT = {
    CGI: "CGI",
    CGI_ANNEX_II: "CGI ann. II",
    COMMERCE: "C. com.",
    "Code des impositions sur les biens et services": "CIBS",
}
CIBS_TEXT_ID = "LEGITEXT000044595989"

# Version states: in force now (VIGUEUR, or ABROGE_DIFF = repeal already scheduled) and
# published for a later date (VIGUEUR_DIFF). Past versions (MODIFIE, ABROGE) and versions
# that never applied (MODIFIE_MORT_NE) are not kept.
CURRENT = ("VIGUEUR", "ABROGE_DIFF")
FUTURE = ("VIGUEUR_DIFF",)

# Légifrance writes "no end date" as a far-future date: 2999-01-01, or 2222-02-22 when a
# repeal is announced without a fixed date. Both mean "end not known".
OPEN_END = date(2222, 1, 1)


class LegalArticle(BaseModel):
    article_id: str  # LEGIARTI id of this version
    code: str
    num: str
    document_id: str  # e.g. "CGI art. 283", "CIBS art. L213-151"
    section_path: list[str]
    start: date
    end: date | None  # exclusive; None when not known
    state: str
    url: str
    html: str


class PisteClient:
    """Minimal Légifrance client: OAuth client credentials, then JSON POSTs."""

    def __init__(self, client_id: str, secret: str, env: str = "sandbox", timeout: float = 60):
        oauth, api = HOSTS[env]
        token = httpx.post(
            f"{oauth}/api/oauth/token",
            data={
                "grant_type": "client_credentials",
                "client_id": client_id,
                "client_secret": secret,
                "scope": "openid",
            },
            timeout=timeout,
        )
        token.raise_for_status()
        self._http = httpx.Client(
            base_url=api + API_PATH,
            headers={"Authorization": f"Bearer {token.json()['access_token']}"},
            timeout=timeout,
        )

    def post(self, endpoint: str, body: dict[str, Any]) -> dict[str, Any]:
        """POST with a pause between calls, and exponential backoff on 429 (PISTE quota)."""
        for attempt in range(MAX_ATTEMPTS):
            time.sleep(PAUSE_SECONDS)
            response = self._http.post(endpoint, json=body)
            if response.status_code != 429 or attempt == MAX_ATTEMPTS - 1:
                break
            delay = float(response.headers.get("Retry-After") or 2 ** (attempt + 1))
            log.info("PISTE rate limit, waiting %.0f s", delay)
            time.sleep(min(delay, 120))
        response.raise_for_status()
        result: dict[str, Any] = response.json()
        return result

    def article(self, article_id: str) -> dict[str, Any]:
        found: dict[str, Any] = self.post("consult/getArticle", {"id": article_id})["article"]
        return found

    def any_version_id(self, code: str, num: str) -> str:
        """Id of some version of article `num` of `code`. getArticleWithIdAndNum returns
        null for articles with many versions, so search by number instead."""
        body = {
            "recherche": {
                "champs": [
                    {
                        "typeChamp": "NUM_ARTICLE",
                        "criteres": [{"typeRecherche": "EXACTE", "valeur": num, "operateur": "ET"}],
                        "operateur": "ET",
                    }
                ],
                "filtres": [{"facette": "NOM_CODE", "valeurs": [code]}],
                "pageNumber": 1,
                "pageSize": 50,
                "operateur": "ET",
                "sort": "PERTINENCE",
                "typePagination": "ARTICLE",
            },
            "fond": "CODE_DATE",
        }
        for result in self.post("search", body).get("results", []):
            for section in result.get("sections") or []:
                for extract in section.get("extracts") or []:
                    if extract.get("title") == num:
                        return str(extract["id"])
        raise LookupError(f"{code} art. {num} not found")


def _date(ms: int) -> date:
    return datetime.fromtimestamp(ms / 1000, UTC).date()


def to_article(raw: dict[str, Any], code: str) -> LegalArticle:
    end = _date(raw["dateFin"])
    sections = [s.strip() for s in (raw.get("fullSectionsTitre") or "").split("&gt;")]
    return LegalArticle(
        article_id=raw["id"],
        code=code,
        num=raw["num"],
        document_id=f"{SHORT[code]} art. {raw['num']}",
        section_path=[s.replace("&amp;", "&") for s in sections if s],
        start=_date(raw["dateDebut"]),
        end=None if end >= OPEN_END else end,
        state=raw["etat"],
        url=f"https://www.legifrance.gouv.fr/codes/article_lc/{raw['id']}",
        html=raw.get("texteHtml") or raw.get("texte") or "",
    )


def kept_versions(client: PisteClient, any_id: str, code: str) -> list[dict[str, Any]]:
    """The versions of an article that apply today or later."""
    versions = client.article(any_id).get("articleVersions") or []
    current = [v for v in versions if v["etat"] in CURRENT][-1:]
    future = [v for v in versions if v["etat"] in FUTURE]
    return [client.article(v["id"]) for v in current + future]


def fetch(client: PisteClient) -> list[LegalArticle]:
    articles: dict[str, LegalArticle] = {}
    successors: set[str] = set()
    for code, num, _why in SELECTED:
        for raw in kept_versions(client, client.any_version_id(code, num), code):
            articles[raw["id"]] = to_article(raw, code)
            successors |= {
                link["articleId"]
                for link in raw.get("lienConcordes") or []
                if link.get("textCid") == CIBS_TEXT_ID and link.get("articleId")
            }
        log.info("%s art. %s: %d CIBS successors so far", SHORT[code], num, len(successors))
    cibs = "Code des impositions sur les biens et services"
    for successor in sorted(successors):
        for raw in kept_versions(client, successor, cibs):
            articles[raw["id"]] = to_article(raw, cibs)
    return sorted(articles.values(), key=lambda a: (a.document_id, a.start))


def save(articles: list[LegalArticle], env: str, path: Path = RAW_FILE) -> None:
    path.write_text("".join(a.model_dump_json() + "\n" for a in articles), encoding="utf-8")
    meta = {
        "source": SOURCE_NAME,
        "publisher": "DILA",
        "licence": LICENCE,
        "api": f"PISTE Légifrance ({env})",
        "downloaded_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "selected": [f"{SHORT[c]} art. {n}" for c, n, _ in SELECTED],
        "article_versions": len(articles),
    }
    META_FILE.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def load(path: Path = RAW_FILE) -> list[LegalArticle]:
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    return [LegalArticle.model_validate_json(line) for line in lines]


def load_meta() -> dict[str, Any]:
    return dict(json.loads(META_FILE.read_text(encoding="utf-8"))) if META_FILE.exists() else {}


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    s = get_settings()
    if not (s.piste_client_id and s.piste_client_secret):
        print("Set OAUTH_CRED_CLIENT_ID and OAUTH_CRED_SECRET_KEY in .env", file=sys.stderr)
        return 1
    client = PisteClient(
        s.piste_client_id.get_secret_value(), s.piste_client_secret.get_secret_value(), s.piste_env
    )
    articles = fetch(client)
    save(articles, s.piste_env)
    chars = sum(len(a.html) for a in articles)
    print(f"{len(articles)} article versions ({chars} characters of HTML) -> {RAW_FILE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
