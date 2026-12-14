import { Activity, ArrowDown, ArrowRight, CircleCheck, Database, Fingerprint, Lock, Radio, Shield, ShieldCheck, TriangleAlert } from 'lucide-react'
import { motion, useReducedMotion } from 'framer-motion'
import { stages, statusLabels, type GateResult, type GateStatus } from './simulation'

const icons = [Shield, Fingerprint, Database, ShieldCheck, Radio]
const horizontal = [
  ['M0 104H114'],
  ['M114 104H342'],
  ['M342 104H381 Q402 104 413 80T444 56H482Q505 56 515 80T548 104H570',
    'M381 104 Q402 104 413 128T444 152H482Q505 152 515 128T548 104'],
  ['M570 104H798'],
  ['M798 104H1026'],
  ['M1026 104H1140'],
]
const vertical = [
  ['M48 0V62'],
  ['M48 62V186'],
  ['M48 186V205 Q48 216 40 223T31 245V253Q31 266 40 273T48 294V310',
    'M48 205 Q48 216 56 223T65 245V253Q65 266 56 273T48 294'],
  ['M48 310V434'],
  ['M48 434V558'],
  ['M48 558V620'],
]
const sparks = [[-36, -27], [4, -47], [41, -32], [49, 5], [32, 36], [-31, 36], [-46, 5]]

export function ValveGate({
  index, status, onInspect,
}: { index: number; status: GateStatus; onInspect: () => void }) {
  const Icon = icons[index]
  const stage = stages[index]
  const reduced = useReducedMotion()
  return (
    <li className="lab-stage" data-status={status}>
      <button className="lab-valve" onClick={onInspect}
        aria-label={`Inspect level ${index + 1}, ${stage.title} (${statusLabels[status]})`}
        aria-haspopup="dialog" aria-describedby={`lab-tooltip-${index}`}>
        <span className="lab-valve-housing">
          <motion.span className="lab-valve-ring"
            key={status}
            initial={false}
            animate={reduced ? undefined : status === 'blocked' ? { rotate: [0, -57, -42, -50] }
              : status === 'passed' ? { rotate: [0, 42] } : { rotate: 0 }}
            transition={{ duration: 0.38 }} />
          <span className="lab-valve-core"><Icon size={29} strokeWidth={1.65} /></span>
          {status === 'blocked' && !reduced && sparks.map(([x, y]) => (
            <motion.span className="lab-spark" key={x}
              initial={{ x: 0, y: 0, opacity: 1, scale: 1.1 }}
              animate={{ x, y, opacity: 0, scale: 0.3 }}
              transition={{ duration: 0.62 }} />
          ))}
        </span>
      </button>
      <div className="lab-stage-label">
        <span className="lab-level">LVL 0{index + 1}</span>
        <h3>{stage.title}</h3>
        <p>{stage.detail}</p>
        <span className="lab-gate-status">
          {status === 'passed' ? <CircleCheck size={12} />
            : status === 'warning' ? <TriangleAlert size={12} />
              : status === 'blocked' ? <Lock size={11} /> : <i />}
          {statusLabels[status]}
        </span>
      </div>
      <span className="lab-tooltip" id={`lab-tooltip-${index}`} role="tooltip">{stage.description}</span>
    </li>
  )
}

function PipeLayout({
  mobile, states, flowing, speed,
}: { mobile?: boolean; states: GateStatus[]; flowing: boolean; speed: number }) {
  const reduced = useReducedMotion()
  const paths = mobile ? vertical : horizontal
  return (
    <svg className={mobile ? 'lab-pipes lab-pipes-mobile' : 'lab-pipes lab-pipes-desktop'}
      viewBox={mobile ? '0 0 96 620' : '0 0 1140 200'} preserveAspectRatio="none" aria-hidden="true">
      {paths.map((segment, index) => {
        const previous = states[index - 1]
        const tone = states[index] === 'blocked' ? 'blocked' : previous === 'warning' || states[index] === 'warning' ? 'warning'
          : previous === 'passed' ? 'passed' : states[index] === 'ready' || index === 0 ? 'ready' : 'waiting'
        const moving = flowing && !reduced && tone !== 'waiting' && tone !== 'blocked'
        return segment.map((path) => (
          <g key={path} data-pipe={tone} className="lab-pipe">
            <path d={path} className="lab-pipe-edge" />
            <path d={path} className="lab-pipe-body" />
            <path d={path} className="lab-pipe-water" />
            {moving && <motion.path key={speed} d={path} className="lab-pipe-particles"
              strokeDasharray="2 10 12 32" initial={{ strokeDashoffset: 56 }}
              animate={{ strokeDashoffset: 0 }}
              transition={{ duration: (tone === 'warning' ? 1.35 : 0.76) / speed, ease: 'linear', repeat: Infinity }} />}
          </g>
        ))
      })}
    </svg>
  )
}

export function PipelineCanvas({
  results, flowing, speed, onInspect,
}: { results: GateResult[]; flowing: boolean; speed: number; onInspect: (gate: number) => void }) {
  const stopped = results.at(-1)?.outcome === 'blocked'
  const states = stages.map((_, index): GateStatus =>
    results[index]?.outcome ?? (index === results.length && !stopped ? 'ready' : 'waiting'))
  return (
    <section className="lab-panel lab-canvas" aria-labelledby="lab-canvas-heading">
      <div className="lab-panel-heading">
        <h2 id="lab-canvas-heading"><Activity size={17} /> Pipeline topology</h2>
        <div className="lab-legend" aria-label="Pipeline status legend">
          <span data-status="ready"><i /> Ready</span>
          <span data-status="passed"><i /> Passed</span>
          <span data-status="warning"><i /> Fallback</span>
          <span data-status="blocked"><i /> Blocked</span>
        </div>
      </div>
      <div className="lab-grid">
        <PipeLayout states={states} flowing={flowing} speed={speed} />
        <PipeLayout mobile states={states} flowing={flowing} speed={speed} />
        <div className="lab-branch-label lab-branch-dense" aria-hidden="true">ChromaDB</div>
        <div className="lab-branch-label lab-branch-sparse" aria-hidden="true">BM25</div>
        <ol className="lab-stages">
          {states.map((status, index) => <ValveGate key={index} index={index} status={status} onInspect={() => onInspect(index)} />)}
        </ol>
      </div>
      <div className="lab-canvas-footer">
        <span><span className="lab-flow-horizontal"><ArrowRight size={14} /></span><span className="lab-flow-vertical"><ArrowDown size={14} /></span> Downstream flow</span>
        <span>Open a valve to inspect its payload and run tests.</span>
      </div>
    </section>
  )
}
