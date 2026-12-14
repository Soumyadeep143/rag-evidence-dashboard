import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { API_BASE, UPSTREAM, api } from './api.js'
import ComparePanel from './ComparePanel.jsx'
import CorpusPanel from './CorpusPanel.jsx'
import EvalDataset from './EvalDataset.jsx'
import SavedQueries from './SavedQueries.jsx'

const EXAMPLES = [
  'How do dependencies with yield work?',
  'How do I read a request body that is not JSON?',
  'What does Depends do when the dependency itself has dependencies?',
  'How do I add a custom response header from a dependency?',
]

function Pill({ tone = 'muted', children, title }) {
  return <span className={`pill pill-${tone}`} title={title}>{children}</span>
}

function Similarity({ value }) {
  const pct = Math.max(0, Math.min(1, value)) * 100
  return (
    <span className="sim">
      <span className="sim-track"><span className="sim-fill" style={{ width: `${pct}%` }} /></span>
      <span className="sim-value">{value.toFixed(3)}</span>
    </span>
  )
}

function CitedAnswer({ text, passages, onJump }) {
  const parts = useMemo(() => String(text).split(/(\[\d{1,2}\])/g), [text])
  return (
    <p className="answer-text">
      {parts.map((part, index) => {
        const match = /^\[(\d{1,2})\]$/.exec(part)
        if (!match) return <React.Fragment key={index}>{part}</React.Fragment>
        const number = Number(match[1])
        const exists = passages.some((passage) => passage.n === number)
        if (!exists) return <span key={index} className="cite cite-missing">{part}</span>
        return (
          <button key={index} type="button" className="cite" onClick={() => onJump(number)} title={`Passage ${number}`}>
            [{number}]
          </button>
        )
      })}
    </p>
  )
}

function Passage({ passage }) {
  const [open, setOpen] = useState(false)
  const long = passage.text.length > 420
  const shown = open || !long ? passage.text : `${passage.text.slice(0, 420)}…`
  return (
    <article className="passage" id={`passage-${passage.n}`}>
      <header className="passage-head">
        <span className="passage-n">{passage.n}</span>
        <div className="passage-meta">
          <a href={passage.url} target="_blank" rel="noreferrer" className="passage-doc">{passage.document}</a>
          {passage.heading_path ? <span className="passage-heading">{passage.heading_path}</span> : null}
          <span className="passage-loc mono">
            chars {passage.char_start}–{passage.char_end} · {passage.source_path}
          </span>
        </div>
        <Similarity value={passage.similarity} />
      </header>
      <pre className="passage-text">{shown}</pre>
      {long ? (
        <button type="button" className="link-btn" onClick={() => setOpen(!open)}>
          {open ? 'Show less' : 'Show the whole chunk'}
        </button>
      ) : null}
    </article>
  )
}

export default function App() {
  const [health, setHealth] = useState(null)
  const [healthError, setHealthError] = useState(null)
  const [question, setQuestion] = useState('')
  const [result, setResult] = useState(null)
  const [asking, setAsking] = useState(false)
  const [waited, setWaited] = useState(0)
  const [askError, setAskError] = useState(null)
  const [evaluation, setEvaluation] = useState(null)
  const [evalRunning, setEvalRunning] = useState(false)
  const [evalError, setEvalError] = useState(null)
  const [corpus, setCorpus] = useState(null)
  const [showCorpus, setShowCorpus] = useState(false)
  const [config, setConfig] = useState(null)
  const [queries, setQueries] = useState([])
  const [retrieveOnly, setRetrieveOnly] = useState(false)
  const [collectionList, setCollectionList] = useState([])
  const [scope, setScope] = useState([])
  const [heading, setHeading] = useState('')
  const [mode, setMode] = useState('')
  const answerRef = useRef(null)

  const loadHealth = useCallback(async () => {
    try {
      setHealth(await api.health())
      setHealthError(null)
    } catch (error) {
      setHealth(null)
      setHealthError(error.message)
    }
  }, [])

  const loadEval = useCallback(async () => {
    try {
      const payload = await api.latestEval()
      setEvaluation(payload.run)
      setEvalError(null)
    } catch (error) {
      setEvalError(error.message)
    }
  }, [])

  useEffect(() => {
    loadHealth()
    loadEval()
    api.corpus().then(setCorpus).catch(() => setCorpus(null))
    api.config().then(setConfig).catch(() => setConfig(null))
    api.queries().then((payload) => setQueries(payload.queries || [])).catch(() => setQueries([]))
    api.collections().then((payload) => setCollectionList(payload.collections || [])).catch(() => setCollectionList([]))
  }, [loadHealth, loadEval])

  useEffect(() => {
    if (!asking) { setWaited(0); return undefined }
    const started = Date.now()
    const timer = setInterval(() => setWaited(Math.round((Date.now() - started) / 1000)), 1000)
    return () => clearInterval(timer)
  }, [asking])

  const ask = async (event) => {
    event?.preventDefault()
    const text = question.trim()
    if (text.length < 3 || asking) return
    setAsking(true)
    setAskError(null)
    try {
      const payload = await api.ask(text, { retrieveOnly, collections: scope, heading, mode })
      setResult(payload)
      api.queries().then((data) => setQueries(data.queries || [])).catch(() => {})
      requestAnimationFrame(() => answerRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }))
    } catch (error) {
      setAskError(error.message)
      setResult(null)
    } finally {
      setAsking(false)
    }
  }

  const runEval = async () => {
    setEvalRunning(true)
    setEvalError(null)
    try {
      await api.runEval()
      // The run happens in the background: poll until the stored run changes.
      const startedWith = evaluation?.id ?? null
      for (let attempt = 0; attempt < 40; attempt += 1) {
        await new Promise((resolve) => setTimeout(resolve, 3000))
        const payload = await api.latestEval()
        const running = payload.state?.running ?? payload.run?.running ?? false
        if (payload.run && payload.run.id !== startedWith && !running) {
          setEvaluation(payload.run)
          break
        }
        if (!running && attempt > 2) {
          setEvalError(payload.state?.error || 'The eval finished without storing a new run.')
          break
        }
      }
    } catch (error) {
      setEvalError(error.message)
    } finally {
      setEvalRunning(false)
    }
  }

  const jump = (n) => document.getElementById(`passage-${n}`)?.scrollIntoView({ behavior: 'smooth', block: 'center' })

  const toggleScope = (name) => {
    setScope((current) => (current.includes(name) ? current.filter((item) => item !== name) : [...current, name]))
  }

  const statusPill = result
    ? {
        answered: <Pill tone="ok">answered from retrieved passages</Pill>,
        no_evidence: <Pill tone="warn">no evidence above threshold</Pill>,
        insufficient: <Pill tone="warn">model found the passages insufficient</Pill>,
        uncited: <Pill tone="warn">answer without a citation</Pill>,
        no_answer_model: <Pill tone="warn">retrieval only, no answer model configured</Pill>,
        answer_unavailable: <Pill tone="warn">answer model busy</Pill>,
        answer_failed: <Pill tone="bad">answer model failed</Pill>,
      }[result.status]
    : null

  return (
    <div className="page">
      <header className="hero">
        <div className="hero-text">
          <h1>Retrieval evidence dashboard</h1>
          <p>
            Ask a question about the {health?.corpus || 'indexed'} corpus. Every answer sits next to the exact
            chunks that were retrieved, with the document, the heading it came from, the character range in the
            source and the cosine similarity that put it there. If nothing clears the threshold, the app says so
            and does not answer.
          </p>
        </div>
        <div className="hero-stats">
          <div className="stat"><span className="stat-label">Documents</span><span className="stat-value">{health?.documents ?? '–'}</span></div>
          <div className="stat"><span className="stat-label">Chunks</span><span className="stat-value">{health?.chunks ?? '–'}</span></div>
          <div className="stat"><span className="stat-label">Threshold</span><span className="stat-value">{health?.threshold?.toFixed(2) ?? '–'}</span></div>
          <div className="stat"><span className="stat-label">Top k</span><span className="stat-value">{health?.top_k ?? '–'}</span></div>
        </div>
      </header>

      {healthError ? (
        <div className="banner banner-bad">
          <strong>The API is not reachable.</strong> {healthError} Nothing below can run until it is back.
        </div>
      ) : null}
      {health && health.error ? (
        <div className="banner banner-bad"><strong>Database problem.</strong> {health.error}</div>
      ) : null}

      <section className="card">
        <form className="ask" onSubmit={ask}>
          <label htmlFor="question" className="ask-label">Your question</label>
          <div className="ask-row">
            <input
              id="question"
              value={question}
              onChange={(event) => setQuestion(event.target.value)}
              placeholder="e.g. How do dependencies with yield work?"
              autoComplete="off"
            />
            <button type="submit" className="btn btn-primary" disabled={asking || question.trim().length < 3}>
              {asking ? 'Retrieving…' : retrieveOnly ? 'Retrieve' : 'Ask'}
            </button>
          </div>
          {asking ? (
            <div className="wake-note">
              <span className="wake-spinner" />
              <span>
                Waiting {waited}s. This API runs on a free Render instance that sleeps after 15 minutes idle,
                so the first request of a session can take up to a minute to wake it. Nothing has finished
                until the answer or the passages appear.
              </span>
            </div>
          ) : null}
          <label className="toggle">
            <input type="checkbox" checked={retrieveOnly} onChange={(event) => setRetrieveOnly(event.target.checked)} />
            Retrieval only, skip the answer model
          </label>
          <div className="scope">
            <label className="scope-label tiny muted" htmlFor="mode">Retrieval</label>
            <select id="mode" className="scope-input" value={mode} onChange={(event) => setMode(event.target.value)}>
              <option value="">default ({config?.retrieval?.mode || 'dense'})</option>
              <option value="dense">dense only</option>
              <option value="hybrid">hybrid (dense + lexical)</option>
            </select>
            <label className="scope-label tiny muted" htmlFor="heading">Heading contains</label>
            <input
              id="heading"
              className="scope-input"
              value={heading}
              onChange={(event) => setHeading(event.target.value)}
              placeholder="e.g. Rotating the secret (optional)"
            />
          </div>
          {collectionList.length > 1 ? (
            <div className="scope">
              <span className="scope-label tiny muted">Scope</span>
              <button
                type="button"
                className={`chip ${scope.length === 0 ? 'chip-on' : ''}`}
                onClick={() => setScope([])}
              >
                Every collection
              </button>
              {collectionList.map((collection) => (
                <button
                  key={collection.name}
                  type="button"
                  className={`chip ${scope.includes(collection.name) ? 'chip-on' : ''}`}
                  onClick={() => toggleScope(collection.name)}
                  title={`${collection.indexed_documents} indexed documents, ${collection.chunks} chunks`}
                >
                  {collection.name} · {collection.chunks}
                </button>
              ))}
            </div>
          ) : null}
          <div className="examples">
            {EXAMPLES.map((example) => (
              <button
                key={example}
                type="button"
                className="chip"
                onClick={() => { setQuestion(example); }}
              >
                {example}
              </button>
            ))}
          </div>
        </form>
      </section>

      {askError ? <div className="banner banner-bad">{askError}</div> : null}

      {result ? (
        <section className="card" ref={answerRef}>
          <div className="card-head">
            <h2>Answer</h2>
            <div className="head-meta">
              {statusPill}
              <span className="mono tiny">{result.answer_model || health?.answer_model}</span>
              <span className="pill pill-muted mono" title="trace id, also written to the query log">trace {result.trace_id}</span>
              <span className="pill pill-muted">{result.operation === 'retrieval_only' ? 'retrieval only' : 'answer generation'}</span>
              <span className="pill pill-muted">
                {result.filters?.collections?.length ? `scoped to ${result.filters.collections.join(', ')}` : 'every collection'}
              </span>
              {result.filters?.heading ? <span className="pill pill-muted">heading contains “{result.filters.heading}”</span> : null}
              <span className="pill pill-muted">{result.mode === 'hybrid' ? 'hybrid retrieval' : 'dense retrieval'}</span>
            </div>
          </div>
          {result.status === 'answered' ? (
            <CitedAnswer text={result.answer} passages={result.passages} onJump={jump} />
          ) : null}
          {result.note ? <p className="note">{result.note}</p> : null}
          {result.retryable ? (
            <button type="button" className="btn btn-primary retry" onClick={() => ask()} disabled={asking}>
              {asking ? 'Retrying…' : 'Retry the answer'}
            </button>
          ) : null}
          <div className="run-meta">
            <span>best similarity <strong>{result.best_similarity.toFixed(3)}</strong></span>
            <span>threshold <strong>{result.threshold.toFixed(2)}</strong></span>
            <span>embed {result.timings.embed_ms} ms</span>
            <span>search {result.timings.search_ms} ms</span>
            <span>answer {result.timings.answer_ms} ms</span>
          </div>
        </section>
      ) : null}

      {result ? (
        <section className="card">
          <div className="card-head">
            <h2>Retrieved evidence</h2>
            <span className="tiny muted">
              {result.passages.length} passage{result.passages.length === 1 ? '' : 's'} at or above {result.threshold.toFixed(2)}
            </span>
          </div>
          {result.passages.length ? (
            <div className="passages">
              {result.passages.map((passage) => <Passage key={passage.n} passage={passage} />)}
            </div>
          ) : (
            <p className="empty">No chunk cleared the threshold, so there is nothing to show as evidence.</p>
          )}
          {result.below_threshold.length ? (
            <details className="below">
              <summary>{result.below_threshold.length} retrieved chunk{result.below_threshold.length === 1 ? '' : 's'} below the threshold, kept for transparency</summary>
              <ul>
                {result.below_threshold.map((hit, index) => (
                  <li key={index}>
                    <Similarity value={hit.similarity} />
                    <a href={hit.url} target="_blank" rel="noreferrer">{hit.document}</a>
                    <span className="muted tiny">{hit.heading_path}</span>
                  </li>
                ))}
              </ul>
            </details>
          ) : null}
        </section>
      ) : null}

      <ComparePanel question={question} collections={scope} mode={mode} />

      <section className="card">
        <div className="card-head">
          <h2>Eval panel</h2>
          <div className="head-meta">
            <button type="button" className="btn" onClick={runEval} disabled={evalRunning}>
              {evalRunning ? 'Running…' : 'Run the eval now'}
            </button>
          </div>
        </div>
        <p className="tiny muted">
          Measured by running each labelled question through this same retrieval and answer path.
          The numbers below come from the stored run, never from a constant in the code.
        </p>
        {evalError ? <div className="banner banner-bad">{evalError}</div> : null}
        {evaluation ? (
          <>
            <div className="eval-stats">
              <div className="stat"><span className="stat-label">Retrieval hit rate</span>
                <span className="stat-value">{(evaluation.retrieval_hit_rate * 100).toFixed(1)}%</span></div>
              <div className="stat"><span className="stat-label">Answer correctness</span>
                <span className="stat-value">{(evaluation.answer_correctness * 100).toFixed(1)}%</span>
                {evaluation.answer_coverage != null && evaluation.answer_coverage < 0.999 ? (
                  <span className="stat-note">
                    over {evaluation.answers_answered} of {evaluation.cases_total} cases —{' '}
                    {evaluation.answers_unavailable} were never answered, so this is not the
                    system's accuracy
                  </span>
                ) : null}
                {evaluation.answer_coverage == null ? (
                  <span className="stat-note">
                    unverified — this run predates coverage recording, so how many cases were
                    actually answered is not known. Treat this figure as unreliable until the
                    next run.
                  </span>
                ) : null}</div>
              <div className="stat"><span className="stat-label">Top-1 source</span>
                <span className="stat-value">{evaluation.top1_accuracy == null ? '–' : `${(evaluation.top1_accuracy * 100).toFixed(1)}%`}</span></div>
              <div className="stat"><span className="stat-label">MRR</span>
                <span className="stat-value">{evaluation.mrr == null ? '–' : evaluation.mrr.toFixed(3)}</span></div>
              <div className="stat"><span className="stat-label">Cases</span>
                <span className="stat-value">{evaluation.cases_total}</span></div>
              <div className="stat"><span className="stat-label">Last run</span>
                <span className="stat-value tiny">{new Date(evaluation.finished_at).toLocaleString()}</span></div>
            </div>
            <div className="table-wrap">
              <table className="rt">
                <thead>
                  <tr><th>Question</th><th>Expected source</th><th>Hit</th><th>Correct</th><th>Top source</th></tr>
                </thead>
                <tbody>
                  {evaluation.detail.cases.map((item, index) => (
                    <tr key={index}>
                      <td className="rt-lead">{item.question}</td>
                      <td className="mono tiny" data-label="Expected source">{item.expected_source || 'none (must refuse)'}</td>
                      <td data-label="Retrieval hit">{item.retrieval_hit ? <span className="yes">yes</span> : <span className="no">no</span>}</td>
                      <td data-label="Answer correct">{item.answer_correct ? <span className="yes">yes</span> : <span className="no">no</span>}</td>
                      <td className="tiny muted" data-label="Top source">{item.top_source || 'none above threshold'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="tiny muted">
              Run with {evaluation.answer_model} for answers and {evaluation.embed_model} for embeddings,
              top_k {evaluation.top_k}, threshold {evaluation.threshold.toFixed(2)},
              retrieval {evaluation.retrieval_mode || 'dense'}. Hit rate says the source was somewhere in
              the top k; top-1 and MRR say how high it ranked.
            </p>
          </>
        ) : (
          <p className="empty">No eval run is stored yet. Run the eval to produce the first measurement.</p>
        )}
      </section>

      <SavedQueries
        question={question}
        collections={scope}
        onLoad={(entry) => { setQuestion(entry.question); setScope(entry.collections || []) }}
      />

      <EvalDataset latestRunId={evaluation?.id} onChanged={loadEval} />

      <section className="card">
        <div className="card-head">
          <h2>Retrieval settings</h2>
          <span className="tiny muted">read from the API, not hardcoded in this page</span>
        </div>
        {config ? (
          <div className="config-grid">
            <div><span className="cfg-label">Threshold</span><span className="cfg-value">{config.threshold.toFixed(2)}</span></div>
            <div><span className="cfg-label">Top k</span><span className="cfg-value">{config.top_k}</span></div>
            <div><span className="cfg-label">Embedding</span><span className="cfg-value tiny">{config.embedding.model}</span><span className="cfg-sub tiny">{config.embedding.dimensions}d · {config.embedding.version}</span></div>
            <div><span className="cfg-label">Chunking</span><span className="cfg-value tiny">{config.chunking.strategy}</span><span className="cfg-sub tiny">target {config.chunking.target_chars}, max {config.chunking.max_chars}, overlap {config.chunking.overlap_chars}</span></div>
            <div><span className="cfg-label">Answer model</span><span className="cfg-value tiny">{config.answer.model}</span><span className="cfg-sub tiny">{config.answer.enabled ? 'enabled' : 'no key configured'}</span></div>
            <div><span className="cfg-label">Serving commit</span><span className="cfg-value tiny mono">{config.service?.commit || health?.commit || 'unknown'}</span><span className="cfg-sub tiny">uptime {config.service?.uptime_seconds ?? health?.uptime_seconds ?? 0}s</span></div>
          </div>
        ) : <p className="empty">Configuration is not available.</p>}
      </section>

      <CorpusPanel onChanged={() => { api.corpus().then(setCorpus).catch(() => {}); loadHealth() }} />

      <section className="card">
        <div className="card-head">
          <h2>Corpus</h2>
          <button type="button" className="btn" onClick={() => setShowCorpus(!showCorpus)}>
            {showCorpus ? 'Hide the document list' : 'Show the document list'}
          </button>
        </div>
        <p className="tiny muted">
          {corpus?.corpus || health?.corpus || 'The corpus'} ({corpus?.licence || health?.licence}), read from the
          project&rsquo;s own source files at a pinned commit. Each chunk carries the file it came from and its
          character offsets, so any claim on this page can be checked against the original page.
        </p>
        {showCorpus && corpus ? (
          <div className="table-wrap">
            <table className="rt">
              <thead><tr><th>Document</th><th>Source path</th><th>Chunks</th></tr></thead>
              <tbody>
                {corpus.documents.map((document) => (
                  <tr key={document.source_path}>
                    <td className="rt-lead"><a href={document.url} target="_blank" rel="noreferrer">{document.title}</a></td>
                    <td className="mono tiny" data-label="Source path">{document.source_path}</td>
                    <td data-label="Chunks">{document.chunks}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
      </section>

      <section className="card">
        <div className="card-head">
          <h2>Recent searches</h2>
          <span className="tiny muted">every request is logged with its trace id, before any answer is generated</span>
        </div>
        {queries.length ? (
          <div className="table-wrap">
            <table className="rt">
              <thead><tr><th>Trace</th><th>Question</th><th>Operation</th><th>Status</th><th>Top source</th><th>Score</th></tr></thead>
              <tbody>
                {queries.slice(0, 12).map((entry) => (
                  <tr key={entry.trace_id}>
                    <td className="rt-lead mono tiny">{entry.trace_id}</td>
                    <td data-label="Question">{entry.question}</td>
                    <td data-label="Operation" className="tiny">{entry.operation}</td>
                    <td data-label="Status" className="tiny">{entry.status}</td>
                    <td data-label="Top source" className="mono tiny">{entry.top_source || '—'}</td>
                    <td data-label="Score" className="tiny">{entry.best_similarity != null ? entry.best_similarity.toFixed(3) : '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : <p className="empty">No searches logged yet.</p>}
      </section>

      <section className="card limits">
        <h2>Limits, stated plainly</h2>
        <ul>
          <li>Retrieval is dense-only: one embedding per chunk, cosine similarity. Lexical search is not combined with it, so an exact rare token can rank lower than a paraphrase.</li>
          <li>Chunks are cut on headings and paragraph boundaries at roughly 900 characters, so a fact split across a boundary can be retrieved only half-visible.</li>
          <li>The threshold is a fixed number for this embedding model, not a calibrated probability. Scores are comparable within this corpus, not across models.</li>
          <li>The answer model is asked to answer only from the passages and to cite them; a citation is checked for existence, not for whether it truly supports the sentence.</li>
          <li>Answer correctness in the eval is a fact check against required phrases, which is stricter than a human reading and blind to a correct paraphrase that words things differently.</li>
          <li>The corpus is a snapshot of the documentation at one commit. It does not update itself.</li>
        </ul>
        <p className="tiny muted">
          API: <a href={`${UPSTREAM}/docs`} target="_blank" rel="noreferrer">{UPSTREAM}/docs</a> · this page calls{' '}
          <span className="mono">{API_BASE}</span>, rewritten by the host to the API origin.
        </p>
      </section>
    </div>
  )
}
