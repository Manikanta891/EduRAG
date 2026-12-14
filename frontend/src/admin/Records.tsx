import { type FormEvent, type ReactNode, useEffect, useId, useRef, useState } from "react";
import { Eye, Pencil, Plus, Trash2, Upload } from "lucide-react";
import { errorMessage, itemUrl, request } from "./api";
import { ConfirmDialog } from "./ConfirmDialog";
import { categories, displayValue, labelFor, recordTypes, type Field, type RecordData, type RecordKind } from "./recordTypes";

const pageSize = 20;
const recordsUrl = "/api/admin/records";
const documentsUrl = "/api/admin/documents";
const scheduleRecordsUrl = "/api/admin/schedule-records";

export function RecordDialog({ title, onClose, children, busy = false }: {
  title: string; onClose: () => void; children: ReactNode; busy?: boolean;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  useEffect(() => {
    const element = dialog.current;
    const trigger = document.activeElement;
    element?.showModal();
    return () => {
      element?.close();
      if (trigger instanceof HTMLElement && trigger.isConnected) trigger.focus();
    };
  }, []);
  return (
    <dialog ref={dialog} className="er-admin-dialog er-admin-record-dialog" aria-labelledby={titleId} onCancel={(event) => {
      event.preventDefault();
      if (!busy) onClose();
    }}>
      <div className="er-admin-panel-head">
        <h2 id={titleId}>{title}</h2>
        <button type="button" onClick={onClose} disabled={busy}>Close</button>
      </div>
      {children}
    </dialog>
  );
}

function Input({ field, value, readOnly }: { field: Field; value: RecordData[string]; readOnly: boolean }) {
  const { name, label, type = "text", optional, choices } = field;
  if (type === "checkbox") {
    return <label className="er-admin-checkbox"><input name={name} type="checkbox" defaultChecked={Boolean(value)} /> {label}</label>;
  }
  const text = String(value ?? "");
  return (
    <label>
      {label}
      {choices ? (
        <select name={name} aria-label={label} defaultValue={text} required={!optional} disabled={readOnly}>
          <option value="">Choose {label.toLowerCase()}</option>
          {text && !choices.includes(text) && <option value={text}>{labelFor(text)}</option>}
          {choices.map((choice) => <option key={choice} value={choice}>{labelFor(choice)}</option>)}
        </select>
      ) : (
        <input name={name} type={type} defaultValue={text} required={!optional} readOnly={readOnly}
          min={type === "number" ? 1 : undefined} max={type === "number" ? 8 : undefined}
          maxLength={type === "url" ? 2000 : 255} />
      )}
    </label>
  );
}

function RecordEditor({ kind, row, onClose, onSaved }: {
  kind: RecordKind; row: RecordData | null; onClose: () => void; onSaved: (draftId?: string) => void;
}) {
  const type = recordTypes[kind];
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const id = row && String(row[type.key]);
  const defaults: RecordData = kind === "students" ? { college_id: "MAIN_CAMPUS" }
    : kind === "faculty" ? { is_active: true }
      : kind === "documents" ? { department: "ALL" } : {};
  const initial = row ?? defaults;
  const scopeFields = ["department", "semester", type.audience];

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving) return;
    const form = new FormData(event.currentTarget);
    setSaving(true);
    setError("");
    try {
      if (kind === "documents") {
        form.set("title", String(form.get("filename") ?? ""));
        form.set("category", String(initial.category ?? form.get("category") ?? ""));
        form.set("drive_url", String(form.get("drive_view_url") ?? ""));
        if (!(form.get("file") as File)?.size) form.delete("file");
        if (!form.get("semester")) form.delete("semester");
        if (!["R20", "R23"].includes(String(form.get("academic_scheme")))) form.delete("academic_scheme");
        await request(id ? itemUrl(documentsUrl, id) : documentsUrl, { method: id ? "PUT" : "POST", body: form });
      } else if (type.schedule) {
        const value = (key: string) => String(form.get(key) ?? "").trim();
        const payload = {
          department: value("department"),
          semester: Number(value("semester")),
          audience: value(type.audience!),
          record_id: id ? Number(id) : null,
          row: Object.fromEntries(type.fields.filter(({ name }) => !scopeFields.includes(name))
            .map(({ name }) => [name, value(name) || null])),
        };
        const draft = await request<{ version_id: string }>(itemUrl(scheduleRecordsUrl, kind), {
          method: "POST", body: JSON.stringify(payload),
        });
        onSaved(draft.version_id);
        return;
      } else {
        const payload = Object.fromEntries(type.fields.map(({ name, type, optional }) => {
          const value = String(form.get(name) ?? "").trim();
          return [name, type === "checkbox" ? form.has(name) : type === "number" ? Number(value) : optional && !value ? null : value];
        }));
        const url = itemUrl(recordsUrl, kind);
        await request(id ? itemUrl(url, id) : url, { method: id ? "PUT" : "POST", body: JSON.stringify(payload) });
      }
      onSaved();
    } catch (cause) {
      setError(errorMessage(cause));
    } finally {
      setSaving(false);
    }
  }

  return (
    <RecordDialog title={`${row ? "Edit" : "Add"} ${type.singular}`} onClose={onClose} busy={saving}>
      <form onSubmit={(event) => void save(event)}>
        <fieldset className="er-admin-form" disabled={saving}>
          <div className="er-admin-fields">
            {type.fields.map((field) => {
              const value = initial[field.name];
              const readOnly = !!row && (field.name === type.key ||
                (type.schedule && scopeFields.includes(field.name)) || field.name === "category");
              return <Input key={field.name} field={field}
                value={field.type === "url" && typeof value === "string" && !value.startsWith("https://") ? null : value}
                readOnly={readOnly} />;
            })}
          </div>
          {kind === "documents" && <label>
            {row ? "Replacement file (optional)" : "Document file"}
            <input name="file" type="file" accept=".txt,.md,.pdf,.docx" required={!row} />
          </label>}
          {type.schedule && <p className="er-admin-hint">The change becomes a draft. Publish it from the schedule review to make it live.</p>}
          {kind === "students" && !row && <p className="er-admin-hint">Creating a profile adds the student to the roster. Login credentials are issued separately.</p>}
          {error && <p className="er-admin-error" role="alert">{error}</p>}
          <div className="er-admin-actions">
            <button className="er-admin-primary" type="submit">{saving ? "Saving…" : type.schedule ? "Review draft" : "Save record"}</button>
          </div>
        </fieldset>
      </form>
    </RecordDialog>
  );
}

type DocumentPreview = { text: string; truncated: boolean };

function ImportDirectory({ kind, onClose, onImported }: {
  kind: "students" | "faculty"; onClose: () => void; onImported: (count: number) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const body = new FormData(event.currentTarget);
    setBusy(true);
    setError("");
    try {
      const result = await request<{ imported: number }>(itemUrl("/api/admin/record-imports", kind), { method: "POST", body });
      onImported(result.imported);
    } catch (cause) {
      setError(errorMessage(cause));
    } finally {
      setBusy(false);
    }
  }
  return (
    <RecordDialog title={`Import ${recordTypes[kind].title.toLowerCase()}`} onClose={onClose} busy={busy}>
      <form onSubmit={(event) => void upload(event)}>
        <fieldset className="er-admin-form" disabled={busy}>
          <label>Directory CSV<input name="file" type="file" accept=".csv" required /></label>
          <p className="er-admin-hint">Use your SRKR spreadsheet headings or the EduRAG upload template. Up to 2,000 new records.</p>
          {error && <p className="er-admin-error" role="alert">{error}</p>}
          <div className="er-admin-actions">
            <button type="submit" className="er-admin-primary">{busy ? "Importing…" : "Import CSV"}</button>
          </div>
        </fieldset>
      </form>
    </RecordDialog>
  );
}

export function RecordDetails({ row, kind, onClose }: { row: RecordData; kind: RecordKind; onClose: () => void }) {
  const [preview, setPreview] = useState<DocumentPreview>();
  const [error, setError] = useState("");
  const id = row[recordTypes[kind].key];
  useEffect(() => {
    if (kind !== "documents") return;
    const abort = new AbortController();
    request<DocumentPreview>(itemUrl(documentsUrl, String(id)), { signal: abort.signal })
      .then(setPreview, (cause) => { if (!abort.signal.aborted) setError(errorMessage(cause)); });
    return () => abort.abort();
  }, [kind, id]);
  return (
    <RecordDialog title={String(row.full_name ?? row.filename ?? row.course_code ?? id)} onClose={onClose}>
      <dl className="er-admin-record-details">
        {Object.entries(row).map(([key, value]) => <div key={key}>
          <dt>{labelFor(key)}</dt>
          <dd>{key === "drive_view_url" && typeof value === "string" && value.startsWith("https://")
            ? <a href={value} target="_blank" rel="noreferrer">Open official source</a> : displayValue(key, value)}</dd>
        </div>)}
      </dl>
      {kind === "documents" && (
        <section aria-label="Indexed content" className="er-admin-document-preview">
          <h3>Indexed content</h3>
          {error ? <p className="er-admin-error" role="alert">{error}</p>
            : !preview ? <p role="status">Loading indexed content…</p>
              : <><p className="er-admin-document-text">{preview.text || "No indexed text is available for this document."}</p>
                {preview.truncated && <p className="er-admin-hint">Showing the first 20 indexed sections.</p>}</>}
        </section>
      )}
    </RecordDialog>
  );
}

const compactColumns: Record<RecordKind, string[]> = {
  students: ["student_id", "full_name"], faculty: ["faculty_id", "full_name"],
  seating_arrangements: ["student_id", "hall_room_number"], exam_schedules: ["course_code", "exam_date"],
  class_routines: ["course_code", "day_of_week"], documents: ["filename", "category"],
};

function recordName(kind: RecordKind, row: RecordData) {
  if (kind === "seating_arrangements") return `${row.student_id}, ${row.course_code}, ${row.exam_date}`;
  if (kind === "class_routines") return `${row.course_code}, ${row.day_of_week}, ${row.period_slot}`;
  if (kind === "exam_schedules") return `${row.course_code}, ${row.exam_date}, ${row.session_timing}`;
  return String(row.full_name ?? row.filename ?? row[recordTypes[kind].key]);
}

const deleteDetails: Partial<Record<RecordKind, string>> = {
  students: "Permanently deletes the profile, any student login and active sessions, and the student's chat history.",
  faculty: "Permanently deletes this faculty member from the directory.",
  documents: "Permanently deletes this copy from EduRAG and removes it from student search. An external source file stays in its original location.",
};

export function Records({ kind, onScheduleDraft, revision, onChanged }: {
  kind: RecordKind; onScheduleDraft: (id: string) => void; revision: number; onChanged: () => void;
}) {
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(0);
  const [result, setResult] = useState<{ total: number; rows: RecordData[] }>();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [editor, setEditor] = useState<{ row: RecordData | null }>();
  const [directoryImport, setDirectoryImport] = useState<"students" | "faculty">();
  const [detail, setDetail] = useState<RecordData>();
  const [removal, setRemoval] = useState<RecordData>();
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [confirmSelection, setConfirmSelection] = useState(false);
  const selectPage = useRef<HTMLInputElement>(null);
  const [removing, setRemoving] = useState(false);
  const [removalError, setRemovalError] = useState("");
  const type = recordTypes[kind];
  const isDirectory = kind === "students" || kind === "faculty";
  const pageIds = result?.rows.map((row) => String(row[type.key])) ?? [];
  const allPageSelected = pageIds.length > 0 && pageIds.every((id) => selected.has(id));
  const somePageSelected = !allPageSelected && pageIds.some((id) => selected.has(id));
  const offset = page * pageSize;
  const columnClass = (key: string) => compactColumns[kind].includes(key) ? undefined : "er-admin-wide-column";

  useEffect(() => {
    const abort = new AbortController();
    setLoading(true);
    setError("");
    const params = new URLSearchParams({ q: query, limit: String(pageSize), offset: String(offset) });
    request<{ total: number; rows: RecordData[] }>(`${itemUrl(recordsUrl, kind)}?${params}`, { signal: abort.signal })
      .then((next) => {
        if (abort.signal.aborted) return;
        if (offset && offset >= next.total) setPage(Math.max(0, Math.ceil(next.total / pageSize) - 1));
        else setResult(next);
      })
      .catch((cause) => { if (!abort.signal.aborted) setError(errorMessage(cause)); })
      .finally(() => { if (!abort.signal.aborted) setLoading(false); });
    return () => abort.abort();
  }, [kind, query, offset, revision]);

  useEffect(() => {
    if (selectPage.current) selectPage.current.indeterminate = somePageSelected;
  }, [somePageSelected, loading]);

  function toggleSelection(ids: string[], checked: boolean) {
    setSelected((current) => {
      const next = new Set(current);
      for (const id of ids) {
        if (checked) next.add(id);
        else next.delete(id);
      }
      return next;
    });
  }

  async function deleteSelection() {
    if (removing) return;
    setRemoving(true);
    setRemovalError("");
    setMessage("");
    try {
      const { deleted } = await request<{ deleted: number }>(itemUrl("/api/admin/record-deletions", kind), {
        method: "POST", body: JSON.stringify({ ids: [...selected] }),
      });
      setSelected(new Set());
      setConfirmSelection(false);
      setMessage(`Deleted ${deleted} ${deleted === 1 ? type.singular : type.title.toLowerCase()}.`);
      onChanged();
    } catch (error) {
      setRemovalError(errorMessage(error));
    } finally {
      setRemoving(false);
    }
  }

  async function deleteRecord(row: RecordData) {
    if (removing) return;
    setRemoving(true);
    setRemovalError("");
    setMessage("");
    const id = String(row[type.key]);
    try {
      if (type.audience) {
        const draft = await request<{ version_id: string }>(`${itemUrl(itemUrl(scheduleRecordsUrl, kind), id)}/remove`, {
          method: "POST",
          body: JSON.stringify({ department: row.department, semester: row.semester, audience: row[type.audience] }),
        });
        setRemoval(undefined);
        onScheduleDraft(draft.version_id);
      } else {
        const url = kind === "documents" ? documentsUrl : itemUrl(recordsUrl, kind);
        await request<void>(itemUrl(url, id), { method: "DELETE" });
        setRemoval(undefined);
        toggleSelection([id], false);
        setMessage(`${recordName(kind, row)} was deleted.`);
        onChanged();
      }
    } catch (error) {
      setRemovalError(errorMessage(error));
    } finally {
      setRemoving(false);
    }
  }

  return (
    <section className="er-admin-stack er-admin-records" aria-labelledby="edurag-records-heading">
      <div className="er-admin-page-head">
        <div>
          <h2 id="edurag-records-heading">{type.title}</h2>
          {type.schedule && <p className="er-admin-hint">Live records. Changes open a draft for review.</p>}
        </div>
        <div className="er-admin-actions">
          {(kind === "students" || kind === "faculty") && (
            <button type="button" onClick={() => setDirectoryImport(kind)}><Upload size={16} aria-hidden="true" /> Import CSV</button>
          )}
          <button type="button" className="er-admin-primary" onClick={() => setEditor({ row: null })}>
            <Plus size={17} aria-hidden="true" /> Add {type.singular}
          </button>
        </div>
      </div>
      <div className="er-admin-panel er-admin-record-panel">
      <div className="er-admin-record-toolbar">
        <label>Search {type.title.toLowerCase()}
          <input type="search" maxLength={120} value={query} onChange={(event) => {
            setPage(0);
            setQuery(event.target.value);
          }} />
        </label>
        <button type="button" disabled={loading} onClick={onChanged}>Refresh records</button>
      </div>
      {message && <p role="status" className="er-admin-scope-status">{message}</p>}
      {error && <p className="er-admin-error" role="alert">{error}</p>}
      {isDirectory && selected.size > 0 && <div className="er-admin-actions">
        <span role="status">{selected.size} selected</span>
        <button type="button" onClick={() => setSelected(new Set())}>Clear selection</button>
        <button type="button" className="er-admin-subtle-danger" disabled={selected.size > 2000}
          onClick={() => { setRemovalError(""); setConfirmSelection(true); }}>Delete selected</button>
        {selected.size > 2000 && <p className="er-admin-hint">Select up to 2,000 records per deletion.</p>}
      </div>}
      <div className="er-admin-pagination">
        {result?.total ? <p className="er-admin-hint" role="status">
          {loading ? "Loading records…" : `${offset + 1}–${offset + result.rows.length} of ${result.total} records`}
        </p> : loading && <p className="er-admin-hint" role="status">Loading records…</p>}
        {(result?.total ?? 0) > pageSize && <div className="er-admin-actions">
          <button type="button" disabled={loading || page === 0} onClick={() => setPage(page - 1)}>Previous</button>
          <button type="button" disabled={loading || offset + pageSize >= (result?.total ?? 0)} onClick={() => setPage(page + 1)}>Next</button>
        </div>}
      </div>
      {result?.rows.length ? (
        <div className="er-admin-table-scroll er-admin-record-table" role="region" aria-label={`${type.title} records`} tabIndex={0} aria-busy={loading}>
          <table>
            <thead><tr>
              {isDirectory && <th scope="col"><input type="checkbox" ref={selectPage} checked={allPageSelected} disabled={loading}
                aria-label="Select all records on this page" onChange={(event) => toggleSelection(pageIds, event.target.checked)} /></th>}
              {type.columns.map((key) => <th scope="col" key={key} className={columnClass(key)}>{labelFor(key)}</th>)}<th scope="col">Actions</th>
            </tr></thead>
            <tbody>{result.rows.map((row) => {
              const id = String(row[type.key]);
              const name = recordName(kind, row);
              const canEdit = kind !== "documents" || categories.includes(String(row.category).toLowerCase());
              return <tr key={id}>
                {isDirectory && <td><input type="checkbox" checked={selected.has(id)} disabled={loading}
                  aria-label={`Select ${name} (${id})`} onChange={(event) => toggleSelection([id], event.target.checked)} /></td>}
                {type.columns.map((key) => <td key={key} className={columnClass(key)}>{displayValue(key, row[key])}</td>)}
                <td><div className="er-admin-row-actions">
                  <button type="button" aria-label={`View ${name}`} onClick={() => setDetail(row)}>
                    <Eye size={16} aria-hidden="true" /> <span>View</span>
                  </button>
                  {canEdit && <button type="button" aria-label={`Edit ${name}`} onClick={() => setEditor({ row })}>
                    <Pencil size={15} aria-hidden="true" /> <span>Edit</span>
                  </button>}
                  {canEdit && <button type="button" className="er-admin-subtle-danger"
                    aria-label={`${type.schedule ? "Remove" : "Delete"} ${name}`}
                    onClick={() => { setRemovalError(""); setRemoval(row); }}>
                    <Trash2 size={15} aria-hidden="true" /> <span>{type.schedule ? "Remove" : "Delete"}</span>
                  </button>}
                </div></td>
              </tr>;
            })}</tbody>
          </table>
        </div>
      ) : !loading && !error && (
        <div className="er-admin-empty">
          <h3>{query.trim() ? "No matching records" : `No ${type.title.toLowerCase()} yet`}</h3>
          {query.trim() && <button type="button" onClick={() => { setQuery(""); setPage(0); }}>Clear search</button>}
        </div>
      )}
      </div>
      {confirmSelection && <ConfirmDialog
        title={`Delete ${selected.size} selected ${selected.size === 1 ? type.singular : type.title.toLowerCase()}?`}
        confirmLabel={removing ? "Deleting…" : "Delete permanently"}
        destructive busy={removing} onCancel={() => setConfirmSelection(false)} onConfirm={() => void deleteSelection()}>
        <p>{kind === "students" ? "Deletes the selected profiles, their EduRAG logins and chat histories." : "Deletes the selected profiles from the faculty directory."}</p>
        {removalError && <p role="alert" className="er-admin-error">{removalError} The selection was kept.</p>}
      </ConfirmDialog>}
      {removal && <ConfirmDialog
        title={`${type.schedule ? "Remove" : "Delete"} this ${type.singular}?`}
        confirmLabel={removing ? "Working…" : type.schedule ? "Review removal" : "Delete permanently"}
        destructive busy={removing} onCancel={() => setRemoval(undefined)} onConfirm={() => void deleteRecord(removal)}>
        <p><strong>{recordName(kind, removal)}</strong></p>
        <p>{[removal[type.key], removal.department, (removal.current_semester ?? removal.semester)
          && `Semester ${removal.current_semester ?? removal.semester}`, type.audience && removal[type.audience]]
          .filter(Boolean).join(" · ")}</p>
        <p>{type.schedule ? "Review and publish the updated schedule to remove this row from the student view." : deleteDetails[kind]}</p>
        {removalError && <p role="alert" className="er-admin-error">{removalError}</p>}
      </ConfirmDialog>}
      {detail && <RecordDetails kind={kind} row={detail} onClose={() => setDetail(undefined)} />}
      {directoryImport && <ImportDirectory kind={directoryImport} onClose={() => setDirectoryImport(undefined)}
        onImported={(count) => {
          setDirectoryImport(undefined);
          setPage(0);
          setQuery("");
          setMessage(`Imported ${count} records.`);
          onChanged();
        }} />}
      {editor && <RecordEditor kind={kind} row={editor.row} onClose={() => setEditor(undefined)}
        onSaved={(draftId) => {
          setEditor(undefined);
          if (draftId) onScheduleDraft(draftId);
          else {
            setMessage("Record saved.");
            onChanged();
          }
        }} />}
    </section>
  );
}
