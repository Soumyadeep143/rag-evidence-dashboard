# Test report

Last run: 2026-12-14, on a machine with a real Postgres 16 and pgvector (a scratch
cluster, not a mock). 80 tests.

## Commands and real output

```
$ DATABASE_URL=postgresql://postgres@127.0.0.1:55432/ragtest python -m pytest -q
80 passed, 2 warnings in 2.57s

$ python -m pytest -q                # no DATABASE_URL: the database tests skip
62 passed, 18 skipped in 0.80s

$ ruff check .
All checks passed!
```

80 tests in seven files:

| File | Tests | What it covers |
| --- | --- | --- |
| `tests/test_api.py` | 33 | API contract through FastAPI's TestClient: session scoping, write gate, admin gate, scope of every corpus read, rate limiting, security headers |
| `tests/test_corpus_lifecycle.py` | 16 | the real database: upload, duplicate, delete, reindex, scoping, saved queries, eval dataset, embedding versions, background ingestion |
| `tests/test_bootstrap.py` | 2 | creating a database the app has never used, and re-running the schema step |
| `tests/test_chunking.py` | 5 | heading paths, character offsets, windowing, short-section folding, title fallback |
| `tests/test_answer.py` | 7 | citation parsing, prompt numbering, the no-key path, refusal handling |
| `tests/test_no_tracked_secrets.py` | 4 | no tracked env or key file, no hard-coded credential, and a positive control proving the scanner fires |
| `tests/test_bundle_artifact.py` | 13 | the shipped bundle carries no credential: clean scan, one planted key per provider, and a key next to the word fake |

The database tests skip when `DATABASE_URL` is unset, so a machine without a
database reports 62 passed and 18 skipped rather than a false green. The bundle scan
skips when `frontend/dist` is absent, which is why the skip count is larger than the
database tests alone.

## Standing up the scratch database (the recipe, learned the hard way)

A server started through `pgserver`'s Python API is a child of that process: it dies
when the shell call ends, and the next call then reports
`connection is bad: connection to server on socket … failed: No such file or directory`.
That error looks exactly like a product defect and is not one. Two runs were lost to it.

What works, from `pgserver`'s bundled binaries:

```
PG=.venv/lib/python3.10/site-packages/pgserver/pginstall/bin
$PG/pg_ctl -D /tmp/pgdata3 -o "-p 55432 -h 127.0.0.1 -k /tmp" -l /tmp/pg3.log -w -t 20 start
$PG/pg_isready -h 127.0.0.1 -p 55432
DATABASE_URL=postgresql://postgres@127.0.0.1:55432/ragtest python -m pytest -q
```

Two failures follow a killed cluster and both need clearing first:

- `lock file "postmaster.pid" already exists` — delete `/tmp/pgdata3/postmaster.pid`.
- `pre-existing shared memory block (key …, ID …) is still in use` — an orphaned
  postmaster is holding it. Kill that PID specifically (`kill -9 <pid>` from the
  message), then remove the pid file and start again.

A `pkill -f postgres` is the wrong tool: it can take the calling shell with it and the
call returns with no output at all.

## Baseline before this pass

At `36956f8` the suite was 21 tests: 15 passed and 6 skipped with no database, and
21 passed once a database was supplied. Standing the database up is what exposed
the defects below; every one of them was invisible to the stubbed tests.

| Defect found | How it surfaced | Classification |
| --- | --- | --- |
| A virgin database could not be initialised: `register_vector()` ran before `create extension vector`, so `init_schema()` raised `vector type not found` | created an empty cluster and called `db.init_schema()` | existing defect, P0 |
| The same document could not be indexed into two collections: `source_path` was unique across the whole corpus, and the 409 blamed a path the caller never chose | two lifecycle tests collided on a hash-derived path | existing defect |
| `/health` returned the raw database exception to any visitor | reading the handler | existing defect, security |
| `POST /compare` did not return `best_similarity` at the response root | the browser test threw `Cannot read properties of undefined` | new code, caught by the Playwright pass |

## Tests added in this pass

- **Bootstrap (2).** Creates a scratch database, runs `init_schema()` on it, and
  asserts the `vector` extension, the five tables and a 384-dimension embedding
  column exist; then runs the schema step again to prove it is idempotent.
- **Health (1).** The database raises an `OperationalError` carrying a host, an IP
  and a password-authentication message; the test asserts the response is
  `degraded` and that none of those strings appear anywhere in it.
- **Scope (2).** `POST /ask` passes `collections`, `document_id` and `heading` into
  retrieval, and passes `None` when no scope is given.
- **Comparison (2).** Three configurations applied to one ranked list produce 1, 3
  and 4 passages, and a configuration whose threshold nothing clears reports
  `would_answer: false` with the dropped hit and its score.
- **Rate limiting (2).** A burst of writes returns 429 with a `retry-after` header,
  and `POST /ask` keeps working after the write budget is spent.
- **Collection scoping against the real database (1).** Two collections hold the
  same runbook; a scoped search returns only the named collection's chunks, an
  unscoped search returns both, a document filter returns only that document, and a
  heading filter returns only matching heading paths.
- **File upload (1).** A markdown file is accepted; a `.pdf` and a non-UTF-8 file
  are refused with `unsupported_file_type` and `not_utf8`.
- **Document detail (1).** Chunk provenance: every chunk has a heading path, a
  character range and a preview.
- **Saved queries (1).** Create, list, fetch, delete, and a rejected threshold.
- **Evaluation dataset (1).** Create, duplicate refused with 409, a case with no
  expectation refused, delete, and seeding is idempotent.
- **Embedding versions (1).** A document forced to an old version appears as stale
  and `reindex_stale` brings it back with zero stale left.

## Live verification on the public URL

Against `https://rag-evidence-api.onrender.com` at commit `3a62c8a`:

| Call | Result |
| --- | --- |
| `GET /health` | `status: ok`, 159 documents, 2,622 chunks, `database: ok`, `commit: 3a62c8ad77c0`, uptime reported, no error text |
| `GET /config` | service block with the same commit, three comparison presets (0.75/0.65/0.55) |
| `GET /maintenance/embeddings` | one version `bge-small-en-v1.5/onnx/1`, 159 documents, 2,622 chunks, 0 stale |
| `GET /eval/cases` | the 10 seeded cases, read from the database |
| `POST /ask` `{retrieve_only, collections:["fastapi-docs"], top_k:3}` | `status: retrieved`, filters echoed, three passages at 0.8252 / 0.8176 / 0.8028, trace `6d9854155801` |
| `POST /compare` | `operation: retrieval_comparison`, three configurations scored against one ranked list |

The frontend changes are **not** in this list: the Vercel deployment for this
commit did not happen, so the live site still serves the previous bundle. See
`DEPLOYMENT_REPORT.md`.

## What these tests do not prove

- Answer quality. That is measured by the eval run, not by pytest.
- The frontend has no unit test suite. It is covered by a scripted Playwright pass
  against a local API (interactions and overflow, four viewports) and by hand, not
  by assertions in CI.
- Load and latency. Timings are per request.
- The consistency check reports only what it looks for: missing chunks, count
  mismatches, stale embedding versions, failed documents and orphan chunks. It is
  not a general integrity proof.


## Retrieval measurement, 2026-12-14

| Run | Cases | Mode | Hit rate (k=6) | Answer correctness | Top-1 | MRR | Duration |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 4 | 10 | dense | 0.90 | 0.90 | not recorded | not recorded | ~80 s |
| 5 | 10 | dense | 0.90 | 0.80 | not recorded | not recorded | ~80 s |
| 6 | 10 | hybrid | 0.90 | 0.90 | not recorded | not recorded | ~80 s |
| 7 | 50 | dense | 0.94 | 0.92 | 0.735 | 0.810 | 9 m 36 s |
| 8 | 50 | dense | 0.94 | 0.14, but see below | 0.735 | 0.810 | 20 m 50 s |

Run 8 is the one that exposed a defect in the instrument. Its answer correctness
came back as 0.14, but the statuses show 42 of the 50 cases were
`answer_unavailable`: the answer provider was throttling throughout, and only six
cases were answered at all — all six scored correct. Reporting that as "answer
correctness 0.14" says the system answers badly when what happened is that there were
almost no answers. The run now records how many cases were answered and how many were
unavailable, computes correctness over the cases that produced an answer, and reports
coverage beside it, so a degraded run reads "6 of 50 answered, 6 of 6 correct".

Its retrieval numbers are valid and match run 7 exactly: 0.94 at k=6, top-1 0.735,
MRR 0.810. Split by suite: seed 0.90 / 0.556 / 0.667, expanded 0.95 / 0.775 / 0.842.
The three misses are high-scoring near-neighbours (0.851, 0.805, 0.731) where a
related page ranked first: a ranking result, not a coverage result.

Run 8 also took 20 m 50 s against 9 m 36 s for the same instrument, which is why the
eval now writes each case as it finishes and marks an abandoned run interrupted: a
half-hour run that loses everything to a deploy is a run nobody starts.

What this says, and what it does not:

- The hit rate is measured at k=6: the expected source was somewhere in the top six.
  At k=1 the same corpus scores 0.735, so the k matters and is stated everywhere the
  number appears.
- Ten cases cannot separate two retrievers: every run over the original ten reported
  0.90 while the single miss moved between cases, and answer correctness swung from
  0.4 to 0.9 on unchanged code. That is why the dataset was widened.
- On fifty cases the hit rate barely moved (0.94) while top-1 came in at 0.735: the
  right document is usually retrieved and ranks first three times in four. That is
  the honest gap to work on, and it was invisible at ten cases.
- Dense versus hybrid is still not decided: the one comparison at ten cases is
  inside the noise of the instrument, so the default stays dense.
- Fifty cases take 9 m 36 s on a free instance against about 80 s for ten, because
  answer-model calls are serialised behind a lock and back off on rate limits. If the
  eval gets slower than this it stops being run, which is a product problem.
