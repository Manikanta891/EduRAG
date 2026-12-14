import { ApiError } from '../api'
import type { BackendEvent } from './types'

export async function workbenchRequest<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers)
  if (init.method && init.method !== 'GET') headers.set('X-EduRAG-CSRF', '1')
  if (typeof init.body === 'string') headers.set('Content-Type', 'application/json')
  const response = await fetch(path, { ...init, headers, credentials: 'same-origin' })
  if (!response.ok) {
    let message = 'The backend could not complete this request.'
    try {
      const payload = await response.json()
      if (typeof payload.detail === 'string') message = payload.detail
    } catch { /* The response can be empty when the API is unavailable. */ }
    throw new ApiError(response.status, message)
  }
  return response.json()
}

export async function runExperiment(
  workspace: string, topic: string, options: Record<string, unknown>, file: File | null,
  signal: AbortSignal, onEvent: (event: BackendEvent) => void,
) {
  const data = new FormData()
  data.set('topic', topic)
  data.set('options', JSON.stringify(options))
  if (file) data.set('file', file)
  const response = await fetch(`/api/dev2/workspaces/${workspace}/runs`, {
    method: 'POST', body: data, credentials: 'same-origin', signal,
    headers: { 'X-EduRAG-CSRF': '1', Accept: 'text/event-stream' },
  })
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    throw new ApiError(response.status, typeof body.detail === 'string' ? body.detail : 'The experiment could not start.')
  }
  if (!response.body || !response.headers.get('content-type')?.includes('text/event-stream')) {
    throw new Error('The backend returned an unexpected response. Check that the API is running.')
  }
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let completed = false
  function consume(frame: string) {
    const lines = frame.split('\n')
    const type = lines.find((line) => line.startsWith('event:'))?.slice(6).trim()
    const payload = lines.filter((line) => line.startsWith('data:')).map((line) => line.slice(5).trimStart()).join('\n')
    if (!type || !payload) return
    onEvent({ type, data: JSON.parse(payload) })
    if (type === 'result' || type === 'failure') completed = true
  }
  try {
    while (true) {
      const { value, done } = await reader.read()
      buffer += decoder.decode(value, { stream: !done }).replace(/\r\n/g, '\n')
      let delimiter = buffer.indexOf('\n\n')
      while (delimiter !== -1) {
        consume(buffer.slice(0, delimiter))
        buffer = buffer.slice(delimiter + 2)
        delimiter = buffer.indexOf('\n\n')
      }
      if (done) break
    }
    if (buffer.trim()) consume(buffer)
    if (!completed) throw new Error('The connection ended before a final result arrived. Open run history to recover the saved evidence.')
  } finally {
    void reader.cancel().catch(() => undefined)
    reader.releaseLock()
  }
}
