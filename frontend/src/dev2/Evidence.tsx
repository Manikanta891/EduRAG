import { useEffect, useState, type ReactNode } from 'react'
import { Braces, Check, ChevronDown, Code2, Copy, ExternalLink, FileText, Layers3, X } from 'lucide-react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { workbenchRequest } from './api'
import { display, record, rows, type SourceInput, type StepResult } from './types'

function label(value: string) {
  return value.replaceAll('_', ' ').replace(/^./, (letter) => letter.toUpperCase())
}

export function DataTable({ data, caption }: { data: Record<string, unknown>[]; caption?: string }) {
  const [page, setPage] = useState(0)
  const [expanded, setExpanded] = useState<number | null>(null)
  const columns = [...new Set(data.flatMap((row) => Object.keys(row)))]
  const visible = data.slice(page * 10, page * 10 + 10)
  if (!data.length) return <p className="wb-empty-inline">No records were returned.</p>
  return (
    <div className="wb-data-table">
      <div className="wb-table-scroll" tabIndex={0} role="region" aria-label={caption || 'Backend records'}>
        <table>
          {caption && <caption>{caption}</caption>}
          <thead><tr><th scope="col" className="wb-row-number">Row</th>{columns.map((column) => <th scope="col" key={column}>{label(column)}</th>)}</tr></thead>
          <tbody>{visible.map((row, index) => <tr key={page * 10 + index}>
            <td><button type="button" className="wb-row-inspect" aria-label={`Inspect row ${page * 10 + index + 1}`}
              aria-expanded={expanded === index} onClick={() => setExpanded(expanded === index ? null : index)}>{page * 10 + index + 1}</button></td>
            {columns.map((column) => <td key={column}><span title={display(row[column])}>{display(row[column])}</span></td>)}
          </tr>)}</tbody>
        </table>
      </div>
      <div className="wb-table-footer">
        <span>{data.length} {data.length === 1 ? 'record' : 'records'} · Select a row number to inspect</span>
        {data.length > 10 && <div className="wb-pager">
          <button type="button" disabled={page === 0} onClick={() => { setPage(page - 1); setExpanded(null) }}>Previous</button>
          <span>{page + 1} / {Math.ceil(data.length / 10)}</span>
          <button type="button" disabled={(page + 1) * 10 >= data.length} onClick={() => { setPage(page + 1); setExpanded(null) }}>Next</button>
        </div>}
      </div>
      {expanded !== null && <pre className="wb-json" tabIndex={0}>{JSON.stringify(visible[expanded], null, 2)}</pre>}
    </div>
  )
}

function TableGrid({ data }: { data: unknown[] }) {
  const grid = data.filter(Array.isArray)
  return <div className="wb-table-scroll" tabIndex={0}><table><tbody>{grid.map((row, index) => (
    <tr key={index}>{(row as unknown[]).map((cell, column) => <td key={column}>{display(cell)}</td>)}</tr>
  ))}</tbody></table></div>
}

function OriginalSource({ source, page }: { source: SourceInput; page: number }) {
  const extension = source.filename.split('.').at(-1)?.toLowerCase()
  if (extension === 'pdf') return <iframe title={`Original document, page ${page}`} src={`${source.url}#page=${page}&toolbar=0&navpanes=0`} />
  if (extension && ['png', 'jpg', 'jpeg'].includes(extension)) return <img src={source.url} alt={`Original uploaded document ${source.filename}`} />
  return <div className="wb-source-placeholder"><FileText size={30} strokeWidth={1.3} /><strong>{source.filename}</strong>
    <p>Open the original to compare its layout with the extracted content.</p>
    <a className="wb-button" href={source.url} target="_blank" rel="noreferrer">Open original <ExternalLink size={13} /></a>
  </div>
}

function Pages({ data, source }: { data: Record<string, unknown>; source: SourceInput | null }) {
  const pages = rows(data.pages)
  const [selected, setSelected] = useState(0)
  const [view, setView] = useState('text')
  const page = pages[selected] || {}
  return <section className="wb-page-explorer">
    <div className="wb-page-controls">
      <label>Page <select aria-label="Extracted page" value={selected} onChange={(event) => setSelected(Number(event.target.value))}>
        {pages.map((item, index) => <option key={index} value={index}>{display(item.page_number)}</option>)}
      </select><span>of {display(data.total_pages)}</span></label>
      <div className="wb-tabs" role="group" aria-label="Extracted page view">
        {['text', 'tables', 'boxes'].map((tab) => <button type="button" key={tab} aria-pressed={view === tab} onClick={() => setView(tab)}>
          {tab === 'boxes' ? 'Word boxes' : label(tab)}
        </button>)}
      </div>
    </div>
    <p className="wb-evidence-note">{display(data.page_semantics)} · {display(page.characters)} characters · {display(record(data.metadata).engine)}</p>
    <div className="wb-document-compare">
      {source && <div className="wb-original"><div className="wb-compare-label">Original source <a href={source.url} target="_blank" rel="noreferrer" aria-label="Open original source"><ExternalLink size={13} /></a></div>
        <OriginalSource source={source} page={Number(page.page_number) || 1} />
      </div>}
      <div className="wb-extracted">
        <div className="wb-compare-label">{view === 'text' ? 'Extracted content' : view === 'tables' ? 'Extracted tables' : 'Word coordinates'}</div>
        {view === 'text' && <pre tabIndex={0} className="wb-extracted-text">{display(page.text)}</pre>}
        {view === 'tables' && (Array.isArray(page.tables) && page.tables.length
          ? page.tables.map((table, index) => <TableGrid key={index} data={Array.isArray(table) ? table : []} />)
          : <p className="wb-empty-inline">This parser returned no tables for this page.</p>)}
        {view === 'boxes' && <DataTable data={rows(page.bounding_boxes)} caption="Extracted word positions" />}
      </div>
    </div>
    {pages.length < Number(data.total_pages) && <p className="wb-evidence-note">Showing the first {pages.length} pages in this preview.</p>}
  </section>
}

function Chunks({ parents }: { parents: Record<string, unknown>[] }) {
  const [selected, setSelected] = useState(0)
  const [child, setChild] = useState<number | null>(null)
  const parent = parents[selected] || {}
  const children = rows(parent.child_chunks)
  const selectedChild = child === null ? null : children[child]
  const text = display(parent.full_text)
  const childText = selectedChild ? display(selectedChild.text) : ''
  const index = childText ? text.indexOf(childText) : -1
  return <div className="wb-chunk-explorer">
    <div className="wb-chunk-list" role="group" aria-label="Parent chunks">
      {parents.map((item, itemIndex) => <button type="button" key={itemIndex} aria-pressed={selected === itemIndex}
        onClick={() => { setSelected(itemIndex); setChild(null) }}>
        <Layers3 size={15} /><span><strong>Parent {itemIndex + 1}</strong><small>Page {display(item.page_number)} · {display(item.char_count ?? String(item.full_text).length)} chars</small></span>
      </button>)}
    </div>
    <div className="wb-chunk-detail">
      <div className="wb-compare-label">Parent context <span>{children.length} children</span></div>
      <p className="wb-mono wb-chunk-id">{display(parent.parent_id)}</p>
      <pre className="wb-parent-text" tabIndex={0}>{index >= 0
        ? <>{text.slice(0, index)}<mark>{childText}</mark>{text.slice(index + childText.length)}</> : text}</pre>
      {children.length > 0 && <>
        <p className="wb-detail-label">Select a child to locate its text</p>
        <div className="wb-child-buttons">{children.map((item, childIndex) => (
          <button type="button" key={childIndex} aria-pressed={child === childIndex} onClick={() => setChild(childIndex)}>
            Child {childIndex + 1}<span>{display(item.char_count)} chars</span>
          </button>
        ))}</div>
      </>}
      {selectedChild && <div className="wb-selected-child"><p className="wb-mono">{display(selectedChild.child_id)}</p>
        <pre tabIndex={0}>{display(selectedChild.text)}</pre></div>}
    </div>
  </div>
}

function Vector({ vector, dimensions }: { vector: unknown[]; dimensions: unknown }) {
  return <div className="wb-vector"><div className="wb-vector-grid">{vector.map((value, index) => (
    <span key={index} title={`Dimension ${index + 1}: ${display(value)}`}
      style={{ opacity: .25 + Math.min(Math.abs(Number(value)) * 15, .75) }}>{Number(value).toFixed(3)}</span>
  ))}</div><p>First {vector.length} values of a {display(dimensions)}-dimensional vector. Hover a cell for its full value.</p></div>
}

function StructuredData({ data, depth = 0 }: { data: unknown; depth?: number }) {
  if (data == null) return <p className="wb-empty-inline">This step returned no payload.</p>
  if (typeof data !== 'object') return <pre className="wb-extracted-text" tabIndex={0}>{display(data)}</pre>
  if (Array.isArray(data)) {
    if (!data.length) return <p className="wb-empty-inline">No records were returned.</p>
    if (data.every((item) => item !== null && typeof item === 'object' && !Array.isArray(item))) return <DataTable data={rows(data)} />
    return <pre className="wb-json" tabIndex={0}>{JSON.stringify(data, null, 2)}</pre>
  }
  const object = record(data)
  const values = Object.entries(object)
  const scalars = values.filter(([, value]) => value == null || typeof value !== 'object')
  const nested = values.filter(([, value]) => value !== null && typeof value === 'object')
  return <div className="wb-structured-data">
    {scalars.length > 0 && <dl className="wb-key-values">{scalars.map(([key, value]) => (
      <div key={key}><dt>{label(key)}</dt><dd>{typeof value === 'string' && value.length > 240
        ? <pre tabIndex={0}>{value}</pre> : display(value)}</dd></div>
    ))}</dl>}
    {nested.map(([key, value]) => <details className="wb-data-section" key={key} open={depth === 0 && ['rows', 'candidates', 'fused_candidates', 'authoritative', 'slots', 'matrix', 'chunks', 'counts', 'before', 'after', 'source_linkage', 'versions', 'tokens'].includes(key)}>
      <summary>{label(key)} {Array.isArray(value) && <span>{value.length}</span>}<ChevronDown size={14} /></summary>
      {depth > 1 ? <pre className="wb-json" tabIndex={0}>{JSON.stringify(value, null, 2)}</pre>
        : <StructuredData data={value} depth={depth + 1} />}
    </details>)}
  </div>
}

function SourceCode({ file }: { file: string }) {
  const [content, setContent] = useState('')
  const [error, setError] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    setContent('')
    setError('')
    workbenchRequest<{ content: string }>(`/api/dev2/source?file=${encodeURIComponent(file)}`, { signal: controller.signal })
      .then((result) => setContent(result.content))
      .catch((error) => { if (!controller.signal.aborted) setError(error.message) })
    return () => controller.abort()
  }, [file])
  return <div className="wb-code-view"><p className="wb-mono">{file}</p>
    {error ? <p role="alert" className="wb-error">{error}</p> : <pre tabIndex={0} aria-label="Backend source code">{content || 'Loading source…'}</pre>}
  </div>
}

export function Evidence({
  step, source, file, empty, defaultTab = 'output', priorCounts,
}: { step: StepResult | null; source: SourceInput | null; file: string; empty: ReactNode; defaultTab?: string; priorCounts?: Record<string, unknown> }) {
  const [tab, setTab] = useState(defaultTab)
  const [copied, setCopied] = useState(false)
  const data = record(step?.data)
  let output = <StructuredData data={step?.data} />
  if (priorCounts && data.counts) output = <><DataTable caption="Document cleanup verification" data={Object.entries(record(data.counts)).map(([store, count]) => ({
    store, before: priorCounts[store], after: count, empty_after_deletion: count === 0,
  }))} /><StructuredData data={{ persisted_bm25: data.persisted_bm25 }} /></>
  else if (Array.isArray(data.pages)) output = <Pages data={data} source={source} />
  else if (Array.isArray(data.parents) && rows(data.parents).some((parent) => Array.isArray(parent.child_chunks))) {
    output = <Chunks parents={rows(data.parents)} />
  } else if (Array.isArray(data.vector)) output = <><Vector vector={data.vector} dimensions={data.dimensions} /><StructuredData data={{ ...data, vector: undefined }} /></>
  else if (typeof data.answer === 'string') output = <><div className="wb-answer"><ReactMarkdown remarkPlugins={[remarkGfm]}>{data.answer}</ReactMarkdown></div><StructuredData data={{ ...data, answer: undefined }} /></>
  else if (typeof data.markdown === 'string') output = <div className="wb-answer"><ReactMarkdown remarkPlugins={[remarkGfm]}>{data.markdown}</ReactMarkdown></div>

  async function copyEvidence() {
    try {
      await navigator.clipboard.writeText(JSON.stringify(step?.data, null, 2))
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1500)
    } catch { setCopied(false) }
  }
  return <section className="wb-evidence" aria-label="Step evidence">
    <div className="wb-evidence-tabs">
      <div role="tablist" aria-label="Evidence views">
        {[['output', FileText, 'Output'], ['checks', Check, 'Checks'], ['code', Code2, 'Source code'], ['json', Braces, 'Raw JSON']].map(([key, Icon, title]) => {
          const Component = Icon as typeof FileText
          return <button type="button" role="tab" key={String(key)} aria-selected={tab === key} onClick={() => setTab(String(key))}>
            <Component size={14} />{String(title)}{key === 'checks' && step?.checks.length ? <span>{step.checks.length}</span> : null}
          </button>
        })}
      </div>
      {step && <button type="button" className="wb-icon-button" aria-label={copied ? 'Evidence copied' : 'Copy evidence'} onClick={() => void copyEvidence()}>
        {copied ? <Check size={14} /> : <Copy size={14} />}
      </button>}
    </div>
    <div role="tabpanel" className="wb-evidence-body" tabIndex={0}>
      {tab === 'code' ? <SourceCode file={file} />
        : !step ? empty
          : tab === 'json' ? <pre className="wb-json" tabIndex={0}>{JSON.stringify(step.data, null, 2)}</pre>
            : tab === 'checks' ? <div className="wb-checks">
              {step.checks.length ? step.checks.map((check) => <p key={check.label} data-pass={check.passed}>
                {check.passed ? <Check size={17} /> : <X size={17} />}<span>{check.label}</span><strong>{check.passed ? 'Pass' : 'Fail'}</strong>
              </p>) : <p className="wb-empty-inline">This step records observations for visual review. Its output has no automatic assertions.</p>}
            </div> : output}
    </div>
  </section>
}
