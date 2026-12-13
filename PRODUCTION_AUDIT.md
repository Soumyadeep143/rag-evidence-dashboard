# Production audit - retrieval evidence dashboard

Audited 2026-12-13 against the live deployment, not against intentions. Every
row below was checked by reading the code and, where a runtime behaviour is
claimed, by calling the deployed service.

Status vocabulary: PASS (implemented and verified), FAIL (implemented incorrectly
or broken), MISSING (required and absent), BLOCKED (needs credentials or a
decision), NOT APPLICABLE.

## 1. Stack

| Area | Finding | Status |
| --- | --- | --- |
| Frontend framework | Vite + React 19, single page, no router (one route by design) | PASS |
| Styling | One hand-written stylesheet, CSS custom properties, no framework | PASS |
| Backend framework | FastAPI 0.115 + uvicorn, one app module | PASS |
| Data layer | Postgres + pgvector through psycopg 3; tables and HNSW index created by the app on first run | PASS |
| Embeddings | fastembed ONNX, `BAAI/bge-small-en-v1.5`, 384 dims, runs in the API process | PASS |
| Answer model | Groq `openai/gpt-oss-120b`, cited answers only | PASS |
| Deploy - frontend | Vercel project `rag-evidence`, root `frontend`, git-linked, push-triggered | PASS |
| Deploy - API | Render `rag-evidence-api`, python env, `PYTHON_VERSION=3.11.9`, health check `/health` | PASS |
| Auth | None, and none needed: public read-only demo, no user data, no writes beyond an eval run | NOT APPLICABLE |
| Background jobs | None. Ingestion is an explicit script, the eval runs on request | NOT APPLICABLE |
| Migrations | No migration tool. The schema is applied idempotently at startup, including `alter table ... add column if not exists` for every column added since the first deploy, so an existing database gains new columns without a manual step | PASS (additive only; a destructive change would still need a real migration) |

## 2. Features traced UI -> backend -> provider

| Feature | UI | Backend | Verified response |
| --- | --- | --- | --- |
| Ask a question | `POST /api/ask` from `src/api.js` | `app/main.py:ask` -> embed -> pgvector -> answer | 200 with `status: answered`, 6 passages, citations |
| See retrieved chunks | passage cards render `passages[]` | same response, `app/retrieve.py` | document, heading path, char range, source path, similarity present |
| Refusal with no evidence | status pill + note | `main.py` threshold branch, no model call | `status: no_evidence`, `answer: null`, `passages: []` (asserted in tests) |
| Model says passages are insufficient | status pill + note | `answer.py` `INSUFFICIENT_EVIDENCE` branch | `status: insufficient`, no answer shown |
| Uncited answer is not presented as fact | `status: uncited` pill + note | `answer.py` citation check | observed on the `body-model` eval case |
| Eval panel | reads `GET /api/eval/latest`, button calls `POST /api/eval/run` | `evals/run_eval.py` writes `rag_eval_runs` | run id 1 stored: hit 0.9, correctness 0.5, 10 cases, timestamp |
| Corpus list | `GET /api/corpus` | `rag_documents` | 159 documents with source path, title, page URL, chunk count |
| Health strip | `GET /api/health` | counts + model + threshold | documents 159, chunks 2622, threshold 0.65, answer_enabled true |

## 3. Configuration and secrets

| Item | Finding | Status |
| --- | --- | --- |
| `DATABASE_URL` | Set in Render, Supabase session pooler, never in the repo | PASS |
| `GROQ_API_KEY` | Set in Render, never in the repo, never printed | PASS |
| `RELEVANCE_THRESHOLD`, `TOP_K`, `ANSWER_MODEL`, `EMBED_MODEL` | Env-overridable with documented defaults | PASS |
| Frontend API base | Relative `/api`, rewritten by `frontend/vercel.json`; no CORS needed | PASS |
| Secret in git history | Checked: no key, password or connection string committed | PASS |

## 4. Error, empty and degraded states

| State | Behaviour | Status |
| --- | --- | --- |
| API unreachable | banner replaces the page content, nothing pretends to work | PASS (rendered when the API was down during the first Render build failure) |
| Request timeout | 45-90 s client timeouts with a "may be waking up" message | PASS |
| Database error | `/health` returns `status: degraded` with the error string, UI shows a red banner | PASS (code path; not yet forced in a test) |
| Empty retrieval | `no_evidence` state with the best score shown | PASS |
| Irrelevant but above-threshold retrieval | model refusal state `insufficient` | PASS |
| Failed ingestion | A failed upload is a `failed` document row with `failure_reason`, shown with a red status badge in the ingestion card; chunks are rolled back so a failed document leaves nothing searchable | PASS |
| Database unavailable | 503 `database_unavailable` with plain wording; a query defect is 500 `corpus_query_failed` so an outage is never blamed for our bug | PASS |
| Eval never run | "No eval run is stored yet" empty state | PASS |
| Eval run failure | banner with the API's error message | PASS (code path; not forced in a test) |

## 5. Responsive layout

Measured faults found by reading the stylesheet, before viewport testing:

| Finding | Status |
| --- | --- |
| Only one breakpoint at 720px, so narrow layouts relied on wrapping | FIXED: a 600px breakpoint now restructures the tables and the passage head |
| Passage header squeezed the heading path beside a fixed meter at 320px | FIXED: the head wraps and the meter drops below the title |
| Eval and corpus tables scrolled horizontally inside a container (670px at a 390px viewport) | FIXED: rows become labelled cards below 600px |
| Unbroken tokens (source paths, char ranges) could exceed their cell | FIXED: `overflow-wrap: anywhere` on card cells and passage locators |

Measured at twelve viewports from 320x568 to 1920x1080 with zero elements past the
viewport edge and zero console errors; the table of measurements is in
RESPONSIVE_TEST_REPORT.md.

## 6. Tests

`python -m pytest tests -q` -> 12 passed. Coverage of the retrieval path is by
unit test with the database and embedder stubbed; the real path is exercised by
the deployed eval run, not by pytest. No frontend test suite exists yet.

| Finding | Status |
| --- | --- |
| Backend unit tests for chunking, citations, refusal, 503 | PASS |
| Frontend tests (states, viewports) | MISSING |
| Load or latency test | MISSING (timings are reported per request: embed 248 ms, search 1870 ms, answer 1225 ms on a free instance) |

## 7. Known limits carried on the page

Dense-only retrieval, heading-boundary chunking, a single-model cosine threshold,
citation existence checked but not entailment, and a corpus snapshot at one commit.
These are printed in the app's own "Limits, stated plainly" section, not hidden.

## Second pass (2026-12-14): what changed and why

Audited at `36956f8` and re-checked at `3a62c8a`. The P0 lifecycle work from the
first pass held up; these are the gaps that survived it.

| Finding | Severity | Status |
| --- | --- | --- |
| A database the app has never used cannot be initialised: `register_vector()` runs before `create extension vector`, so `init_schema()` raises `vector type not found`. The README claimed the app creates its schema on first run. | P0 — bring-your-own-database and restore-from-backup are broken | FIXED: `init_schema` runs on a raw connection; a test creates a scratch database and asserts the extension, the tables and the column |
| `/health` returns the raw database exception to any visitor, including hosts and driver internals | P0 — information disclosure | FIXED: the detail goes to the log with the request id, the visitor gets a plain statement; a test asserts no host, IP or driver text appears |
| Retrieval ignores collections entirely, so a second collection can be ingested but never scoped: collections were labels, not boundaries | P0 — the isolation requirement the directive states for workspaces | FIXED: `/ask` and `/compare` scope by `collections`, `document_id`, `heading`, `source_path`; the query log records the scope |
| The same document cannot exist in two collections: `source_path` is unique across the corpus and the 409 blames a path the caller never chose | P0 — blocks ingesting shared documentation into a second collection | FIXED: the unique index is `(collection_id, source_path)`; the message names the collection |
| Embedding versions are recorded per document but nothing reports the mix or acts on it | P0 — "embedding version management" | FIXED: `/maintenance/embeddings` and `/maintenance/reindex-stale`, with a test that forces a stale version and re-embeds it |
| No request identity: a log line could not be tied to a response | P1 — PART 7 observability | FIXED: `x-request-id` on every response, one JSON log line per request, `/health` echoes the id |
| A deployment could not be checked against the commit it serves | P1 — release verification | FIXED: `/health` and `/config` report the serving commit and uptime |
| The corpus is public and writable with no limit on how fast | P1 — abuse of a public write surface | FIXED: per-client write rate limit (30/min, `WRITE_RATE_LIMIT=0` disables), `/ask` exempt; tested |
| No way to ingest a file, compare configurations, save a test query, manage the eval dataset, or export a run | P1 — the developer-tool surface the directive asks for | ADDED: file upload, `/compare`, saved queries, DB-backed eval dataset, JSON/CSV export, document detail |
| Frontend has no automated test suite | P1 — PART 8 | PARTIAL: a scripted Playwright pass asserts interactions and overflow at four viewports; it is not wired into CI |
| The Vercel project did not deploy either commit pushed in this pass while Render deployed both | P1 — release path | OPEN: needs a GitHub or Vercel session; the GitHub password in the vault is rejected by GitHub, so the check is with the user |

Status vocabulary unchanged: PASS, FAIL, MISSING, BLOCKED, NOT APPLICABLE.

## Limits a reader should know before deploying this

| Limit | Measured | Consequence |
| --- | --- | --- |
| One worker on a free instance | answer calls serialised; 50-case eval took 9 m 36 s | an eval run degrades interactive writes: 502 from the proxy and stale list reloads were observed during one |
| Upload latency vs the proxy | a live upload returned 502 while the ingest completed | the caller sees a failure for work that succeeded; the stuck-processing sweep closes the interrupted case |
| Dense-only default | hybrid is implemented and opt-in, not measured better | no claim is made that hybrid improves anything on this corpus |
| Hit rate is at k=6 | top-1 is 0.735 on fifty cases | the hit rate alone overstates retrieval quality; quote k and the ranking metrics with it |
