import React, { useCallback, useEffect, useState } from 'react'
import { api } from './api.js'

export default function SavedQueries({ question, collections, onLoad }) {
  const [entries, setEntries] = useState([])
  const [label, setLabel] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const [message, setMessage] = useState(null)
  const [run, setRun] = useState(null)

  const load = useCallback(async () => {
    try {
      const payload = await api.savedQueries()
      setEntries(payload.queries || [])
      setError(null)
    } catch (err) {
      setError(err.message)
    }
  }, [])

  useEffect(() => { load() }, [load])

  const save = async (event) => {
    event.preventDefault()
    setBusy(true)
    setError(null)
    setMessage(null)
    try {
      const payload = { label: label.trim(), question: question.trim() }
      if (collections.length) payload.collections = collections
      const created = await api.saveQuery(payload)
      setMessage(`Saved "${created.query.label}" as query ${created.query.id}.`)
      setLabel('')
      await load()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  const runSaved = async (entry) => {
    setBusy(true)
    setError(null)
    setMessage(null)
    try {
      setRun(await api.runSavedQuery(entry.id))
    } catch (err) {
      setError(err.message)
      setRun(null)
    } finally {
      setBusy(false)
    }
  }

  const remove = async (entry) => {
    setBusy(true)
    setError(null)
    try {
      await api.deleteSavedQuery(entry.id)
      if (run && run.saved_query.id === entry.id) setRun(null)
      await load()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="card">
      <div className="card-head">
        <h2>Saved test queries</h2>
        <span className="tiny muted">a question plus the scope it was judged under, so a result can be reproduced</span>
      </div>
      <form className="save-row" onSubmit={save}>
        <label>Label
          <input value={label} onChange={(event) => setLabel(event.target.value)} placeholder="yield dependencies" />
        </label>
        <button type="submit" className="btn btn-primary" disabled={busy || label.trim().length < 2 || question.trim().length < 3}>
          Save the current question
        </button>
      </form>
      <p className="tiny faint">
        {question.trim().length < 3
          ? 'Ask a question above first; the saved query takes its text and scope from the form.'
          : `Will save: "${question.trim()}"${collections.length ? ` in ${collections.join(', ')}` : ' across every collection'}`}
      </p>
      {message ? <div className="banner banner-ok">{message}</div> : null}
      {error ? <div className="banner banner-bad">{error}</div> : null}

      {entries.length ? (
        <div className="table-wrap">
          <table className="rt">
            <thead><tr><th>Label</th><th>Question</th><th>Scope</th><th>Config</th><th /></tr></thead>
            <tbody>
              {entries.map((entry) => (
                <tr key={entry.id}>
                  <td className="rt-lead">{entry.label}</td>
                  <td data-label="Question">{entry.question}</td>
                  <td data-label="Scope" className="tiny mono">{entry.collections.length ? entry.collections.join(', ') : 'all'}</td>
                  <td data-label="Config" className="tiny mono">
                    {entry.top_k ? `k ${entry.top_k}` : 'k default'} · {entry.threshold != null ? entry.threshold.toFixed(2) : 'threshold default'}
                  </td>
                  <td className="row-actions">
                    <button type="button" className="btn btn-sm" onClick={() => runSaved(entry)} disabled={busy}>Run</button>
                    <button type="button" className="btn btn-sm" onClick={() => onLoad?.(entry)} disabled={busy}>Load</button>
                    <button type="button" className="btn btn-sm" onClick={() => remove(entry)} disabled={busy}>Delete</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : <p className="empty">No saved queries yet.</p>}

      {run ? (
        <div className="saved-run">
          <div className="run-meta">
            <span><strong>{run.saved_query.label}</strong></span>
            <span>threshold <strong>{run.threshold.toFixed(2)}</strong></span>
            <span>top k <strong>{run.top_k}</strong></span>
            <span>best <strong>{run.best_similarity.toFixed(3)}</strong></span>
            <span>{run.passages.length} passage{run.passages.length === 1 ? '' : 's'} kept</span>
          </div>
          {run.passages.length ? (
            <ol className="saved-passages">
              {run.passages.map((passage) => (
                <li key={passage.n}>
                  <span className="mono tiny">{passage.similarity.toFixed(3)}</span> {passage.document}
                  <span className="tiny muted"> · {passage.heading_path}</span>
                </li>
              ))}
            </ol>
          ) : <p className="note">Nothing cleared the threshold for this query, so it would be refused.</p>}
        </div>
      ) : null}
    </section>
  )
}
