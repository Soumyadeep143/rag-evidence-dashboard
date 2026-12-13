"""Postgres + pgvector access."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

import psycopg
from pgvector.psycopg import register_vector

from .config import DATABASE_URL, EMBED_DIM

SCHEMA = f"""
create extension if not exists vector;

create table if not exists rag_documents (
  id serial primary key,
  source_path text unique not null,
  title text not null,
  url text not null,
  licence text not null,
  commit_sha text not null,
  chunk_count int not null default 0
);

create table if not exists rag_chunks (
  id serial primary key,
  document_id int not null references rag_documents(id) on delete cascade,
  ord int not null,
  heading_path text not null,
  text text not null,
  char_start int not null,
  char_end int not null,
  embedding vector({EMBED_DIM}) not null
);

create index if not exists rag_chunks_embedding_idx
  on rag_chunks using hnsw (embedding vector_cosine_ops);

create table if not exists rag_eval_runs (
  id serial primary key,
  started_at timestamptz not null,
  finished_at timestamptz not null,
  retrieval_hit_rate double precision not null,
  answer_correctness double precision not null,
  cases_total int not null,
  top_k int not null,
  threshold double precision not null,
  answer_model text not null,
  embed_model text not null,
  detail jsonb not null
);
"""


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
