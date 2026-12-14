const RAW = import.meta.env.VITE_API_BASE_URL || '/api'
export const API_BASE = RAW.replace(/\/$/, '')
export const UPSTREAM = 'https://rag-evidence-api.onrender.com'

const SESSION_KEY = 'rag.session'

// Writes go to a collection named after this browser's session, so the shared corpus
// everyone reads stays read-only. The id is generated here and kept locally.
export function sessionId() {
  try {
    let id = localStorage.getItem(SESSION_KEY)
    if (!id) {
      id = `s${Math.random().toString(36).slice(2, 12)}${Date.now().toString(36)}`
      localStorage.setItem(SESSION_KEY, id)
    }
    return id
  } catch {
    return 's-anonymous0000'
  }
}

async function request(path, { method = 'GET', body, form, timeout = 60000 } = {}) {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeout)
  let response
  try {
    response = await fetch(API_BASE + path, {
      method,
      headers: {
        'X-Session-Id': sessionId(),
        ...(form ? {} : body ? { 'Content-Type': 'application/json' } : {}),
      },
      body: form ? form : body ? JSON.stringify(body) : undefined,
      signal: controller.signal,
    })
  } catch (error) {
    clearTimeout(timer)
    if (error.name === 'AbortError') throw new Error('The request timed out. This API runs on a free Render instance that sleeps when idle, so a cold start can exceed the wait. Try again; the second request is usually fast.')
    throw new Error(`Cannot reach the API at ${API_BASE}. It may still be waking from a free-instance sleep; try again in a moment.`)
  }
  clearTimeout(timer)
  const text = await response.text()
  let payload = null
  if (text) {
    try { payload = JSON.parse(text) } catch { payload = { detail: text } }
  }
  if (!response.ok) {
    const detail = payload?.detail
    const message = typeof detail === 'string' ? detail : detail?.message || detail?.error
    throw new Error(message || `Request failed with status ${response.status}`)
  }
  return payload
}

function scopeBody(question, collections) {
  const body = { question }
  if (collections && collections.length) body.collections = collections
  return body
}

export const api = {
  health: () => request('/health', { timeout: 45000 }),
  corpus: () => request('/corpus'),
  config: () => request('/config'),
  collections: () => request('/collections'),
  documents: (limit = 40) => request(`/documents?limit=${limit}`),
  queries: () => request('/queries'),
  consistency: () => request('/maintenance/consistency'),
  embeddings: () => request('/maintenance/embeddings'),
  reindexStale: () => request('/maintenance/reindex-stale', { method: 'POST', body: {}, timeout: 180000 }),
  upload: (payload) => request('/documents', { method: 'POST', body: payload, timeout: 120000 }),
  uploadFile: (file, fields) => {
    const form = new FormData()
    form.append('file', file)
    Object.entries(fields || {}).forEach(([key, value]) => { if (value) form.append(key, value) })
    return request('/documents/upload', { method: 'POST', form, timeout: 180000 })
  },
  document: (id) => request(`/documents/${id}`),
  removeDocument: (id) => request(`/documents/${id}`, { method: 'DELETE', timeout: 60000 }),
  reindex: (id) => request(`/documents/${id}/reindex`, { method: 'POST', body: {}, timeout: 120000 }),
  ask: (question, { retrieveOnly = false, collections = [], heading = '', mode = '' } = {}) => {
    const body = { ...scopeBody(question, collections), retrieve_only: retrieveOnly }
    if (heading.trim()) body.heading = heading.trim()
    if (mode) body.mode = mode
    return request('/ask', { method: 'POST', body, timeout: 90000 })
  },
  compare: (question, collections = [], mode = '') =>
    request('/compare', {
      method: 'POST',
      body: { ...scopeBody(question, collections), ...(mode ? { mode } : {}) },
      timeout: 90000,
    }),
  savedQueries: () => request('/saved-queries'),
  saveQuery: (payload) => request('/saved-queries', { method: 'POST', body: payload, timeout: 60000 }),
  deleteSavedQuery: (id) => request(`/saved-queries/${id}`, { method: 'DELETE', timeout: 60000 }),
  runSavedQuery: (id) => request(`/saved-queries/${id}/run`, { method: 'POST', body: {}, timeout: 90000 }),
  evalCases: () => request('/eval/cases'),
  addEvalCase: (payload) => request('/eval/cases', { method: 'POST', body: payload, timeout: 60000 }),
  deleteEvalCase: (id) => request(`/eval/cases/${id}`, { method: 'DELETE', timeout: 60000 }),
  evalRuns: () => request('/eval/runs'),
  latestEval: () => request('/eval/latest'),
  runEval: () => request('/eval/run', { method: 'POST', body: {}, timeout: 45000 }),
  exportUrl: (runId, format) => `${API_BASE}/eval/runs/${runId}/export?format=${format}`,
}
