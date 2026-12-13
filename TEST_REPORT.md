# Test report

Run on 2026-12-13 in this repository, at commit d15745e.

## Command and real output

```
$ python -m pytest tests -q
19 passed in 50.74s
```

Nineteen tests in two groups.

**Unit tests (16, no database needed).** Chunking heading paths, character offsets,
window sizing, short-section folding, title fallback; citation parsing including
bracketed lists and full-width brackets; the no-key answer path; and the API
contract through FastAPI's TestClient: a below-threshold question returns
`no_evidence` *and does not call the answer model*, an above-threshold question
returns passages with provenance, an answer-model outage keeps the passages and
does not leak the provider status, a repeated question is served from cache, and an
embedding failure is a 503.

**Lifecycle tests (3, against the real Postgres/pgvector database).** An upload is
indexed with the reported chunk count verified in the database; identical text is
refused with 409 `duplicate_document`; a delete reports `chunks_removed` equal to
the chunk count and leaves zero rows; the consistency check reports no
`indexed_without_chunks` or `chunk_count_mismatch`; a short document is rejected;
and document listing works with and without a collection filter (a regression test
for an untyped-NULL defect that shipped in 4572517 and was fixed in d15745e).

These skip when `DATABASE_URL` is unset, so a machine without the database sees 16
passed and 3 skipped rather than a false green.

## Live verification by hand on the deployed API

| Step | Result |
| --- | --- |
| Upload a new runbook | 200, document 157, `upload/eeb294538bb8.md`, 3 chunks, status `indexed` |
| Upload the identical text again | 409 `duplicate_document`, naming document 157 |
| Ask a question only that document answers | 200 `answered`, top source `upload/eeb294538bb8.md`, similarity 0.9025, trace `3e9e44ce2319` |
| Same question with `retrieve_only` | 200 `retrieved`, `answer: null`, 3 passages, no model call |
| Delete document 157 | `chunks_removed: 3`, `chunks_remaining: 0`, `document_rows_remaining: 0` |
| Ask again | 200 `no_evidence`, best similarity 0.5852, nothing above the 0.65 threshold |
| `GET /queries` | three entries logged with trace ids, operations and scores |

## What these tests do not prove

- No frontend test suite. The UI is covered by the viewport pass in
  RESPONSIVE_TEST_REPORT.md and by hand, not by assertions.
- No load test. Timings are per request: embed 6-300 ms, search ~1.9 s on a cold
  free instance, answer ~1.3 s.
- Answer quality is measured by the eval panel, not by pytest. The last stored run
  predates the citation and rate-limit changes, so it is stale and not quoted here.
- The consistency check reports only what it looks for: missing chunks, count
  mismatches, stale embedding versions, failed documents, orphan chunks. It is not a
  general integrity proof.
