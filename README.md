# Retrieval evidence dashboard

Ask a question about a real corpus, get an answer, and check the answer against
the exact passages that produced it. The retrieval step is the product here: every
answer sits beside the chunks that were retrieved, each with its source document,
heading, character range in that document and cosine similarity.

- Frontend: <https://rag-evidence.vercel.app>
- API: <https://rag-evidence-api.onrender.com/docs>

## Bring your own documentation

Uploading authorised documentation is the point of the product, not an extra:

```bash
curl -s -X POST localhost:8000/documents -H 'content-type: application/json' \
  -d '{"title":"Widget runbook","collection":"fastapi-docs","text":"# Widget\n\n..."}'
```

A document moves `processing` -> `indexed`, or to `failed` with the reason kept on
the row and no chunks left behind. Identical text is refused with 409 rather than
indexed twice. A delete removes the chunk rows in the same transaction and reports
how many actually went, so "deleted" is measured rather than assumed.

## The corpus

The FastAPI documentation source, read from
[fastapi/fastapi](https://github.com/fastapi/fastapi) at commit
`a11076c7e22a1d756f3641e7e4a8d8b4b886b229` (MIT licence). 159 markdown source files, 2622 chunks. Every chunk stores its file path, the heading path inside that
file and its character offsets, and every document stores the URL of the rendered
page, so a reader can open the original and check the passage.

Re-ingest (needs `DATABASE_URL`):

```bash
git clone --depth 1 https://github.com/fastapi/fastapi /tmp/fastapi
python ingest/ingest.py --docs /tmp/fastapi/docs/en/docs --sha <commit> --reset
```

## How it works

1. `app/chunking.py` splits markdown on headings, then windows long sections at
   ~900 characters on paragraph boundaries with overlap. Short sections fold into
   the previous chunk instead of shipping a stub.
2. `app/embed.py` embeds with `BAAI/bge-small-en-v1.5` through fastembed (ONNX,
   384 dimensions, no API key, runs on CPU inside the API process).
3. `app/retrieve.py` ranks chunks by cosine similarity in pgvector
   (`embedding <=> query`), top 6 by default.
4. If the best hit is below the relevance threshold the API returns
   `status: no_evidence` and never calls the answer model. The dashboard says
   nothing cleared the bar and shows the scores.
5. Above the threshold, `app/answer.py` asks `openai/gpt-oss-120b` on Groq to
   answer only from the numbered passages and cite them. Citations are parsed and
   checked against the passages that exist; an answer with no valid citation comes
   back as `status: uncited` and is shown as unsupported, not as fact.

### The threshold is measured, not guessed

With this embedding model on this corpus, questions the corpus answers score
0.76-0.83 on the top hit, and questions it cannot answer score 0.49-0.57. The
default threshold is **0.65**, inside that gap. Unrelated questions that still
retrieve plausible-looking passages are caught a second way: the model is told to
reply `INSUFFICIENT_EVIDENCE` when the passages do not answer, and that outcome is
reported as `insufficient` rather than answered.

## Eval panel

The dataset lives in the database and currently holds 50 labelled cases in two
suites: `seed` (the original ten: nine with an expected source file and required
facts, plus one the corpus cannot answer) and `expanded` (forty written against
documents the corpus holds, each naming its source and one identifier the answer
should contain). `evals/cases.json` seeds the first ten; `evals/cases-expanded.json`
holds the forty and `evals/import_cases.py` loads a case file through the API.

A run reports each suite separately, because a hit rate over ten cases moves ten
points on one case and cannot separate two retrievers. **The hit rate is measured at
k=6**, the default `TOP_K`: it says the expected source appeared somewhere in the top
six. `top-1` and `MRR` say how high it ranked, and those are the numbers to compare
retrievers on. `evals/run_eval.py` runs
each one through the same retrieval and answer path, measures whether the expected
source was retrieved above the threshold and whether the answer contained the
required facts, then stores the run in Postgres with a timestamp. The dashboard
reads the stored run and can trigger a fresh one; the numbers on the page are
whatever the last real execution produced.

```bash
python evals/run_eval.py
```

## API

| Method | Path | What it does |
| --- | --- | --- |
| GET | `/health` | corpus size, models, threshold, database state, serving commit, uptime; never a raw driver error |
| GET | `/config` | threshold, top k, embedding model and version, chunking, answer model, comparison presets, serving commit |
| GET | `/corpus` | ingested documents with source paths and chunk counts |
| POST | `/ask` | `{question}` -> answer, citations, passages with scores and provenance; accepts `retrieve_only`, `top_k`, `threshold`, `collections`, `document_id`, `heading`, `source_path` |
| POST | `/compare` | one question against several retrieval configurations side by side, no answer model |
| POST | `/eval/run` | execute the labelled eval now and store the result |
| GET | `/eval/latest` | the most recent stored eval run |
| GET | `/config` | threshold, top k, embedding model and version, chunking, answer model |
| GET | `/collections` | collections with document, indexed and chunk counts |
| POST | `/collections` | create a collection |
| GET | `/documents` | documents with status, chunk count, content hash |
| GET | `/documents/{id}` | one document with its metadata and the first chunks' heading paths and character offsets |
| POST | `/documents` | upload markdown or text as JSON; chunks, embeds and indexes it |
| POST | `/documents/upload` | upload a `.md`, `.markdown` or `.txt` file (multipart, UTF-8, 1.5 MB limit) |
| DELETE | `/documents/{id}` | delete a document and report the chunk rows removed |
| GET | `/maintenance/consistency` | missing chunks, count mismatches, stale embedding versions, failed documents, orphan chunks |
| GET | `/maintenance/embeddings` | which embedding versions are in the index, and which documents are stale |
| POST | `/maintenance/reindex-stale` | re-embed documents whose embedding version is not current, one result per document |
| GET | `/saved-queries` | saved test queries with their scope and configuration |
| POST | `/saved-queries` | save a question, its collections and its `top_k`/threshold |
| POST | `/saved-queries/{id}/run` | re-run a saved query with the configuration it was saved under |
| GET | `/eval/cases` | the evaluation dataset |
| POST | `/eval/cases` | add a case: expected source, required facts, or must-refuse |
| GET | `/eval/runs` | stored eval runs |
| GET | `/eval/runs/{id}/export?format=json\|csv` | download a stored run |
| GET | `/queries` | the query log: trace id, question, operation, status, score |

`POST /ask` also takes `retrieve_only: true`, which returns the retrieved passages
and skips the answer model entirely, and every response carries a `trace_id` and an
`operation` field (`retrieval_only` or `answer_generation`) so a search can be
followed in the log.

## Frontend

`frontend/` is a Vite + React app. It calls `/api/*` on its own origin and the host
rewrites that to the API, so no cross-origin request is made.

```bash
cd frontend && npm install && npm run dev      # proxies /api to localhost:8000
```

## Deploy notes

- **API**: Render web service from this repo, build `pip install -r requirements.txt`,
  start `uvicorn app.main:app --host 0.0.0.0 --port $PORT`, health check `/health`
  (it answers JSON, so a 200 here is a health answer and not a static file).
  Env: `DATABASE_URL` (Supabase pooler URL), `GROQ_API_KEY`, optional
  `RELEVANCE_THRESHOLD` and `TOP_K`, and `WRITE_TOKEN` for the admin path below.
- The embedding model downloads on first use (~130 MB) and is cached in the
  container. On a free instance the first request after a cold start pays that
  download plus model load, roughly 20-30 seconds.
- **Database**: any Postgres with the `vector` extension. The app creates its
  tables and an HNSW index on first run.
- **Frontend**: Vercel, root `frontend`. `frontend/vercel.json` rewrites
  `/api/:path*` to the Render API, so the API needs no CORS middleware.

## Who may write

The corpus everyone asks against is shared, so writes are scoped by session rather than
open. The dashboard generates a session id per browser and sends it as `X-Session-Id`;
an upload lands in `sandbox-<session>`, deletes and reindexes only touch that same
collection, and default retrieval leaves sandbox collections out, so one visitor's
documents never reach another's answers. Naming a shared collection returns 403
`shared_corpus_read_only`. `/health` reports `writes` as `session-scoped` (or `gated` when
a token is set) so the state is visible from outside.

Three capabilities need `WRITE_TOKEN` in `X-Write-Token`, and are off rather than open
when it is unset: writing into a shared collection (the admin path for authorised
ingestion), `POST /eval/run`, and `POST /maintenance/reindex-stale`. Without a token
configured they answer 403 `admin_not_configured`.

Reads are public: ask, compare, documents, corpus, collections, consistency, retrieval
configuration. The query log, saved queries and eval cases are per session; the published
eval dataset (rows with no session) is what a run evaluates, so a visitor cannot change
the numbers the site publishes.

## Tests

```bash
python -m pytest tests -q
```

83 tests. With a database and a built frontend they all run; the database tests skip
without `DATABASE_URL` and the bundle scan skips without `frontend/dist`, so a bare
machine reports 62 passed and 18 skipped rather than a false green. The scratch-database
recipe, including the pgserver failure that reads like a product defect, is in
`TEST_REPORT.md`.

### Frontend end-to-end check

`frontend/e2e/verify.mjs` drives the real page with Playwright: it scopes a
question, filters by heading, runs a comparison, saves and re-runs a test query,
adds and removes an evaluation case, and measures horizontal overflow at 320, 390,
768 and 1440. Anything it creates it deletes, so it is safe to point at a deployed
API.

```bash
cd frontend && BASE=http://localhost:5173 npm run verify
```

It exits non-zero on the first assertion that fails and writes screenshots to
`/tmp/rag-verify` (override with `OUT`).

Chunking (heading paths, offsets, windowing, folding), citation parsing, the
no-key path, and the API contract: a below-threshold question must refuse without
calling the answer model, an above-threshold question must return passages with
provenance, and an embedding failure must surface as a 503.

## Limits

- Hybrid retrieval (dense fused with lexical by reciprocal rank fusion) exists and is
  opt-in: it has not been measured better than dense on this corpus, so dense stays the
  default.
- Chunks are cut on headings and paragraph boundaries; a fact split across a
  boundary can be retrieved half-visible.
- Similarity is a cosine score from one embedding model. It is comparable inside
  this corpus, not across models, and it is not a calibrated probability.
- Citations are checked for existence, not for whether they support each sentence.
  The eval's answer check looks for required phrases, so a correct paraphrase
  worded differently counts as a miss.
- The corpus is a snapshot at one commit and does not update itself.
