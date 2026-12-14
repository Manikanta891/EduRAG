import { Droplet, Gauge, Timer } from 'lucide-react'
import { type GateResult } from './simulation'

function trend(values: number[], max: number) {
  const points = [0, ...values].map((value, index) => [index * 17, 36 - 30 * Math.min(value / max, 1)])
  const end = points.at(-1)!
  return { end, line: points.map(([x, y]) => `${x},${y}`).join(' ') }
}

export function TelemetryHUD({ results }: { results: GateResult[] }) {
  let elapsed = 0
  const latest = results.at(-1)
  const metrics = [
    { label: 'Water pressure', caption: 'Throughput', unit: 'req/s', icon: Gauge, color: 'cyan',
      value: latest?.pressure ?? 0, history: results.map((result) => result.pressure), max: 32 },
    { label: 'Water purity', caption: 'Grounding', unit: '%', icon: Droplet, color: 'mint',
      value: latest?.purity ?? '—', history: results.flatMap((result) => result.purity === null ? [] : [result.purity]), max: 100 },
    { label: 'Turbulence', caption: 'End-to-end latency', unit: 'ms', icon: Timer, color: 'violet',
      value: results.reduce((total, result) => total + result.latency, 0),
      history: results.map((result) => { elapsed += result.latency; return elapsed }), max: 600 },
  ]
  return (
    <section className="lab-metrics" aria-label="Stream telemetry">
      {metrics.map(({ label, caption, unit, icon: Icon, color, value, history, max }) => {
        const { end, line } = trend(history, max)
        return (
          <article className="lab-metric lab-panel" key={label} data-metric={color}>
            <div className="lab-metric-label"><span><Icon size={17} /></span><h2>{label}</h2></div>
            <div className="lab-metric-reading"><strong>{value}</strong> <span>{unit}</span></div>
            <p>{caption}</p>
            <svg className="lab-trend" viewBox="0 0 88 40" aria-hidden="true">
              <path d="M0 36H88M0 23H88M0 10H88" className="lab-trend-grid" />
              {history.length > 0 && <polygon points={`${line} ${end[0]},36`} className="lab-trend-fill" />}
              <polyline points={history.length > 0 ? line : '0,36 85,36'} className="lab-trend-line" />
              <circle cx={history.length > 0 ? end[0] : 85} cy={end[1]} r="2.5" />
            </svg>
          </article>
        )
      })}
    </section>
  )
}
