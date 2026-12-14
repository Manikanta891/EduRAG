import { useEffect, useRef } from 'react'
import { motion, useReducedMotion } from 'framer-motion'
import { Braces, Check, ChevronRight, FlaskConical, Minus, TriangleAlert, X } from 'lucide-react'
import { evaluateGate, runThrough, samples, stages, type GateResult, type SampleId } from './simulation'

function JsonViewer({ value }: { value: Record<string, unknown> }) {
  const tokens = JSON.stringify(value, null, 2).split(/("(?:\\.|[^"\\])*"(?=\s*:)|"(?:\\.|[^"\\])*"|\b(?:true|false|null)\b|-?\d+(?:\.\d+)?)/g)
  return <pre className="lab-json" tabIndex={0} aria-label="Raw JSON payload"><code>
    {tokens.map((token, index) => {
      if (index % 2 === 0) return token
      const color = token.startsWith('"') ? tokens[index + 1]?.trimStart().startsWith(':') ? 'key' : 'string' : 'literal'
      return <span key={index} data-token={color}>{token}</span>
    })}
  </code></pre>
}

export function InspectorDrawer({
  gate, sample, skipped, results, onSample, onToggle, onRun, onClose,
}: {
  gate: number
  sample: SampleId
  skipped: string[]
  results: GateResult[]
  onSample: (sample: SampleId) => void
  onToggle: (assertion: string, gate: number) => void
  onRun: () => void
  onClose: () => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const reduced = useReducedMotion()
  useEffect(() => {
    const element = dialog.current!
    const trigger = document.activeElement
    element.showModal()
    return () => {
      element.close()
      if (trigger instanceof HTMLElement && trigger.isConnected) trigger.focus()
    }
  }, [])

  const stage = stages[gate]
  const preview = results[gate] ?? evaluateGate(gate, sample, skipped, runThrough(sample, skipped, gate - 1))
  const profile = preview.payload.profile as { department: string; semester: number; section: string } | null | undefined
  const chunks = preview.payload.chunks as { id: string; title: string; similarity: number; dense_rank: number; bm25_rank: number; rrf_score: number }[] | undefined
  return (
    <dialog ref={dialog} className="lab-dialog" aria-labelledby="lab-inspector-heading"
      onCancel={(event) => { event.preventDefault(); onClose() }}
      onClick={(event) => { if (event.target === event.currentTarget) onClose() }}>
      <motion.div className="lab lab-drawer"
        initial={{ x: reduced ? 0 : '100%', opacity: reduced ? 1 : 0.7 }}
        animate={{ x: 0, opacity: 1 }} exit={{ x: reduced ? 0 : '100%', opacity: 0 }}
        transition={{ duration: reduced ? 0 : 0.24, ease: 'easeOut' }}>
        <div className="lab-drawer-heading">
          <div>
            <span className="lab-mono lab-accent">QUALITY VALVE / 0{gate + 1}</span>
            <h2 id="lab-inspector-heading">{stage.title}</h2>
            <p>{stage.description}</p>
          </div>
          <button className="lab-control lab-icon-control" autoFocus type="button" aria-label="Close inspector" onClick={onClose}><X size={20} /></button>
        </div>
        <div className="lab-drawer-content">
          <section>
            <h3><FlaskConical size={16} /> Test samples</h3>
            <div className="lab-samples">
              {samples.map((fixture) => <button type="button" className="lab-chip" key={fixture.id}
                aria-pressed={sample === fixture.id} onClick={() => onSample(fixture.id)}>{fixture.label}</button>)}
            </div>
          </section>
          <section>
            <div className="lab-section-title">
              <h3>Quality assertions</h3>
              <span className="lab-mono">{results[gate] ? 'RESULT' : 'PREVIEW'}</span>
            </div>
            <ul className="lab-checklist">
              {preview.assertions.map((assertion) => {
                const inactive = skipped.includes(assertion.id)
                const result = inactive ? 'Skipped' : assertion.passed ? 'Pass' : assertion.severity === 'warning' ? 'Fallback' : 'Fail'
                return (
                  <li key={assertion.id}>
                    <label>
                      <input type="checkbox" checked={!inactive} onChange={() => onToggle(assertion.id, gate)} />
                      <span>{assertion.label}</span>
                      <span className="lab-assertion-result" data-status={inactive ? 'waiting' : assertion.passed ? 'passed' : assertion.severity ?? 'blocked'}>
                        {inactive ? <Minus size={13} /> : assertion.passed ? <Check size={13} /> : <TriangleAlert size={13} />}
                        {result}
                      </span>
                    </label>
                  </li>
                )
              })}
            </ul>
            <p className="lab-outcome" data-status={preview.outcome}>{preview.message}</p>
            {results.at(-1)?.outcome === 'blocked' && results.length <= gate &&
              <p className="lab-outcome" data-status="blocked">The stream stopped at level {results.length} before reaching this valve.</p>}
          </section>
          {gate === 1 && <div className="lab-scope">
            <div className="lab-samples">
              <span className="lab-chip">Role: {String(preview.payload.role)}</span>
              {profile && <span className="lab-chip">{profile.department} · Sem {profile.semester} · Sec {profile.section}</span>}
            </div>
            <p className="lab-mono">Intent: {String(preview.payload.intent)}</p>
          </div>}
          {chunks && <section>
            <h3>Ranked chunks <span className="lab-mono">MIN 0.55</span></h3>
            <ul className="lab-chunks">
              {chunks.map((chunk) => <li key={chunk.id}>
                <span><strong>{chunk.title}</strong><small>Dense #{chunk.dense_rank} · BM25 #{chunk.bm25_rank} · RRF {chunk.rrf_score.toFixed(5)}</small></span>
                <strong data-status={chunk.similarity >= 0.55 ? 'passed' : 'warning'}>{chunk.similarity.toFixed(2)}</strong>
              </li>)}
            </ul>
          </section>}
          <section>
            <div className="lab-section-title"><h3><Braces size={16} /> Raw payload</h3><span className="lab-mono">JSON</span></div>
            <JsonViewer value={preview.payload} />
          </section>
        </div>
        <div className="lab-drawer-footer">
          <button type="button" className="lab-control lab-primary" onClick={onRun}>Run to this valve <ChevronRight size={17} /></button>
        </div>
      </motion.div>
    </dialog>
  )
}
