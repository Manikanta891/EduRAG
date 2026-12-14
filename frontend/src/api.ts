export interface Account {
  id: string
  username: string
  name: string
  role: 'student' | 'admin'
  department?: string | null
  semester?: number | null
  section?: string | null
}

export interface Quota {
  daily_count: number
  max_quota: number
  remaining: number
}

export interface DailyCard {
  card_type: string
  title: string
  key_details: Record<string, unknown>
  generated_at: string
}

export interface SeatAssignment {
  course_code: string
  exam_name: string
  exam_date: string
  block_name: string | null
  hall_room_number: string
  desk_id: string
  reporting_time: string | null
}

export interface SeatData {
  status: 'assigned' | 'exam_scheduled' | 'no_published_seat'
  seats: SeatAssignment[]
}

export interface ClassPeriod {
  day_of_week: string
  period_slot: string
  course_code: string
  room_number: string | null
  faculty_id: string | null
  faculty_name?: string | null
  course_title?: string | null
}

export interface Timetable {
  today: string
  classes: ClassPeriod[]
}

export interface Source {
  id: string
  title: string
  url: string | null
  excerpt: string | null
}

export type VerifiedResult = { kind: 'seat'; data: SeatData } | { kind: 'timetable'; data: Timetable }

export interface ChatSummary {
  session_id: string
  title: string
  updated_at: string
}

export interface Exchange {
  exchange_id: string
  user_message: string
  answer_markdown: string
  status: 'complete' | 'incomplete'
  sources: Source[]
  verified_results: VerifiedResult[]
  created_at: string
}

export interface ChatTranscript extends ChatSummary {
  exchanges: Exchange[]
}

type StreamEvents = {
  progress: { stage: string; message: string }
  text: { delta: string }
  sources: { sources: Source[] }
  verified_result: VerifiedResult
  complete: { session_id: string; exchange_id: string }
  error: { code: string; message: string; retryable: boolean }
}

type StreamEvent = {
  [K in keyof StreamEvents]: { type: K; data: StreamEvents[K] }
}[keyof StreamEvents]

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message)
  }
}

async function request(path: string, options: RequestInit = {}) {
  const method = (options.method ?? 'GET').toUpperCase()
  const headers = new Headers(options.headers)
  if (options.body) headers.set('Content-Type', 'application/json')
  if (method !== 'GET' && method !== 'HEAD') headers.set('X-EduRAG-CSRF', '1')

  const response = await fetch(`/api${path}`, { ...options, headers, cache: 'no-store' })
  if (response.ok) return response

  const body = await response.json().catch(() => null)
  const detail: unknown = body?.detail
  const message = typeof detail === 'string' ? detail : Array.isArray(detail)
    ? detail.flatMap((item: { msg?: string }) => item?.msg ? [item.msg] : []).join(' ')
    : ''
  throw new ApiError(response.status, message || `Request failed (HTTP ${response.status}).`)
}

export async function api<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await request(path, options)
  return response.status === 204 ? undefined as T : response.json()
}

export function errorMessage(error: unknown, fallback: string) {
  return error instanceof ApiError ? error.message : fallback
}

const chatEvents = new Set(['progress', 'text', 'sources', 'verified_result', 'complete', 'error'])

export async function streamChat(
  message: string,
  sessionId: string | null,
  signal: AbortSignal,
  onSession: (id: string) => void,
  onEvent: (event: StreamEvent) => void,
) {
  const response = await request('/chat', {
    method: 'POST',
    signal,
    headers: { Accept: 'text/event-stream' },
    body: JSON.stringify({ user_message: message, session_id: sessionId, stream_format: 'pilot-v1' }),
  })
  if (!response.body || !response.headers.get('content-type')?.includes('text/event-stream')) {
    throw new Error('Expected a chat event stream.')
  }

  const id = response.headers.get('X-Chat-Session')
  if (id) onSession(id)

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let eventType = ''
  let dataLines: string[] = []

  function processLine(line: string) {
    if (line === '') {
      const type = eventType
      const data = dataLines
      eventType = ''
      dataLines = []
      if (!data.length || !chatEvents.has(type)) return false
      onEvent({ type, data: JSON.parse(data.join('\n')) } as StreamEvent)
      return type === 'complete' || type === 'error'
    }

    if (line.startsWith('event:')) eventType = line.slice(6).trimStart()
    if (line.startsWith('data:')) dataLines.push(line.slice(5).replace(/^ /, ''))
    return false
  }

  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) {
        if (buffer.endsWith('\r')) processLine(buffer.slice(0, -1))
        return
      }
      buffer += decoder.decode(value, { stream: true })

      // Leave a trailing CR buffered until we know whether it starts a CRLF.
      let newline = buffer.search(/[\r\n]/)
      while (newline !== -1 && !(buffer[newline] === '\r' && newline === buffer.length - 1)) {
        const line = buffer.slice(0, newline)
        const delimiter = buffer.slice(newline, newline + 2) === '\r\n' ? 2 : 1
        buffer = buffer.slice(newline + delimiter)
        if (processLine(line)) return
        newline = buffer.search(/[\r\n]/)
      }
    }
  } finally {
    void reader.cancel().catch(() => undefined)
    reader.releaseLock()
  }
}
