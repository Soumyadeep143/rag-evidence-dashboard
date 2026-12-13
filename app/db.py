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


def corpus_stats() -> dict:
    with connection() as conn:
        row = conn.execute(
            "select (select count(*) from rag_documents), (select count(*) from rag_chunks)"
        ).fetchone()
    return {"documents": int(row[0]), "chunks": int(row[1])}


def chunks_for_document(document_id: int) -> int:
    with connection() as conn:
        return int(
            conn.execute("select count(*) from rag_chunks where document_id = %s", (document_id,)).fetchone()[0]
        )
