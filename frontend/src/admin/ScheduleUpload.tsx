import { type FormEvent, useId, useRef, useState } from "react";
import { ChevronDown, FileSpreadsheet } from "lucide-react";
import { kinds, scheduleFields, type ScheduleKind, type ScheduleScope } from "./scheduleTypes";

const maxUploadBytes = 10 * 1024 * 1024;

function normalizeHeader(header: string) {
  return header.trim()
    .replace(/[^\p{L}\p{N}_\s]/gu, "_")
    .replace(/[\s_]+/g, "_")
    .replace(/^_|_$/g, "")
    .toLowerCase() || "unnamed_column";
}

function* delimitedRows(text: string, separator: string) {
  const contents = text.replace(/^\uFEFF/u, "").replace(/^(?:[ \t]*\r?\n)+/u, "");
  let row: string[] = [];
  let field = "";
  let quoted = false;
  for (let index = 0; index < contents.length; index += 1) {
    const character = contents[index];
    if (character === '"') {
      if (quoted && contents[index + 1] === '"') {
        field += '"';
        index += 1;
      } else if (quoted || !field) {
        quoted = !quoted;
      } else {
        field += '"';
      }
    } else if (!quoted && (character === "\n" || character === "\r")) {
      row.push(field);
      yield row;
      row = [];
      field = "";
      if (character === "\r" && contents[index + 1] === "\n") index += 1;
    } else if (!quoted && character === separator) {
      row.push(field);
      field = "";
    } else {
      field += character;
    }
  }
  if (field || row.length) yield [...row, field];
}

function normalizeHeaders(headers: string[]) {
  const counts = new Map<string, number>();
  return headers.map((header) => {
    const normalized = normalizeHeader(header);
    const count = counts.get(normalized) ?? 0;
    counts.set(normalized, count + 1);
    return count ? `${normalized}_${count}` : normalized;
  });
}

const audienceFields = { class_routines: "section", exam_schedules: "academic_cycle", seating_arrangements: "exam_name" } as const;
const scopeFields = ["department", "semester", "section", "academic_cycle", "exam_name", "exam_cycle", "class_cohort"];

function departmentCode(input: string) {
  const code = input.toUpperCase();
  return code === "MECH" ? "ME" : code === "CE" ? "CIVIL" : code;
}

async function readColumns(file: File) {
  const bytes = await file.arrayBuffer();
  let contents: string;
  try {
    contents = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
  } catch {
    const characters = new Uint8Array(bytes);
    contents = "";
    for (let offset = 0; offset < characters.length; offset += 8192) {
      contents += String.fromCharCode(...characters.subarray(offset, offset + 8192));
    }
  }
  const rows = delimitedRows(contents, file.name.toLowerCase().endsWith(".tsv") ? "\t" : ",");
  const headers = normalizeHeaders(rows.next().value ?? []);
  const srkrKind: ScheduleKind | undefined = headers.includes("class_cohort") ? "class_routines"
    : headers.includes("scheduled_date") && headers.includes("max_marks") ? "exam_schedules"
      : headers.includes("exam_cycle") && headers.includes("roll_number") && headers.includes("exam_block")
        ? "seating_arrangements" : undefined;
  const groups = new Map<string, ScheduleScope>();
  const columns = scopeFields.flatMap((name) => {
    const index = headers.indexOf(name);
    return index === -1 ? [] : [{ name, index, values: new Map<string, string>() }];
  });
  for (const row of rows) {
    if (!row.some((value) => value.trim())) continue;
    for (const { index, values } of columns) {
      const value = row[index]?.trim();
      if (value && values.size < 2) values.set(value.toLowerCase(), value);
    }
    if (srkrKind) {
      const value = (column: string) => row[headers.indexOf(column)]?.trim() ?? "";
      const cohort = value("class_cohort").match(/^(.+)_Year_[1-4]_Sem_([1-8])_Sec_([A-E]|ALL)$/i);
      const department = departmentCode(cohort?.[1] ?? value("department"));
      const semester = Number(cohort?.[2] ?? value("semester"));
      const audience = srkrKind === "class_routines" ? (cohort?.[3] ?? value("section")).toUpperCase()
        : value(audienceFields[srkrKind]) || value("exam_cycle");
      if (department && semester >= 1 && semester <= 8 && audience) {
        groups.set(JSON.stringify([department, semester, audience.toUpperCase()]), { kind: srkrKind, department, semester, audience });
      }
    } else if (columns.every(({ values }) => values.size === 2)) break;
  }
  const scopeValues = Object.fromEntries(columns.map(({ name, values }) => [name, [...values.values()]]));
  return { headers, scopeValues, srkrKind, groups: [...groups.values()] };
}

function singleValue(values: string[] | undefined) {
  return values?.length === 1 ? values[0] : undefined;
}

interface ScheduleUploadProps {
  blocked: boolean;
  uploading: boolean;
  onUpload: (form: FormData, scope: ScheduleScope, filename: string) => void;
}

export function ScheduleUpload({ blocked, uploading, onUpload }: ScheduleUploadProps) {
  const [kind, setKind] = useState<ScheduleKind>("seating_arrangements");
  const [file, setFile] = useState<File | null>(null);
  const [headers, setHeaders] = useState<string[]>([]);
  const [scopeValues, setScopeValues] = useState<Record<string, string[]>>({});
  const [groups, setGroups] = useState<ScheduleScope[]>([]);
  const [groupIndex, setGroupIndex] = useState(0);
  const [department, setDepartment] = useState("");
  const [semester, setSemester] = useState("1");
  const [audience, setAudience] = useState("");
  const [mapping, setMapping] = useState<Record<string, string>>({});
  const [mappingOpen, setMappingOpen] = useState(false);
  const [reading, setReading] = useState(false);
  const [error, setError] = useState("");
  const fileInput = useRef<HTMLInputElement>(null);
  const mappingId = useId();
  const isPdf = /\.pdf$/i.test(file?.name ?? "");
  const fields = scheduleFields(kind);
  const audienceField = audienceFields[kind];

  function sourceColumn(field: string, alias?: string) {
    if (Object.hasOwn(mapping, field)) return mapping[field];
    if (!headers.length || headers.includes(field)) return field;
    return alias && headers.includes(alias) ? alias : "";
  }

  const audienceSource = sourceColumn(audienceField, kind === "class_routines" ? undefined : "exam_cycle");
  const detectedAudience = singleValue(scopeValues[audienceSource]);
  const detectedDepartment = singleValue(scopeValues.department);
  const detectedSemester = singleValue(scopeValues.semester);
  const needsMapping = fields.some(([field, definition]) => !definition.optional && !sourceColumn(field, definition.alias));
  const showMapping = mappingOpen || needsMapping;

  function selectGroup(group: ScheduleScope, index: number) {
    setGroupIndex(index);
    setDepartment(group.department);
    setSemester(String(group.semester));
    setAudience(group.audience);
  }

  function fillScope(values: Record<string, string[]>, audienceColumn: string) {
    const department = singleValue(values.department);
    const semester = singleValue(values.semester);
    const audience = singleValue(values[audienceColumn]);
    if (department) setDepartment(department.toUpperCase());
    if (semester && /^[1-8]$/.test(semester)) setSemester(semester);
    if (audience) setAudience(audience);
  }

  async function chooseFile(nextFile: File | null) {
    setFile(nextFile);
    setHeaders([]);
    setScopeValues({});
    setGroups([]);
    setMapping({});
    setMappingOpen(!!nextFile && /\.xlsx?$/i.test(nextFile.name));
    setError("");
    setReading(false);
    if (!nextFile || !/\.(csv|tsv)$/i.test(nextFile.name) || nextFile.size > maxUploadBytes) return;

    setReading(true);
    try {
      const { headers, scopeValues, srkrKind, groups } = await readColumns(nextFile);
      if (fileInput.current?.files?.[0] === nextFile) {
        setHeaders(headers);
        setScopeValues(scopeValues);
        if (srkrKind) setKind(srkrKind);
        setGroups(groups);
        if (groups.length) selectGroup(groups[0], 0);
        else {
          const selectedKind = srkrKind ?? kind;
          const field = audienceFields[selectedKind];
          const column = headers.includes(field) || selectedKind === "class_routines" ? field : "exam_cycle";
          fillScope(scopeValues, column);
        }
      }
    } catch {
      if (fileInput.current?.files?.[0] === nextFile) {
        setError("Could not read the headers. Enter the column names and try again.");
      }
    } finally {
      if (fileInput.current?.files?.[0] === nextFile) setReading(false);
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (blocked || reading || !file) return;
    setError("");
    if (!file.size || file.size > maxUploadBytes) {
      setError("Choose a file between 1 byte and 10 MiB.");
      return;
    }
    if (!/\.(csv|tsv|xls|xlsx)$/i.test(file.name) && !(isPdf && kind !== "seating_arrangements")) {
      setError("Choose a supported file format for this schedule type.");
      return;
    }

    const form = new FormData(event.currentTarget);
    const department = String(form.get("department")).trim().toUpperCase();
    const audienceValue = String(form.get("audience")).trim();
    const audience = kind === "class_routines" ? audienceValue.toUpperCase() : audienceValue;
    if (!department || department === "ALL" || !audience) {
      setError(`Enter a specific department and ${kinds[kind].audience.toLowerCase()}.`);
      return;
    }

    const columnMapping = new Map<string, string>();
    if (!isPdf) {
      for (const [field, definition] of fields) {
        const source = sourceColumn(field, definition.alias).trim();
        if (!source) continue;
        const normalized = normalizeHeader(source);
        if (columnMapping.has(normalized)) {
          setError(`Assign the ${normalized} column to only one schedule field.`);
          return;
        }
        columnMapping.set(normalized, field);
      }
      for (const [field] of fields) {
        if (!columnMapping.has(field) && (!headers.length || headers.includes(field))) {
          // A canonical header left unmapped would otherwise still be used by the parser.
          columnMapping.set(field, `__unused_${field}`);
        }
      }
    }

    form.set("department", department);
    form.set("audience", audience);
    form.set("semester", semester);
    if (groups.length) {
      form.set("kind", kind);
      form.set("filter_scope", "true");
    }
    form.set("column_mapping", JSON.stringify(Object.fromEntries(
      [...columnMapping].filter(([source, target]) => source !== target),
    )));
    onUpload(form, { kind, department, semester: Number(form.get("semester")), audience }, file.name);
  }

  return (
    <section className="er-admin-panel er-admin-upload-panel" aria-labelledby="edurag-schedule-upload">
      <h3 id="edurag-schedule-upload">Schedule file and audience</h3>
      <form onSubmit={submit}>
        <fieldset className="er-admin-form" disabled={blocked} aria-label="Schedule upload">
          <div className="er-admin-fields">
            <label>
              Schedule type
              <select name="kind" value={kind} disabled={reading} onChange={(event) => {
                const nextKind = event.target.value as ScheduleKind;
                setKind(nextKind);
                // A detected file must not permanently lock the type selector.
                setFile(null);
                if (fileInput.current) fileInput.current.value = "";
                setHeaders([]);
                setScopeValues({});
                setGroups([]);
                setGroupIndex(0);
                setMapping({});
                setMappingOpen(false);
                setError("");
                setAudience("");
              }}>
                {Object.entries(kinds).map(([value, definition]) => (
                  <option key={value} value={value}>{definition.label}</option>
                ))}
              </select>
            </label>
            <label>
              Schedule file
              <input ref={fileInput} name="file" type="file" required
                accept={kind === "seating_arrangements" ? ".csv,.tsv,.xls,.xlsx" : ".csv,.tsv,.xls,.xlsx,.pdf"}
                onChange={(event) => void chooseFile(event.currentTarget.files?.[0] ?? null)} />
            </label>
          </div>
          <p className="er-admin-hint er-admin-file-note"><FileSpreadsheet size={16} aria-hidden="true" />
            CSV, TSV, Excel{kind !== "seating_arrangements" && " or PDF"} up to 10 MiB. Publish one cohort at a time.
          </p>
          <p className="er-admin-hint">Changing the schedule type clears the selected file. Choose a file for the new type.</p>
          {!!groups.length && <label>
            Cohort from SRKR file
            <select value={groupIndex} onChange={(event) => {
              const index = Number(event.target.value);
              selectGroup(groups[index], index);
            }}>
              {groups.map((group, index) => <option key={index} value={index}>
                {group.department} · Semester {group.semester} · {group.kind === "class_routines" && "Section "}{group.audience}
              </option>)}
            </select>
          </label>}
          <div className="er-admin-fields er-admin-scope-fields">
            <label>
              Department
              <input name="department" required maxLength={50} placeholder="CSE" readOnly={groups.length > 0}
                value={department} onChange={(event) => setDepartment(event.target.value)} />
            </label>
            <label>
              Semester
              <select name="semester" value={semester} disabled={groups.length > 0} onChange={(event) => setSemester(event.target.value)}>
                {Array.from({ length: 8 }, (_, index) => index + 1).map((semester) => (
                  <option key={semester} value={semester}>{semester}</option>
                ))}
              </select>
            </label>
            <label>
              {kinds[kind].audience}
              <input name="audience" required maxLength={80} value={audience} readOnly={groups.length > 0}
                placeholder={kind === "class_routines" ? "A or ALL" : undefined}
                onChange={(event) => setAudience(event.target.value)} />
            </label>
          </div>
          {kind === "class_routines" && <p className="er-admin-hint">Use ALL for every section in the selected department and semester.</p>}
          {reading && <p role="status" className="er-admin-hint">Reading schedule file…</p>}
          {!groups.length && (detectedDepartment || detectedSemester || detectedAudience) && (
            <p role="status" className="er-admin-scope-status">
              {["Detected in file", detectedDepartment, detectedSemester && `Semester ${detectedSemester}`,
                detectedAudience && (kind === "class_routines" && detectedAudience.toUpperCase() === "ALL"
                  ? "All sections (ALL)" : `${kinds[kind].audience} ${detectedAudience}`)].filter(Boolean).join(" · ")}
            </p>
          )}
          {file && !reading && !isPdf && (
            <div className="er-admin-mapping">
              <button type="button" className="er-admin-disclosure" aria-expanded={showMapping} aria-controls={mappingId}
                disabled={needsMapping} onClick={() => setMappingOpen(!showMapping)}>
                <ChevronDown size={16} aria-hidden="true" /> Column mapping
                {needsMapping && <span className="er-admin-hint">Required columns need attention</span>}
              </button>
              <fieldset id={mappingId} className="er-admin-form er-admin-mapping-fields" hidden={!showMapping} aria-label="Schedule column mapping">
              <p className="er-admin-hint">
                {headers.length
                  ? "Choose the uploaded column for each schedule field."
                  : "Enter the spreadsheet header for each field. Standard headers are filled in."}
              </p>
              <div className="er-admin-fields">
                {fields.map(([field, definition]) => {
                  const label = `${definition.label} source column`;
                  const value = sourceColumn(field, definition.alias);
                  return (
                    <label key={field}>
                      {label}{definition.optional && <span aria-hidden="true"> (optional)</span>}
                      {headers.length ? (
                        <select
                          aria-label={label}
                          required={!definition.optional}
                          value={value}
                          onChange={(event) => setMapping({ ...mapping, [field]: event.target.value })}
                        >
                          <option value="">{definition.optional ? "No column" : "Choose a column"}</option>
                          {[...new Set(headers)].map((header) => (
                            <option key={header} value={header}>{header}</option>
                          ))}
                        </select>
                      ) : (
                        <input
                          aria-label={label}
                          required={!definition.optional}
                          value={value}
                          onChange={(event) => setMapping({ ...mapping, [field]: event.target.value })}
                        />
                      )}
                    </label>
                  );
                })}
              </div>
              </fieldset>
            </div>
          )}
          {error && <p role="alert" className="er-admin-error">{error}</p>}
          <div className="er-admin-actions">
            <button type="submit" className="er-admin-primary" disabled={reading}>
              {uploading ? "Parsing schedule…" : "Preview schedule"}
            </button>
          </div>
        </fieldset>
      </form>
    </section>
  );
}
