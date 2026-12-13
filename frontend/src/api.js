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
    if (error.name === 'AbortError') throw new Error('The request timed out. The API may be waking up; try again.')
    throw new Error(`Cannot reach the API at ${API_BASE}.`)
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
  ask: (question) => request('/ask', { method: 'POST', body: { question }, timeout: 90000 }),
  latestEval: () => request('/eval/latest'),
  runEval: () => request('/eval/run', { method: 'POST', body: {}, timeout: 180000 }),
}
