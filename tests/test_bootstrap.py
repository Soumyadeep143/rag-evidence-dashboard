"""A database that has never been used must be initialisable by the app itself.

This is the bring-your-own-Postgres and restore-from-backup path. It regressed
once: connections registered the pgvector type before `create extension vector`
had run, so a virgin database raised "vector type not found" and the app never
created its own schema. Supabase hid it because the extension was enabled by
hand there.
"""
import os
import uuid

import psycopg
import pytest

pytestmark = pytest.mark.skipif(
    not os.getenv("DATABASE_URL"), reason="needs DATABASE_URL to create and inspect a scratch database"
)

from app import db  # noqa: E402


def _admin_url(base: str) -> str:
    return base.rsplit("/", 1)[0] + "/postgres"


@pytest.fixture
def virgin_database(monkeypatch):
    base = os.environ["DATABASE_URL"]
    name = f"bootstrap_{uuid.uuid4().hex[:8]}"
    admin = _admin_url(base)
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(f'create database "{name}"')
    fresh = base.rsplit("/", 1)[0] + "/" + name
    try:
        monkeypatch.setattr(db, "DATABASE_URL", fresh)
        yield fresh
    finally:
        monkeypatch.undo()
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(f'drop database if exists "{name}" with (force)')


def test_init_schema_creates_the_extension_and_tables_on_a_virgin_database(virgin_database):
    db.init_schema()

    with db.connection() as conn:
        extensions = {
            row[0] for row in conn.execute("select extname from pg_extension").fetchall()
        }
        tables = {
            row[0]
            for row in conn.execute(
                "select table_name from information_schema.tables where table_schema = 'public'"
            ).fetchall()
        }
        dimension = conn.execute(
            "select atttypmod from pg_attribute"
            " where attrelid = 'rag_chunks'::regclass and attname = 'embedding'"
        ).fetchone()[0]

    assert "vector" in extensions, "the extension the app depends on must be created by the app"
    assert {"rag_collections", "rag_documents", "rag_chunks", "rag_query_log", "rag_eval_cases"} <= tables
    assert dimension == 384


def test_schema_step_is_idempotent_on_a_database_it_already_initialised(virgin_database):
    db.init_schema()
    db.init_schema()
    with db.connection() as conn:
        indexes = {
            row[0] for row in conn.execute("select indexname from pg_indexes where schemaname = 'public'").fetchall()
        }
    assert "rag_chunks_embedding_idx" in indexes
