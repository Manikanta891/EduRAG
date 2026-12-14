import { ArrowDown, ArrowUp, ArrowUpRight, BookOpen, CircleAlert, FileText, Square } from 'lucide-react'
import { useEffect, useLayoutEffect, useRef, useState, type FormEvent } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { useLocation, useNavigate, useParams } from 'react-router-dom'
import { ApiError, errorMessage, streamChat, type ChatTranscript, type Exchange, type Source } from './api'
import { SeatCards, TimetableCard } from './CampusRecords'
import { QuickQuestions } from './Dashboard'
import type { StudentAccess } from './StudentApp'

interface ChatTurn extends Omit<Exchange, 'status'> {
  status: Exchange['status'] | 'streaming'
  progress?: string[]
  failure?: { message: string; retryable: boolean }
}

interface ChatProps {
  access: StudentAccess
  onExpired: () => void
  quotaReached: boolean
  onQuotaReached: () => void
  refreshData: () => void
}

function safeSourceURL(url: string | null) {
  if (!url) return null
  try {
    const resolved = new URL(url, window.location.origin)
    if (resolved.protocol !== 'http:' && resolved.protocol !== 'https:') return null
    if (url.startsWith('/api/') && resolved.origin === window.location.origin && resolved.pathname.startsWith('/api/')) {
      return `${resolved.pathname}${resolved.search}${resolved.hash}`
    }
    return /^https?:\/\//i.test(url) ? resolved.href : null
  } catch {
    return null
  }
}

function OfficialSources({ sources }: { sources: Source[] }) {
  const [selection, setSelection] = useState<string>()
  const source = sources.find((candidate) => candidate.id === selection) ?? sources[0]
  const url = safeSourceURL(source.url)

  return (
    <section className="sources-section" aria-label="Official Sources">
      <h3><FileText size={17} /> Official Sources</h3>
      <div className="source-grid">
        <ul className="source-list">
          {sources.map((candidate) => (
            <li key={candidate.id}>
              <button type="button" aria-pressed={candidate.id === source.id} onClick={() => setSelection(candidate.id)}>
                <FileText size={15} /> <span>{candidate.title}</span>
              </button>
            </li>
          ))}
        </ul>
        <div className="source-details" aria-live="polite">
          <strong>{source.title}</strong>
          {source.excerpt && <p>{source.excerpt}</p>}
          <small>{source.id}</small>
          {url && <a href={url} target="_blank" rel="noopener noreferrer">Open source <ArrowUpRight size={14} /></a>}
        </div>
      </div>
    </section>
  )
}

function Answer({ turn, onRetry, retryDisabled }: { turn: ChatTurn; onRetry: () => void; retryDisabled: boolean }) {
  const streaming = turn.status === 'streaming'
  const retryable = turn.failure?.retryable
  const lastProgress = turn.progress?.at(-1)

  return (
    <article className="exchange">
      <div className="question">{turn.user_message}</div>
      <div className="answer">
        <span className="answer-avatar" aria-hidden="true"><BookOpen size={18} /></span>
        <div className="answer-content">
          <div className="answer-heading">EduRAG</div>
          {Boolean(turn.progress?.length) && (
            <details className="chat-progress" open={streaming || undefined}>
              <summary>{streaming ? 'Progress' : 'Response progress'}</summary>
              <ol>{turn.progress?.map((step, index) => <li key={index}>{step}</li>)}</ol>
            </details>
          )}
          {streaming && <span className="sr-only" role="status">{lastProgress || 'Waiting for the server'}</span>}
          {streaming && !turn.answer_markdown && !lastProgress && <p className="muted pending-copy">Waiting for the server…</p>}
          {turn.answer_markdown && <div className="answer-markdown">
            <ReactMarkdown remarkPlugins={[remarkGfm]} skipHtml disallowedElements={['a', 'img']} unwrapDisallowed>{turn.answer_markdown}</ReactMarkdown>
          </div>}
          {turn.verified_results.map((result) => result.kind === 'seat' ? (
            <section className="answer-records" aria-label="Verified exam seating" key={result.kind}>
              <h3>Exam seating</h3>
              <SeatCards data={result.data} />
            </section>
          ) : (
            <section className="answer-records" aria-label="Verified class timetable" key={result.kind}>
              <h3>Class timetable</h3>
              <TimetableCard data={result.data} />
            </section>
          ))}
          {turn.status === 'incomplete' && (
            <div className="chat-failure" role={turn.failure ? 'alert' : undefined}>
              <CircleAlert size={17} />
              <div><strong>Response incomplete</strong><p>{turn.failure?.message ?? 'This response ended before the server confirmed completion.'}</p></div>
              {retryable && <button className="button button-secondary" type="button" onClick={onRetry} disabled={retryDisabled}>Retry</button>}
            </div>
          )}
          {turn.status === 'complete' && !turn.answer_markdown && !turn.verified_results.length && !turn.sources.length && (
            <p className="muted">The server returned an empty response.</p>
          )}
          {!streaming && turn.sources.length > 0 && <OfficialSources sources={turn.sources} />}
        </div>
      </div>
    </article>
  )
}

export function ChatPage({ access, onExpired, quotaReached, onQuotaReached, refreshData }: ChatProps) {
  const { sessionId } = useParams()
  const location = useLocation()
  const navigate = useNavigate()
  const routeState = location.state as { newChat?: boolean; prompt?: string } | null
  const newChatKey = routeState?.newChat ? location.key : null
  const [draft, setDraft] = useState('')
  const [turns, setTurns] = useState<ChatTurn[]>([])
  const [loading, setLoading] = useState(Boolean(sessionId))
  const [loadError, setLoadError] = useState('')
  const [loadAttempt, setLoadAttempt] = useState(0)
  const [streaming, setStreaming] = useState(false)
  const [stopping, setStopping] = useState(false)
  const [canJump, setCanJump] = useState(false)
  const opened = useRef<{ id: string | null; attempt: number } | null>(null)
  const active = useRef<AbortController | null>(null)
  const scroll = useRef<HTMLDivElement>(null)
  const transcript = useRef<HTMLDivElement>(null)
  const follow = useRef(true)
  const nextKey = useRef(0)

  function jumpToLatest() {
    follow.current = true
    if (scroll.current) scroll.current.scrollTop = scroll.current.scrollHeight
    setCanJump(false)
  }

  function trackScroll() {
    const element = scroll.current
    if (!element) return
    follow.current = element.scrollHeight - element.scrollTop - element.clientHeight < 64
    setCanJump(!follow.current)
  }

  useLayoutEffect(() => {
    if (follow.current && scroll.current) scroll.current.scrollTop = scroll.current.scrollHeight
  }, [turns, loading])

  useEffect(() => {
    const element = transcript.current
    if (!element) return
    const observer = new ResizeObserver(() => {
      if (follow.current && scroll.current) scroll.current.scrollTop = scroll.current.scrollHeight
    })
    observer.observe(element)
    return () => observer.disconnect()
  }, [])

  function send(value: string, target = opened.current?.id ?? null) {
    const message = value.trim()
    if (!message || active.current || quotaReached) return
    const controller = new AbortController()
    active.current = controller
    const turnId = `local-${++nextKey.current}`
    const turn: ChatTurn = {
      exchange_id: turnId,
      user_message: message,
      answer_markdown: '',
      status: 'streaming',
      sources: [],
      verified_results: [],
      created_at: new Date().toISOString(),
    }
    setDraft('')
    setStreaming(true)
    jumpToLatest()
    setTurns((current) => [...current, turn])

    let assignedId = target
    let terminal = false
    function update(change: (current: ChatTurn) => ChatTurn) {
      if (active.current === controller) {
        setTurns((current) => current.map((item) => item.exchange_id === turnId ? change(item) : item))
      }
    }

    function fail(message: string, retryable = true) {
      terminal = true
      update((current) => ({ ...current, status: 'incomplete', failure: { message, retryable } }))
    }

    void streamChat(message, target, controller.signal, (id) => { assignedId = id }, (event) => {
      if (active.current !== controller) return
      switch (event.type) {
        case 'progress':
          update((current) => ({ ...current, progress: [...(current.progress ?? []), event.data.message] }))
          break
        case 'text':
          update((current) => ({ ...current, answer_markdown: current.answer_markdown + event.data.delta }))
          break
        case 'sources':
          update((current) => ({ ...current, sources: event.data.sources }))
          break
        case 'verified_result':
          update((current) => ({
            ...current,
            verified_results: [...current.verified_results.filter((result) => result.kind !== event.data.kind), event.data],
          }))
          break
        case 'complete':
          terminal = true
          assignedId = event.data.session_id
          update((current) => ({ ...current, status: 'complete' }))
          break
        case 'error':
          if (event.data.code === 'quota_exceeded') onQuotaReached()
          fail(event.data.message, event.data.retryable && event.data.code !== 'quota_exceeded')
          break
      }
    }).then(() => {
      if (!terminal) fail('The connection ended before the response was complete. You can retry your question.')
    }).catch((error) => {
      if (active.current !== controller) return
      if (controller.signal.aborted) {
        fail('You stopped this response.')
      } else if (error instanceof ApiError && error.status === 401) {
        onExpired()
      } else if (error instanceof ApiError && error.status === 429) {
        onQuotaReached()
        fail('Daily question limit reached.', false)
      } else {
        fail(errorMessage(error, 'The connection was interrupted. Try your question again.'), !(error instanceof ApiError && error.status < 500))
      }
    }).finally(() => {
      if (active.current !== controller) return
      active.current = null
      setStreaming(false)
      setStopping(false)
      if (!target && assignedId) {
        opened.current = { id: assignedId, attempt: loadAttempt }
        navigate(`/chat/${encodeURIComponent(assignedId)}`, { replace: true })
      }
      refreshData()
    })
  }

  useLayoutEffect(() => {
    const requested = sessionId ?? null
    if (!newChatKey && opened.current?.id === requested && opened.current.attempt === loadAttempt) return
    const previous = active.current
    active.current = null
    previous?.abort()
    opened.current = { id: requested, attempt: loadAttempt }
    jumpToLatest()
    setDraft('')
    setTurns([])
    setStreaming(false)
    setStopping(false)
    setLoading(Boolean(requested))
    setLoadError('')

    if (newChatKey) {
      navigate('/chat', { replace: true })
      if (routeState?.prompt) send(routeState.prompt, null)
      return
    }
    if (!requested) return

    const controller = new AbortController()
    access<ChatTranscript>(`/student/chats/${encodeURIComponent(requested)}`, { signal: controller.signal })
      .then(({ exchanges }) => {
        if (!controller.signal.aborted) setTurns(exchanges)
      })
      .catch((error) => {
        if (!controller.signal.aborted) {
          setLoadError(error instanceof ApiError && error.status === 404
            ? 'This conversation is unavailable. Open another chat or start a new one.'
            : errorMessage(error, 'Could not load this conversation.'))
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    return () => controller.abort()
    // Only navigation, a requested reset, or an explicit retry opens another transcript.
  }, [sessionId, newChatKey, loadAttempt, access])

  useLayoutEffect(() => () => {
    const previous = active.current
    active.current = null
    previous?.abort()
  }, [])

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!loading && !loadError) send(draft)
  }

  return (
    <main id="main-content" className="chat-page">
      <div ref={scroll} className="chat-scroll" role="region" aria-label="Conversation" tabIndex={0} onScroll={trackScroll}>
        <div ref={transcript} className={`transcript${!turns.length ? ' transcript-empty' : ''}`}>
          {loading && <p className="muted" role="status">Loading conversation…</p>}
          {loadError && <div className="error-box" role="alert">
            <p>{loadError}</p>
            <button type="button" className="text-button mt-2" onClick={() => setLoadAttempt((value) => value + 1)}>Reload conversation</button>
          </div>}
          {!loading && !loadError && !turns.length && (
            <div className="chat-empty">
              <span className="chat-empty-icon"><BookOpen size={25} /></span>
              <h1>What can I help you find?</h1>
              <p className="muted">Ask about your classes, exam seating or official notices.</p>
              <QuickQuestions onAsk={(prompt) => send(prompt)} disabled={quotaReached} />
            </div>
          )}
          {turns.map((turn) => <Answer key={turn.exchange_id} turn={turn} onRetry={() => send(turn.user_message)} retryDisabled={streaming || quotaReached} />)}
        </div>
      </div>
      <div className="composer-area">
        <div className="composer-inner">
          {canJump && <button type="button" className="button button-secondary jump-button" onClick={jumpToLatest}><ArrowDown size={15} /> Latest reply</button>}
          {quotaReached && <p className="notice mb-2" role="status">Daily question limit reached. You can still read your conversations.</p>}
          <form className="composer" onSubmit={submit}>
            <textarea aria-label="Message" rows={2} placeholder="Ask EduRAG…" value={draft}
              disabled={quotaReached || loading || Boolean(loadError)}
              onChange={(event) => setDraft(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                  event.preventDefault()
                  event.currentTarget.form?.requestSubmit()
                }
              }} />
            {streaming ? <button type="button" className="send-button stop-button" aria-label="Stop response" title="Stop response" disabled={stopping} onClick={() => {
              setStopping(true)
              active.current?.abort()
            }}><Square size={16} fill="currentColor" /></button> : (
              <button type="submit" className="send-button" aria-label="Send message" title="Send message" disabled={!draft.trim() || quotaReached || loading || Boolean(loadError)}>
                <ArrowUp size={20} aria-hidden="true" />
              </button>
            )}
          </form>
        </div>
      </div>
    </main>
  )
}
