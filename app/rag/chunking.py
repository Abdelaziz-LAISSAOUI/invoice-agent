"""Split BOFiP documents by legal structure (CLAUDE.md section 11), not by fixed size.

BOFiP content is HTML: headings h1..h6 (I., A., 1., ...) and numbered paragraphs (a
`numero-de-paragraphe` element holding "10", "20", ... followed by the paragraph's text).
Lawyers cite "BOI-TVA-DED-30-30-20 § 10", so one chunk is one numbered paragraph, with
its heading path kept for context and display. Text before the first number becomes an
"intro" chunk. A paragraph longer than `MAX_CHARS` is split at element boundaries, since
the embedding model takes about 2,000 tokens per text.

Law articles from Légifrance (`chunk_article`) are cited as "CGI art. 283, 2": an
article under `ARTICLE_WHOLE_CHARS` is one chunk; a longer one is split at its highest
level of numbered parts (I., A., 1., a.) that occurs at least twice. Each chunk keeps the
dates of its version, so retrieval can tell which text applied on a given date.
"""

import re
import unicodedata
from datetime import date

from lxml import html as lxml_html
from lxml.etree import ParserError
from lxml.html import HtmlElement
from pydantic import BaseModel

from app.rag.legifrance import SOURCE_NAME as LEGIFRANCE
from app.rag.legifrance import LegalArticle
from app.rag.sources import SOURCE_NAME, BofipDocument

MAX_CHARS = 4000
HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}


class Chunk(BaseModel):
    chunk_id: str  # e.g. "BOI-TVA-DED-30-30-20 §10", or "... §10 (2)" for a split part
    source: str
    document_id: str
    title: str
    section_path: list[str]
    paragraph: str | None  # BOFiP paragraph number or article part ("2 bis"); None if whole
    publication_date: date  # start of validity of this version
    valid_until: date | None = None  # end of validity (exclusive); None if not known
    url: str
    text: str

    def text_for_embedding(self) -> str:
        """Title and headings give the vector the context a bare paragraph lacks."""
        return "\n".join([self.title, *self.section_path, self.text])


def clean_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)  # also turns non-breaking spaces into spaces
    return re.sub(r"\s+", " ", text).strip()


def _classes(el: HtmlElement) -> str:
    return str(el.get("class") or "")


def _table_text(table: HtmlElement) -> str:
    rows = []
    for tr in table.iter("tr"):
        cells = [clean_text(td.text_content()) for td in tr if td.tag in ("td", "th")]
        if any(cells):
            rows.append(" | ".join(cells))
    return "\n".join(rows)


def _blocks(root: HtmlElement) -> list[tuple[str, str]]:
    """Flatten the HTML into (kind, text) in reading order: heading level, number or text."""
    out: list[tuple[str, str]] = []

    def walk(node: HtmlElement) -> None:
        for child in node:
            if not isinstance(child.tag, str):
                continue  # comments, processing instructions
            if child.tag in HEADINGS:
                out.append((child.tag, clean_text(child.text_content())))
            elif child.tag == "table":
                out.append(("text", _table_text(child)))
            elif child.tag in ("p", "li"):
                if str(child.get("id") or "").startswith("actualite-liee"):
                    continue  # link to a news item, not doctrine
                text = clean_text(child.text_content())
                kind = "number" if "numero-de-paragraphe" in _classes(child) else "text"
                out.append((kind, text))
            else:
                walk(child)

    walk(root)
    return [(kind, text) for kind, text in out if text]


def _split(parts: list[str]) -> list[str]:
    """Group text blocks into pieces of at most MAX_CHARS (a longer block is cut at spaces)."""
    pieces: list[str] = []
    current = ""
    for part in parts:
        while len(part) > MAX_CHARS:
            cut = part.rfind(" ", 0, MAX_CHARS)
            cut = cut if cut > 0 else MAX_CHARS
            if current:
                pieces.append(current)
                current = ""
            pieces.append(part[:cut])
            part = part[cut:].strip()
        if current and len(current) + 1 + len(part) > MAX_CHARS:
            pieces.append(current)
            current = ""
        current = f"{current}\n{part}" if current else part
    if current:
        pieces.append(current)
    return pieces


def chunk_document(doc: BofipDocument) -> list[Chunk]:
    # The open-data export doubles the quotes of HTML attributes (class=""x""): undo it.
    source = doc.html.replace('""', '"')
    try:
        root = lxml_html.fragment_fromstring(source, create_parent="div")
    except ParserError:
        return []

    headings: list[str] = []
    groups: list[tuple[str | None, list[str], list[str]]] = []  # (number, path, texts)
    current: tuple[str | None, list[str], list[str]] = (None, [], [])
    for kind, text in _blocks(root):
        if kind in HEADINGS:
            level = HEADINGS[kind]
            headings = [*headings[: level - 1], text]
        elif kind == "number":
            groups.append(current)
            current = (text, list(headings), [])
        else:
            current[2].append(text)
    groups.append(current)

    chunks: list[Chunk] = []
    seen: set[str] = set()
    for number, path, texts in groups:
        if not texts:
            continue
        base = f"{doc.document_id} §{number}" if number else f"{doc.document_id} intro"
        if base in seen:  # a repeated number in the source: keep both, distinctly
            base = f"{base} #{len(chunks)}"
        seen.add(base)
        pieces = _split(texts)
        for i, piece in enumerate(pieces, start=1):
            chunks.append(
                Chunk(
                    chunk_id=base if len(pieces) == 1 else f"{base} ({i})",
                    source=SOURCE_NAME,
                    document_id=doc.document_id,
                    title=clean_text(doc.title),
                    section_path=path,
                    paragraph=number,
                    publication_date=doc.publication_date,
                    url=doc.url,
                    text=piece,
                )
            )
    return chunks


# --- Law articles (Légifrance) --------------------------------------------------------

ARTICLE_WHOLE_CHARS = 2000
_SUFFIX = r"(?: (?:bis|ter|quater|quinquies|sexies|septies|octies|nonies|decies))?"
_DASH = "[-\u2013\u2014]"  # hyphen, en dash, em dash
# Part markers at the start of a block, from the highest level down: "I. -", "A. -",
# "2 bis." (or "1 Le ..." without the dot, as in CGI art. 269), "a bis.".
PART_LEVELS = (
    re.compile(rf"^(?P<m>[IVX]+{_SUFFIX})\s?\.?\s?{_DASH}"),
    re.compile(rf"^(?P<m>[A-H]{_SUFFIX})\.\s?{_DASH}"),
    re.compile(rf"^(?P<m>\d+{_SUFFIX})(?:\.|\s(?=[A-ZÀ-Ý]))"),
    re.compile(rf"^(?P<m>[a-z]{_SUFFIX})\.\s"),
)
# A part that only says it was repealed: "a ter. (Abrogé) ;".
_REPEALED = re.compile(rf"^\S+(?: \S+)?\.?\s*{_DASH}?\s*\(Abrog[ée]s?[^)]*\)\s*[;.]?$")


def article_parts(blocks: list[str]) -> list[tuple[str | None, list[str]]]:
    """Group an article's text blocks under its highest repeated level of part markers."""
    for level in PART_LEVELS:
        if sum(1 for b in blocks if level.match(b)) >= 2:
            parts: list[tuple[str | None, list[str]]] = [(None, [])]
            for block in blocks:
                match = level.match(block)
                if match:
                    parts.append((match["m"], []))
                parts[-1][1].append(block)
            return [(marker, texts) for marker, texts in parts if texts]
    return [(None, blocks)]


def chunk_article(article: LegalArticle) -> list[Chunk]:
    try:
        # Légifrance separates some lines with <br/>: keep a space there ("assujetti. Le").
        source = re.sub(r"<br\s*/?>", " ", article.html or "<p></p>")
        root = lxml_html.fragment_fromstring(source, create_parent="div")
    except ParserError:
        return []
    blocks = [text for _kind, text in _blocks(root)]
    if not blocks:
        return []
    total = sum(len(b) for b in blocks)
    parts = [(None, blocks)] if total <= ARTICLE_WHOLE_CHARS else article_parts(blocks)
    code_title = article.code if article.code.startswith("Code") else f"Code {article.code}"
    chunks: list[Chunk] = []
    for marker, texts in parts:
        if len(texts) == 1 and _REPEALED.match(texts[0]):
            continue
        if marker is None and len(parts) > 1:
            marker = "intro"
        base = article.document_id + (f", {marker}" if marker else "")
        pieces = _split(texts)
        for i, piece in enumerate(pieces, start=1):
            suffix = f" ({i})" if len(pieces) > 1 else ""
            chunks.append(
                Chunk(
                    chunk_id=f"{base}{suffix} [{article.start.isoformat()}]",
                    source=LEGIFRANCE,
                    document_id=article.document_id,
                    title=f"{code_title} - article {article.num}",
                    section_path=article.section_path[-3:],
                    paragraph=marker,
                    publication_date=article.start,
                    valid_until=article.end,
                    url=article.url,
                    text=piece,
                )
            )
    return chunks
