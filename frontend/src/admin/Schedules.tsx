import { useCallback, useEffect, useRef, useState } from "react";
import { ArrowLeft, CalendarDays, RefreshCw, Upload } from "lucide-react";
import { errorMessage, formatDate, itemUrl, request, schedulesUrl } from "./api";
import { ConfirmDialog } from "./ConfirmDialog";
import { ScheduleUpload } from "./ScheduleUpload";
import {
  liveVersion, sameScope, scheduleFields, scopeLabel,
  type DraftResponse, type ScheduleReview, type ScheduleScope, type ScheduleVersion,
} from "./scheduleTypes";

const pageSize = 25;
const stateLabels = { draft: "Ready for review", published: "Published", superseded: "Earlier publication" };
type Change = { action: "publish" | "restore" | "remove"; version: ScheduleVersion };

function ReviewRows({ review }: { review: ScheduleReview }) {
  const [page, setPage] = useState(0);
  const start = page * pageSize;
  const end = Math.min(start + pageSize, review.rows.length);
  const columns = [...new Set(review.rows.flatMap(Object.keys))];
  const labels = new Map(scheduleFields(review.kind).map(([field, definition]) => [field, definition.label]));

  return (
    <>
      {!!review.warnings?.length && (
        <div className="er-admin-warning">
          <h3>Warnings</h3>
          <ul>{review.warnings.map((warning, index) => <li key={index}>{warning}</li>)}</ul>
        </div>
      )}
      {start === end ? <p>No rows in this version.</p> : (
        <>
          <div className="er-admin-table-scroll" role="region" aria-label="Parsed schedule rows" tabIndex={0}>
            <table>
              <caption className="er-admin-sr-only">Parsed schedule rows for {review.filename}</caption>
              <thead>
                <tr>{columns.map((key) => <th scope="col" key={key}>{labels.get(key) ?? key.replaceAll("_", " ")}</th>)}</tr>
              </thead>
              <tbody>
                {review.rows.slice(start, end).map((row, index) => (
                  <tr key={start + index}>
                    {columns.map((key) => <td key={key}>{row[key] == null ? "—" : String(row[key])}</td>)}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="er-admin-pagination">
            <p role="status" className="er-admin-hint">Rows {start + 1}–{end} of {review.rows.length}</p>
            {review.rows.length > pageSize && (
              <div className="er-admin-actions">
                <button type="button" onClick={() => setPage(page - 1)} disabled={page === 0}>Previous rows</button>
                <button type="button" onClick={() => setPage(page + 1)} disabled={end === review.rows.length}>Next rows</button>
              </div>
            )}
          </div>
        </>
      )}
    </>
  );
}

export function Schedules({ draftId, onPublished }: { draftId?: string; onPublished: () => void }) {
  const [versions, setVersions] = useState<ScheduleVersion[]>([]);
  const [review, setReview] = useState<ScheduleReview | null>(null);
  const [confirmation, setConfirmation] = useState<Change | null>(null);
  const [busy, setBusy] = useState("");
  const [loading, setLoading] = useState(true);
  const [listError, setListError] = useState("");
  const [actionError, setActionError] = useState("");
  const [notice, setNotice] = useState("");
  const [affectedScope, setAffectedScope] = useState<ScheduleScope | null>(null);
  const [openedReview, setOpenedReview] = useState(0);
  const [view, setView] = useState<"versions" | "upload" | "review">("versions");
  const [uploadVisited, setUploadVisited] = useState(false);
  const [versionFilter, setVersionFilter] = useState("all");
  const [versionQuery, setVersionQuery] = useState("");
  const [versionPage, setVersionPage] = useState(0);
  const reviewHeading = useRef<HTMLHeadingElement>(null);
  const errorFeedback = useRef<HTMLParagraphElement>(null);

  const refreshVersions = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    setListError("");
    try {
      const items = await request<ScheduleVersion[]>(schedulesUrl, { signal });
      if (!signal?.aborted) setVersions(items);
    } catch (error) {
      if (!signal?.aborted) setListError(errorMessage(error));
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void refreshVersions(controller.signal);
    return () => controller.abort();
  }, [refreshVersions]);

  useEffect(() => {
    if (openedReview) reviewHeading.current?.focus();
  }, [openedReview]);

  useEffect(() => {
    if (actionError) errorFeedback.current?.focus();
  }, [actionError]);

  function startAction(message: string, scope: ScheduleScope | null = null) {
    setBusy(message);
    setActionError("");
    setNotice("");
    setAffectedScope(scope);
  }

  async function upload(form: FormData, scope: ScheduleScope, filename: string) {
    startAction("Preparing schedule preview…", scope);
    try {
      const draft = await request<DraftResponse>(schedulesUrl, { method: "POST", body: form });
      const prepared: ScheduleReview = {
        ...scope,
        filename,
        version_id: draft.version_id,
        state: draft.status,
        parent_version: draft.replaces,
        rows: draft.rows,
        warnings: draft.warnings,
      };
      setReview(prepared);
      setView("review");
      setOpenedReview((count) => count + 1);
    } catch (error) {
      setActionError(`Could not prepare the schedule. ${errorMessage(error)} Check the file, scope and column mapping before trying again.`);
    } finally {
      await refreshVersions();
      setBusy("");
    }
  }

  const openReview = useCallback(async (versionId: string, scope?: ScheduleScope) => {
    setBusy("Loading schedule preview…");
    setActionError("");
    setNotice("");
    try {
      const preview = await request<ScheduleReview>(itemUrl(schedulesUrl, versionId));
      setAffectedScope(preview);
      setReview((previous) => ({
        ...preview,
        warnings: preview.warnings ?? (previous?.version_id === preview.version_id ? previous.warnings : undefined),
      }));
      setVersions((items) => items.some((item) => item.version_id === versionId)
        ? items.map((item) => item.version_id === versionId ? preview : item) : [preview, ...items]);
      setView("review");
      setOpenedReview((count) => count + 1);
    } catch (error) {
      setAffectedScope(scope ?? null);
      setActionError(`Could not open this version. ${errorMessage(error)} Refresh versions and try again.`);
      await refreshVersions();
    } finally {
      setBusy("");
    }
  }, [refreshVersions]);

  useEffect(() => {
    if (draftId) {
      void openReview(draftId);
      void refreshVersions();
    }
  }, [draftId, openReview, refreshVersions]);

  async function commit(change: Change) {
    const restoring = change.action === "restore";
    const removing = change.action === "remove";
    setConfirmation(null);
    startAction(removing ? "Preparing removal draft…" : restoring ? "Restoring schedule…" : "Publishing schedule…", change.version);
    try {
      const url = `${itemUrl(schedulesUrl, change.version.version_id)}/${change.action}`;
      if (removing) {
        const draft = await request<DraftResponse>(url, { method: "POST" });
        await openReview(draft.version_id, change.version);
        return;
      }
      const version = await request<ScheduleReview>(
        url,
        { method: "POST" },
      );
      setVersions((items) => [
        version,
        ...items.filter((item) => item.version_id !== version.version_id).map<ScheduleVersion>((item) =>
          item.state === "published" && sameScope(item, version) ? { ...item, state: "superseded" } : item,
        ),
      ]);
      setReview((previous) => previous?.version_id === version.version_id ? { ...previous, ...version } : previous);
      setNotice(version.rows.length === 0
        ? "There are now no live rows for this scope."
        : `${version.filename} was ${restoring ? "restored" : "published"}.`);
      onPublished();
    } catch (error) {
      const action = removing ? "prepare removal of" : restoring ? "restore" : "publish";
      setActionError(`Could not ${action} the schedule. ${errorMessage(error)}`);
    } finally {
      await refreshVersions();
      setBusy("");
    }
  }

  const filtered = versions.filter((version) => (versionFilter === "all" || version.state === versionFilter) &&
    `${version.filename} ${scopeLabel(version)} ${version.version_id}`.toLowerCase().includes(versionQuery.trim().toLowerCase()));
  const versionsPerPage = 8;
  const page = Math.min(versionPage, Math.max(0, Math.ceil(filtered.length / versionsPerPage) - 1));
  const displayed = filtered.slice(page * versionsPerPage, (page + 1) * versionsPerPage);
  const currentReview = review && (versions.find((version) => version.version_id === review.version_id) ?? review);
  const reviewLive = currentReview ? liveVersion(versions, currentReview) : undefined;
  const staleDraft = currentReview?.state === "draft" && !loading && !listError &&
    !!reviewLive && currentReview.parent_version !== reviewLive.version_id;
  const affectedVersion = affectedScope ? liveVersion(versions, affectedScope) : undefined;
  const hasLiveRows = (version?: ScheduleVersion) => !!version && version.row_count !== 0;
  const blocked = !!busy || loading;
  const uploading = busy === "Preparing schedule preview…";

  function changeView(next: "versions" | "upload") {
    setActionError("");
    setNotice("");
    setView(next);
    if (next === "upload") setUploadVisited(true);
    window.scrollTo(0, 0);
  }

  return (
    <div className="er-admin-stack">
      {view !== "versions" && <button type="button" className="er-admin-back" disabled={!!busy}
        onClick={() => changeView("versions")}><ArrowLeft size={17} aria-hidden="true" /> Back to versions</button>}
      <div className="er-admin-page-head">
        <div>
          <h2>{view === "versions" ? "Schedules" : view === "upload" ? "Upload a schedule"
            : currentReview?.state === "published" ? "Published schedule"
              : currentReview?.state === "superseded" ? "Earlier publication" : "Review changes"}</h2>
          {view === "versions" && <p className="er-admin-hint">Publish class timetables, exam timetables and seating assignments.</p>}
        </div>
        {view !== "upload" && <button type="button" className={view === "versions" ? "er-admin-primary" : undefined}
          disabled={!!busy} onClick={() => changeView("upload")}><Upload size={16} aria-hidden="true" /> Upload schedule</button>}
      </div>
      {(view === "upload" || (view === "review" && currentReview?.state === "draft")) && <ol className="er-admin-steps" aria-label="Schedule publishing steps">
        <li data-state={view === "upload" ? "current" : "done"} aria-current={view === "upload" ? "step" : undefined}>Upload</li>
        <li data-state={view === "review" ? "current" : undefined}
          aria-current={view === "review" ? "step" : undefined}>Review</li>
        <li>Publish</li>
      </ol>}
      {(busy || notice) && <p role="status" className="er-admin-scope-status">{busy || notice}</p>}
      {actionError && <p role="alert" ref={errorFeedback} tabIndex={-1} className="er-admin-error">{actionError}</p>}
      {uploadVisited && <div hidden={view !== "upload"}>
        <ScheduleUpload blocked={blocked} uploading={uploading} onUpload={(...args) => void upload(...args)} />
      </div>}
      {view === "review" && review && currentReview && (
            <section className="er-admin-panel" aria-labelledby="edurag-schedule-review">
              <div className="er-admin-review-head">
                <div>
                  <h3 id="edurag-schedule-review" ref={reviewHeading} tabIndex={-1}>{review.filename}</h3>
                  <p className="er-admin-hint">{scopeLabel(review)} · {review.rows.length} rows</p>
                </div>
                <div className="er-admin-actions">
                  <span className="er-admin-state" data-state={currentReview.state}>{stateLabels[currentReview.state]}</span>
                  {currentReview.state === "draft" && <button type="button" className={review.rows.length ? "er-admin-primary" : "er-admin-danger"}
                    disabled={blocked || staleDraft} onClick={() => setConfirmation({ action: "publish", version: currentReview })}>
                    {review.rows.length ? "Publish schedule" : "Publish removal"}
                  </button>}
                  {currentReview.state === "published" && review.rows.length > 0 && (
                    <button type="button" className="er-admin-subtle-danger" disabled={blocked}
                      onClick={() => setConfirmation({ action: "remove", version: currentReview })}>Remove live schedule</button>
                  )}
                  {currentReview.state === "superseded" && <button type="button" disabled={blocked}
                    onClick={() => setConfirmation({ action: "restore", version: currentReview })}>Restore version</button>}
                </div>
              </div>
              <p role="status" className="er-admin-scope-status">
                {loading ? "Checking the live version…" : listError ? "Live version could not be checked."
                  : reviewLive && hasLiveRows(reviewLive) ? <>Currently live: <strong>{reviewLive.filename}</strong></>
                    : "No schedule rows are live for this scope."}
              </p>
              {staleDraft && (
                <p className="er-admin-warning">The live version changed after this draft was created. Start a new draft from the current data.</p>
              )}
              {currentReview.state === "draft" && !review.rows.length && (
                <p className="er-admin-warning">Publishing removes all live rows for this scope from the student view. The previous version remains in Schedule versions.</p>
              )}
              {currentReview.state === "draft" && review.rows.length > 0 && (
                <p className="er-admin-hint">Publishing makes these {review.rows.length} rows visible to students in this group and replaces their current schedule.</p>
              )}
              <ReviewRows key={openedReview} review={review} />
            </section>
      )}
      {view === "versions" && <>
          {(notice || actionError) && affectedVersion && <p role="status" className="er-admin-scope-status">
            {hasLiveRows(affectedVersion) ? <>Currently live: <strong>{affectedVersion.filename}</strong></>
              : "No schedule rows are live for this scope."}
          </p>}
          <section className="er-admin-panel" aria-labelledby="edurag-version-history">
            <div className="er-admin-panel-head">
              <h2 id="edurag-version-history">Schedule publishing history</h2>
              <button type="button" disabled={blocked} onClick={() => void refreshVersions()}>
                <RefreshCw size={15} aria-hidden="true" /> Refresh versions
              </button>
            </div>
            <p className="er-admin-hint">Published is what students see. Ready for review contains pending changes. Earlier publications are available to restore.</p>
            <div className="er-admin-fields">
              <label>Search versions
                <input type="search" value={versionQuery} onChange={(event) => { setVersionQuery(event.target.value); setVersionPage(0); }} />
              </label>
              <label>Status
                <select value={versionFilter} onChange={(event) => { setVersionFilter(event.target.value); setVersionPage(0); }}>
                  <option value="all">All schedules</option>
                  <option value="published">Published</option>
                  <option value="draft">Ready for review</option>
                  <option value="superseded">Earlier publications</option>
                </select>
              </label>
            </div>
            {listError && <p role="alert" className="er-admin-error">Could not refresh versions. {listError}</p>}
            {loading && <p role="status">Loading schedule versions…</p>}
            {!loading && !listError && !filtered.length && <div className="er-admin-empty">
              <CalendarDays size={22} aria-hidden="true" />
              <h3>{versions.length ? "No matching versions" : "No schedules uploaded yet"}</h3>
              {!versions.length && <p className="er-admin-hint">Upload a file to preview its rows before publishing.</p>}
            </div>}
            {filtered.length > versionsPerPage && <div className="er-admin-pagination">
              <p className="er-admin-hint">Versions {page * versionsPerPage + 1}–{Math.min(filtered.length, (page + 1) * versionsPerPage)} of {filtered.length}</p>
              <div className="er-admin-actions">
                <button type="button" disabled={!page} onClick={() => setVersionPage(page - 1)}>Previous versions</button>
                <button type="button" disabled={(page + 1) * versionsPerPage >= filtered.length}
                  onClick={() => setVersionPage(page + 1)}>Next versions</button>
              </div>
            </div>}
            {!!displayed.length && (
              <ul className="er-admin-list er-admin-bounded">
                {displayed.map((version) => (
                  <li key={version.version_id} className="er-admin-version-row">
                    <div>
                      <div className="er-admin-actions">
                        <h3>{version.filename}</h3>
                        <span className="er-admin-state" data-state={version.state}>
                          {version.state === "published" && version.row_count === 0 ? "No live rows" : stateLabels[version.state]}
                        </span>
                      </div>
                      <p className="er-admin-hint">{scopeLabel(version)}</p>
                      {version.published_at && (
                        <p className="er-admin-hint">
                          Published {formatDate(version.published_at)}{version.published_by && ` by ${version.published_by}`}
                        </p>
                      )}
                    </div>
                    <div className="er-admin-actions" role="group" aria-label={`Actions for ${version.filename} (${version.version_id})`}>
                      <button type="button" disabled={blocked} onClick={() => void openReview(version.version_id, version)}>
                        {version.state === "draft" ? "Review draft" : "View version"}
                      </button>
                      {version.state === "superseded" && (
                        <button
                          type="button"
                          disabled={blocked}
                          onClick={() => setConfirmation({ action: "restore", version })}
                        >
                          Restore
                        </button>
                      )}
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </section>
      </>}
      {confirmation && (
        <ConfirmDialog
          title={confirmation.action === "remove" ? "Remove the live schedule?" : confirmation.action === "restore"
            ? "Restore this schedule?" : review?.rows.length === 0 ? "Publish this removal?" : "Publish this schedule?"}
          confirmLabel={confirmation.action === "remove" ? "Review removal" : confirmation.action === "restore" ? "Confirm restore" : "Confirm publish"}
          destructive={confirmation.action === "remove" || (confirmation.action === "publish" && review?.rows.length === 0)}
          onCancel={() => setConfirmation(null)}
          onConfirm={() => void commit(confirmation)}
        >
          <p>{scopeLabel(confirmation.version)}</p>
          <p><strong>{confirmation.version.filename}</strong></p>
          <p>{confirmation.action === "remove" ? "This opens a draft that clears all live rows in this scope when published."
            : confirmation.action === "publish" && review?.rows.length === 0 ? "Students will lose access to the currently live rows for this scope."
              : "Students in this scope will see this version once the server completes the change."}</p>
          {confirmation.action === "restore" && <p>This replaces the currently live version for this scope.</p>}
        </ConfirmDialog>
      )}
    </div>
  );
}
