import { scheduleFields } from "./scheduleTypes";

export type RecordData = Record<string, string | number | boolean | null>;
export type RecordKind = "students" | "faculty" | "seating_arrangements" | "exam_schedules" | "class_routines" | "documents";
export type Field = {
  name: string;
  label: string;
  type?: "text" | "number" | "email" | "date" | "checkbox" | "url";
  optional?: boolean;
  choices?: readonly string[];
};

type RecordType = {
  title: string;
  singular: string;
  key: string;
  columns: string[];
  fields: Field[];
  audience?: string;
  schedule?: boolean;
};

export const categories = [
  "syllabi", "syllabus", "policies", "policy", "lecture_notes", "resource_links", "general",
  "notices", "notice", "circulars", "notices_and_circulars",
];

function fields(...pairs: [string, string][]): Field[] {
  return pairs.map(([name, label]) => ({ name, label }));
}

function scheduleInput(kind: "seating_arrangements" | "exam_schedules" | "class_routines", audience: string): Field[] {
  return [
    { name: "department", label: "Department" },
    { name: "semester", label: "Semester", type: "number" },
    { name: audience, label: labels[audience] },
    ...scheduleFields(kind).filter(([name]) => name !== audience).map(([name, field]): Field => ({
      name,
      label: field.label,
      optional: field.optional,
      type: name === "exam_date" ? "date" : "text",
      choices: name === "day_of_week" ? ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
        : name === "max_marks" ? ["30", "70"]
          : name === "status" ? kind === "seating_arrangements" ? ["ACTIVE", "ACTIVE_CURRENT", "ARCHIVED_PAST_CYCLE"]
            : ["SCHEDULED", "RESCHEDULED", "COMPLETED"] : undefined,
    })),
  ];
}

export const labels: Record<string, string> = {
  student_id: "Roll number", full_name: "Name", email: "Email", current_semester: "Semester",
  academic_year: "Academic year", study_year: "Year of study", college_id: "College ID", has_login: "Login", faculty_id: "Faculty ID",
  cabin_number: "Cabin", official_email: "Official email", consultation_hours: "Consultation hours",
  subjects_taught: "Subjects taught", academic_scheme: "Academic regulation", reference_number: "Reference number",
  faculty_name: "Teacher name", max_marks: "Maximum marks",
  is_active: "Status", exam_name: "Exam name", academic_cycle: "Academic cycle", section: "Section",
  course_code: "Course", course_title: "Course title", exam_date: "Exam date", block_name: "Block",
  hall_room_number: "Room", room_number: "Room", desk_id: "Desk", reporting_time: "Reporting time",
  session_timing: "Session time", period_slot: "Period", day_of_week: "Day",
  filename: "Title", document_id: "Document ID", drive_view_url: "Source link", doc_version: "Version",
};

export const recordTypes: Record<RecordKind, RecordType> = {
  students: {
    title: "Students", singular: "student", key: "student_id",
    columns: ["student_id", "full_name", "department", "current_semester", "section", "email", "has_login"],
    fields: [
      ...fields(["student_id", "Roll number"], ["full_name", "Full name"]),
      { name: "email", label: "College email", type: "email" },
      { name: "department", label: "Department" },
      { name: "current_semester", label: "Semester", type: "number" },
      { name: "section", label: "Section", optional: true },
      ...fields(["academic_year", "Academic year"], ["college_id", "College ID"]),
    ],
  },
  faculty: {
    title: "Faculty", singular: "faculty member", key: "faculty_id",
    columns: ["faculty_id", "full_name", "department", "designation", "cabin_number", "official_email", "is_active"],
    fields: [
      ...fields(["faculty_id", "Faculty ID"], ["full_name", "Full name"], ["department", "Department"],
        ["designation", "Designation"], ["cabin_number", "Cabin"]),
      { name: "official_email", label: "Official email", type: "email" },
      { name: "consultation_hours", label: "Consultation hours", optional: true },
      { name: "subjects_taught", label: "Subjects taught", optional: true },
      { name: "is_active", label: "Active in faculty directory", type: "checkbox" },
    ],
  },
  seating_arrangements: {
    title: "Exam seating", singular: "seat assignment", key: "allocation_id", audience: "exam_name", schedule: true,
    columns: ["student_id", "full_name", "course_code", "exam_date", "hall_room_number", "desk_id", "department", "semester", "exam_name"],
    fields: scheduleInput("seating_arrangements", "exam_name"),
  },
  exam_schedules: {
    title: "Exam timetable", singular: "exam", key: "schedule_id", audience: "academic_cycle", schedule: true,
    columns: ["course_code", "course_title", "exam_date", "session_timing", "department", "semester", "academic_cycle"],
    fields: scheduleInput("exam_schedules", "academic_cycle"),
  },
  class_routines: {
    title: "Class timetable", singular: "class period", key: "routine_id", audience: "section", schedule: true,
    columns: ["course_code", "day_of_week", "period_slot", "room_number", "faculty_id", "department", "semester", "section"],
    fields: scheduleInput("class_routines", "section"),
  },
  documents: {
    title: "Documents", singular: "document", key: "document_id",
    columns: ["filename", "category", "department", "semester", "section", "is_active", "doc_version"],
    fields: [
      { name: "filename", label: "Title" },
      { name: "category", label: "Category", choices: ["syllabi", "policies", "lecture_notes", "resource_links", "notices", "general"] },
      { name: "department", label: "Department" },
      { name: "semester", label: "Semester", type: "number", optional: true },
      { name: "section", label: "Section", optional: true },
      { name: "effective_date", label: "Effective date", type: "date", optional: true },
      { name: "academic_scheme", label: "Academic regulation", choices: ["R20", "R23"], optional: true },
      { name: "valid_until", label: "Valid until", type: "date", optional: true },
      { name: "drive_view_url", label: "Official HTTPS link", type: "url", optional: true },
    ],
  },
};

export function labelFor(key: string) {
  const label = labels[key] ?? key.replaceAll("_", " ");
  return label.charAt(0).toUpperCase() + label.slice(1);
}

export function displayValue(key: string, value: RecordData[string]) {
  if (value == null || value === "") return "—";
  if (key === "has_login") return value ? "Issued" : "Profile only";
  if (key === "is_active") return value ? "Active" : "Inactive";
  if (key === "is_corrigendum") return value ? "Yes" : "No";
  return String(value);
}
