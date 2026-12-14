import { ArrowUpRight, CalendarDays, MapPin, Megaphone, RefreshCw } from 'lucide-react'
import { useEffect, useState } from 'react'
import { api, errorMessage, type Account, type DailyCard, type SeatData, type Timetable } from './api'
import { SeatCards, TimetableCard } from './CampusRecords'
import { readableDate } from './ui'

const suggestions = [
  { title: 'Today’s classes', prompt: 'What classes do I have today?', icon: CalendarDays },
  { title: 'My exam seat', prompt: 'Where is my exam seat?', icon: MapPin },
  { title: 'Latest notices', prompt: 'What are the latest campus notices?', icon: Megaphone },
]

export function QuickQuestions({ onAsk, disabled = false }: { onAsk: (message: string) => void; disabled?: boolean }) {
  return (
    <div className="quick-grid">
      {suggestions.map(({ title, prompt, icon: Icon }) => (
        <button className="quick-card" type="button" key={title} onClick={() => onAsk(prompt)} disabled={disabled}>
          <span className="quick-icon"><Icon size={19} /></span>
          <span>{title}</span>
          <ArrowUpRight className="quick-arrow" size={17} aria-hidden="true" />
        </button>
      ))}
    </div>
  )
}

type ReadResult<T> = { data: T; error?: never } | { data?: never; error: string }

export function Dashboard({ account, access, onAsk, quotaReached }: {
  account: Account
  access: <T>(path: string, options?: RequestInit) => Promise<T>
  onAsk: (message: string) => void
  quotaReached: boolean
}) {
  const [daily, setDaily] = useState<ReadResult<DailyCard>>()
  const [seat, setSeat] = useState<ReadResult<SeatData>>()
  const [timetable, setTimetable] = useState<ReadResult<Timetable>>()
  const [refresh, setRefresh] = useState(0)
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    function refreshOnFocus() {
      setRefresh((value) => value + 1)
    }
    window.addEventListener('focus', refreshOnFocus)
    return () => window.removeEventListener('focus', refreshOnFocus)
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    async function load<T>(path: string, update: (result: ReadResult<T>) => void, fallback: string) {
      try {
        const data = await access<T>(path, { signal: controller.signal })
        if (!controller.signal.aborted) update({ data })
      } catch (error) {
        if (!controller.signal.aborted) update({ error: errorMessage(error, fallback) })
      }
    }
    void Promise.all([
      load('/student/proactive-card', setDaily, 'Could not load today’s campus update.'),
      load('/student/seat', setSeat, 'Could not load exam seating.'),
      load('/student/timetable', setTimetable, 'Could not load the class timetable.'),
    ]).finally(() => {
      if (!controller.signal.aborted) setLoading(false)
    })
    return () => controller.abort()
  }, [access, refresh])

  const firstName = account.name.trim().split(/\s+/)[0] || account.username
  const cohort = [account.department, account.semester != null && `Semester ${account.semester}`, account.section && `Section ${account.section}`].filter(Boolean)
  const classCount = timetable?.data?.classes.filter((period) => period.day_of_week === timetable.data?.today).length
  const title = daily?.data?.title
  const details = daily?.data?.key_details
  const upcomingExam = daily?.data?.card_type === 'UPCOMING_EXAM'
    ? [details?.exam_name, details?.course_code, typeof details?.exam_date === 'string' && readableDate(details.exam_date)]
      .filter((value): value is string => typeof value === 'string' && Boolean(value)).join(' · ')
    : ''

  return (
    <div className="dashboard-scroll">
      <main id="main-content" className="dashboard">
        <header className="welcome">
          <div>
            <h1>Welcome, {firstName}.</h1>
            <p className="muted">{cohort.length ? cohort.join(' · ') : account.username}</p>
          </div>
          <button type="button" className="button button-secondary refresh-button" onClick={() => setRefresh((value) => value + 1)} disabled={loading} aria-label="Refresh dashboard" title="Refresh dashboard">
            <RefreshCw size={16} className={loading ? 'spin' : ''} /> <span>Refresh</span>
          </button>
        </header>
        <section className="daily-card" aria-labelledby="daily-title" aria-busy={loading}>
          <div className="daily-copy">
            <p className="daily-date"><CalendarDays size={16} /> {timetable?.data?.today ?? 'Campus today'}</p>
            <h2 id="daily-title">{title || 'Your campus day'}</h2>
            {daily?.error ? <p role="alert">{daily.error}</p> : upcomingExam ? <p>{upcomingExam}</p> : null}
          </div>
          <div className="daily-facts">
            {classCount !== undefined && <div><strong>{classCount}</strong><span>{classCount === 1 ? 'Class' : 'Classes'} today</span></div>}
            {seat?.data && <div><strong>{seat.data.seats.length}</strong><span>{seat.data.seats.length === 1 ? 'Assigned seat' : 'Assigned seats'}</span></div>}
          </div>
        </section>
        <section className="dashboard-section" aria-labelledby="ask-title">
          <h2 id="ask-title">Ask EduRAG</h2>
          {quotaReached && <p className="notice mb-3" role="status">Daily question limit reached. Campus records are still available below.</p>}
          <QuickQuestions onAsk={onAsk} disabled={quotaReached} />
        </section>
        <div className="dashboard-records">
          <section className="dashboard-section" aria-labelledby="seat-title">
            <h2 id="seat-title">Exam seating</h2>
            {seat?.data ? <SeatCards data={seat.data} /> : seat?.error
              ? <p className="error-box" role="alert">{seat.error}</p>
              : <p className="muted" role="status">Loading exam seating…</p>}
          </section>
          <section className="dashboard-section" aria-labelledby="timetable-title">
            <h2 id="timetable-title">Class timetable</h2>
            {timetable?.data ? <TimetableCard data={timetable.data} /> : timetable?.error
              ? <p className="error-box" role="alert">{timetable.error}</p>
              : <p className="muted" role="status">Loading your timetable…</p>}
          </section>
        </div>
      </main>
    </div>
  )
}
