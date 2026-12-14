import { type FormEvent, useEffect, useRef, useState } from "react";
import { ArrowLeft, Megaphone, RefreshCw, Upload } from "lucide-react";
import { errorMessage, formatDate, itemUrl, noticesUrl, request } from "./api";
import { ConfirmDialog } from "./ConfirmDialog";
import { RecordDetails } from "./Records";

interface Notice {
  document_id: string;
  title: string;
  department: string;
  section: string | null;
  semester: number | null;
  reference_number: string | null;
  effective_date: string | null;
  is_corrigendum: boolean;
  drive_url: string | null;
  published_at: string | null;
}

function noticeAudience(notice: Notice) {
  return notice.department === "ALL"
    ? "All departments"
    : [notice.department, notice.semester && `Semester ${notice.semester}`, notice.section && `Section ${notice.section}`].filter(Boolean).join(" · ");
}

export function Notices({ revision, onChanged }: { revision: number; onChanged: () => void }) {
  const [notices, setNotices] = useState<Notice[]>([]);
  const [confirmation, setConfirmation] = useState<Notice | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState("");
  const [listError, setListError] = useState("");
  const [actionError, setActionError] = useState("");
  const [message, setMessage] = useState("");
  const [uploadOpen, setUploadOpen] = useState(false);
  const [filter, setFilter] = useState("");
  const [preview, setPreview] = useState<Notice | null>(null);
  const [replacementId, setReplacementId] = useState("");
  const feedback = useRef<HTMLParagraphElement>(null);

  async function refreshNotices(signal?: AbortSignal) {
    setLoading(true);
    setListError("");
    try {
      const response = await request<{ notices: Notice[] }>(noticesUrl, { signal });
      if (!signal?.aborted) setNotices(response.notices);
      return response.notices;
    } catch (error) {
      if (!signal?.aborted) setListError(errorMessage(error));
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }

  useEffect(() => {
    const controller = new AbortController();
    void refreshNotices(controller.signal);
    return () => controller.abort();
  }, [revision]);

  useEffect(() => {
    if (actionError) feedback.current?.focus();
  }, [actionError]);

  function startAction(pending: string) {
    setBusy(pending);
    setActionError("");
    setMessage("");
  }

  async function publish(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || loading) return;
    const form = event.currentTarget;
    const data = new FormData(form);
    const file = data.get("file");
    const replacement = notices.find((notice) => notice.document_id === replacementId);
    const department = replacement?.department ?? (String(data.get("department")).trim().toUpperCase() || "ALL");
    const section = replacement ? replacement.section ?? "" : String(data.get("section")).trim().toUpperCase();
    const semester = replacement ? String(replacement.semester ?? "") : String(data.get("semester") ?? "");
    setMessage("");
    if (!(file instanceof File) || !file.size || file.size > 10 * 1024 * 1024) {
      setActionError("Choose a notice file between 1 byte and 10 MiB.");
      return;
    }
    if (department === "ALL" && (section || semester)) {
      setActionError("Enter the department when publishing a notice for a specific semester or section.");
      return;
    }
    data.set("department", department);
    data.set("drive_url", String(data.get("drive_url")).trim());
    if (section) data.set("section", section);
    else data.delete("section");
    if (semester) data.set("semester", semester);
    else data.delete("semester");
    for (const name of ["reference_number", "effective_date", "supersedes_doc_id"]) {
      if (!data.get(name)) data.delete(name);
    }

    startAction("Publishing notice…");
    try {
      await request<{ document_id: string; status: "published" }>(noticesUrl, { method: "POST", body: data });
      const title = String(data.get("title") ?? "").trim() || file.name;
      setMessage(`${title} was published.`);
      form.reset();
      setReplacementId("");
      setUploadOpen(false);
      onChanged();
    } catch (error) {
      setActionError(`Could not confirm publication of ${file.name}. ${errorMessage(error)} Check Published notices before retrying.`);
      await refreshNotices();
    } finally {
      setBusy("");
    }
  }

  async function remove(notice: Notice) {
    setConfirmation(null);
    startAction("Removing notice…");
    try {
      await request<void>(itemUrl(noticesUrl, notice.document_id), { method: "DELETE" });
      setNotices((current) => current.filter((item) => item.document_id !== notice.document_id));
      setMessage(`${notice.title} was removed.`);
      onChanged();
    } catch (error) {
      const current = await refreshNotices();
      if (current?.every((item) => item.document_id !== notice.document_id)) {
        setMessage(`${notice.title} is no longer in Published notices.`);
      } else {
        setActionError(`Could not remove ${notice.title}. ${errorMessage(error)} Refresh notices and try again.`);
      }
    } finally {
      setBusy("");
    }
  }

  const blocked = !!busy || loading;
  const displayed = notices.filter((notice) =>
    `${notice.title} ${notice.reference_number ?? ""} ${notice.department} ${notice.section ?? ""}`.toLowerCase().includes(filter.trim().toLowerCase()));

  return (
    <div className="er-admin-stack">
      {uploadOpen && <button type="button" className="er-admin-back" disabled={!!busy} onClick={() => { setActionError(""); setUploadOpen(false); }}>
        <ArrowLeft size={17} aria-hidden="true" /> Back to notices
      </button>}
      <div className="er-admin-page-head">
        <div><h2>{uploadOpen ? "Upload a notice" : "Notices"}</h2></div>
        {!uploadOpen && <button type="button" className="er-admin-primary"
          disabled={!!busy} onClick={() => { setActionError(""); setMessage(""); setReplacementId(""); setUploadOpen(true); }}>
          <Upload size={16} aria-hidden="true" /> Upload notice
        </button>}
      </div>
      {(busy || message) && <p role="status" className="er-admin-scope-status">{busy || message}</p>}
      {actionError && <p ref={feedback} tabIndex={-1} role="alert" className="er-admin-error">{actionError}</p>}
        {uploadOpen ? <section className="er-admin-panel er-admin-upload-panel" aria-labelledby="edurag-notice-upload">
          <h3 id="edurag-notice-upload">Notice file and audience</h3>
          <form onSubmit={(event) => void publish(event)}>
            <fieldset className="er-admin-form" disabled={blocked} aria-label="Notice upload">
              <label>
                Notice file
                <input name="file" type="file" accept=".pdf,.docx,.txt,.md,.png,.jpg,.jpeg" required />
              </label>
              <p className="er-admin-hint">PDF, Word, text, Markdown or image. Up to 10 MiB.</p>
              <label>
                Display title (optional)
                <input name="title" maxLength={255} placeholder="Defaults to the filename" />
              </label>
              <label>
                Official SRKR or Google Drive/Docs link (optional)
                <input name="drive_url" type="url" placeholder="https://drive.google.com/…" maxLength={2000} />
              </label>
              <div className="er-admin-fields">
                <label>Reference number (optional)
                  <input name="reference_number" maxLength={120} placeholder="SRKREC/COE/EXAM/2026/CORR-019" />
                </label>
                <label>Effective date (optional)
                  <input name="effective_date" type="date" />
                </label>
              </div>
              <label>Corrects a published notice (optional)
                <select name="supersedes_doc_id" value={replacementId} onChange={(event) => setReplacementId(event.target.value)}>
                  <option value="">New notice</option>
                  {notices.map((notice) => <option key={notice.document_id} value={notice.document_id}>
                    {notice.title} · {noticeAudience(notice)}
                  </option>)}
                </select>
              </label>
              {replacementId ? <p className="er-admin-hint">
                This corrigendum uses the previous notice’s audience. Publish revised timetables or seating separately in Schedules.
              </p> : (
              <div className="er-admin-fields">
                <label>
                  Department
                  <input name="department" placeholder="ALL" defaultValue="ALL" maxLength={50} />
                </label>
                <label>
                  Section (optional)
                  <input name="section" maxLength={20} />
                </label>
                <label>Semester (optional)
                  <input name="semester" type="number" min={1} max={8} />
                </label>
              </div>
              )}
              <div className="er-admin-actions">
                <button type="submit" className="er-admin-primary">
                  {busy === "Publishing notice…" ? busy : "Publish notice"}
                </button>
              </div>
            </fieldset>
          </form>
        </section> :
        <section className="er-admin-panel" aria-labelledby="edurag-published-notices">
          <div className="er-admin-panel-head">
            <h2 id="edurag-published-notices">Published notices</h2>
            <button type="button" disabled={blocked} onClick={() => void refreshNotices()}>
              <RefreshCw size={15} aria-hidden="true" /> Refresh notices
            </button>
          </div>
          <label>Search notices
            <input type="search" value={filter} onChange={(event) => setFilter(event.target.value)} />
          </label>
          {loading && <p role="status">Loading notices…</p>}
          {listError && <p role="alert" className="er-admin-error">Could not refresh notices. {listError} Use Refresh notices to try again.</p>}
          {!blocked && !listError && !displayed.length && <div className="er-admin-empty">
            <Megaphone size={22} aria-hidden="true" />
            <h3>{notices.length ? "No matching notices" : "No notices published yet"}</h3>
          </div>}
          {!!displayed.length && (
            <ul className="er-admin-list er-admin-bounded">
              {displayed.map((notice) => (
                <li key={notice.document_id} className="er-admin-version-row">
                  <div>
                  <h3>{notice.title}</h3>
                  {(notice.reference_number || notice.is_corrigendum) && <p className="er-admin-hint">
                    {[notice.is_corrigendum && "Corrigendum", notice.reference_number].filter(Boolean).join(" · ")}
                  </p>}
                  <p className="er-admin-hint">{noticeAudience(notice)}</p>
                  {notice.published_at && <p className="er-admin-hint">Published {formatDate(notice.published_at)}</p>}
                  </div>
                  <div className="er-admin-actions">
                    <button type="button" onClick={() => setPreview(notice)} aria-label={`View ${notice.title}`}>View notice</button>
                    {notice.drive_url && /^https:\/\//i.test(notice.drive_url) && (
                      <a href={notice.drive_url} aria-label={`Open source for ${notice.title}`}>Open source</a>
                    )}
                    <button
                      type="button"
                      className="er-admin-subtle-danger"
                      aria-label={`Remove notice: ${notice.title}`}
                      disabled={blocked}
                      onClick={() => setConfirmation(notice)}
                    >
                      Remove notice
                    </button>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </section>}
      {preview && <RecordDetails kind="documents" row={{
        document_id: preview.document_id,
        filename: preview.title,
        department: preview.department,
        section: preview.section,
        semester: preview.semester,
        reference_number: preview.reference_number,
        effective_date: preview.effective_date,
        drive_view_url: preview.drive_url,
      }} onClose={() => setPreview(null)} />}
      {confirmation && (
        <ConfirmDialog
          destructive
          title="Remove this notice?"
          confirmLabel="Confirm removal"
          onCancel={() => setConfirmation(null)}
          onConfirm={() => void remove(confirmation)}
        >
          <p><strong>{confirmation.title}</strong></p>
          <p>{noticeAudience(confirmation)}</p>
          <p>Students will lose access to this notice through EduRAG.</p>
        </ConfirmDialog>
      )}
    </div>
  );
}
