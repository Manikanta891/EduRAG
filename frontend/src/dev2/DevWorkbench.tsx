import { useEffect, useRef, useState, type FormEvent } from 'react'
import {
  ArrowDownToLine, ArrowLeft, ArrowRight, BookOpen, Check, CheckCheck, ChevronDown, ChevronRight, Circle,
  CircleAlert, Code2, Database, FileText, FlaskConical, Folder, History, Layers3, Lightbulb, LoaderCircle,
  LogIn, Menu, Play, Plus, Search, ShieldCheck, Sparkles, SquareArrowOutUpRight, X,
} from 'lucide-react'
import { Link, useSearchParams } from 'react-router-dom'
import { ApiError, type Account } from '../api'
import { Evidence } from './Evidence'
import { ExperimentInputs, initialOptions } from './ExperimentInputs'
import { runExperiment, workbenchRequest } from './api'
import { record, type Catalog, type Lesson, type Run, type RunSummary, type SourceInput, type StepResult, type Workspace } from './types'
import './workbench.css'

function AuthDialog({ onClose, onAccount }: { onClose: () => void; onAccount: (account: Account) => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => {
    const trigger = document.activeElement
    dialog.current?.showModal()
    dialog.current?.querySelector('input')?.focus({ preventScroll: true })
    return () => {
      dialog.current?.close()
      if (trigger instanceof HTMLElement && trigger.isConnected) trigger.focus()
    }
  }, [])
  async function signIn(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (pending) return
    setPending(true)
    setError('')
    const fields = new FormData(event.currentTarget)
    try {
      const result = await workbenchRequest<Account>('/api/auth/login', {
        method: 'POST', body: JSON.stringify({ username: fields.get('username'), password: fields.get('password') }),
      })
      if (result.role !== 'admin') {
        setError('An administrator account is required to run backend experiments.')
        return
      }
      onAccount(result)
      onClose()
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Could not sign in.')
    } finally {
      setPending(false)
    }
  }
  return <dialog className="wb-auth-dialog wb" ref={dialog} aria-labelledby="wb-auth-title"
    onCancel={(event) => { event.preventDefault(); onClose() }}
    onClick={(event) => { if (event.currentTarget === event.target) onClose() }}>
    <div className="wb-auth-content">
      <button type="button" className="wb-icon-button wb-modal-close" aria-label="Close sign in" onClick={onClose}><X size={18} /></button>
      <span className="wb-small-icon"><ShieldCheck size={24} /></span>
      <h2 id="wb-auth-title">Connect your backend</h2>
      <p>Sign in with your EduRAG administrator account to run code in your own test workspace.</p>
      <form onSubmit={(event) => void signIn(event)}>
        <label className="wb-field"><span>Username</span><input name="username" autoComplete="username" autoFocus required /></label>
        <label className="wb-field"><span>Password</span><input name="password" type="password" autoComplete="current-password" required /></label>
        {error && <p className="wb-error" role="alert">{error}</p>}
        <button type="submit" className="wb-button wb-primary" disabled={pending}>
          {pending ? <LoaderCircle size={15} className="wb-spin" /> : <LogIn size={15} />}{pending ? 'Connecting…' : 'Connect as admin'}
        </button>
      </form>
    </div>
  </dialog>
}

function StageDiagram({ lesson, step, results, inputLabel, onStep, running }: {
  lesson: Lesson; step: number; results: StepResult[]; inputLabel: string; onStep: (index: number) => void; running: boolean
}) {
  const icons = [FileText, Layers3, Database, CheckCheck]
  return <div className="wb-diagram" aria-label="Experiment checkpoints">
    <div className="wb-diagram-caption"><span><FlaskConical size={13} /> {inputLabel}</span>
      <span>{running ? <><LoaderCircle size={12} className="wb-spin" /> Running backend code</> : results.length ? 'Recorded execution' : 'Explore the steps, then try a real run'}</span>
    </div>
    <div className="wb-stage-cards" style={{ '--wb-stages': lesson.steps.length } as React.CSSProperties}>
      {lesson.steps.map((checkpoint, index) => {
        const Icon = icons[Math.min(index, icons.length - 1)]
        const result = results.find((item) => item.index === index)
        return <button type="button" key={checkpoint.title} className="wb-stage-card" aria-pressed={step === index}
          data-status={result?.status || 'ready'} onClick={() => onStep(index)}>
          <span className="wb-card-index">0{index + 1}</span>
          <span className="wb-stage-icon"><Icon size={28} strokeWidth={1.25} /></span>
          <strong>{checkpoint.title}</strong>
          <span className="wb-stage-caption">{result ? `${result.duration_ms} ms` : index === 0 ? 'Input' : index === lesson.steps.length - 1 ? 'Evidence' : 'Processing'}</span>
          {result && <span className="wb-stage-state">{result.status === 'passed' ? <Check size={12} />
            : ['failed', 'unavailable'].includes(result.status) ? <CircleAlert size={12} /> : <Circle size={10} />}{result.status}</span>}
        </button>
      })}
    </div>
    <div className="wb-diagram-footer"><span className="wb-mono">{lesson.steps[step].source}</span><span>{lesson.steps.length} checkpoints</span></div>
  </div>
}

function Sidebar({ catalog, active, search, expanded, latest, disabled, onToggle, onSelect }: {
  catalog: Catalog; active: string; search: string; expanded: string[]; latest: Record<string, RunSummary>;
  disabled: boolean; onToggle: (id: string) => void; onSelect: (lesson: Lesson) => void
}) {
  const count = Object.keys(latest).length
  return <aside className="wb-sidebar" aria-label="Backend curriculum">
    <div className="wb-sidebar-heading"><span><BookOpen size={16} /> Explore the backend</span><small>{catalog.total} labs</small></div>
    <nav aria-label="Subsystem lessons">
      {catalog.groups.map((chapter, chapterIndex) => {
        const matches = chapter.lessons.filter((lesson) => `${chapter.title} ${lesson.title} ${lesson.description}`.toLowerCase().includes(search.toLowerCase()))
        if (!matches.length) return null
        const open = Boolean(search) || expanded.includes(chapter.id)
        const completed = chapter.lessons.filter((lesson) => latest[lesson.id]).length
        return <div className="wb-chapter" data-color={chapter.color} key={chapter.id}>
          <button type="button" className="wb-chapter-toggle" aria-expanded={open} onClick={() => onToggle(chapter.id)}>
            {open ? <ChevronDown size={12} /> : <ChevronRight size={12} />}<Folder size={15} fill="currentColor" strokeWidth={1.4} />
            <span>{String(chapterIndex + 1).padStart(2, '0')}. {chapter.title}</span><small>{completed}/{chapter.lessons.length}</small>
          </button>
          {open && <ul>{matches.map((lesson) => {
            const run = latest[lesson.id]
            return <li key={lesson.id}><button type="button" aria-current={active === lesson.id ? 'page' : undefined}
              disabled={disabled} onClick={() => onSelect(lesson)}>
              <span className="wb-lesson-symbol" data-status={run?.status || 'ready'}>{run?.status === 'passed' ? <Check size={12} />
                : run?.status === 'failed' || run?.status === 'unavailable' ? <CircleAlert size={12} /> : <FileText size={12} />}</span>
              <span>{lesson.title}</span>
            </button></li>
          })}</ul>}
        </div>
      })}
    </nav>
    {search && !catalog.groups.some((group) => group.lessons.some((lesson) => `${group.title} ${lesson.title} ${lesson.description}`.toLowerCase().includes(search.toLowerCase()))) &&
      <p className="wb-empty-inline">No lessons match “{search}”.</p>}
    <div className="wb-coverage"><span>Run coverage<strong>{count} / {catalog.total}</strong></span>
      <progress value={count} max={catalog.total} aria-label="Experiment run coverage" />
      <small>Results are backed by saved backend runs.</small>
    </div>
  </aside>
}

export default function DevWorkbench() {
  const [params, setParams] = useSearchParams()
  const [catalog, setCatalog] = useState<Catalog | null>(null)
  const [catalogError, setCatalogError] = useState('')
  const [reload, setReload] = useState(0)
  const [active, setActive] = useState(params.get('lesson') || 'extract')
  const [expanded, setExpanded] = useState(['ingestion'])
  const [search, setSearch] = useState('')
  const [menuOpen, setMenuOpen] = useState(false)
  const [stepIndex, setStepIndex] = useState(0)
  const [account, setAccount] = useState<Account | null>(null)
  const [authOpen, setAuthOpen] = useState(false)
  const [workspace, setWorkspace] = useState<Workspace | null>(null)
  const [workspaceLoading, setWorkspaceLoading] = useState(false)
  const [options, setOptions] = useState<Record<string, unknown>>({})
  const [file, setFile] = useState<File | null>(null)
  const [runs, setRuns] = useState<Record<string, Run>>({})
  const [history, setHistory] = useState<RunSummary[]>([])
  const [liveSteps, setLiveSteps] = useState<Record<string, StepResult[]>>({})
  const [sources, setSources] = useState<Record<string, SourceInput>>({})
  const [tokens, setTokens] = useState<Record<string, string>>({})
  const [running, setRunning] = useState<string | null>(null)
  const [runError, setRunError] = useState('')
  const [dirty, setDirty] = useState(false)
  const [historyOpen, setHistoryOpen] = useState(false)
  const searchInput = useRef<HTMLInputElement>(null)
  const activeRef = useRef(active)
  const follow = useRef(true)
  const runController = useRef<AbortController | null>(null)
  activeRef.current = active

  const lessons = catalog?.groups.flatMap((chapter) => chapter.lessons) || []
  const lesson = lessons.find((item) => item.id === active) || lessons.find((item) => item.id === 'extract')
  const chapter = catalog?.groups.find((group) => group.lessons.some((item) => item.id === lesson?.id))
  const result = runs[active]
  const isRunning = running === active
  const steps = isRunning ? liveSteps[active] || [] : result?.steps || []
  const selected = steps.find((step) => step.index === stepIndex) || null
  const latest: Record<string, RunSummary> = {}
  for (const run of history) if (!latest[run.topic]) latest[run.topic] = run
  for (const run of Object.values(runs)) latest[run.topic] = run

  useEffect(() => {
    const controller = new AbortController()
    workbenchRequest<Catalog>('/api/dev2/catalog', { signal: controller.signal })
      .then((value) => { setCatalog(value); setCatalogError('') })
      .catch(() => { if (!controller.signal.aborted) setCatalogError('The backend workbench API is unavailable. Start or restart the updated FastAPI server, then reconnect.') })
    return () => controller.abort()
  }, [reload])

  useEffect(() => {
    const controller = new AbortController()
    workbenchRequest<Account>('/api/auth/me', { signal: controller.signal }).then(setAccount).catch(() => undefined)
    const originalTitle = document.title
    document.title = 'Backend Lab · EduRAG'
    return () => { controller.abort(); runController.current?.abort(); document.title = originalTitle }
  }, [])

  useEffect(() => {
    if (!catalog) return
    const requested = params.get('lesson') || 'extract'
    const next = lessons.some((item) => item.id === requested) ? requested : 'extract'
    if (next !== active) {
      setActive(next)
      setStepIndex(0)
    }
    if (requested !== next) setParams({ lesson: next }, { replace: true })
  }, [params, catalog])

  useEffect(() => {
    if (!lesson) return
    setOptions(runs[lesson.id]?.input.options || initialOptions(lesson))
    setFile(null)
    setStepIndex(0)
    setDirty(false)
    setRunError('')
    if (chapter) setExpanded((value) => value.includes(chapter.id) ? value : [...value, chapter.id])
  }, [lesson?.id])

  async function connectWorkspace(current: Account, fresh = false) {
    if (current.role !== 'admin') return
    setWorkspaceLoading(true)
    setRunError('')
    const key = `edurag-dev2-workspace:${current.id}`
    try {
      let previous = ''
      try { previous = sessionStorage.getItem(key) || '' } catch { /* Storage can be disabled by the browser. */ }
      let next: Workspace
      try {
        next = previous && !fresh ? await workbenchRequest<Workspace>(`/api/dev2/workspaces/${previous}`)
          : await workbenchRequest<Workspace>('/api/dev2/workspaces', { method: 'POST' })
      } catch (error) {
        if (previous && error instanceof ApiError && error.status === 404) {
          next = await workbenchRequest<Workspace>('/api/dev2/workspaces', { method: 'POST' })
        } else throw error
      }
      setWorkspace(next)
      try { sessionStorage.setItem(key, next.id) } catch { /* The workspace is still usable for this visit. */ }
      const saved = await workbenchRequest<RunSummary[]>(`/api/dev2/workspaces/${next.id}/runs`)
      setHistory(saved)
      if (fresh) { setRuns({}); setLiveSteps({}); setSources({}); setTokens({}) }
    } catch (cause) {
      setRunError(cause instanceof Error ? cause.message : 'Could not open a workspace.')
    } finally {
      setWorkspaceLoading(false)
    }
  }

  useEffect(() => {
    if (account?.role === 'admin' && catalog) void connectWorkspace(account)
  }, [account?.id, catalog])

  useEffect(() => {
    function shortcuts(event: KeyboardEvent) {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault()
        searchInput.current?.focus()
        setMenuOpen(true)
      }
      if (event.target instanceof HTMLElement && event.target.closest('input, textarea, select, dialog, [contenteditable]')) return
      if (event.key === 'ArrowRight' && lesson) { setStepIndex((value) => Math.min(value + 1, lesson.steps.length - 1)); follow.current = false }
      if (event.key === 'ArrowLeft') { setStepIndex((value) => Math.max(value - 1, 0)); follow.current = false }
    }
    window.addEventListener('keydown', shortcuts)
    return () => window.removeEventListener('keydown', shortcuts)
  }, [lesson])

  function choose(next: Lesson) {
    setActive(next.id)
    setParams({ lesson: next.id }, { replace: false })
    setMenuOpen(false)
    follow.current = false
  }

  function selectStep(index: number) {
    setStepIndex(index)
    follow.current = false
  }

  async function run() {
    if (!lesson || running) return
    if (account?.role !== 'admin') { setAuthOpen(true); return }
    if (!workspace) { await connectWorkspace(account); return }
    if (file && file.size > 10 * 1024 * 1024) { setRunError('Choose a file smaller than 10 MB.'); return }
    if (typeof options.filters === 'string' || typeof options.mapping === 'string') { setRunError('Complete the JSON fields before running this experiment.'); return }
    const topic = lesson.id
    const controller = new AbortController()
    runController.current = controller
    setRunning(topic)
    setRunError('')
    setLiveSteps((current) => ({ ...current, [topic]: [] }))
    setTokens((current) => ({ ...current, [topic]: '' }))
    setDirty(false)
    setStepIndex(0)
    follow.current = true
    try {
      const upload = lesson.id === 'publishing' && options.publish_action !== 'preview' ? null : file
      await runExperiment(workspace.id, topic, options, upload, controller.signal, (event) => {
        if (event.type === 'input') setSources((current) => ({ ...current, [topic]: event.data as SourceInput }))
        if (event.type === 'step_start' && activeRef.current === topic && follow.current) setStepIndex(Number(record(event.data).index))
        if (event.type === 'step') {
          const checkpoint = event.data as StepResult
          setLiveSteps((current) => ({ ...current, [topic]: [...(current[topic] || []).filter((item) => item.index !== checkpoint.index), checkpoint].sort((a, b) => a.index - b.index) }))
        }
        if (event.type === 'token') setTokens((current) => ({ ...current, [topic]: (current[topic] || '') + String(record(event.data).text || '') }))
        if (event.type === 'failure') setRunError(String(record(event.data).message))
        if (event.type === 'result') {
          const completed = event.data as Run
          setRuns((current) => ({ ...current, [topic]: completed }))
          setWorkspace(completed.after)
          setHistory((current) => [completed, ...current.filter((item) => item.id !== completed.id)])
        }
      })
    } catch (cause) {
      if (!controller.signal.aborted) setRunError(cause instanceof Error ? cause.message : 'The experiment did not finish.')
      if (cause instanceof ApiError && cause.status === 401) { setAccount(null); setAuthOpen(true) }
    } finally {
      setRunning(null)
      runController.current = null
    }
  }

  async function recover(summary: RunSummary) {
    if (!workspace) return
    try {
      const saved = await workbenchRequest<Run>(`/api/dev2/workspaces/${workspace.id}/runs/${summary.id}`)
      const next = lessons.find((item) => item.id === saved.topic)
      setRuns((current) => ({ ...current, [saved.topic]: saved }))
      if (saved.input.source) setSources((current) => ({ ...current, [saved.topic]: saved.input.source! }))
      if (next) choose(next)
      setHistoryOpen(false)
    } catch (cause) { setRunError(cause instanceof Error ? cause.message : 'Could not load this run.') }
  }

  function download() {
    if (!result) return
    const url = URL.createObjectURL(new Blob([JSON.stringify(result, null, 2)], { type: 'application/json' }))
    const link = document.createElement('a')
    link.href = url
    link.download = `edurag-${result.topic}-${result.id.slice(0, 8)}.json`
    link.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  const checkpoint = lesson?.steps[stepIndex]
  const source = sources[active] || null
  const versionAction = lesson?.id === 'publishing' && options.publish_action !== 'preview'
  const inputLabel = versionAction ? 'Stored schedule version'
    : lesson?.inputs.includes('upload') ? source?.filename || file?.name || String(options.sample || lesson.sample)
      : lesson?.inputs.includes('query') ? 'Student question'
        : lesson?.inputs.includes('text') ? 'Text input'
          : lesson?.inputs.includes('document') ? 'Stored source'
            : lesson?.inputs.includes('student') ? 'Student profile' : 'Workspace records'
  return <div className="wb wb-app">
    <header className="wb-topbar">
      <button className="wb-icon-button wb-mobile-menu" type="button" aria-label="Toggle lesson navigation" aria-expanded={menuOpen} onClick={() => setMenuOpen(!menuOpen)}><Menu size={20} /></button>
      <Link to="/dev2" className="wb-brand" aria-label="EduRAG Backend Lab"><span className="wb-brand-symbol"><Layers3 size={23} strokeWidth={1.5} /></span><strong>EduRAG</strong><span>Backend Lab</span></Link>
      <label className="wb-search"><Search size={15} /><input ref={searchInput} value={search} placeholder="Find a lesson or process…" aria-label="Search backend lessons"
        onFocus={() => setMenuOpen(true)}
        onChange={(event) => { setSearch(event.target.value); if (event.target.value) setMenuOpen(true) }} /><kbd>Ctrl K</kbd></label>
      <span className="wb-connection"><i data-online={Boolean(catalog)} />{catalog ? 'Backend connected' : 'Connecting'}</span>
      <button type="button" className="wb-button wb-account" onClick={() => setAuthOpen(true)}>{account?.role === 'admin' ? <ShieldCheck size={14} /> : <LogIn size={14} />}{account?.role === 'admin' ? 'Admin connected' : 'Connect admin'}</button>
      <Link className="wb-icon-button wb-back-link" to="/" aria-label="Back to EduRAG"><SquareArrowOutUpRight size={16} /></Link>
    </header>
    {catalog && <div className={`wb-navigation ${menuOpen ? 'wb-navigation-open' : ''}`}>
      <Sidebar catalog={catalog} active={active} search={search} expanded={expanded} latest={latest} disabled={false}
        onToggle={(id) => setExpanded((current) => current.includes(id) ? current.filter((item) => item !== id) : [...current, id])} onSelect={choose} />
    </div>}
    {menuOpen && <button className="wb-mobile-backdrop" aria-label="Close lesson navigation" onClick={() => setMenuOpen(false)} />}
    {!catalog || !lesson || !chapter || !checkpoint ? <main className="wb-offline" role="status">
      <BookOpen size={35} strokeWidth={1.2} /><h1>EduRAG Backend Lab</h1>
      <p>{catalogError || 'Loading the backend curriculum…'}</p>
      {catalogError && <><code>python -m uvicorn src.api.main:app --reload</code><button type="button" className="wb-button wb-primary" onClick={() => setReload(reload + 1)}>Reconnect</button></>}
    </main> : <>
      <main className="wb-main">
        <div className="wb-lesson-heading">
          <div className="wb-breadcrumb wb-mono">{String(catalog.groups.indexOf(chapter) + 1).padStart(2, '0')}. {chapter.title}<ChevronRight size={11} />Lesson {chapter.lessons.indexOf(lesson) + 1} of {chapter.lessons.length}</div>
          <div className="wb-title-row"><h1>{lesson.title}</h1><span className="wb-lesson-type"><FlaskConical size={12} />Live experiment</span></div>
          <p>{lesson.description}</p>
        </div>
        <div className="wb-workspace-strip">
          <div><span className="wb-status-dot" data-online={Boolean(workspace)} /><strong>{workspaceLoading ? 'Opening workspace…' : workspace ? 'Test workspace' : 'Connect to start testing'}</strong>
            {workspace && <code>{workspace.id.slice(0, 8)}</code>}</div>
          <div className="wb-workspace-actions">
            <button type="button" className="wb-text-button" disabled={!workspace || Boolean(running)} onClick={() => setHistoryOpen(!historyOpen)}><History size={13} /> Runs {history.length > 0 && <span>{history.length}</span>}</button>
            <button type="button" className="wb-icon-button" title="Create a fresh test workspace" aria-label="Create fresh workspace" disabled={!account || Boolean(running) || workspaceLoading} onClick={() => account && void connectWorkspace(account, true)}><Plus size={15} /></button>
          </div>
        </div>
        {historyOpen && <section className="wb-history" aria-label="Saved experiment runs">
          <div><strong>Saved runs</strong><button type="button" className="wb-icon-button" aria-label="Close run history" onClick={() => setHistoryOpen(false)}><X size={15} /></button></div>
          {history.length ? history.map((item) => <button key={item.id} type="button" onClick={() => void recover(item)}>
            <span>{lessons.find((lesson) => lesson.id === item.topic)?.title || item.topic}</span><small>{new Date(item.created_at).toLocaleString()}</small><span className="wb-run-status" data-status={item.status}>{item.status}</span>
          </button>) : <p className="wb-empty-inline">Your completed runs will appear here.</p>}
        </section>}
        <div className="wb-metrics" aria-label="Workspace measurements">
          {[['Documents', workspace?.counts.document_catalog], ['Parent chunks', workspace?.counts.document_parent_chunks], ['BM25 entries', workspace?.bm25_entries], ['Dense vectors', workspace?.vectors]].map(([name, value]) => (
            <div key={String(name)}><span>{name}</span><strong>{value == null ? '—' : value}</strong></div>
          ))}
        </div>
        <StageDiagram lesson={lesson} step={stepIndex} results={steps} inputLabel={inputLabel} running={isRunning} onStep={selectStep} />
        <div className="wb-stepper">
          <div className="wb-stepper-heading"><strong>Inside this experiment</strong><span>Step {stepIndex + 1} / {lesson.steps.length}</span></div>
          <ol>{lesson.steps.map((item, index) => <li key={item.title}><button type="button" aria-current={stepIndex === index ? 'step' : undefined} onClick={() => selectStep(index)}>
            <span>{index + 1}</span><strong>{item.title}</strong>
          </button></li>)}</ol>
        </div>
        {runError && <p className="wb-error" role="alert"><CircleAlert size={16} />{runError}</p>}
        {isRunning && tokens[active] && <div className="wb-live-answer" aria-label="Live backend response"><strong><Sparkles size={14} /> Live response</strong><p>{tokens[active]}</p></div>}
        <div className="wb-results-heading"><h2>{selected ? 'What the backend returned' : 'Inspect the evidence'}</h2>
          {result && !isRunning && <span className="wb-run-status" data-status={result.status}>{result.status} · {result.duration_ms.toFixed(0)} ms</span>}
          {selected && <span className="wb-mono">{selected.duration_ms} ms</span>}
          {result && <button type="button" className="wb-icon-button" aria-label="Download run evidence" onClick={download}><ArrowDownToLine size={15} /></button>}
        </div>
        {steps.some((step) => step.status === 'failed' || step.status === 'unavailable') && <div className="wb-findings" role="note">
          <strong><CircleAlert size={14} /> Findings from this run</strong>
          {steps.filter((step) => step.status === 'failed' || step.status === 'unavailable').map((step) => (
            <button type="button" key={step.index} onClick={() => selectStep(step.index)}>
              <span>{step.title}</span>{step.checks.filter((check) => !check.passed).map((check) => check.label).join(' · ') || String(record(step.data).error || 'Inspect the recorded output.')}<ArrowRight size={13} />
            </button>
          ))}
        </div>}
        <Evidence key={`${active}-${stepIndex}-${result?.id || 'new'}`} step={selected} source={source} file={checkpoint.source}
          priorCounts={lesson.id === 'delete' && stepIndex === 2 ? record(record(steps[0]?.data).counts) : undefined}
          empty={<div className="wb-no-evidence"><span className="wb-small-icon"><Code2 size={23} strokeWidth={1.4} /></span>
            <strong>{isRunning ? 'Waiting for this step’s output…' : 'No execution recorded'}</strong>
            <p>{isRunning ? 'The output appears when the backend finishes this checkpoint.' : 'Run this lesson to inspect real output, compare it with the source, and see which checks pass.'}</p>
            <span className="wb-mono">{checkpoint.source}</span>
          </div>} />
        <a className="wb-button wb-sage wb-mobile-try" href="#wb-experiment">Try experiment <ArrowRight size={13} /></a>
      </main>
      <aside className="wb-guide" id="wb-experiment" aria-label="Lesson explanation and experiment inputs">
        <div className="wb-guide-scroll">
          <div className="wb-guide-top wb-mono"><span>STEP {String(stepIndex + 1).padStart(2, '0')} / {String(lesson.steps.length).padStart(2, '0')}</span><span>{selected ? 'OBSERVATION' : 'UNDERSTAND'}</span></div>
          <h2>{checkpoint.title}</h2><p className="wb-guide-body">{checkpoint.body}</p>
          <div className="wb-key-idea"><Lightbulb size={17} strokeWidth={1.5} /><div><strong className="wb-mono">THE IDEA</strong><p>{lesson.idea}</p></div></div>
          <div className="wb-guide-nav"><button type="button" className="wb-button" disabled={stepIndex === 0} onClick={() => selectStep(stepIndex - 1)}><ArrowLeft size={13} />Back</button>
            <button type="button" className="wb-button wb-sage" disabled={stepIndex === lesson.steps.length - 1} onClick={() => selectStep(stepIndex + 1)}>Next step<ArrowRight size={13} /></button></div>
          <p className="wb-keyboard-hint">← → explore steps</p>
          <ExperimentInputs key={lesson.id} lesson={lesson} catalog={catalog} workspace={workspace} options={options} file={file} disabled={Boolean(running)}
            preview={steps[0] ? record(steps[0].data) : null}
            onChange={(key, value) => { setOptions((current) => ({ ...current, [key]: value })); setDirty(true) }}
            onFile={(value) => { setFile(value); setDirty(true) }} />
          {lesson.requires && <p className="wb-provider-note"><i data-online={catalog.providers[lesson.requires]} />{lesson.requires} {catalog.providers[lesson.requires] ? 'configured' : 'configuration required'}<span>Provider calls use your backend configuration.</span></p>}
        </div>
        <div className="wb-run-footer">
          {dirty && result && <p>Inputs changed. Run again to compare.</p>}
          <button type="button" className="wb-button wb-primary wb-run-button" disabled={Boolean(running) || workspaceLoading}
            onClick={() => void run()}>{running ? <LoaderCircle size={15} className="wb-spin" /> : <Play size={15} fill="currentColor" />}
            {isRunning ? 'Running experiment…' : running ? 'Another experiment is running' : 'Run experiment'}{!running && <ArrowRight size={15} />}</button>
          <small>{workspace ? 'Executes backend code in your test workspace.' : 'Admin sign-in opens your test workspace.'}</small>
        </div>
      </aside>
    </>}
    {authOpen && <AuthDialog onClose={() => setAuthOpen(false)} onAccount={setAccount} />}
  </div>
}
