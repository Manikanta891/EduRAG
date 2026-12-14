import { useState } from "react";
import { BookOpen, CalendarDays, ClipboardList, FileText, GraduationCap, MapPin, Megaphone, UsersRound, KeyRound, LayoutDashboard } from "lucide-react";
import { useSearchParams } from "react-router-dom";
import { Notices } from "./Notices";
import { Records } from "./Records";
import { recordTypes, type RecordKind } from "./recordTypes";
import { Schedules } from "./Schedules";
import { StudentAccess } from "./StudentAccess";
import { Overview } from "./Overview";
import { Database } from "./Database";
import "./admin.css";

const recordViews = [
  ["students", GraduationCap], ["faculty", UsersRound], ["class_routines", CalendarDays],
  ["exam_schedules", ClipboardList], ["seating_arrangements", MapPin], ["documents", FileText],
] as const;

export default function AdminApp() {
  const [params, setParams] = useSearchParams();
  const view = params.get("view") ?? "overview";
  const currentRecord = recordViews.find(([key]) => key === view)?.[0];
  const section = ["schedules", "notices", "access", "overview", "database"].includes(view) ? view : "records";
  const [lastRecord, setLastRecord] = useState<RecordKind>(currentRecord ?? "students");
  const record = currentRecord ?? lastRecord;
  const [draft, setDraft] = useState<string>();
  const [revision, setRevision] = useState(0);
  const [visited, setVisited] = useState(new Set(["records", section]));

  function open(next: RecordKind | "schedules" | "notices" | "access" | "overview" | "database") {
    const isRecord = recordViews.some(([key]) => key === next);
    if (isRecord) setLastRecord(next as RecordKind);
    else if (currentRecord) setLastRecord(currentRecord);
    setVisited((current) => new Set(current).add(isRecord ? "records" : next));
    setParams({ view: next });
    window.scrollTo(0, 0);
  }

  function recordsChanged() {
    setRevision((value) => value + 1);
  }

  return (
    <main className="er-admin">
      <div className="er-admin-inner">
        <aside className="er-admin-header">
          <h1>Admin workspace</h1>
          <nav aria-label="Admin sections" className="er-admin-nav">
            <button type="button" aria-pressed={section === "overview"} onClick={() => open("overview")}>
              <LayoutDashboard size={18} aria-hidden="true" /> Dashboard
            </button>
            <button type="button" className="er-admin-record-root" aria-pressed={section === "records"} onClick={() => open(record)}>
              <BookOpen size={18} aria-hidden="true" /> Records
            </button>
            <div className="er-admin-record-nav">
              {recordViews.map(([key, Icon]) => (
                <button key={key} type="button" aria-pressed={section === "records" && record === key} onClick={() => open(key)}>
                  <Icon size={16} aria-hidden="true" /> {recordTypes[key].title}
                </button>
              ))}
            </div>
            <div className="er-admin-nav-divider" aria-hidden="true" />
            <button type="button" aria-pressed={section === "schedules"} onClick={() => open("schedules")}>
              <CalendarDays size={18} aria-hidden="true" /> Schedules
            </button>
            <button type="button" aria-pressed={section === "notices"} onClick={() => open("notices")}>
              <Megaphone size={18} aria-hidden="true" /> Notices
            </button>
            <button type="button" aria-pressed={section === "access"} onClick={() => open("access")}>
              <KeyRound size={18} aria-hidden="true" /> Credentials & quotas
            </button>
            <button type="button" aria-pressed={section === "database"} onClick={() => open("database")}><BookOpen size={18} aria-hidden="true" /> Database inspector</button>
          </nav>
        </aside>
        <div className="er-admin-content">
          {section === "overview" && <Overview revision={revision} onChanged={recordsChanged} />}
          {section === "database" && <Database revision={revision} onChanged={recordsChanged} />}
          {section === "access" && <StudentAccess revision={revision} onChanged={recordsChanged} />}
          <section aria-label="Records" hidden={section !== "records"}>
            <label className="er-admin-record-picker">Record type
              <select aria-label="Record type" value={record} onChange={(event) => open(event.target.value as RecordKind)}>
                {recordViews.map(([key]) => <option key={key} value={key}>{recordTypes[key].title}</option>)}
              </select>
            </label>
            <Records key={record} kind={record} revision={revision} onChanged={recordsChanged}
              onScheduleDraft={(id) => { setDraft(id); open("schedules"); }} />
          </section>
          <section aria-label="Schedules" hidden={section !== "schedules"}>
            {(section === "schedules" || visited.has("schedules")) && <Schedules draftId={draft} onPublished={recordsChanged} />}
          </section>
          <section aria-label="Notices" hidden={section !== "notices"}>
            {(section === "notices" || visited.has("notices")) && <Notices revision={revision} onChanged={recordsChanged} />}
          </section>
        </div>
      </div>
    </main>
  );
}
