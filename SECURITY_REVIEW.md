# Security review

Reviewed 2026-12-14 against the deployed service and the source, not against
intentions. Every "verified" line was checked by calling the deployment or reading the
code path.

## Secret scanning alerts on this repository (2026-12-14)

GitHub secret scanning raised two alerts on `tests/test_bundle_artifact.py` at commit
`24b2c10c`, created 02:51:22Z, types `google_api_key` and `openai_api_key`. Both are
fixtures this repository generated for its own scanner tests: they are the planted keys
the bundle scanner is asserted to detect, they were never issued by any provider, and
they have never been used against any service.

Both are now resolved with the reason `used_in_tests`, which is accurate — "false
positive" would not be, because the strings are exactly the shape the scanner exists to
find. The alert was correct about the pattern and wrong only about the intent.

What this costs: a fixture that is a real key shape will always trip push protection or
secret scanning eventually, and a repository that resolves them by habit will one day
resolve a real one the same way. The durable fix is to build fixtures at run time from
fragments with `"".join([...])` rather than `+`, because CPython folds adjacent literals
and concatenation at compile time and the shape then reappears in the `.pyc`. That change has since been made in the working tree — the fixtures are assembled with
`"".join([...])`, which the compiler does not fold — while the published commit keeps the
original literals, because rewriting it to hide a synthetic value would obscure the record
of what happened.

## What the product holds

No user accounts, no personal data, no payment data, no credentials. The assets are
the corpus (public FastAPI documentation, MIT) and whatever documentation an operator
uploads. The threat model is therefore not "protect user data" but "do not become a
vector, do not leak infrastructure, do not let a public write surface be abused".

## Findings

| Area | Finding | State |
| --- | --- | --- |
| Error surfaces | `/health` used to return the raw database exception, including hosts and driver text, to any visitor | FIXED: detail is logged with the request id, the visitor gets a plain statement; a test asserts no host, IP or driver text appears |
| SQL injection | Every statement is parameterised through psycopg; no string interpolation of user input. Filters (`collections`, `heading`, `source_path`) are passed as bound parameters | PASS (reviewed) |
| Input validation | Pydantic bounds on every request model: question 3-500 chars, top_k 1-12, threshold 0-1, collections ≤10, upload ≤1.5 MB and UTF-8 only, collection name 2-80 | PASS |
| Security headers | `x-content-type-options: nosniff`, `referrer-policy: no-referrer`, `x-frame-options: DENY`, `permissions-policy` on every API response; the same four on the static site through `vercel.json` | VERIFIED live on `86bdf60` |
| Content security policy | Not set. It can only be verified against a deployed page and the frontend build was rate-limited during this pass | OPEN, deliberately |
| Rate limiting | Writes (POST/PUT/PATCH/DELETE except `/ask` and `/compare`) limited to 30 per client per minute with `retry-after`; `/ask` is exempt because it is a read that happens to use POST | VERIFIED: burst returns 429 |
| Authentication | None, and none is claimed. The corpus is public and writable by design (a demo an operator can try), which means anyone can upload, delete or re-index a document, and start an eval run | DOCUMENTED LIMIT — see below |
| Secrets | `DATABASE_URL` and `GROQ_API_KEY` live in Render's environment only; the repository contains none; nothing prints them | PASS (reviewed; git history checked in the first pass) |
| Dependencies | `pip-audit` against `requirements.txt` reported advisories in starlette (14, via fastapi), python-multipart (12), python-dotenv (2), filelock (44), pillow (42) | FIXED: fastapi 0.162.5 / starlette 1.7.0 / python-multipart 0.0.31 / python-dotenv 1.2.2 verified locally with 45 tests and live on `86bdf60`; filelock ≥4.3 and pillow ≥13 pinned for the Python 3.11 deployment and verified by that deployment serving |
| File upload | Extension allow-list (`.md`, `.markdown`, `.txt`), strict UTF-8 decode, byte limit enforced before storage, file name reduced to its base name so a path cannot escape | PASS (tested) |
| Prompt injection via corpus | An uploaded document can contain text addressed to the answer model. The model is instructed to answer only from the passages and to cite them, citations are checked for existence, and a claim with no valid citation is shown as unsupported rather than as fact. It is not a guarantee: a malicious passage can still shape an answer that cites it | DOCUMENTED LIMIT |
| Data exposure in logs | Request logs carry method, path, status, duration and request id. Questions are written to the query log, which is public through `/queries` — a visitor can read other visitors' questions | DOCUMENTED LIMIT: consider a retention window or a private log |
| Transport | HTTPS terminated by the platforms; HSTS is set by Vercel on the frontend | PASS (observed) |

## The public write surface, stated plainly

Anyone who finds the URL can upload a document, delete a document, re-index, add or
remove evaluation cases, save test queries and start an eval run. That is the intended
demo behaviour, it is bounded by the write rate limit, and it is not a mistake — but it
is the largest security property a buyer must understand before putting their own
documentation in. The mitigation, if this were operated for a real team, is a bearer
token on the mutating routes; the code is a single middleware away from it, and it is
not implemented because it would close the demo.

## What was not tested

- No penetration test, no fuzzing, no load test beyond the timings in
  `DEPLOYMENT_REPORT.md`.
- No test of the answer path against a deliberately poisoned corpus.
- The CSP, once added, needs verification against the deployed page rather than a
  local build.
