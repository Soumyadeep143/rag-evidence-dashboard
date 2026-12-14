# Architecture

## Shape

```
browser ──► Vercel (static Vite build) ──/api/* rewrite──► Render (FastAPI, 1 worker)
                                                              │
                                                              ├── fastembed ONNX, in process (bge-small-en-v1.5, 384d)
                                                              ├── Groq chat completions (openai/gpt-oss-120b)
                                                              └── Supabase Postgres + pgvector
```

The frontend calls `/api/*` on its own origin and the host rewrites that to the API,
so there is no cross-origin request and the API needs no CORS middleware. The API
serves the SPA and the JSON, nothing else.

## Modules

| Module | Responsibility |
| --- | --- |
| `app/main.py` | HTTP surface, request identity and logging, write rate limit, retrieval orchestration, eval runner, export |
| `app/retrieve.py` | one SQL statement per mode: dense cosine, or dense fused with lexical by reciprocal rank fusion; all scope filters applied inside both rankings |
| `app/corpus.py` | document lifecycle (upload, delete, re-index, consistency, embedding versions, stuck-ingestion sweep), saved queries, evaluation dataset |
| `app/chunking.py` | markdown splitting on headings, then paragraph windows with overlap; heading path and character offsets per chunk |
| `app/embed.py` | one process-wide ONNX model instance |
| `app/answer.py` | prompt construction, citation parsing and checking, provider retry, refusal statuses |
| `app/db.py` | connections; `init_schema()` runs on a raw connection so a virgin database can be initialised |
| `app/schema.py` | idempotent DDL, additive migrations |
| `evals/run_eval.py` | the labelled evaluation: incremental writes, metrics, suites |
| `ingest/ingest.py` | the corpus loader: resumable, shardable, pinned to a commit |

## Data model

```
rag_collections   id, name, description, licence, embedding_model, embedding_version
rag_documents     id, collection_id, source_path, title, url, licence, commit_sha,
                  chunk_count, status, content_hash, byte_size, failure_reason,
                  raw_text, embedding_version, timestamps
                  unique (collection_id, source_path)
rag_chunks        id, document_id, ord, heading_path, text, char_start, char_end,
                  embedding vector(384), tsv (generated)
rag_query_log     trace_id, question, operation, status, top_source, best_similarity,
                  passage_count, embed_ms, search_ms, answer_ms, collections,
                  document_id, request_id, cached
rag_eval_runs     started_at, finished_at, metrics, top_k, threshold, models,
                  retrieval_mode, top1_accuracy, mrr, answers_answered,
                  answers_unavailable, answer_coverage, status, cases_done, detail
rag_eval_case_results  run_id, case_key, suite, rank, similarity, hit, correct, status
rag_eval_cases    question, expected_source, required_facts, must_refuse, active, suite
rag_saved_queries label, question, collections, top_k, threshold, notes
```

`rag_documents.raw_text` is what makes re-indexing possible without re-uploading: the
source text is kept so a chunker or embedding change can be applied in place.

## Request flows

**Ask.** validate → embed (in process) → one SQL statement with scope predicates →
split hits at the threshold → if nothing clears it, return `no_evidence` **without
calling the answer model** → if `retrieve_only`, return the passages → else generate a
cited answer, check every citation against the passages that exist → log the request
with its trace id, scope and timings. An answer cache keyed on question, scope, top_k
and threshold serves repeats for 120 seconds.

**Compare.** one embedding, one search at the widest `top_k`, then each configuration's
threshold and cut-off applied to that same ranked list. The comparison isolates the
configuration instead of comparing two different searches.

**Ingest.** insert the document row as `processing` → chunk → embed in batches of 64 →
insert chunks and flip to `indexed` in one transaction; on failure delete any partial
chunks and mark `failed` with the reason. A document interrupted mid-ingest is
reported by the consistency check and closed out at the next startup.

**Evaluate.** open the run row as `running` → for each case: retrieve, generate, score,
**write the case immediately** and advance `cases_done` → at the end compute metrics
and flip the row to `finished`. A restart marks an abandoned run `interrupted` with its
partial case results intact.

## Retrieval, precisely

Dense: `1 - (embedding <=> q)` over an HNSW cosine index, top k.
Hybrid: the dense ranking and a `websearch_to_tsquery` lexical ranking are fused by
reciprocal rank fusion (`1/(60+rank)`), on ranks because a cosine and `ts_rank_cd` are
not on one scale. The similarity shown is always the cosine; the fused score is only
the ordering. Default is dense, because hybrid has not been measured better.

Scope filters are applied inside both rankings, so a narrow scope returns fewer
passages rather than padding from outside it.

## Failure modes, and what each does

| Failure | Behaviour |
| --- | --- |
| Database unreachable | 503 `database_unavailable`, plain wording; a query defect is a 500 `corpus_query_failed` so an outage is never blamed for a bug |
| Embedding model fails to load | 503 `embedding_unavailable` |
| Answer provider rate-limits or errors | `answer_unavailable`, passages still returned, retry control; four attempts with backoff, serialised behind a lock |
| Provider returns no citation | `uncited`: shown as unsupported, never as fact |
| Ingestion fails | `failed` document with the reason, no chunks left searchable |
| Ingestion interrupted | `stuck_processing` in the consistency check, closed out at startup |
| Eval killed by a deploy | run marked `interrupted`, cases it reached are kept |
| Proxy timeout on a slow upload | 502 to the caller while the ingest completes; the document is indexed |

## Scaling limits, measured

One free Render instance, one worker. A 50-case eval took 9 m 36 s warm and 20 m 50 s
under provider pressure; during one such run the live site returned a 502 from the
proxy and two writes came back with stale lists. The eval and interactive use do not
coexist on this instance. The fixes are a paid instance with more than one worker, or
running the eval out of process.
