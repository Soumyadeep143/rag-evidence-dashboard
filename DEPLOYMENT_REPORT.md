# Deployment report

Live URLs on 2026-12-13:

- Frontend: https://rag-evidence.vercel.app
- API: https://rag-evidence-api.onrender.com (interactive docs at `/docs`)

## What is deployed, and from which commit

| Piece | Where | Build |
| --- | --- | --- |
| Frontend | Vercel project `rag-evidence`, root `frontend`, git-linked to `Soumyadeep143/rag-evidence-dashboard` | production from 4572517 (no frontend change in d15745e) |
| API | Render web service `rag-evidence-api`, Singapore, free plan, `PYTHON_VERSION=3.11.9` | live on d15745e |
| Database | Supabase Postgres with pgvector, session pooler | schema created at startup, idempotent |
| Corpus | FastAPI documentation at commit a11076c7 (MIT) | 145 documents, 1192 chunks |

Both deploys are push-triggered. The two manual Render deploys in the first hour
were while diagnosing an initial build failure: the service defaulted to a Python
version with no onnxruntime wheel.

## Environment variables

| Name | Where | Purpose |
| --- | --- | --- |
| `DATABASE_URL` | Render only | Supabase pooler URL, never in the repo |
| `GROQ_API_KEY` | Render only | answer model, never in the repo, never printed |
| `PYTHON_VERSION` | Render | 3.11.9 |
| `RELEVANCE_THRESHOLD` | optional | default 0.65, measured (see README) |
| `TOP_K`, `ANSWER_MODEL`, `EMBED_MODEL`, `EMBED_VERSION`, `UPLOAD_MAX_CHARS` | optional | defaults in `app/config.py` |

The frontend holds no secrets. It calls `/api/*` on its own origin and
`frontend/vercel.json` rewrites that to the API, so the API needs no CORS middleware.

## Health and recovery

- `GET /health` returns status, corpus counts, embedding model and version,
  threshold, and whether an answer model is configured. It reports `degraded` with
  the error string when the database is unreachable.
- A free Render instance spins down when idle; the first request then pays a cold
  start plus the embedding model load, 20-30 seconds. The UI shows a wake-up timeout
  message rather than hanging.
- Redeploy safety: the schema step is idempotent and pre-existing documents are
  adopted into the default collection at startup instead of being orphaned.
- Recovery from a bad deploy: every deploy is a commit, so revert plus push restores
  the previous build. The schema only ever adds columns.

## Verified after deploy, on the live URL

- `GET /health` -> `status: ok`, 145 documents, 1192 chunks, embedding version
  `bge-small-en-v1.5/onnx/1`.
- `GET /config` -> threshold 0.65, top_k 6, chunking target 900 / overlap 120.
- `GET /collections` -> `fastapi-docs`, 145/145 indexed, 1192 chunks.
- `GET /maintenance/consistency` -> `ok: true`, 0 issues.
- `GET /api/documents` through the Vercel proxy -> 145 documents.
- The upload / duplicate / ask / retrieve-only / delete / ask-again sequence in
  TEST_REPORT.md, run against the deployed API.

## Known limits

- One free Render instance, one uvicorn worker. Answer-model calls are serialised
  behind a lock, so concurrent visitors queue rather than fail.
- Uploaded documents live in Postgres and survive redeploys; the FastAPI corpus is a
  snapshot at one commit and does not update itself.
- No custom domain, no alerting, no uptime monitor. `/health` exists for one to be
  pointed at.
