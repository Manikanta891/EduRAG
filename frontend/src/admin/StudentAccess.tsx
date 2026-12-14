import { useEffect, useState, type FormEvent } from "react";
import { request, errorMessage, itemUrl } from "./api";
import { RecordDialog } from "./Records";
import { ConfirmDialog } from "./ConfirmDialog";

const accessUrl = "/api/admin/student-access";

type AccessRow = {
  student_id: string; full_name: string; department: string; current_semester: number; section: string | null;
  has_login: boolean; used: number; daily_limit: number; limit_override: number | null; remaining: number; active_sessions: number;
};
type AccessResult = { day: string; default_limit: number; missing_logins: number; total: number; rows: AccessRow[] };
type Credential = { username: string; name: string; password: string };
type PendingAction = { action: "issue" | "reset-password" | "revoke-sessions"; row?: AccessRow };

function downloadCredentials(credentials: Credential[]) {
  const quote = (value: string) => `"${value.replaceAll('"', '""')}"`;
  const csv = ["username,name,password", ...credentials.map((row) =>
    [row.username, row.name, row.password].map(quote).join(","))].join("\r\n");
  const url = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = "student-credentials.csv";
  link.click();
  URL.revokeObjectURL(url);
}

export function StudentAccess({ revision, onChanged }: { revision: number; onChanged: () => void }) {
  const [result, setResult] = useState<AccessResult>();
  const [query, setQuery] = useState("");
  const [day, setDay] = useState("");
  const [page, setPage] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [pending, setPending] = useState<PendingAction>();
  const [quota, setQuota] = useState<AccessRow>();
  const [credentials, setCredentials] = useState<Credential[]>();
  const [actionError, setActionError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");
    const params = new URLSearchParams({ q: query, offset: String(page * 20), limit: "20" });
    if (day) params.set("day", day);
    request<AccessResult>(`${accessUrl}?${params}`, { signal: controller.signal })
      .then((data) => { if (!controller.signal.aborted) setResult(data); })
      .catch((cause) => { if (!controller.signal.aborted) setError(errorMessage(cause)); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [query, day, page, revision]);

  async function runAction(change: PendingAction) {
    if (busy) return;
    setBusy(true);
    setActionError("");
    setMessage("");
    try {
      const url = change.action === "issue" ? `${accessUrl}/issue`
        : `${itemUrl(accessUrl, change.row!.student_id)}/${change.action}`;
      const result = await request<{ credentials: Credential[] } | undefined>(url, {
        method: "POST", ...(change.action === "issue" ? { body: JSON.stringify(change.row ? { ids: [change.row.student_id] } : {}) } : {}),
      });
      setPending(undefined);
      if (result) {
        if (result.credentials.length) setCredentials(result.credentials);
        else setMessage("All imported students already have logins.");
      } else setMessage("Student sessions signed out.");
      onChanged();
    } catch (cause) {
      setActionError(errorMessage(cause));
    } finally {
      setBusy(false);
    }
  }

  async function saveQuota(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || !quota || !result) return;
    const data = new FormData(event.currentTarget);
    setBusy(true);
    setActionError("");
    try {
      await request(`${itemUrl(accessUrl, quota.student_id)}/quota`, {
        method: "PUT", body: JSON.stringify({
          day: result.day, used: Number(data.get("used")),
          limit_override: data.get("limit") ? Number(data.get("limit")) : null,
        }),
      });
      setQuota(undefined);
      setMessage("Daily quota saved.");
      onChanged();
    } catch (cause) {
      setActionError(errorMessage(cause));
    } finally {
      setBusy(false);
    }
  }

  return <div className="er-admin-stack">
    <div className="er-admin-page-head">
      <div><h2>Credentials & quotas</h2>
        <p className="er-admin-hint">Issue student logins and manage their daily query allowances.</p></div>
      <button type="button" className="er-admin-primary" disabled={loading || !result?.missing_logins || busy}
        onClick={() => { setActionError(""); setPending({ action: "issue" }); }}>
        Issue {result?.missing_logins ?? ""} missing logins
      </button>
    </div>
    <section className="er-admin-panel" aria-label="Student access">
      <div className="er-admin-fields">
        <label>Search students
          <input type="search" value={query} onChange={(event) => { setQuery(event.target.value); setPage(0); }} />
        </label>
        <label>Quota date
          <input type="date" value={day || result?.day || ""} onChange={(event) => { setDay(event.target.value); setPage(0); }} />
        </label>
      </div>
      <p className="er-admin-hint">Default allowance is {result?.default_limit ?? "…"} queries per student per day. Changes apply to the selected date.
        {result && <> Configured campus date is available under Overview.</>}</p>
      {loading && <p role="status">Loading student access…</p>}
      {error && <p role="alert" className="er-admin-error">{error}</p>}
      {message && <p role="status" className="er-admin-scope-status">{message}</p>}
      <div className="er-admin-actions">
        <button type="button" onClick={onChanged} disabled={loading || busy}>Refresh access</button>
        <button type="button" onClick={() => setPage(page - 1)} disabled={loading || page === 0}>Previous</button>
        <button type="button" onClick={() => setPage(page + 1)} disabled={loading || !result || (page + 1) * 20 >= result.total}>Next</button>
        {result && <span>{result.total} students</span>}
      </div>
      <div className="er-admin-table-scroll" role="region" aria-label="Student credentials and quotas" tabIndex={0}>
        <table><thead><tr>
          <th>Student</th><th>Group</th><th>Login</th><th>Sessions</th><th>Used</th><th>Limit</th><th>Remaining</th><th>Actions</th>
        </tr></thead><tbody>{result?.rows.map((row) => <tr key={row.student_id}>
          <td>{row.full_name}<br />{row.student_id}</td>
          <td>{row.department} · {row.current_semester} · {row.section || "—"}</td>
          <td>{row.has_login ? "Issued" : "Profile only"}</td><td>{row.active_sessions}</td>
          <td>{row.used}</td><td>{row.daily_limit}{row.limit_override !== null ? " (custom)" : ""}</td><td>{row.remaining}</td>
          <td><div className="er-admin-actions">
            <button type="button" disabled={loading || busy} onClick={() => {
              setActionError(""); setPending({ action: row.has_login ? "reset-password" : "issue", row });
            }}>{row.has_login ? "Reset password" : "Issue login"}</button>
            <button type="button" disabled={loading || busy} onClick={() => { setActionError(""); setQuota(row); }}>Edit quota</button>
            {!!row.active_sessions && <button type="button" disabled={loading || busy} onClick={() => {
              setActionError(""); setPending({ action: "revoke-sessions", row });
            }}>Sign out sessions</button>}
          </div></td>
        </tr>)}</tbody></table>
      </div>
      {!loading && result?.total === 0 && <p>No matching students.</p>}
    </section>
    {pending && <ConfirmDialog
      title={pending.action === "issue" ? "Issue student credentials?" : pending.action === "reset-password" ? "Reset student password?" : "Sign out student sessions?"}
      confirmLabel={busy ? "Working…" : pending.action === "issue" ? "Issue logins" : pending.action === "reset-password" ? "Reset password" : "Sign out"}
      busy={busy} onCancel={() => setPending(undefined)} onConfirm={() => void runAction(pending)}>
      <p>{pending.row ? `${pending.row.full_name} · ${pending.row.student_id}` : `${result?.missing_logins} students without logins.`}</p>
      <p>{pending.action === "revoke-sessions" ? "The student will need to sign in again."
        : pending.action === "reset-password" ? "This generates a new password and signs out the student's sessions."
          : "Download the generated credentials after issuance to share with each student."}</p>
      {actionError && <p role="alert" className="er-admin-error">{actionError}</p>}
    </ConfirmDialog>}
    {quota && result && <RecordDialog title="Edit daily quota" busy={busy} onClose={() => setQuota(undefined)}>
      <p>{quota.full_name} · {quota.student_id} · {result.day}</p>
      <form className="er-admin-form" onSubmit={(event) => void saveQuota(event)}>
        <label>Queries used
          <input type="number" name="used" defaultValue={quota.used} min={0} max={1000000} required disabled={busy} />
        </label>
        <label>Daily query limit
          <input type="number" name="limit" defaultValue={quota.limit_override ?? ""} min={0} max={10000}
            placeholder={String(result.default_limit)} disabled={busy} />
        </label>
        <p className="er-admin-hint">Leave the limit blank to use {result.default_limit}. Set used to 0 to reset usage. A limit of 0 blocks queries for this date.</p>
        {actionError && <p role="alert" className="er-admin-error">{actionError}</p>}
        <button type="submit" className="er-admin-primary" disabled={busy}>{busy ? "Saving…" : "Save quota"}</button>
      </form>
    </RecordDialog>}
    {credentials && <RecordDialog title="Generated student credentials" onClose={() => setCredentials(undefined)}>
      <p>Save these {credentials.length} credentials before closing. Passwords are displayed when generated and can be replaced with Reset password.</p>
      <button type="button" className="er-admin-primary" onClick={() => downloadCredentials(credentials)}>Download credentials CSV</button>
      <div className="er-admin-table-scroll">
        <table><thead><tr><th>Student</th><th>Username</th><th>Password</th></tr></thead><tbody>
          {credentials.map((row) => <tr key={row.username}><td>{row.name}</td><td>{row.username}</td><td><code>{row.password}</code></td></tr>)}
        </tbody></table>
      </div>
    </RecordDialog>}
  </div>;
}
