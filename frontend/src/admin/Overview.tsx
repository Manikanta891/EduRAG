import { useEffect, useState } from "react";
import { errorMessage, request } from "./api";

const countNames: Record<string, string> = {
  students: "Student profiles", faculty_directory: "Faculty", class_routines: "Class periods",
  exam_schedules: "Exam papers", seating_arrangements: "Seat assignments", published_documents: "Published documents",
  student_logins: "Student logins", active_student_sessions: "Active student sessions",
};

export function Overview({ revision, onChanged }: { revision: number; onChanged: () => void }) {
  const [data, setData] = useState<{ day: string; default_daily_limit: number; counts: Record<string, number>; activity: Record<string, number> }>();
  const [error, setError] = useState("");
  useEffect(() => {
    const abort = new AbortController();
    setError("");
    request<typeof data>("/api/admin/operations", { signal: abort.signal }).then(setData)
      .catch((cause) => { if (!abort.signal.aborted) setError(errorMessage(cause)); });
    return () => abort.abort();
  }, [revision]);
  return <section className="er-admin-stack">
    <div className="er-admin-page-head"><h2>Admin dashboard</h2><button type="button" onClick={onChanged}>Refresh dashboard</button></div>
    {error && <p role="alert" className="er-admin-error">{error}</p>}
    {data ? <>
      <p className="er-admin-scope-status">Configured campus date {data.day} · Default daily quota {data.default_daily_limit}</p>
      <section className="er-admin-panel" aria-label="Campus record counts">
        <dl className="er-admin-record-details">
          {Object.entries(data.counts).map(([key, count]) => <div key={key}><dt>{countNames[key] ?? key}</dt><dd>{count}</dd></div>)}
        </dl>
      </section>
      <section className="er-admin-panel" aria-label="Query and cache statistics"><h3>Query and cache activity</h3><p className="er-admin-hint">Totals from retained records, across all dates. Incomplete responses include interrupted attempts.</p>
        <dl className="er-admin-record-details">{Object.entries(data.activity).map(([key, count]) => <div key={key}><dt>{({ queries: "Recorded queries", cache_hits: "Cached query responses", average_latency_ms: "Average response time (ms)", cache_entries: "Unexpired cache entries", cache_reuses: "Cache entry reuses", incomplete_responses: "Incomplete responses", draft_schedules: "Draft schedules" } as Record<string, string>)[key] ?? key}</dt><dd>{Math.round(count)}</dd></div>)}</dl>
      </section>
      <section className="er-admin-panel"><h3>Manage your college data</h3><div className="er-admin-actions"><a href="/admin?view=students">Students</a><a href="/admin?view=schedules">Upload schedules</a><a href="/admin?view=notices">Notices</a><a href="/admin?view=database">Inspect database</a></div></section>
    </> : !error && <p role="status">Loading overview…</p>}
  </section>;
}
