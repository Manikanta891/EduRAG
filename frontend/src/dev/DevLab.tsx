import { useEffect, useRef, useState } from 'react'
import { AnimatePresence, useReducedMotion } from 'framer-motion'
import {
  ArrowUpRight, AudioLines, Check, CircleCheck, Droplets, FileText, FlaskConical, History, Lock,
  Pause, Play, Radio, RotateCcw, SkipForward, Terminal, TriangleAlert, Volume2, VolumeX,
} from 'lucide-react'
import { Link } from 'react-router-dom'
import { InspectorDrawer } from './InspectorDrawer'
import { PipelineCanvas } from './PipelineCanvas'
import { TelemetryHUD } from './TelemetryHUD'
import { evaluateGate, runThrough, sampleById, sources, stages, type GateResult, type Outcome, type SampleId } from './simulation'
import './dev.css'

function useLabSound() {
  const [enabled, setEnabled] = useState(false)
  const audio = useRef<AudioContext | null>(null)
  useEffect(() => () => { void audio.current?.close() }, [])

  function sound(kind: Outcome | 'click' | 'start', context = audio.current) {
    if (!context || context.state === 'closed') return
    if (kind === 'start') {
      const buffer = context.createBuffer(1, Math.ceil(context.sampleRate * 0.22), context.sampleRate)
      const noise = buffer.getChannelData(0)
      for (let index = 0; index < noise.length; index += 1) noise[index] = Math.random() * 2 - 1
      const hiss = context.createBufferSource()
      const filter = context.createBiquadFilter()
      const volume = context.createGain()
      const now = context.currentTime
      hiss.buffer = buffer
      filter.type = 'highpass'
      filter.frequency.value = 2200
      volume.gain.setValueAtTime(0.025, now)
      volume.gain.exponentialRampToValueAtTime(0.0001, now + 0.22)
      hiss.connect(filter).connect(volume).connect(context.destination)
      hiss.start()
    }
    const notes = kind === 'blocked' ? [132, 88] : kind === 'warning' ? [380, 290]
      : kind === 'passed' ? [550, 740] : kind === 'start' ? [185, 260, 370] : [275]
    notes.forEach((frequency, index) => {
      const now = context.currentTime + index * 0.075
      const oscillator = context.createOscillator()
      const gain = context.createGain()
      oscillator.type = kind === 'blocked' ? 'triangle' : 'sine'
      oscillator.frequency.setValueAtTime(frequency, now)
      gain.gain.setValueAtTime(0.0001, now)
      gain.gain.exponentialRampToValueAtTime(0.09, now + 0.012)
      gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.15)
      oscillator.connect(gain).connect(context.destination)
      oscillator.start(now)
      oscillator.stop(now + 0.16)
    })
  }

  async function toggle() {
    if (enabled) {
      setEnabled(false)
      await audio.current?.suspend()
      return
    }
    if (!window.AudioContext) return
    const context = audio.current ?? new AudioContext()
    audio.current = context
    try {
      await context.resume()
      sound('click', context)
      setEnabled(true)
    } catch {
      setEnabled(false)
    }
  }

  return { enabled, toggle, sound: (kind: Outcome | 'click' | 'start') => { if (enabled) sound(kind) } }
}

function DeliveryMessage({ result, speed, latency }: { result: GateResult; speed: number; latency: number }) {
  const answer = String(result.payload.answer)
  const reduced = useReducedMotion()
  const [length, setLength] = useState(0)
  const [activeCitation, setActiveCitation] = useState<string | null>(null)
  const citations = result.payload.citations as string[]
  const activeSource = sources.find((source) => source.id === activeCitation)
  const complete = reduced || length >= answer.length
  useEffect(() => {
    if (complete) return
    const timer = window.setInterval(() => setLength((previous) => previous + 19), 90 / speed)
    return () => window.clearInterval(timer)
  }, [complete, speed])
  return (
    <div className="lab-delivery-result">
      <p aria-live={complete ? 'polite' : 'off'}>{complete ? answer : answer.slice(0, length)}{!complete && <span className="lab-cursor" aria-hidden="true" />}</p>
      {complete && <>
        {citations.length > 0 && <div className="lab-samples">
          {sources.filter((source) => citations.includes(source.id)).map((source) => (
            <button key={source.id} type="button" className="lab-chip" aria-pressed={activeCitation === source.id}
              onClick={() => setActiveCitation(activeCitation === source.id ? null : source.id)}><FileText size={13} /> {source.id}</button>
          ))}
        </div>}
        {activeSource && <div className="lab-citation"><strong>{activeSource.title} <small>Mock source</small></strong><p>{activeSource.excerpt}</p></div>}
        <div className="lab-delivery-meta lab-mono">
          <span><Check size={13} /> SSE done</span><span>{latency} ms total</span>
          <span>{result.payload.grounding_score == null ? 'Fallback' : `${result.payload.grounding_score}% grounding`}</span>
          <span>{String(result.payload.tokens)} tokens</span>
        </div>
      </>}
    </div>
  )
}

function OutputPanels({ results, sample, speed }: { results: GateResult[]; sample: SampleId; speed: number }) {
  const blocked = results.at(-1)?.outcome === 'blocked'
  const delivery = results[4]?.outcome === 'passed' ? results[4] : null
  const latency = results.reduce((total, result) => total + result.latency, 0)
  let eventTime = 0
  return (
    <div className="lab-output-grid">
      <section className="lab-panel lab-output" aria-labelledby="lab-output-heading">
        <div className="lab-panel-heading">
          <h2 id="lab-output-heading"><Radio size={16} /> Student response</h2>
          <span className="lab-tag lab-mono">SSE OUTPUT</span>
        </div>
        <div className="lab-output-body">
          {delivery ? <DeliveryMessage key={sample} result={delivery} latency={latency} speed={speed} />
            : <div className="lab-empty" role="status">
              <span className="lab-empty-icon">{blocked ? <Lock size={20} /> : <Terminal size={20} />}</span>
              <div><strong>{blocked ? 'Response withheld' : 'Awaiting delivery'}</strong>
                <p>{blocked ? results.at(-1)?.message : 'The response and citations appear after the final valve.'}</p></div>
            </div>}
        </div>
      </section>
      <section className="lab-panel lab-output" aria-labelledby="lab-events-heading">
        <div className="lab-panel-heading">
          <h2 id="lab-events-heading"><History size={16} /> Stream events</h2>
          <span className="lab-tag lab-mono">{results.length} {results.length === 1 ? 'EVENT' : 'EVENTS'}</span>
        </div>
        <div className="lab-output-body">
          {results.length === 0
            ? <div className="lab-empty"><span className="lab-empty-icon"><AudioLines size={20} /></span>
              <div><strong>Ready to run</strong><p>Play or step through to record checkpoint events.</p></div></div>
            : <ol className="lab-events" aria-live="polite">
              {results.map((result, index) => {
                eventTime += result.latency
                const Icon = result.outcome === 'blocked' ? Lock : result.outcome === 'warning' ? TriangleAlert : CircleCheck
                return <li key={index} data-status={result.outcome}>
                  <Icon size={15} /><div><strong>{stages[index].title}</strong> <p>{result.message}</p></div>
                  <time className="lab-mono">+{eventTime} ms</time>
                </li>
              })}
            </ol>}
        </div>
      </section>
    </div>
  )
}

export default function DevLab() {
  const [sample, setSample] = useState<SampleId>('valid')
  const [skipped, setSkipped] = useState<string[]>([])
  const [results, setResults] = useState<GateResult[]>([])
  const [playing, setPlaying] = useState(false)
  const [speed, setSpeed] = useState<1 | 2>(1)
  const [inspection, setInspection] = useState<number | null>(null)
  const [pulsing, setPulsing] = useState(false)
  const { enabled, toggle, sound } = useLabSound()
  const last = results.at(-1)
  const blocked = last?.outcome === 'blocked'
  const complete = !blocked && results.length === stages.length
  const canAdvance = !complete && !blocked
  const passed = results.filter((result) => result.outcome === 'passed').length
  const progressed = blocked ? results.length - 1 : results.length

  useEffect(() => {
    const previousTitle = document.title
    document.title = 'Pipeline Inspector | EduRAG'
    return () => { document.title = previousTitle }
  }, [])

  useEffect(() => {
    if (!playing || !canAdvance) return
    const timer = window.setTimeout(() => {
      const next = evaluateGate(results.length, sample, skipped, results)
      setResults([...results, next])
      sound(next.outcome)
      if (next.outcome === 'blocked' || results.length + 1 === stages.length) setPlaying(false)
    }, 940 / speed)
    return () => window.clearTimeout(timer)
  }, [playing, canAdvance, results, sample, skipped, speed, enabled])

  useEffect(() => {
    if (!pulsing) return
    const timer = window.setTimeout(() => setPulsing(false), 750 / speed)
    return () => window.clearTimeout(timer)
  }, [pulsing, results, speed])

  function step() {
    if (!canAdvance) return
    const next = evaluateGate(results.length, sample, skipped, results)
    setPlaying(false)
    setResults([...results, next])
    setPulsing(next.outcome !== 'blocked')
    sound(next.outcome)
  }

  function reset() {
    setPlaying(false)
    setPulsing(false)
    setResults([])
    sound('click')
  }

  function inspect(gate: number) {
    setPlaying(false)
    setPulsing(false)
    setInspection(gate)
    sound('click')
  }

  function selectSample(next: SampleId) {
    if (sample === next) return
    setSample(next)
    reset()
  }

  function toggleAssertion(assertion: string, gate: number) {
    setSkipped((current) => current.includes(assertion) ? current.filter((id) => id !== assertion) : [...current, assertion])
    if (gate < results.length) setResults(results.slice(0, gate))
    sound('click')
  }

  function runToValve(gate: number) {
    const next = runThrough(sample, skipped, gate)
    const outcome = next.at(-1)!.outcome
    setResults(next)
    setPulsing(outcome !== 'blocked')
    sound(outcome)
  }

  return (
    <div className="lab lab-page">
      <header className="lab-topbar">
        <div className="lab-topbar-inner">
          <div className="lab-brand"><span className="lab-mark"><Droplets size={21} strokeWidth={1.9} /></span>
            <span>EduRAG</span><span className="lab-brand-divider" aria-hidden="true" /><span className="lab-brand-section">Developer Lab</span></div>
          <div className="flex items-center gap-2 sm:gap-3">
            <button type="button" className="lab-control lab-icon-control" aria-label="Sound effects"
              title={enabled ? 'Mute sound effects' : 'Enable sound effects'} aria-pressed={enabled} onClick={() => void toggle()}>
              {enabled ? <Volume2 size={18} /> : <VolumeX size={18} />}
            </button>
            <Link to="/" className="lab-control lab-return" aria-label="Back to EduRAG"><span>Back to EduRAG</span> <ArrowUpRight size={15} /></Link>
          </div>
        </div>
      </header>
      <main className="lab-main">
        <div className="lab-intro">
          <div>
            <div className="lab-kicker lab-mono"><FlaskConical size={14} /> SIMULATION SANDBOX</div>
            <h1>Pipeline Inspector<span>.</span></h1>
            <p>Trace a student query through five quality valves, from intake to answer.</p>
          </div>
          <div className="lab-progress" aria-label={`${progressed} of 5 valves cleared, ${passed} passed`}>
            <div><span>Valves cleared</span><strong className="lab-mono">{progressed} <span>/ 5</span></strong></div>
            <div className="lab-segments" aria-hidden="true">{stages.map((stage, index) => <i key={stage.title} data-status={results[index]?.outcome ?? 'waiting'} />)}</div>
          </div>
        </div>
        <TelemetryHUD results={results} />
        <section className="lab-panel lab-controls" aria-label="Stream controls">
          <div className="lab-transport">
            <h2>Stream controls</h2>
            <div className="lab-toolbar">
              <button type="button" className="lab-control lab-primary" disabled={!canAdvance}
                onClick={() => {
                  setPlaying(!playing)
                  setPulsing(false)
                  sound(playing ? 'click' : 'start')
                }}>
                {playing ? <Pause size={15} fill="currentColor" /> : <Play size={15} fill="currentColor" />}
                {playing ? 'Pause' : 'Play'}
              </button>
              <button type="button" className="lab-control" onClick={step} disabled={!canAdvance || playing} title="Run the next checkpoint"><SkipForward size={16} /> Step</button>
              <button type="button" className="lab-control" onClick={reset} title="Reset the current stream"><RotateCcw size={15} /> Reset</button>
              <div className="lab-speed" role="group" aria-label="Playback speed">
                <button type="button" aria-pressed={speed === 1} onClick={() => setSpeed(1)}>1×</button>
                <button type="button" aria-pressed={speed === 2} onClick={() => setSpeed(2)}>2×</button>
              </div>
            </div>
          </div>
          <div className="lab-stream-info">
            <button type="button" className="lab-control lab-fixture" aria-haspopup="dialog"
              title={sampleById(sample).query} onClick={() => inspect(Math.min(results.length, stages.length - 1))}>
              <FlaskConical size={15} /> {sampleById(sample).label}
            </button>
            <span role="status" className="lab-stream-state lab-mono" data-status={blocked ? 'blocked' : complete ? 'passed' : playing ? 'ready' : 'waiting'}>
              <i /> {blocked ? 'Blocked' : complete ? 'Complete' : playing ? 'Running' : results.length ? 'Paused' : 'Idle'}
            </span>
          </div>
        </section>
        <PipelineCanvas results={results} flowing={playing || pulsing} speed={speed} onInspect={inspect} />
        <OutputPanels results={results} sample={sample} speed={speed} />
      </main>
      <AnimatePresence>
        {inspection !== null && <InspectorDrawer gate={inspection} sample={sample} skipped={skipped} results={results}
          onSample={selectSample} onToggle={toggleAssertion} onRun={() => runToValve(inspection)} onClose={() => setInspection(null)} />}
      </AnimatePresence>
    </div>
  )
}
