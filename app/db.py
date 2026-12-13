"""Postgres + pgvector access."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

import psycopg
from pgvector.psycopg import register_vector

from .config import DATABASE_URL
from .schema import SCHEMA




@contextmanager
def connection() -> Iterator[psycopg.Connection]:
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not set")
    with psycopg.connect(DATABASE_URL, connect_timeout=20) as conn:
        register_vector(conn)
        yield conn


def init_schema() -> None:
    with connection() as conn:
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
