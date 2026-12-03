"""What the agent's `search_tax_rules` tool calls: retrieval over the loaded index.

`TaxSearch` returns None when no tax source is loaded (fresh database, no snapshot), so
the tool can tell the model "nothing is indexed, cite nothing" rather than "no match".
"""

from collections.abc import Callable
from datetime import date

from sqlalchemy import Connection, text
from sqlalchemy.exc import DBAPIError

from app.rag.embed import Embedder
from app.rag.store import Hit, search

TOP_K = 5

TaxSearch = Callable[[str, date], list[Hit] | None]


def no_tax_search(query: str, as_of: date) -> list[Hit] | None:
    return None


def index_is_loaded(conn: Connection) -> bool:
    if conn.dialect.name != "postgresql":
        return False  # SQLite (unit tests, local runs without PostgreSQL)
    try:
        with conn.begin_nested():
            return bool(conn.execute(text("SELECT EXISTS (SELECT 1 FROM rag_chunks)")).scalar())
    except DBAPIError:  # table missing: migration 0003 not applied
        return False


def make_tax_search(conn: Connection, embedder: Embedder, k: int = TOP_K) -> TaxSearch:
    loaded = index_is_loaded(conn)

    def tax_search(query: str, as_of: date) -> list[Hit] | None:
        if not loaded:
            return None
        return search(conn, embedder, query, k=k, as_of=as_of)

    return tax_search
