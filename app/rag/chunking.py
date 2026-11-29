"""Split BOFiP documents by legal structure (CLAUDE.md section 11), not by fixed size.

BOFiP content is HTML: headings h1..h6 (I., A., 1., ...) and numbered paragraphs (a
`numero-de-paragraphe` element holding "10", "20", ... followed by the paragraph's text).
Lawyers cite "BOI-TVA-DED-30-30-20 § 10", so one chunk is one numbered paragraph, with
its heading path kept for context and display. Text before the first number becomes an
"intro" chunk. A paragraph longer than `MAX_CHARS` is split at element boundaries, since
the embedding model takes about 2,000 tokens per text.
"""

import re
import unicodedata
from datetime import date

from lxml import html as lxml_html
from lxml.etree import ParserError
from lxml.html import HtmlElement
from pydantic import BaseModel

from app.rag.sources import SOURCE_NAME, BofipDocument

MAX_CHARS = 4000
HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}


class Chunk(BaseModel):
    chunk_id: str  # e.g. "BOI-TVA-DED-30-30-20 §10", or "... §10 (2)" for a split part
    source: str
    document_id: str
    title: str
    section_path: list[str]
    paragraph: str | None  # BOFiP paragraph number, None for the intro
    publication_date: date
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
