const RAW = import.meta.env.VITE_API_BASE_URL || '/api'
export const API_BASE = RAW.replace(/\/$/, '')
export const UPSTREAM = 'https://rag-evidence-api.onrender.com'

async function request(path, { method = 'GET', body, timeout = 60000 } = {}) {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeout)
  let response
  try {
    response = await fetch(API_BASE + path, {
      method,
      headers: body ? { 'Content-Type': 'application/json' } : undefined,
      body: body ? JSON.stringify(body) : undefined,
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
    throw new Error((typeof detail === 'string' && detail) || `Request failed with status ${response.status}`)
  }
  return payload
}

export const api = {
  health: () => request('/health', { timeout: 45000 }),
  corpus: () => request('/corpus'),
  config: () => request('/config'),
  collections: () => request('/collections'),
  documents: () => request('/documents'),
  queries: () => request('/queries'),
  consistency: () => request('/maintenance/consistency'),
  upload: (payload) => request('/documents', { method: 'POST', body: payload, timeout: 120000 }),
  removeDocument: (id) => request(`/documents/${id}`, { method: 'DELETE', timeout: 60000 }),
  reindex: (id) => request(`/documents/${id}/reindex`, { method: 'POST', body: {}, timeout: 120000 }),
  ask: (question, retrieveOnly = false) =>
    request('/ask', { method: 'POST', body: { question, retrieve_only: retrieveOnly }, timeout: 90000 }),
  latestEval: () => request('/eval/latest'),
  runEval: () => request('/eval/run', { method: 'POST', body: {}, timeout: 45000 }),
}
