"""Postgres + pgvector access."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

import psycopg
from pgvector.psycopg import register_vector

from .config import DATABASE_URL
from .schema import SCHEMA


def _connect() -> psycopg.Connection:
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not set")
    return psycopg.connect(DATABASE_URL, connect_timeout=20)


@contextmanager
def connection() -> Iterator[psycopg.Connection]:
    """A connection with the pgvector type registered.

    Only usable once the schema exists: register_vector() resolves the `vector`
    type at connect time, and a database that has never been initialised does not
    have it yet.
    """
    with _connect() as conn:
        register_vector(conn)
        yield conn


def init_schema() -> None:
    """Create the extension, the tables and the additive migrations.

    Deliberately on a raw connection: on a virgin database the `vector` type does
    not exist until `create extension vector` below has run, so a connection that
    registers the type first would fail before this could create it. This is what
    makes bring-your-own-Postgres and restore-from-backup work.
    """
    with _connect() as conn:
        conn.execute(SCHEMA)
        conn.commit()


def corpus_stats(sandbox_prefix: str = "sandbox-") -> dict:
    """The shared corpus, with visitor sandboxes counted separately.

    A single total would answer "how big is the corpus" with a number that includes
    documents only their author can retrieve, which is the kind of number that quietly
    stops matching what the site serves.
    """
    with connection() as conn:
        row = conn.execute(
            "select"
            " (select count(*) from rag_documents d join rag_collections c on c.id = d.collection_id"
            "   where c.name not like %(p)s),"
            " (select count(*) from rag_chunks ch join rag_documents d on d.id = ch.document_id"
            "   join rag_collections c on c.id = d.collection_id where c.name not like %(p)s),"
            " (select count(*) from rag_documents d join rag_collections c on c.id = d.collection_id"
            "   where c.name like %(p)s)",
            {"p": f"{sandbox_prefix}%"},
        ).fetchone()
    return {"documents": int(row[0]), "chunks": int(row[1]), "sandbox_documents": int(row[2])}


def chunks_for_document(document_id: int) -> int:
    with connection() as conn:
        return int(
            conn.execute("select count(*) from rag_chunks where document_id = %s", (document_id,)).fetchone()[0]
        )
