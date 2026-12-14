import React, { useCallback, useEffect, useState } from 'react'
import { api } from './api.js'

const EMPTY_FORM = { collection: '', title: '', text: '', licence: '', source_path: '', url: '' }

function StatusBadge({ status }) {
  const tone = status === 'indexed' ? 'ok' : status === 'failed' ? 'bad' : 'warn'
  return <span className={`pill pill-${tone}`}>{status}</span>
}

export default function CorpusPanel({ onChanged }) {
  const [collections, setCollections] = useState([])
  const [documents, setDocuments] = useState([])
  const [form, setForm] = useState(EMPTY_FORM)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState(null)
  const [error, setError] = useState(null)
  const [report, setReport] = useState(null)
  const [checking, setChecking] = useState(false)
  const [file, setFile] = useState(null)

  const load = useCallback(async () => {
    try {
      const [c, d] = await Promise.all([api.collections(), api.documents()])
      setCollections(c.collections || [])
      setDocuments(d.documents || [])
      setError(null)
    } catch (err) {
      setError(err.message)
    }
  }, [])

  useEffect(() => { load() }, [load])

  const pollUntilIndexed = async (documentId) => {
    for (let attempt = 0; attempt < 90; attempt += 1) {
      const payload = await api.document(documentId)
      if (payload.document.status !== 'processing') return payload.document
      setMessage(`Document ${documentId} is indexing… (${attempt * 2}s)`)
      await new Promise((resolve) => setTimeout(resolve, 2000))
    }
    return null
  }

  const upload = async (event) => {
    event.preventDefault()
    setBusy(true)
    setMessage(null)
    setError(null)
    try {
      const payload = { ...form }
      Object.keys(payload).forEach((key) => { if (!payload[key]) delete payload[key] })
      const result = await api.upload(payload)
      const finished = result.background ? await pollUntilIndexed(result.document.id) : result.document
      setMessage(
        finished
          ? `Indexed document ${finished.id} "${finished.title}" into ${finished.collection}: ${finished.chunk_count} chunks, status ${finished.status}.`
          : `Document ${result.document.id} is still indexing; check the list in a moment.`
      )
      setForm({ ...EMPTY_FORM, collection: form.collection })
      await load()
      onChanged?.()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  const uploadFile = async (event) => {
    event.preventDefault()
    if (!file) return
    setBusy(true)
    setMessage(null)
    setError(null)
    try {
      const result = await api.uploadFile(file, {
        collection: form.collection,
        licence: form.licence,
        title: form.title || undefined,
      })
      const finished = result.background ? await pollUntilIndexed(result.document.id) : result.document
      setMessage(
        finished
          ? `Indexed ${finished.title} into ${finished.collection}: ${finished.chunk_count} chunks from ${finished.source_path}, status ${finished.status}.`
          : `${result.document.title} is still indexing; check the list in a moment.`
      )
      setFile(null)
      event.target.reset?.()
      await load()
      onChanged?.()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  const remove = async (document) => {
    if (!window.confirm(`Delete document ${document.id} "${document.title}" and its ${document.chunks} chunks?`)) return
    setBusy(true)
    setMessage(null)
    setError(null)
    try {
      const result = await api.removeDocument(document.id)
      setMessage(`Deleted document ${result.document_id}: ${result.chunks_removed} chunks removed, ${result.chunks_remaining} left for that document.`)
      await load()
      onChanged?.()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  const reindex = async (document) => {
    setBusy(true)
    setMessage(null)
    setError(null)
    try {
      const result = await api.reindex(document.id)
      setMessage(
        `Re-indexed document ${result.document_id}: ${result.chunks_before} chunks before, ${result.chunks_after} after, ` +
        `${result.chunks_in_database} verified in the database, embedding ${result.embedding_version_after}.`
      )
      await load()
      onChanged?.()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  const check = async () => {
    setChecking(true)
    setError(null)
    try {
      setReport(await api.consistency())
    } catch (err) {
      setError(err.message)
    } finally {
      setChecking(false)
    }
  }

  return (
    <section className="card">
      <div className="card-head">
        <h2>Corpus and ingestion</h2>
        <div className="head-meta">
          <button type="button" className="btn" onClick={check} disabled={checking}>
            {checking ? 'Checking…' : 'Run consistency check'}
          </button>
        </div>
      </div>
      <p className="tiny muted">
        Upload authorised markdown or plain text and it is chunked, embedded and searchable immediately. Identical text is
        refused rather than indexed twice, and a delete reports how many chunk rows actually went.
      </p>

      {message ? <div className="banner banner-ok">{message}</div> : null}
      {error ? <div className="banner banner-bad">{error}</div> : null}

      <form className="upload" onSubmit={upload}>
        <div className="upload-row">
          <p className="note">
            Documents you add go into your own sandbox collection for this browser session. The
            shared corpus every visitor asks against is read-only, so nothing you add here changes
            anyone else's answers.
          </p>
          <label>Title<input value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} placeholder="Widget service runbook" /></label>
          <label>Licence<input value={form.licence} onChange={(e) => setForm({ ...form, licence: e.target.value })} placeholder="internal / MIT / CC-BY" /></label>
        </div>
        <label className="upload-text">Document text (markdown)
          <textarea rows={5} value={form.text} onChange={(e) => setForm({ ...form, text: e.target.value })} placeholder="# Heading&#10;&#10;Paste the documentation you are allowed to index." />
        </label>
        <div className="upload-row">
          <label>Source path (optional)<input value={form.source_path} onChange={(e) => setForm({ ...form, source_path: e.target.value })} placeholder="upload/runbook.md" /></label>
          <label>Source URL (optional)<input value={form.url} onChange={(e) => setForm({ ...form, url: e.target.value })} placeholder="https://…" /></label>
          <button type="submit" className="btn btn-primary" disabled={busy || form.title.trim().length < 2 || form.text.trim().length < 40}>
            {busy ? 'Indexing…' : 'Index document'}
          </button>
        </div>
      </form>

      <form className="upload-file" onSubmit={uploadFile}>
        <label>Upload a documentation file
          <input
            type="file"
            accept=".md,.markdown,.txt,text/markdown,text/plain"
            onChange={(event) => setFile(event.target.files?.[0] || null)}
          />
        </label>
        <span className="tiny muted">Markdown or plain text, UTF-8, up to 1.5 MB. It goes into the collection above.</span>
        <button type="submit" className="btn" disabled={busy || !file}>{busy ? 'Indexing…' : 'Upload and index'}</button>
      </form>

      <div className="collections">
        {collections.map((collection) => (
          <span key={collection.id} className="chip-static">
            {collection.name}: {collection.indexed_documents}/{collection.documents} indexed, {collection.chunks} chunks
          </span>
        ))}
      </div>

      {report ? (
        <div className={`banner ${report.ok ? 'banner-ok' : 'banner-warn'}`}>
          <strong>Consistency check {report.ok ? 'found no issues' : `found ${report.issues.length} issue(s)`}</strong> over{' '}
          {report.documents} documents and {report.chunks} chunks, embedding version {report.embedding_version}.
          {report.issues.length ? (
            <ul>{report.issues.slice(0, 8).map((issue, index) => (
              <li key={index} className="tiny">{issue.kind}: {issue.title || ''} {issue.document_id ? `(document ${issue.document_id})` : ''} {issue.reason || ''}</li>
            ))}</ul>
          ) : null}
        </div>
      ) : null}

      <div className="table-wrap">
        <table className="rt">
          <thead><tr><th>Document</th><th>Collection</th><th>Status</th><th>Chunks</th><th>Hash</th><th /></tr></thead>
          <tbody>
            {documents.slice(0, 40).map((document) => (
              <tr key={document.id}>
                <td className="rt-lead">{document.title} <span className="mono tiny faint">#{document.id}</span></td>
                <td data-label="Collection">{document.collection || '—'}</td>
                <td data-label="Status"><StatusBadge status={document.status} />
                  {document.failure_reason ? <span className="tiny no"> {document.failure_reason.slice(0, 60)}</span> : null}</td>
                <td data-label="Chunks">{document.chunks}</td>
                <td data-label="Hash" className="mono tiny faint">{(document.content_hash || '').slice(0, 10)}</td>
                <td className="row-actions">
                  <button type="button" className="btn btn-sm" onClick={() => reindex(document)} disabled={busy}>Re-index</button>
                  <button type="button" className="btn btn-sm" onClick={() => remove(document)} disabled={busy}>Delete</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {documents.length > 40 ? <p className="tiny faint">Showing the 40 most recent of {documents.length} documents.</p> : null}
    </section>
  )
}
