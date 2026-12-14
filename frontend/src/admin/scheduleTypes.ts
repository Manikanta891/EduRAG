export const kinds = {
  seating_arrangements: {
    label: "Exam seating",
    audience: "Exam name",
    fields: {
      student_id: { label: "Student ID", alias: "roll_number" },
      course_code: { label: "Course code" },
      course_title: { label: "Course title", optional: true },
      exam_date: { label: "Exam date", alias: "scheduled_date" },
      block_name: { label: "Block", alias: "exam_block" },
      hall_room_number: { label: "Room", alias: "room_number" },
      desk_id: { label: "Desk", alias: "seat_number" },
      reporting_time: { label: "Reporting time", alias: "time_slot" },
      status: { label: "Status", optional: true },
      exam_name: { label: "Exam name", alias: "exam_cycle", optional: true },
    },
  },
  class_routines: {
    label: "Class timetable",
    audience: "Section",
    fields: {
      day_of_week: { label: "Day", alias: "day" },
      period_slot: { label: "Period", alias: "time_slot" },
      course_code: { label: "Course code" },
      course_title: { label: "Course title", optional: true },
      room_number: { label: "Room", alias: "classroom" },
      faculty_id: { label: "Faculty ID", optional: true },
      faculty_name: { label: "Teacher name", alias: "faculty_incharge", optional: true },
      section: { label: "Section", optional: true },
    },
  },
  exam_schedules: {
    label: "Exam timetable",
    audience: "Academic cycle",
    fields: {
      course_code: { label: "Course code" },
      course_title: { label: "Course title" },
      exam_date: { label: "Exam date", alias: "scheduled_date" },
      session_timing: { label: "Session timing", alias: "time_slot" },
      max_marks: { label: "Maximum marks", optional: true },
      status: { label: "Status", optional: true },
      academic_cycle: { label: "Academic cycle", alias: "exam_cycle", optional: true },
    },
  },
} satisfies Record<string, { label: string; audience: string; fields: Record<string, ScheduleField> }>;

interface ScheduleField {
  label: string;
  alias?: string;
  optional?: boolean;
}

export type ScheduleKind = keyof typeof kinds;

export interface ScheduleScope {
  kind: ScheduleKind;
  department: string;
  semester: number;
  audience: string;
}

export interface ScheduleVersion extends ScheduleScope {
  version_id: string;
  filename: string;
  state: "draft" | "published" | "superseded";
  parent_version?: string | null;
  published_by?: string | null;
  published_at?: string | null;
  row_count?: number;
}

export type ScheduleRow = Record<string, string | number | boolean | null>;

export interface ScheduleReview extends ScheduleVersion {
  rows: ScheduleRow[];
  warnings?: string[];
}

export interface DraftResponse {
  version_id: string;
  status: "draft";
  replaces: string | null;
  rows: ScheduleRow[];
  warnings: string[];
}

export function scopeLabel({ kind, department, semester, audience }: ScheduleScope) {
  return `${kinds[kind].label} · ${department} · Semester ${semester} · ${kinds[kind].audience} ${audience}`;
}

export function sameScope(left: ScheduleScope, right: ScheduleScope) {
  return left.kind === right.kind &&
    left.department.toUpperCase() === right.department.toUpperCase() &&
    left.semester === right.semester &&
    left.audience.toUpperCase() === right.audience.toUpperCase();
}

export function liveVersion(versions: ScheduleVersion[], scope: ScheduleScope) {
  return versions.find((version) => version.state === "published" && sameScope(version, scope));
}

export function scheduleFields(kind: ScheduleKind): [string, ScheduleField][] {
  return Object.entries(kinds[kind].fields);
}
