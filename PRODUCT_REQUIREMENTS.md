# Product requirements — retrieval evidence dashboard

## Target users

1. **A developer evaluating a RAG system before trusting it.** They need to see what
   was retrieved, at what score, from which file and which heading, and whether the
   answer was actually supported by it.
2. **A documentation owner** who wants their own documentation answerable, alongside
   the shipped corpus, without destroying it.
3. **A team running retrieval experiments** who need a measurement they can compare
   across configurations and over time.

## Problems being solved

- RAG demos show an answer and hide the retrieval. A wrong answer and an
  unsupported answer look identical.
- "It works" is usually asserted, not measured. A single hit rate hides whether the
  right document ranked first, and a correctness score hides whether an answer was
  produced at all.
- Documentation corpora are treated as fixed. Ingesting a second source usually means
  rebuilding the first.

## Primary workflows

1. **Ask and inspect.** Type a question, read the answer with `[n]` citations, and
   check each citation against the passage it names: document, heading path,
   character range in the source, source URL, cosine similarity.
2. **Scope a search.** Restrict retrieval to a collection, a document, or a heading,
   and see the scope echoed on the answer.
3. **Compare configurations.** Run one question against several threshold and top-k
   settings over the same ranked list and see which passages each would keep or drop.
4. **Ingest your own documentation.** Upload markdown or text into a collection; it is
   chunked, embedded, indexed and immediately answerable, and the existing corpus is
   untouched.
5. **Measure.** Run the labelled evaluation, read hit rate at k, top-1, MRR,
   correctness and coverage, split by dataset suite, and export the run.
6. **Operate the corpus.** See embedding versions, re-embed stale documents, run a
   consistency check, re-index or delete a document, and read the query log.

## Existing capabilities (verified, not claimed)

- FastAPI documentation corpus: 159 documents, 2,622 chunks, `bge-small-en-v1.5`
  (384 dims, ONNX in-process), pgvector with an HNSW cosine index.
- Answers from `openai/gpt-oss-120b` on Groq, cited, with the answer model skipped
  entirely below the relevance threshold and on `retrieve_only`.
- Refusal states: `no_evidence`, `insufficient`, `uncited`, `answer_unavailable`,
  `no_answer_model`; a provider outage keeps the evidence visible.
- Corpus lifecycle: upload (JSON and file), duplicate refusal, delete with a measured
  chunk count, re-index, consistency check, stuck-ingestion sweep, embedding versions.
- Scoping: collections, document, heading, source path; the same document may live in
  two collections.
- Traceability: a trace id per request, a query log with operation, status, scope and
  timings, and a request id on every response.
- Evaluation: 50 labelled cases in two suites, hit rate at k=6, top-1, MRR,
  correctness over answered cases, coverage, per-case results written as they land,
  JSON and CSV export.
- 45 tests against a real Postgres+pgvector, plus a committed Playwright pass that
  runs against the public URL.

## Missing, and ranked

**P0 — complete.** Every P0 item in the directive is implemented and verified on the
public URL: ingestion and deletion lifecycle, re-indexing, duplicate detection,
embedding version management, index consistency validation, retrieval configuration
visibility, chunk metadata, request traceability, database and provider failure
handling, and the retrieval-only versus answer-generation distinction.

**P1 — complete.** Upload, separate collections, query and result comparison, why
evidence passed or failed the threshold, search by document and heading, configuration
comparison, saved test queries, export, and a user-managed evaluation dataset.

**P2 — partial.**

| Item | State |
| --- | --- |
| Hybrid retrieval | implemented, opt-in, **not measured better**: at ten cases the difference was inside the noise, and the metric that could separate them was only built afterwards |
| Reranking | not started, deliberately: configuring a reranker without an evaluation to configure it against is a knob with no evidence |
| Configurable embedding models | not started; the embedding version is recorded per document and per run, which is the prerequisite |
| Chunking strategy comparison | not started; the chunker is parameterised but not exposed per run |
| Retrieval regression testing | partial: runs are stored and comparable, nothing gates on a change |
| Precision, recall, MRR, nDCG | MRR and top-1 are measured; precision and recall need per-case relevance judgements the dataset does not carry |
| Versioned experiments | partial: every run records mode, threshold, top-k and models |
| Public API and SDK | the API is public and documented; no SDK |
| External documentation repositories | not started: ingestion is upload or the CLI script, not a repository URL |

## API and database requirements

Postgres with pgvector 0.6+; five tables for the corpus and three for the evaluation,
all created idempotently at startup including on a database that has never been used.
The API is read-mostly and public; writes are rate limited per client. No user
accounts, because there is no per-user data: the corpus and the runs are the product.

## Security and privacy requirements

See `SECURITY_REVIEW.md`. In short: no secrets in the repo, no PII, no user accounts,
sanitised error surfaces, parameterised SQL, security headers, a write rate limit, and
a public write surface that is deliberately open for the demo and documented as such.

## Deployment and operating requirements

See `DEPLOYMENT_REPORT.md`. Render for the API (push-triggered), Vercel for the
frontend (push-triggered), Supabase Postgres. One worker, which is the measured limit
on running an eval and serving visitors at the same time.

## Acceptance criteria

A change is done when: the tests pass against a real database, the production build
succeeds, the deployed URL serves the change and reports the commit it serves, the
end-to-end pass against the public URL passes, and the documents carry the measured
numbers rather than the intended ones.
