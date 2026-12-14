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

-- A source path identifies a document inside its collection. Two collections may
-- legitimately hold the same runbook, so the uniqueness is composite.
drop index if exists rag_documents_source_path_idx;
create unique index if not exists rag_documents_collection_source_path_idx
  on rag_documents (collection_id, source_path);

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

-- Lexical half of hybrid retrieval. Generated from the chunk text, so an existing
-- corpus gains it without re-embedding anything.
alter table rag_chunks add column if not exists tsv tsvector
  generated always as (to_tsvector('english', text)) stored;

create index if not exists rag_chunks_tsv_idx on rag_chunks using gin (tsv);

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
alter table rag_query_log add column if not exists collections text;
alter table rag_query_log add column if not exists document_id int;
alter table rag_query_log add column if not exists request_id text;
alter table rag_query_log add column if not exists cached boolean not null default false;
-- Who asked. The query log holds other people's words, so a listing without a session
-- filter would show one visitor what another asked.
alter table rag_query_log add column if not exists session_id text;
create index if not exists rag_query_log_session_idx on rag_query_log (session_id, created_at desc);

-- A saved test query is a question plus the retrieval configuration it was
-- judged under, so a result can be reproduced instead of remembered.
create table if not exists rag_saved_queries (
  id serial primary key,
  label text not null,
  question text not null,
  collections text not null default '',
  top_k int,
  threshold double precision,
  notes text not null default '',
  created_at timestamptz not null default now()
);

-- A saved query belongs to the session that saved it: a listing without a session
-- filter would show one visitor another's saved questions.
alter table rag_saved_queries add column if not exists session_id text;

-- The evaluation dataset is data, not a file in the repo: cases can be added,
-- retired and re-run without a deploy.
create table if not exists rag_eval_cases (
  id serial primary key,
  question text not null,
  expected_source text not null default '',
  required_facts jsonb not null default '[]'::jsonb,
  must_refuse boolean not null default false,
  active boolean not null default true,
  created_at timestamptz not null default now()
);

create unique index if not exists rag_eval_cases_question_idx on rag_eval_cases (question);

-- Cases a visitor adds belong to their session; the published dataset is the rows with
-- no session, which is what a run evaluates.
alter table rag_eval_cases add column if not exists session_id text;

-- Which part of the dataset a case belongs to: the ten hand-written seed cases,
-- the heading-derived expansion, or one added through the API. Reported separately
-- so a change in resolution is visible rather than a jump in the score.
alter table rag_eval_cases add column if not exists suite text not null default 'seed';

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

alter table rag_eval_runs add column if not exists retrieval_mode text not null default 'dense';
-- Ranking quality, computed from the same retrieval the run already did: a hit
-- rate alone cannot separate two retrievers that both find the source somewhere
-- in the top k.
alter table rag_eval_runs add column if not exists top1_accuracy double precision;
alter table rag_eval_runs add column if not exists mrr double precision;
-- A run is written as it goes, not at the end: a deploy or a crash then costs the
-- cases not yet reached instead of the whole run, and the duration of a partial run
-- is still a recorded fact.
alter table rag_eval_runs add column if not exists status text not null default 'finished';
-- How many cases actually got an answer. Without this a run where the provider was
-- unavailable reads as "the answers were wrong" instead of "there were no answers".
alter table rag_eval_runs add column if not exists answers_answered int not null default 0;
alter table rag_eval_runs add column if not exists answers_unavailable int not null default 0;
alter table rag_eval_runs add column if not exists answer_coverage double precision;
alter table rag_eval_runs add column if not exists cases_done int not null default 0;

create table if not exists rag_eval_case_results (
  id bigserial primary key,
  run_id int not null references rag_eval_runs(id) on delete cascade,
  case_key text not null,
  question text not null,
  suite text not null default 'seed',
  expected_source text not null default '',
  retrieved_sources jsonb not null default '[]'::jsonb,
  expected_rank int,
  best_similarity double precision,
  retrieval_hit boolean not null default false,
  answer_correct boolean not null default false,
  answer_status text,
  created_at timestamptz not null default now(),
  unique (run_id, case_key)
);

create index if not exists rag_eval_case_results_run_idx on rag_eval_case_results (run_id);
"""
