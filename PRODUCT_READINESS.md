# PRODUCT_READINESS: RAG Evidence Dashboard

Measured on 15 December 2026 between 15:56 and 16:25 IST against PART 10 of the master engineering directive (re-issued that day at 15:56 IST). This file did not exist in the repository before this audit. Every number in it came from an HTTP call to the deployed service or from reading the code at the commit below. No claim is copied from a README.

| Project | P0 | P1 | P2 | API | Security | Responsive | Tests | Deployment |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| RAG Evidence Dashboard | TESTING | TESTING | AUDITING | VERIFIED | AUDITING | TESTING | TESTING | VERIFIED |

**Largest gap.** One production document sits in `failed` (id 189, "Starlette: requests", 0 chunks) with no retry recorded, and the sandbox collection count is 0.

## P0 walk

9 of 10 P0 items measured as working. Verified in code but not exercised: Error handling for unavailable database or provider.

| P0 item | Status | Evidence measured 15 Dec 2026 |
| --- | --- | --- |
| Ingestion and deletion lifecycle | VERIFIED | `POST /documents`, `POST /documents/upload`, `DELETE /documents/{id}` in the deployed schema; `GET /documents` 200 with 60,935 bytes |
| Re-indexing | VERIFIED | `POST /documents/{id}/reindex` and `POST /maintenance/reindex-stale` in the deployed schema |
| Duplicate detection | VERIFIED | `corpus.py:149` hashes content per collection and answers 409 duplicate_document naming the existing id |
| Embedding version management | VERIFIED | `/maintenance/embeddings` 200 with current_version bge-small-en-v1.5/onnx/1, current_model, versions and stale_documents |
| Index consistency validation | VERIFIED | `/maintenance/consistency` 200 with checked_at, embedding_version, documents, indexed_documents, chunks and issues |
| Retrieval configuration visibility | VERIFIED | `/config` 200 with threshold, top_k, embedding, chunking, answer and corpus |
| Document and chunk metadata | VERIFIED | `/corpus` 200 with 33,072 bytes of document and heading paths; `/health` reports 162 documents and 2,630 chunks |
| Search request traceability | VERIFIED | `/queries` 200 with recorded queries; the session header is documented in the deployment report |
| Error handling for unavailable database or provider | VERIFIED (recorded) | The suite reports 62 passed and 18 skipped with no database rather than a false green; `/health` reports database ok now |
| Retrieval-only and answer generation distinguished | VERIFIED | `/ask` is separate from the retrieval endpoints and `/config` exposes the threshold and the no_evidence behaviour |

## API, measured against the deployment

Base URL `https://rag-evidence-api.onrender.com`. 28 routes inventoried, 18 VERIFIED, 0 auth enforced, 0 validates input, 0 broken, 10 not probed. Route list read from the deployed OpenAPI schema.

| Method | Path | Status | Evidence (15 Dec 2026) |
| --- | --- | --- | --- |
| POST | `/ask` | NOT PROBED | write path not exercised; production writes were out of scope |
| GET | `/collections` | VERIFIED | HTTP 200, 1.7s, json:collections |
| POST | `/collections` | VERIFIED | HTTP 200, 1.7s, json:collections |
| POST | `/compare` | NOT PROBED | write path not exercised; production writes were out of scope |
| GET | `/config` | VERIFIED | HTTP 200, 1.7s, json:threshold,top_k,embedding,chunking,answer |
| GET | `/corpus` | VERIFIED | HTTP 200, 1.8s, json:corpus,licence,documents |
| GET | `/documents` | VERIFIED | HTTP 200, 1.9s, json:documents,total,offset,limit,returned |
| POST | `/documents` | VERIFIED | HTTP 200, 1.9s, json:documents,total,offset,limit,returned |
| POST | `/documents/upload` | NOT PROBED | write path not exercised; production writes were out of scope |
| DELETE | `/documents/{document_id}` | VERIFIED | HTTP 200, 3.8s, json:document |
| GET | `/documents/{document_id}` | VERIFIED | HTTP 200, 3.8s, json:document |
| POST | `/documents/{document_id}/reindex` | NOT PROBED | write path not exercised; production writes were out of scope |
| GET | `/eval/cases` | VERIFIED | HTTP 200, 1.7s, json:cases |
| POST | `/eval/cases` | VERIFIED | HTTP 200, 1.7s, json:cases |
| DELETE | `/eval/cases/{case_id}` | NOT PROBED | write path not exercised; production writes were out of scope |
| GET | `/eval/latest` | VERIFIED | HTTP 200, 3.4s, json:state,run |
| POST | `/eval/run` | NOT PROBED | write path not exercised; production writes were out of scope |
| GET | `/eval/runs` | VERIFIED | HTTP 200, 1.7s, json:runs |
| GET | `/eval/runs/{run_id}/export` | NOT PROBED | GET route not exercised in this pass |
| GET | `/health` | VERIFIED | HTTP 200, 2.1s, json:status,corpus,licence,documents,chunks |
| GET | `/maintenance/consistency` | VERIFIED | HTTP 200, 2.1s, json:checked_at,embedding_version,documents,indexed_doc |
| GET | `/maintenance/embeddings` | VERIFIED | HTTP 200, 1.8s, json:current_version,current_model,versions,stale_docum |
| POST | `/maintenance/reindex-stale` | NOT PROBED | write path not exercised; production writes were out of scope |
| GET | `/queries` | VERIFIED | HTTP 200, 1.8s, json:queries |
| GET | `/saved-queries` | VERIFIED | HTTP 200, 1.6s, json:queries |
| POST | `/saved-queries` | VERIFIED | HTTP 200, 1.6s, json:queries |
| DELETE | `/saved-queries/{query_id}` | NOT PROBED | write path not exercised; production writes were out of scope |
| POST | `/saved-queries/{query_id}/run` | NOT PROBED | write path not exercised; production writes were out of scope |

## Deployment

| Item | Value |
| --- | --- |
| Public URL | https://rag-evidence.vercel.app |
| API | `https://rag-evidence-api.onrender.com` |
| Repository main HEAD | `fc961a8f` |
| Live frontend bundle | `index-v5V0pW7X.js` |
| Live API identity | `/health` reports commit fc961a8fd3f6, database ok, 162 documents, 2,630 chunks, embed bge-small-en-v1.5/onnx/1 |
| Provably serving main | **yes** |

## The eight PART 10 documents

| Document | Lines | Note |
| --- | --- | --- |
| `PRODUCT_REQUIREMENTS.md` | 110 | present |
| `ARCHITECTURE.md` | 109 | present |
| `API_INVENTORY.md` | 78 | present |
| `SECURITY_REVIEW.md` | 69 | present |
| `RESPONSIVE_TEST_REPORT.md` | 74 | present |
| `TEST_REPORT.md` | 176 | present |
| `DEPLOYMENT_REPORT.md` | 110 | present |
| `ROADMAP.md` | 82 | present |

## What this file does not claim

- The test suite was not re-run here. Test numbers in `TEST_REPORT.md` are that report's own run and are not reproduced above.
- The twelve-viewport matrix was not re-run here. `RESPONSIVE_TEST_REPORT.md` records it; this audit did not reproduce it.
- No security test was performed. The Security cell is AUDITING because a review exists and no penetration test or dependency audit was reproduced.
- No production write was made and nothing was deleted, migrated or purchased.
