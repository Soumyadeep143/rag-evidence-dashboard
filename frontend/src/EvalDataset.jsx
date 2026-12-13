import React, { useCallback, useEffect, useState } from 'react'
import { api } from './api.js'

const EMPTY = { question: '', expected_source: '', required_facts: '', must_refuse: false }

export default function EvalDataset({ latestRunId, onChanged }) {
  const [cases, setCases] = useState([])
  const [form, setForm] = useState(EMPTY)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const [message, setMessage] = useState(null)

  const load = useCallback(async () => {
    try {
      const payload = await api.evalCases()
      setCases(payload.cases || [])
      setError(null)
    } catch (err) {
      setError(err.message)
    }
  }, [])

  useEffect(() => { load() }, [load])

  const add = async (event) => {
    event.preventDefault()
    setBusy(true)
    setError(null)
    setMessage(null)
    try {
      const payload = {
        question: form.question.trim(),
        must_refuse: form.must_refuse,
        expected_source: form.must_refuse ? '' : form.expected_source.trim(),
        required_facts: form.required_facts.trim(),
      }
      const created = await api.addEvalCase(payload)
      setMessage(`Added case ${created.case.id}. It is used by the next eval run.`)
      setForm(EMPTY)
      await load()
      onChanged?.()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  const remove = async (entry) => {
    setBusy(true)
    setError(null)
    try {
      await api.deleteEvalCase(entry.id)
      await load()
      onChanged?.()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  const ready = form.question.trim().length >= 3 && (form.must_refuse || form.expected_source.trim().length > 0)

  return (
    <section className="card">
      <div className="card-head">
        <h2>Evaluation dataset</h2>
        <div className="head-meta">
          {latestRunId ? (
            <>
              <a className="btn btn-sm" href={api.exportUrl(latestRunId, 'json')} download>Export run JSON</a>
              <a className="btn btn-sm" href={api.exportUrl(latestRunId, 'csv')} download>Export run CSV</a>
            </>
          ) : null}
        </div>
      </div>
      <p className="tiny muted">
        The dataset is data, not a file in the repository: a case names the source a question should retrieve and the facts
        the answer must contain, or says the question must be refused. The next eval run measures whatever is listed here.
      </p>
      {message ? <div className="banner banner-ok">{message}</div> : null}
      {error ? <div className="banner banner-bad">{error}</div> : null}

      <form className="upload" onSubmit={add}>
        <label className="upload-text">Question
          <input value={form.question} onChange={(event) => setForm({ ...form, question: event.target.value })} placeholder="How do dependencies with yield work?" />
        </label>
        <div className="upload-row">
          <label>Expected source file
            <input
              value={form.expected_source}
              onChange={(event) => setForm({ ...form, expected_source: event.target.value })}
              placeholder="tutorial/dependencies/dependencies-with-yield.md"
              disabled={form.must_refuse}
            />
          </label>
          <label>Required facts (comma separated)
            <input value={form.required_facts} onChange={(event) => setForm({ ...form, required_facts: event.target.value })} placeholder="yield, after" />
          </label>
          <label className="toggle">
            <input
              type="checkbox"
              checked={form.must_refuse}
              onChange={(event) => setForm({ ...form, must_refuse: event.target.checked })}
            />
            Must be refused
          </label>
          <button type="submit" className="btn btn-primary" disabled={busy || !ready}>Add case</button>
        </div>
      </form>

      {cases.length ? (
        <div className="table-wrap">
          <table className="rt">
            <thead><tr><th>Question</th><th>Expected source</th><th>Required facts</th><th>Expectation</th><th /></tr></thead>
            <tbody>
              {cases.map((entry) => (
                <tr key={entry.id}>
                  <td className="rt-lead">{entry.question}</td>
                  <td className="mono tiny" data-label="Expected source">{entry.expected_source || '—'}</td>
                  <td className="tiny" data-label="Required facts">{entry.required_facts.length ? entry.required_facts.join(', ') : '—'}</td>
                  <td data-label="Expectation" className="tiny">
                    {entry.must_refuse ? <span className="pill pill-warn">must refuse</span> : <span className="pill pill-muted">must answer</span>}
                  </td>
                  <td className="row-actions">
                    <button type="button" className="btn btn-sm" onClick={() => remove(entry)} disabled={busy}>Remove</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : <p className="empty">The dataset is empty. Add a case, or restart the API to seed the shipped ones.</p>}
    </section>
  )
}
