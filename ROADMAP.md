# Roadmap

Ordered by what the evidence says, not by what would look best in a list. Each item
carries the measurement or the gap that justifies it.

## Now

**0. Assemble the scanner's fixtures at run time.** The bundle scanner's planted keys are
key-shaped literals in `tests/test_bundle_artifact.py`, which is why GitHub secret scanning
raised two alerts on commit `24b2c10c`. Both are resolved as `used_in_tests`, and both are
synthetic. The durable fix is `"".join([...])` rather than `+`, because CPython folds
adjacent literals and concatenation at compile time, so the shape comes back in the `.pyc`
even after the source is cleaned. Until then every fixture-shaped literal risks a push
being refused by push protection, which costs a deployment attempt.

**0b. Set `WRITE_TOKEN` on the Render service.** The admin path for authorised ingestion
exists and is inert without it, so the shared corpus is read-only to everyone, including
the operator: the Starlette collection has been stuck at 3 documents of a staged 13 because
of it. This is a configuration step, not code.

**1. Make the eval cheap enough to run.** Measured: 9 m 36 s for 50 cases warm, 20 m
50 s under provider pressure, and during one such run the live site returned a 502 and
two writes came back with stale lists. Cases are now written as they land and an
interrupted run is marked, so nothing is lost — but the instrument still cannot be run
while anyone is using the product. Next: run the evaluation out of process (a worker
or a scheduled job), or move to an instance with more than one worker, and record the
duration with every run.

**2. Re-run the fifty once the provider is not throttling.** Run 8 reported
correctness 0.14 because 42 of its 50 cases never got an answer. The retrieval numbers
from that run are valid (0.94 at k=6, top-1 0.735, MRR 0.810); the correctness number
is not, and it is the only thing standing between this project and a defensible answer
quality figure.

**3. Improve ranking, which is the measured gap.** Top-1 is 0.735 while the hit rate is
0.94: the right document is retrieved and ranks first three times in four. The three
misses in run 8 are near-neighbours at 0.851, 0.805 and 0.731 where a related page
ranked first. This is a reranking or fusion problem, and it now has an instrument that
can tell whether a change helped.

## Next

**4. Decide hybrid retrieval on evidence.** It is implemented and opt-in. At ten cases
dense and hybrid were inside the noise; with fifty cases and top-1/MRR the comparison
can finally be made. Change the default only if it wins.

**5. Precision and recall.** MRR and top-1 are measured; precision and recall need
per-case relevance judgements, not just one expected source. That is a dataset change
(a case can name several acceptable sources) before it is a metric change.

**6. Ingest from a repository URL.** The directive's P2 asks for external documentation
repositories. Today ingestion is a file upload or the CLI loader pinned to a commit.
The next honest step is a fetch from a URL with a recorded commit, licence and
fetch time, reusing the duplicate detection and embedding version machinery that
already exists.

**7. Chunking comparison.** The chunker is parameterised but the parameters are not
recorded per run. Recording them, then running the same dataset at two chunk sizes, is
the smallest experiment that uses the instrument already built.

**8. Regression gate.** Runs are stored and comparable. Nothing fails a change that
lowers top-1 or MRR. A gate needs a baseline run and a tolerance, and both are now
possible.

## Deliberately not doing

- **Reranking configuration before an evaluation to configure it against.** That was
  the original plan; the instrument had to exist first, and it now does.
- **Accounts and multi-tenancy.** There is no per-user data. A public corpus with a
  documented write surface is the honest shape for this product; adding accounts would
  be infrastructure with nothing behind it.
- **A second embedding model.** The embedding version is recorded per document and per
  run, which is the prerequisite. Adding a model before the corpus is re-embeddable in
  one operation would produce exactly the mixed index the consistency check exists to
  detect.

## Done, for the record

P0 in full, P1 in full, and of P2: hybrid retrieval (implemented, opt-in, unproven),
retrieval regression testing (runs stored and comparable), versioned experiments
(mode, threshold, top-k and models recorded per run), and the public API with
interactive docs. See `PRODUCT_REQUIREMENTS.md` for the item-by-item state.
