# API inventory

One row per feature. "Frontend" is the call site; "Backend" is the function that
answers it; "Verified" is what the deployed service actually returned.

| Feature | Endpoint / provider | Backend implementation | Frontend integration | Validation | Loading / empty / error states | Timeout / retry | Verified |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Ask a question | `POST /ask` | `app/main.py:ask` -> `app/embed.py:embed_query` -> `app/retrieve.py:search` -> `app/answer.py:generate` | `api.ask()` in `src/api.js`, form in `src/App.jsx` | Pydantic: question 3-500 chars, `top_k` 1-12 | button shows "Retrieving...", `no_evidence` / `insufficient` / `uncited` / `answer_failed` states each rendered, error banner on 4xx/5xx | client 90 s abort with a wake-up message; answer model retries 429/5xx with backoff | `status: answered`, citations [2,4,1,5], 6 passages, top similarity 0.825 |
| Retrieval evidence | same response, `passages[]` | `app/retrieve.py:search` (pgvector cosine, top k) | passage cards with document, heading path, char range, source path, score, expand/collapse | `top_k` bound at the API | below-threshold hits shown collapsed under "kept for transparency" | n/a | document `Dependencies with yield`, chars 2864-4208, `tutorial/dependencies/dependencies-with-yield.md`, 0.825 |
| Refuse without evidence | `POST /ask` branch | `main.py` threshold check before the model call | `no_evidence` pill + note | threshold from env, default 0.65 | empty evidence list rendered explicitly | no model call at all (asserted in tests) | eval case `no-evidence`: best 0.5076, status `no_evidence` |
| Model-side refusal | `POST /ask` | `app/answer.py` `INSUFFICIENT_EVIDENCE` branch | `insufficient` pill + note | n/a | no answer rendered | retried once per backoff policy | observed live for an unrelated question that still retrieved 0.5-similarity chunks |
| Citation checking | `POST /ask` | `app/answer.py:parse_citations` | `[n]` badges, unresolvable ones marked red, click jumps to the passage | indices bounded by passage count | `uncited` state when the model cites nothing | n/a | eval case `body-model` came back `uncited` and was scored incorrect |
| Eval panel (read) | `GET /eval/latest` | `app/main.py:eval_latest` | eval card, per-case table | none | "No eval run is stored yet" when the table is empty | client 60 s | run id 1, hit 0.9, correctness 0.5, 10 cases, finished 2026-12-13T12:51:42Z |
| Eval panel (run) | `POST /eval/run` | `evals/run_eval.py:run` writes `rag_eval_runs` | "Run the eval now" button | empty body | button shows "Running...", error banner on failure | client 180 s; 1 s spacing between cases to respect free-tier rate limits | produced run id 1 above |
| Corpus list | `GET /corpus` | `app/main.py:corpus` | collapsible document table | none | hidden until opened; empty state text if the API fails | client 60 s | 159 documents with titles, page URLs and chunk counts |
| Health | `GET /health` | `app/main.py:health` | header stat strip + API pill | none | `degraded` status with the DB error string in a red banner | client 45 s | `status: ok`, documents 159, chunks 2622, embed `bge-small-en-v1.5`, answer `gpt-oss-120b`, threshold 0.65 |
| Embeddings | in-process model, no HTTP | `app/embed.py` (fastembed ONNX) | n/a | n/a | 503 with the exception text if the model cannot load | n/a | 248 ms for a query on the free instance |
| Answer generation | Groq `POST /openai/v1/chat/completions` | `app/answer.py:generate` | n/a | temperature 0, 700 max tokens, citations required by prompt | `no_answer_model` when no key, `answer_failed` with the HTTP status | 45 s timeout, up to 4 attempts on 429/500/502/503/504 | HTTP 200, answer with citations |
| Ingestion | CLI `ingest/ingest.py` | chunk -> embed -> insert into `rag_chunks` | none (not exposed over HTTP) | `--sha` required, `--reset`, `--shard/--shards` | progress per document; a failure aborts that document and leaves earlier ones committed | n/a | 159 documents, 2622 chunks ingested |

## Corpus lifecycle (added for P0)

| Feature | Endpoint | Backend implementation | Frontend integration | Validation | States | Verified |
| --- | --- | --- | --- | --- | --- | --- |
| Retrieval configuration | `GET /config` | `main.py:retrieval_config` reads the same constants the retrieval path uses | "Retrieval settings" card | none | falls back to "Configuration is not available" | threshold 0.65, top_k 6, `bge-small-en-v1.5`, version `bge-small-en-v1.5/onnx/1`, chunking 900/1400/160/120 |
| Collections | `GET /collections`, `POST /collections` | `app/corpus.py:list_collections`, `ensure_default_collection` | collection chips in the ingestion card | name 2-80 chars | empty list renders nothing | `fastapi-docs`: 159/159 indexed, 2622 chunks |
| Upload a document | `POST /documents` | `app/corpus.py:upload_document` (chunk, embed, insert, status transitions) | ingestion form | title >= 2 chars, text >= 40 chars and <= `UPLOAD_MAX_CHARS`, duplicate content hash -> 409, duplicate source path -> 409 | `processing` -> `indexed`, or `failed` with `failure_reason` | document 157 indexed with 3 chunks; identical text -> 409 `duplicate_document` |
| Delete a document | `DELETE /documents/{id}` | `app/corpus.py:delete_document` | Delete button with a confirm | id must exist, else 404 | reports `chunks_removed`, `chunks_remaining`, `document_rows_remaining` | `chunks_removed: 3`, `chunks_remaining: 0` |
| Index consistency | `GET /maintenance/consistency` | `app/corpus.py:consistency_check` | "Run consistency check" button | none | `ok: true/false` with an issue list | `ok: true`, 0 issues over 159 documents and 2622 chunks |
| Query traceability | `POST /ask`, `GET /queries` | `app/corpus.py:record_query`, `recent_queries` | trace pill on the answer card, "Recent searches" table | question 3-500 chars | `retrieval_only` vs `answer_generation` recorded per row | trace `3e9e44ce2319` logged with top source `upload/eeb294538bb8.md`, score 0.9025 |
| Retrieval-only mode | `POST /ask` with `retrieve_only: true` | `main.py` returns before answer generation | "Retrieval only, skip the answer model" checkbox | none | `status: retrieved`, `answer: null` | 200 `retrieved`, 3 passages, no model call |
| Database outage | any endpoint | `main.py:_database_error` | red banner | n/a | 503 `database_unavailable` for connectivity, 500 `corpus_query_failed` for a query defect | both paths exercised during the untyped-NULL defect in 4572517 |

## Second pass (2026-12-14): scoping, comparison and the dataset

Verified against the deployed API at `3a62c8a`, or against a local API on a real
Postgres where the deployment did not carry the change yet.

| Feature | Endpoint | Backend implementation | Frontend integration | Validation | States | Verified |
| --- | --- | --- | --- | --- | --- | --- |
| Fresh-database bootstrap | startup | `app/db.py:init_schema` on a raw connection, then `create extension vector` | n/a | idempotent | reports the failure in the log and keeps serving `/health` as `degraded` | test creates a scratch database, asserts extension + tables + 384-dim column |
| Scoped retrieval | `POST /ask` with `collections`, `document_id`, `heading`, `source_path` | `app/retrieve.py:search` predicates, `app/main.py:_filters` | scope chips in the ask form | ≤10 collections, `document_id` ≥ 1, heading ≤200 chars | response echoes `filters`; a scope that matches nothing returns `no_evidence` with the best score | live: `collections:["fastapi-docs"]` → 3 passages 0.8252/0.8176/0.8028 |
| Configuration comparison | `POST /compare` | `app/main.py:compare` — one embedding, one search at the widest `top_k`, each config's threshold and cut-off applied to that list | comparison card with one column per configuration | ≤5 configs, `top_k` 1-12, threshold 0-1 | `would_answer` true/false per column, dropped hits listed with scores | live: `retrieval_comparison`, 3 configurations; local: 1/3/4 passages kept |
| Embedding versions | `GET /maintenance/embeddings` | `app/corpus.py:embedding_versions` | maintenance card (API) | none | lists every version present, flags the current one, names stale documents | live: 1 version, 159 documents, 2,622 chunks, 0 stale |
| Re-embed stale documents | `POST /maintenance/reindex-stale` | `app/corpus.py:reindex_stale` → `reindex_document` per document | API | limit 1-50 | per-document ok/error, `remaining_stale` after the batch | test: a document forced to `old-model/0` is re-embedded, 0 stale left |
| File upload | `POST /documents/upload` (multipart) | `app/corpus.py:upload_file` → `upload_document` | file input in the corpus card | `.md`/`.markdown`/`.txt`, UTF-8, ≤1.5 MB | `processing` → `indexed`, or `failed` with the reason | test: markdown accepted, `.pdf` and non-UTF-8 refused; local upload of 12 FastAPI docs |
| Document detail | `GET /documents/{id}` | `app/corpus.py:get_document` | API | 404 when absent | first 25 chunks with heading path, character range, preview | test asserts chunk provenance |
| Saved test queries | `GET/POST /saved-queries`, `POST /saved-queries/{id}/run`, `DELETE` | `app/corpus.py` saved-query functions | saved-queries card: save the current question, run, load, delete | label ≥2, question ≥3, `top_k` 1-12, threshold 0-1 | empty state; a run with nothing above threshold says it would refuse | local: saved and re-ran, best 0.825, 6 passages |
| Evaluation dataset | `GET/POST /eval/cases`, `DELETE /eval/cases/{id}` | `app/corpus.py` eval-case functions, seeded from `evals/cases.json` on an empty table | dataset card with add and remove | question ≥3, an expectation is required, duplicate question 409 | "must refuse" vs "must answer" per case | live: 10 seeded cases; test: duplicate refused, empty dataset re-seeded once |
| Run export | `GET /eval/runs`, `GET /eval/runs/{id}/export?format=json\|csv` | `app/main.py:export_eval_run` | download links in the dataset card | 404 for an unknown run | JSON keeps structure, CSV one row per case | covered by the API test for the runs list; export path exercised locally |
| Request identity | every response | middleware sets `x-request-id`, logs one JSON line per request, `/health` echoes it | trace pill, recent-searches table | 32-char cap | 429 path logs the same shape | live: `/health` returns `request_id`; the server log shows the matching line |
| Write rate limit | mutating methods | `app/main.py:request_context` | none (transparent) | 30/min per client, `WRITE_RATE_LIMIT=0` disables | 429 with `retry-after` | test: burst hits 429; `/ask` unaffected |

## Third pass (2026-12-14): who may write, and what a read returns

Every mutating route now decides its scope before it acts. The rules, as the code enforces
them and as the live service answers:

| Route | Anonymous caller | With a session (`X-Session-Id`) | With the admin token (`X-Write-Token`) |
| --- | --- | --- | --- |
| `POST /documents`, `POST /documents/upload` | 400 `session_required` | 202, document lands in `sandbox-<session>` | 202, may target a shared collection |
| `DELETE /documents/{id}`, `POST /documents/{id}/reindex` | 400 `session_required` | only documents in that session's sandbox, else 403 `shared_corpus_read_only` | any document |
| `POST /collections` | 400 `session_required` | 403 `shared_corpus_read_only` | creates a shared collection |
| `POST /eval/run`, `POST /maintenance/reindex-stale` | 403 `admin_not_configured` when no token is set, else 401/403 | same | runs |
| `GET /queries`, `GET /saved-queries` | 0 rows | that session's rows only | — |
| `GET /eval/cases` | the published dataset | published dataset plus that session's own cases | — |
| `GET /documents`, `GET /corpus`, `GET /collections` | shared corpus | shared corpus plus that session's own sandbox | — |
| `GET /documents/{id}` | shared documents | shared, plus own sandbox documents; another session's sandbox document is 404 | — |

`/health` reports the state from outside: `writes` is `session-scoped` (or `gated` when a
token is set), `documents` and `chunks` count the shared corpus only, and
`sandbox_documents` counts visitor sandboxes separately.

Verified on the live service at `0e35165`: no session → 400 `session_required`; naming
`fastapi-docs` → 403 `shared_corpus_read_only`; own sandbox write → 202; another session
reading that document → 404; `DELETE` of a shared document → 403; `GET /queries` with a
never-used session → 0 rows.

