"""Schema for the corpus, its lifecycle and the query log.

Everything is idempotent so a redeploy can run it at startup: an existing
deployment keeps its data and gains the new columns.
"""
from __future__ import annotations

from .config import EMBED_DIM, EMBED_MODEL, EMBED_VERSION

SCHEMA = f"""
create extension if not exists vector;

create table if not exists rag_collections (
  id serial primary key,
  name text unique not null,
  description text not null default '',
  licence text not null default '',
  embedding_model text not null default '{EMBED_MODEL}',
  embedding_version text not null default '{EMBED_VERSION}',
  created_at timestamptz not null default now()
);

create table if not exists rag_documents (
  id serial primary key,
  collection_id int references rag_collections(id) on delete cascade,
  source_path text not null,
  title text not null,
  url text not null default '',
  licence text not null default '',
  commit_sha text not null default '',
  chunk_count int not null default 0,
  status text not null default 'indexed',
  content_hash text,
  byte_size int,
  failure_reason text,
  raw_text text,
  embedding_version text not null default '{EMBED_VERSION}',
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

-- A deployment that already has the pre-collection tables gains the new columns
-- here rather than being recreated.
alter table rag_documents add column if not exists collection_id int references rag_collections(id) on delete cascade;
alter table rag_documents add column if not exists status text not null default 'indexed';
alter table rag_documents add column if not exists content_hash text;
alter table rag_documents add column if not exists byte_size int;
alter table rag_documents add column if not exists failure_reason text;
alter table rag_documents add column if not exists raw_text text;
alter table rag_documents add column if not exists embedding_version text not null default '{EMBED_VERSION}';
alter table rag_documents add column if not exists created_at timestamptz not null default now();
alter table rag_documents add column if not exists updated_at timestamptz not null default now();
alter table rag_documents alter column url set default '';

create unique index if not exists rag_documents_source_path_idx
  on rag_documents (source_path);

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

create table if not exists rag_query_log (
  id bigserial primary key,
  trace_id text unique not null,
  question text not null,
  operation text not null,
  status text not null,
  top_source text,
  best_similarity double precision,
  passage_count int not null default 0,
  embed_ms int,
  search_ms int,
  answer_ms int,
  created_at timestamptz not null default now()
);

create index if not exists rag_query_log_created_idx on rag_query_log (created_at desc);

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
