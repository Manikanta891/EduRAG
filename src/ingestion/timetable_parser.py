"""4-Stage Timetable PDF Ingestion Pipeline for EduRAG (Subsystem 2).

Stages:
Stage 1: pdfplumber table bounding box and grid extraction.
Stage 2: Groq Llama 3.3 slot unroller matching TimetableSlot Pydantic schema.
Stage 3: Python validation of course codes, rooms, and period times.
Stage 4: Visual preview payload generator for admin review before SQLite commit.
"""

from __future__ import annotations

import io
import json
import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO, Dict, List, Optional, Tuple, Union

from src.ingestion.schemas import (
    COURSE_CODE_REGEX,
    ROOM_NUMBER_REGEX,
    VALID_DAYS,
    TimetableSlot,
    ValidatedSlot,
)
from src.storage.db import DatabaseManager

logger = logging.getLogger(__name__)


class TimetableParser:
    """4-Stage Timetable PDF Ingestion Engine."""

    def __init__(
        self,
        groq_api_key: Optional[str] = None,
        groq_model: str = "openai/gpt-oss-120b",
        gemini_api_key: Optional[str] = None,
    ) -> None:
        self.groq_api_key = groq_api_key or os.getenv("GROQ_API_KEY")
        self.groq_model = groq_model
        self.gemini_api_key = gemini_api_key or os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        self.last_engine_used: str = "Deterministic Heuristic Matrix Parser"
        self.last_raw_llm_response: str = ""
        self.last_raw_prompt: str = ""

    # =========================================================================
    # STAGE 1: pdfplumber Table Bounding Box and Grid Extraction
    # =========================================================================
    def stage1_extract_grid(
        self,
        file_input: Union[str, Path, bytes, BinaryIO],
    ) -> List[Dict[str, Any]]:
        """Stage 1: Extracts table bounding boxes and raw cell grids using pdfplumber."""
        import pdfplumber

        file_bytes: bytes
        if isinstance(file_input, (str, Path)):
            with open(file_input, "rb") as f:
                file_bytes = f.read()
        elif isinstance(file_input, bytes):
            file_bytes = file_input
        else:
            cur = file_input.tell()
            file_bytes = file_input.read()
            file_input.seek(cur)

        extracted_tables_data: List[Dict[str, Any]] = []

        with pdfplumber.open(io.BytesIO(file_bytes)) as pdf:
            for page_num, page in enumerate(pdf.pages, start=1):
                # 1. Try finding tables with bounding coordinates
                tables = page.find_tables()
                if tables:
                    for tbl_idx, tbl in enumerate(tables):
                        extracted_tables_data.append({
                            "page": page_num,
                            "table_index": tbl_idx,
                            "bbox": tbl.bbox,  # (x0, top, x1, bottom)
                            "grid": tbl.extract(),  # 2D list of cells
                        })
                else:
                    # 2. Try extract_tables
                    raw_grid = page.extract_tables() or []
                    for tbl_idx, grid in enumerate(raw_grid):
                        extracted_tables_data.append({
                            "page": page_num,
                            "table_index": tbl_idx,
                            "bbox": (0, 0, page.width, page.height),
                            "grid": grid,
                        })

                # 3. Fallback: If no geometric grid lines found, parse text lines into a matrix
                if not extracted_tables_data:
                    page_text = page.extract_text() or ""
                    lines = [ln.strip() for ln in page_text.splitlines() if ln.strip()]
                    matrix: List[List[str]] = []
                    for line in lines:
                        # Split by 2 or more spaces or tabs or pipes
                        parts = re.split(r"\s{2,}|\t|\|", line)
                        parts = [p.strip() for p in parts if p.strip()]
                        if len(parts) >= 2:
                            matrix.append(parts)
                    if len(matrix) >= 2:
                        extracted_tables_data.append({
                            "page": page_num,
                            "table_index": 0,
                            "bbox": (0, 0, page.width, page.height),
                            "grid": matrix,
                        })

        return extracted_tables_data

    # =========================================================================
    # STAGE 2: Groq Llama 3.3 Slot Unroller matching TimetableSlot schema
    # =========================================================================
    def stage2_unroll_slots(
        self,
        raw_tables: List[Dict[str, Any]],
        default_department: str = "CSE",
        default_semester: int = 1,
        default_section: str = "A",
    ) -> List[TimetableSlot]:
        """Stage 2: Unrolls multi-hour and merged period cells into discrete TimetableSlot rows.
        
        Attempts LLM unrolling with Groq Llama 3.3; falls back deterministically to
        a heuristic matrix unroller when Groq is unconfigured or offline.
        """
        if not raw_tables:
            return []

        if self.groq_api_key:
            try:
                slots = self._unroll_with_groq(
                    raw_tables=raw_tables,
                    default_department=default_department,
                    default_semester=default_semester,
                    default_section=default_section,
                )
                if slots:
                    return slots
            except Exception as e:
                logger.warning(f"Groq slot unroller encountered error: {e}")

        # Secondary LLM fallback: Gemini
        if self.gemini_api_key:
            try:
                slots = self._unroll_with_gemini(
                    raw_tables=raw_tables,
                    default_department=default_department,
                    default_semester=default_semester,
                    default_section=default_section,
                )
                if slots:
                    return slots
            except Exception as e:
                logger.warning(f"Gemini slot unroller encountered error: {e}")

        # Deterministic heuristic unroller fallback
        self.last_engine_used = "Deterministic Heuristic Matrix Parser (Fallback)"
        return self._unroll_heuristically(
            raw_tables=raw_tables,
            default_department=default_department,
            default_semester=default_semester,
            default_section=default_section,
        )

    def _unroll_with_groq(
        self,
        raw_tables: List[Dict[str, Any]],
        default_department: str,
        default_semester: int,
        default_section: str,
    ) -> List[TimetableSlot]:
        """Calls Groq LLM to unroll complex academic timetable tables into discrete slot objects."""
        from groq import Groq

        client = Groq(api_key=self.groq_api_key)

        prompt = (
            "You are an expert academic timetable extraction assistant.\n"
            "Below are extracted raw table grids from an academic timetable PDF.\n"
            "Your task is to unroll any merged period slots, multi-hour laboratory blocks, "
            "or shared rows into discrete, atomic slot objects.\n\n"
            f"Defaults if missing: department='{default_department}', semester={default_semester}, section='{default_section}'.\n\n"
            "Output strictly a valid JSON array of objects conforming to this schema:\n"
            "[\n"
            "  {\n"
            "    \"department\": \"CSE\",\n"
            "    \"semester\": 1,\n"
            "    \"section\": \"A\",\n"
            "    \"day_of_week\": \"Monday\",\n"
            "    \"period_slot\": \"09:00 AM - 10:00 AM\",\n"
            "    \"course_code\": \"CS101\",\n"
            "    \"room_number\": \"LH-101\",\n"
            "    \"faculty_id\": \"FAC101\",\n"
            "    \"course_title\": \"Programming in C\"\n"
            "  }\n"
            "]\n\n"
            f"RAW TIMETABLE GRIDS:\n{json.dumps([t['grid'] for t in raw_tables], indent=2)}\n\n"
            "Respond ONLY with the raw JSON array. No markdown fences, no conversational text."
        )
        self.last_raw_prompt = prompt

        candidate_models = [self.groq_model, "openai/gpt-oss-120b", "qwen/qwen3.8-27b"]
        last_err = None

        for model_name in candidate_models:
            try:
                response = client.chat.completions.create(
                    model=model_name,
                    messages=[
                        {"role": "system", "content": "You output strictly valid JSON arrays of timetable slot objects."},
                        {"role": "user", "content": prompt},
                    ],
                    temperature=0.0,
                    max_tokens=4096,
                )
                reply_content = response.choices[0].message.content or "[]"
                cleaned_json = re.sub(r"^```json\s*", "", reply_content.strip(), flags=re.IGNORECASE)
                cleaned_json = re.sub(r"```$", "", cleaned_json).strip()

                data = json.loads(cleaned_json)
                slots: List[TimetableSlot] = []
                for item in data:
                    try:
                        # Normalize key names if LLM varied them
                        norm_item = {
                            "department": item.get("department") or default_department,
                            "semester": int(item.get("semester") or default_semester),
                            "section": item.get("section") or default_section,
                            "day_of_week": item.get("day_of_week") or item.get("day") or "Monday",
                            "period_slot": item.get("period_slot") or item.get("time") or "09:00 AM - 10:00 AM",
                            "course_code": item.get("course_code") or item.get("title") or "TBA",
                            "room_number": item.get("room_number") or item.get("location") or "TBA",
                            "faculty_id": item.get("faculty_id") or item.get("faculty"),
                            "course_title": item.get("course_title"),
                        }
                        slots.append(TimetableSlot(**norm_item))
                    except Exception as item_err:
                        logger.debug(f"Failed to parse item from Groq response: {item} - {item_err}")

                if slots:
                    self.last_engine_used = f"Groq LLM ({model_name})"
                    self.last_raw_llm_response = reply_content
                    return slots
            except Exception as m_err:
                last_err = m_err
                continue

        if last_err:
            raise last_err
        return []

    def _unroll_with_gemini(
        self,
        raw_tables: List[Dict[str, Any]],
        default_department: str,
        default_semester: int,
        default_section: str,
    ) -> List[TimetableSlot]:
        """Calls Gemini LLM to unroll timetable tables into slot objects."""
        import google.generativeai as genai
        genai.configure(api_key=self.gemini_api_key)
        model = genai.GenerativeModel("gemini-2.5-flash")

        prompt = (
            "You are an academic timetable extraction assistant. "
            "Convert these 2D timetable grids into a JSON array of objects conforming to this schema:\n"
            '[{"department": "CSE", "semester": 1, "section": "A", "day_of_week": "Monday", "period_slot": "09:00 AM - 10:00 AM", "course_code": "CS101", "room_number": "LH-101", "faculty_id": "FAC101"}]\n\n'
            f"Defaults: department='{default_department}', semester={default_semester}, section='{default_section}'.\n\n"
            f"GRIDS: {json.dumps([t['grid'] for t in raw_tables])}\n\n"
            "Output ONLY raw JSON array."
        )
        self.last_raw_prompt = prompt
        response = model.generate_content(prompt)
        reply_content = response.text or "[]"
        cleaned_json = re.sub(r"^```json\s*", "", reply_content.strip(), flags=re.IGNORECASE)
        cleaned_json = re.sub(r"```$", "", cleaned_json).strip()

        data = json.loads(cleaned_json)
        slots: List[TimetableSlot] = []
        for item in data:
            norm_item = {
                "department": item.get("department") or default_department,
                "semester": int(item.get("semester") or default_semester),
                "section": item.get("section") or default_section,
                "day_of_week": item.get("day_of_week") or item.get("day") or "Monday",
                "period_slot": item.get("period_slot") or item.get("time") or "09:00 AM - 10:00 AM",
                "course_code": item.get("course_code") or item.get("title") or "TBA",
                "room_number": item.get("room_number") or item.get("location") or "TBA",
                "faculty_id": item.get("faculty_id") or item.get("faculty"),
                "course_title": item.get("course_title"),
            }
            slots.append(TimetableSlot(**norm_item))

        self.last_engine_used = "Gemini LLM (gemini-2.5-flash)"
        self.last_raw_llm_response = reply_content
        return slots

    def _unroll_heuristically(
        self,
        raw_tables: List[Dict[str, Any]],
        default_department: str,
        default_semester: int,
        default_section: str,
    ) -> List[TimetableSlot]:
        """Deterministic Python unroller for typical timetable grid formats."""
        slots: List[TimetableSlot] = []

        for tbl_data in raw_tables:
            grid = tbl_data.get("grid") or []
            if len(grid) < 2:
                continue

            header_row = [str(c or "").strip() for c in grid[0]]
            # Locate time slot column headers
            time_columns: List[Tuple[int, str]] = []
            day_col_idx = 0

            for col_idx, col_text in enumerate(header_row):
                # Check if this column represents a time slot (e.g., "09:00 - 10:00" or "9:00 AM")
                if re.search(r"\d{1,2}[:.]\d{2}", col_text) or any(
                    k in col_text.lower() for k in ["am", "pm", "slot", "period", "session"]
                ):
                    time_columns.append((col_idx, self._normalize_time_slot(col_text)))
                elif "day" in col_text.lower():
                    day_col_idx = col_idx

            if not time_columns:
                # If no time slot in headers, inspect rows as potential transpose
                for col_idx in range(1, len(header_row)):
                    time_columns.append((col_idx, f"Period {col_idx} (0{8+col_idx}:00 AM - 0{9+col_idx}:00 AM)"))

            # Process rows
            current_day = "Monday"
            for row in grid[1:]:
                if not row or not any(row):
                    continue

                raw_day_cell = str(row[day_col_idx] or "").strip()
                matched_day = self._find_matching_day(raw_day_cell)
                if matched_day:
                    current_day = matched_day

                for col_idx, time_slot in time_columns:
                    if col_idx >= len(row):
                        continue
                    cell_value = str(row[col_idx] or "").strip()
                    if not cell_value or cell_value.lower() in ["break", "lunch", "recess", "free", "-", "nil"]:
                        continue

                    # Parse course code, room, faculty from cell
                    parsed_slot = self._parse_cell_content(
                        cell_text=cell_value,
                        day=current_day,
                        time_slot=time_slot,
                        default_department=default_department,
                        default_semester=default_semester,
                        default_section=default_section,
                    )
                    if parsed_slot:
                        slots.append(parsed_slot)

        return slots

    def _normalize_time_slot(self, raw_slot: str) -> str:
        """Converts raw time slot to standard 'HH:MM AM - HH:MM PM'."""
        cleaned = re.sub(r"[\n\r]+", " ", raw_slot).strip()
        times = re.findall(r"\d{1,2}(?::\d{2})?\s*(?:AM|PM|am|pm)?", cleaned)
        if len(times) >= 2:
            return f"{times[0].strip()} - {times[1].strip()}"
        return cleaned

    def _find_matching_day(self, text: str) -> Optional[str]:
        cleaned = text.strip().lower()
        for day in VALID_DAYS:
            if day.lower() in cleaned or day[:3].lower() == cleaned[:3]:
                return day
        return None

    def _parse_cell_content(
        self,
        cell_text: str,
        day: str,
        time_slot: str,
        default_department: str,
        default_semester: int,
        default_section: str,
    ) -> Optional[TimetableSlot]:
        """Extracts course_code, room_number, and optional faculty from cell text."""
        # Find course code
        code_match = re.search(r"([A-Za-z]{2,4}\s*[-_]?\s*\d{2,4}[A-Za-z]?)", cell_text)
        course_code = code_match.group(1).replace(" ", "").upper() if code_match else None

        # Find room number (e.g. LH-101, LAB-2, Room 304)
        room_match = re.search(
            r"(LH\s*[-_]?\s*\d+|HALL\s*[-_]?\s*\d+|LAB\s*[-_]?\s*\d+|ROOM\s*[-_]?\s*\d+|[A-Z]-\d{2,3})",
            cell_text,
            re.IGNORECASE,
        )
        room_number = room_match.group(1).upper() if room_match else "TBA"

        # Find faculty ID or Name
        fac_match = re.search(r"(FAC\d{2,4})", cell_text, re.IGNORECASE)
        faculty_id = fac_match.group(1).upper() if fac_match else None

        name_match = re.search(r"((?:Dr\.|Prof\.|Mr\.|Ms\.)\s+[A-Za-z\s]+)", cell_text)
        faculty_name = name_match.group(1).strip() if name_match else None

        # Course title (strip out code and room)
        title_text = cell_text
        if code_match:
            title_text = title_text.replace(code_match.group(0), "")
        if room_match:
            title_text = title_text.replace(room_match.group(0), "")
        if name_match:
            title_text = title_text.replace(name_match.group(0), "")
        clean_title = re.sub(r"[()\[\]/\\_\-]", " ", title_text).strip()

        # If no explicit alphanumeric code like CS501 was in the cell,
        # use the clean subject title rather than hallucinating CS101
        if not course_code:
            course_code = clean_title if clean_title else "TBA"

        try:
            return TimetableSlot(
                department=default_department,
                semester=default_semester,
                section=default_section,
                day_of_week=day,
                period_slot=time_slot,
                course_code=course_code,
                room_number=room_number,
                faculty_id=faculty_id,
                faculty_name=faculty_name,
                course_title=clean_title or None,
            )
        except Exception as e:
            logger.debug(f"Error creating TimetableSlot: {e}")
            return None

    # =========================================================================
    # STAGE 3: Python Validation of Course Codes, Rooms, and Period Times
    # =========================================================================
    def stage3_validate_slots(self, slots: List[TimetableSlot]) -> List[ValidatedSlot]:
        """Stage 3: Validates slots for academic integrity, course code formatting, and room safety."""
        validated: List[ValidatedSlot] = []

        for slot in slots:
            errors: List[str] = []
            warnings: List[str] = []

            # 1. Course Code Validation
            if slot.course_code in ["TBA", "UNASSIGNED", "TBD"]:
                warnings.append("Course code is unassigned / TBA.")
            elif not COURSE_CODE_REGEX.match(slot.course_code):
                if slot.course_title or len(slot.course_code) >= 3:
                    warnings.append(f"Descriptive or non-standard course name: '{slot.course_code}'.")
                else:
                    errors.append(f"Invalid course code format: '{slot.course_code}'. Expected e.g. CS101, EC203.")

            # 2. Room Number Validation
            if not slot.room_number or len(slot.room_number.strip()) < 2:
                errors.append("Room number is empty or incomplete.")
            elif slot.room_number.upper() in ["TBA", "UNASSIGNED", "TBD", "ONLINE"]:
                warnings.append(f"Classroom / Hall is unassigned ({slot.room_number}).")
            elif not ROOM_NUMBER_REGEX.match(slot.room_number):
                warnings.append(f"Non-standard room identifier: '{slot.room_number}'.")

            # 3. Period Time Validation
            if not slot.period_slot or len(slot.period_slot.strip()) < 3:
                errors.append("Period time slot cannot be empty.")
            else:
                # Check for standard time structure
                if not re.search(r"\d{1,2}[:.]\d{2}", slot.period_slot):
                    warnings.append(f"Period slot '{slot.period_slot}' does not follow standard HH:MM format.")

            # 4. Day of Week Validation
            if slot.day_of_week not in VALID_DAYS:
                errors.append(f"Invalid day of week: '{slot.day_of_week}'.")

            # 5. Semester Validation
            if not (1 <= slot.semester <= 8):
                errors.append(f"Semester must be between 1 and 8, found: {slot.semester}.")

            is_valid = len(errors) == 0
            validated.append(
                ValidatedSlot(
                    slot=slot,
                    is_valid=is_valid,
                    errors=errors,
                    warnings=warnings,
                )
            )

        return validated

    # =========================================================================
    # STAGE 4: Visual Preview Payload Generator for Admin Review
    # =========================================================================
    def stage4_generate_preview_payload(
        self,
        validated_slots: List[ValidatedSlot],
        raw_tables: Optional[List[Dict[str, Any]]] = None,
        document_name: str = "Timetable.pdf",
    ) -> Dict[str, Any]:
        """Stage 4: Constructs structured visual preview payload for Streamlit and admin review."""
        valid_slots = [v for v in validated_slots if v.is_valid]
        invalid_slots = [v for v in validated_slots if not v.is_valid]

        unique_departments = sorted(list({v.slot.department for v in validated_slots}))
        unique_semesters = sorted(list({v.slot.semester for v in validated_slots}))
        unique_days = [d for d in VALID_DAYS if any(v.slot.day_of_week == d for v in validated_slots)]
        unique_periods = sorted(list({v.slot.period_slot for v in validated_slots}))

        # Construct 2D Schedule Matrix: Day -> Period Slot -> Slot details
        matrix: Dict[str, Dict[str, List[Dict[str, Any]]]] = {day: {p: [] for p in unique_periods} for day in unique_days}
        for item in validated_slots:
            d = item.slot.day_of_week
            p = item.slot.period_slot
            if d in matrix and p in matrix[d]:
                matrix[d][p].append({
                    "course_code": item.slot.course_code,
                    "course_title": item.slot.course_title,
                    "room_number": item.slot.room_number,
                    "section": item.slot.section,
                    "faculty_id": item.slot.faculty_id,
                    "faculty_name": item.slot.faculty_name,
                    "is_valid": item.is_valid,
                })

        return {
            "document_name": document_name,
            "engine_used": getattr(self, "last_engine_used", "Deterministic Heuristic Matrix Parser"),
            "raw_llm_response": getattr(self, "last_raw_llm_response", ""),
            "raw_prompt": getattr(self, "last_raw_prompt", ""),
            "total_slots": len(validated_slots),
            "valid_slots_count": len(valid_slots),
            "invalid_slots_count": len(invalid_slots),
            "departments": unique_departments,
            "semesters": unique_semesters,
            "days": unique_days,
            "period_slots": unique_periods,
            "matrix": matrix,
            "slots": [v.to_dict() for v in validated_slots],
            "raw_tables_count": len(raw_tables) if raw_tables else 0,
            "raw_tables": raw_tables or [],
            "can_commit": len(valid_slots) > 0,
        }

    # =========================================================================
    # Complete End-to-End Pipeline
    # =========================================================================
    def process_pdf(
        self,
        file_input: Union[str, Path, bytes, BinaryIO],
        document_name: str = "Timetable.pdf",
        default_department: str = "CSE",
        default_semester: int = 1,
        default_section: str = "A",
    ) -> Dict[str, Any]:
        """Runs all 4 stages and returns the Stage 4 preview payload."""
        # Stage 1: Grid extraction
        raw_tables = self.stage1_extract_grid(file_input)

        # Stage 2: Slot unrolling
        unrolled_slots = self.stage2_unroll_slots(
            raw_tables=raw_tables,
            default_department=default_department,
            default_semester=default_semester,
            default_section=default_section,
        )

        # Stage 3: Validation
        validated_slots = self.stage3_validate_slots(unrolled_slots)

        # Stage 4: Preview generation
        return self.stage4_generate_preview_payload(
            validated_slots=validated_slots,
            raw_tables=raw_tables,
            document_name=document_name,
        )

    def commit_slots_to_db(
        self,
        preview_payload: Dict[str, Any],
        db_manager: DatabaseManager,
    ) -> int:
        """Commits valid slots from the preview payload directly into class_routines SQLite table."""
        slots_data = preview_payload.get("slots", [])
        inserted_count = 0

        for slot_info in slots_data:
            if not slot_info.get("is_valid", False):
                continue

            resolved_fac_id = slot_info.get("faculty_id")
            fac_name = slot_info.get("faculty_name")
            if not resolved_fac_id and fac_name:
                try:
                    with db_manager.get_connection() as conn:
                        cur = conn.execute(
                            "SELECT faculty_id FROM faculty_directory WHERE full_name LIKE ? LIMIT 1",
                            (f"%{fac_name}%",),
                        )
                        row = cur.fetchone()
                        if row:
                            resolved_fac_id = row["faculty_id"]
                except Exception:
                    pass

            db_manager.insert_class_routine(
                department=slot_info["department"],
                semester=slot_info["semester"],
                section=slot_info.get("section", "A"),
                day_of_week=slot_info["day_of_week"],
                period_slot=slot_info["period_slot"],
                course_code=slot_info["course_code"],
                room_number=slot_info["room_number"],
                faculty_id=resolved_fac_id,
            )
            inserted_count += 1

        return inserted_count
