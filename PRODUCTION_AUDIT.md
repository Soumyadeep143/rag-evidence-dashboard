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
| Corpus list | `GET /api/corpus` | `rag_documents` | 145 documents with source path, title, page URL, chunk count |
| Health strip | `GET /api/health` | counts + model + threshold | documents 145, chunks 1192, threshold 0.65, answer_enabled true |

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
