# Deployment report

Live URLs:

- Frontend: <https://rag-evidence.vercel.app>
- API: <https://rag-evidence-api.onrender.com> (interactive docs at `/docs`)

## What is live right now, and from which commit

Checked by calling the deployments, not by reading a build log.

| Piece | State at 2026-12-14 01:04 UTC | Evidence |
| --- | --- | --- |
| API (Render) | live on `3a62c8a` | `GET /health` returns `commit: 3a62c8ad77c0`, `database: ok`, 159 documents / 2,622 chunks |
| Frontend (Vercel) | **not** on this commit: serving the pre-change bundle `assets/index-CbMg6rvH.js` | the HTML's own cache age showed the last deployment was ~20 minutes old while two pushes had happened since |
| Database | Supabase Postgres with pgvector, schema applied at startup, idempotent | `/maintenance/consistency` → `ok: true`, 0 issues |

Two commits were pushed to `main` in this pass, both by plain `git push` (no Vercel
CLI and no Vercel API call was used at any point):

1. `3a62c8a` — bootstrap, collection scoping, embedding versions, sanitised health,
   request ids, write rate limit, file upload, saved queries, eval dataset, export.
   **Render deployed it.** Vercel did not.
2. `356f034` — `best_similarity` at the root of the comparison response. Pushed at
   01:03 UTC. Render's build had not landed at the time of writing; Vercel had not
   produced a deployment.

So the same push deployed on Render and produced nothing on Vercel. That rules out
the commit, the build and the account's deployment quota as explanations, and
points at this project's Vercel git link or the GitHub App's per-repository grant.
That check needs a GitHub or Vercel session and is open.

## What this means for the frontend work

The new interface exists, builds, and is verified locally against a real API:

- `npm run build` → `dist/assets/index-CztT8wfh.js` 259.8 kB (78.3 kB gzip), CSS 10.8 kB
- Playwright against a local API on a real Postgres: scope picker, scoped
  retrieval, three-column comparison, saved query save/run, eval case add, file
  upload control present, no console errors, no horizontal overflow at 320, 390,
  768 and 1440
- Screenshots: `desktop-1440.png`, `viewport-320/390/768/1440.png`

None of that is reachable on the public URL yet. It becomes reachable when the
Vercel project deploys `356f034` or any later commit.

## Environment variables

No new variable is required for this pass. `python-multipart` was added to
`requirements.txt` for the file upload endpoint; it is a dependency, not a secret.

| Name | Where | Purpose |
| --- | --- | --- |
| `DATABASE_URL` | Render only | Supabase pooler URL, never in the repo |
| `GROQ_API_KEY` | Render only | answer model, never in the repo, never printed |
| `PYTHON_VERSION` | Render | 3.11.9 |
| `RELEVANCE_THRESHOLD`, `TOP_K`, `ANSWER_MODEL`, `EMBED_MODEL`, `EMBED_VERSION`, `UPLOAD_MAX_CHARS`, `UPLOAD_MAX_BYTES`, `WRITE_RATE_LIMIT` | optional | defaults in `app/config.py` |

## Health, identity and recovery

- `GET /health` reports status, corpus counts, models, threshold, database state,
  the serving commit (`RENDER_GIT_COMMIT` / `VERCEL_GIT_COMMIT_SHA` / `GIT_COMMIT`),
  the process start time and uptime. A deployment can be checked against the commit
  it claims to serve; the endpoint that used to leak driver errors is now the one
  that proves the deployment.
- `GET /config` carries the same commit in its `service` block, plus the write rate
  limit and the upload limit actually in force.
- A free Render instance spins down when idle; the first request pays a cold start
  plus the embedding model load, 20-30 seconds.
- Restore and bring-your-own-database: `init_schema()` now runs on a raw connection,
  so a database that has never had the `vector` extension is initialised by the app.
  A test creates a scratch database and proves it.
- Recovery from a bad deploy: every deploy is a commit, so revert plus push restores
  the previous build. The schema only ever adds columns and indexes.

## Verified after deploy, on the live URL

- `GET /health` → `status: ok`, 159 documents, 2,622 chunks, `database: ok`,
  `commit: 3a62c8ad77c0`, no error text
- `GET /config` → service block and comparison presets
- `GET /maintenance/embeddings` → 1 version, 159 documents, 2,622 chunks, 0 stale
- `GET /eval/cases` → 10 cases from the database
- `POST /ask` with `retrieve_only` and `collections: ["fastapi-docs"]` → `retrieved`,
  three passages at 0.8252 / 0.8176 / 0.8028, trace `6d9854155801`
- `POST /compare` → `retrieval_comparison` over one ranked list

## Known limits

- One free Render instance, one uvicorn worker. Answer-model calls are serialised
  behind a lock; the answer cache is per process.
- **A fifty-case eval run and interactive use do not coexist on this instance.**
  Measured 2026-12-14: with a fifty-case eval running (9 m 36 s, answer calls
  serialised and embeddings saturating the CPU), a Playwright pass against the live
  site saw a 502 from the platform proxy and two writes whose list reloads came back
  stale. The same pass against a local API on a real Postgres, and against the live
  site on an idle instance, is the acceptance test. The fix is a paid instance with
  more than one worker, or running the eval out of process; both are deployment
  decisions, not code.
- **A deploy and an in-flight eval cannot coexist.** The eval runs in a worker
  thread, so a redeploy (or any restart) kills it: the run is lost with no record and
  the API reports no error, only that nothing is running. Measured twice tonight — two
  fifty-case runs died mid-flight when a push triggered a Render deploy. Run the eval
  when the deployment is settled, and do not push while it runs.
- An upload of a new document can also return 502 from the proxy while the ingestion
  completes server side. A document left in `processing` by an interruption is now
  reported by the consistency check and closed out at the next startup.
- Write rate limiting is in-process, per instance, per client address. It is a
  guard against a runaway script, not a distributed quota.
- No custom domain, no alerting, no uptime monitor. `/health` exists for one to be
  pointed at.
