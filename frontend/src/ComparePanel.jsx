import React, { useState } from 'react'
import { api } from './api.js'

function Sim({ value }) {
  const pct = Math.max(0, Math.min(1, value)) * 100
  return (
    <span className="sim">
      <span className="sim-track"><span className="sim-fill" style={{ width: `${pct}%` }} /></span>
      <span className="sim-value">{value.toFixed(3)}</span>
    </span>
  )
}

export default function ComparePanel({ question, collections, mode }) {
  const [result, setResult] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)

  const run = async () => {
    setBusy(true)
    setError(null)
    try {
      setResult(await api.compare(question, collections, mode))
    } catch (err) {
      setError(err.message)
      setResult(null)
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="card">
      <div className="card-head">
        <h2>Compare retrieval configurations</h2>
        <div className="head-meta">
          <button type="button" className="btn" onClick={run} disabled={busy || question.trim().length < 3}>
            {busy ? 'Comparing…' : 'Compare configurations'}
          </button>
        </div>
      </div>
      <p className="tiny muted">
        One embedding and one search at the widest top k, then each configuration&rsquo;s threshold and cut-off applied to
        that same ranked list, so what changes is the configuration and not the search. Nothing here calls the answer model.
      </p>
      {error ? <div className="banner banner-bad">{error}</div> : null}
      {result ? (
        <>
          <p className="tiny muted">
            {result.ranked_pool} chunks ranked in scope{result.filters.collections ? ` (${result.filters.collections.join(', ')})` : ''} ·
            best similarity <strong>{(result.best_similarity ?? result.configs[0]?.best_similarity ?? 0).toFixed(3)}</strong> · trace <span className="mono">{result.trace_id}</span>
          </p>
          <div className="compare-grid">
            {result.configs.map((config) => (
              <article key={config.label} className="compare-col">
                <header className="compare-head">
                  <span className="compare-label">{config.label}</span>
                  <span className={`pill pill-${config.would_answer ? 'ok' : 'warn'}`}>
                    {config.would_answer ? 'would answer' : 'would refuse'}
                  </span>
                </header>
                <div className="compare-meta tiny mono">top_k {config.top_k} · threshold {config.threshold.toFixed(2)}</div>
                <div className="compare-count">
                  {config.passage_count} of {config.top_k} kept
                </div>
                <ol className="compare-list">
                  {config.passages.map((passage) => (
                    <li key={passage.n}>
                      <Sim value={passage.similarity} />
                      <span className="compare-doc">{passage.document}</span>
                      <span className="tiny muted">{passage.heading_path}</span>
                    </li>
                  ))}
                  {config.passages.length === 0 ? <li className="tiny faint">Nothing clears this threshold.</li> : null}
                </ol>
                {config.dropped_by_threshold.length ? (
                  <details className="below">
                    <summary className="tiny">
                      {config.dropped_by_threshold.length} dropped by this threshold
                    </summary>
                    <ul>
                      {config.dropped_by_threshold.map((hit, index) => (
                        <li key={index}>
                          <Sim value={hit.similarity} />
                          <span className="tiny muted">{hit.document} · {hit.heading_path}</span>
                        </li>
                      ))}
                    </ul>
                  </details>
                ) : null}
              </article>
            ))}
          </div>
        </>
      ) : null}
    </section>
  )
}
