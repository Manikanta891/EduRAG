export interface Checkpoint {
  title: string
  body: string
  source: string
}

export interface Lesson {
  id: string
  title: string
  description: string
  idea: string
  steps: Checkpoint[]
  inputs: string[]
  sample: string
  requires: string | null
}

export interface Chapter {
  id: string
  title: string
  color: string
  lessons: Lesson[]
}

export interface Catalog {
  groups: Chapter[]
  total: number
  samples: { name: string; description: string }[]
  providers: Record<string, boolean>
  table_fields: Record<string, string[]>
}

export interface StepResult extends Checkpoint {
  index: number
  status: string
  data: unknown
  duration_ms: number
  checks: { label: string; passed: boolean }[]
}

export interface WorkspaceDocument {
  document_id: string
  filename: string
  department: string
  is_corrigendum: boolean
}

export interface Workspace {
  id: string
  counts: Record<string, number>
  vectors: number
  bm25_entries: number
  embedding_cache: number
  documents: WorkspaceDocument[]
  students: { student_id: string; full_name: string; department: string; section: string }[]
  versions: { version_id: string; filename: string; state: string }[]
}

export interface RunSummary {
  id: string
  topic: string
  status: string
  created_at: string
  duration_ms: number
}

export interface Run extends RunSummary {
  steps: StepResult[]
  before: Workspace
  after: Workspace
  error: string | null
  input: { options: Record<string, unknown>; filename: string; source?: SourceInput | null }
}

export interface SourceInput {
  filename: string
  bytes: number
  sha256: string
  url: string
}

export interface BackendEvent {
  type: string
  data: unknown
}

export function record(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {}
}

export function rows(value: unknown): Record<string, unknown>[] {
  return Array.isArray(value) ? value.map(record) : []
}

export function display(value: unknown): string {
  if (value == null) return '—'
  if (typeof value === 'object') return JSON.stringify(value, null, 2)
  return String(value)
}
