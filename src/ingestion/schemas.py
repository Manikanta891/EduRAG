"""Pydantic Schemas and Ingestion Contracts for EduRAG (Subsystem 2).

Defines core data contracts specified in docs/subsystems/02_ingestion_and_indexing.md:
1. TimetableSlot: Normalized atomic academic schedule period slot.
2. IngestedDocumentMetadata: Metadata container for cataloged campus documents with multi-version lineage tracking.
3. ValidatedSlot: Wrapper containing a TimetableSlot and validation diagnostics.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field, field_validator

VALID_DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
COURSE_CODE_REGEX = re.compile(r"^[A-Z]{2,4}\s*[-_]?\s*\d{2,4}[A-Z]?$", re.IGNORECASE)
ROOM_NUMBER_REGEX = re.compile(r"^(LH|HALL|ROOM|LAB|SEM|AUD|CR|LT)?\s*[-_]?\s*[A-Z0-9]+", re.IGNORECASE)


class TimetableSlot(BaseModel):
    """Normalized schema for a discrete academic timetable period slot."""
    department: str = Field(default="CSE", description="Academic department code (e.g. CSE, ECE, ME)")
    semester: int = Field(default=1, ge=1, le=8, description="Semester level (1-8)")
    section: str = Field(default="A", description="Section letter/code (e.g. A, B)")
    day_of_week: str = Field(default="Monday", description="Day name, e.g. Monday")
    period_slot: str = Field(default="09:00 AM - 10:00 AM", description="Standard period time range, e.g. '09:00 AM - 10:00 AM'")
    course_code: str = Field(default="TBA", description="Official course code, e.g. CS101, EC203, or TBA")
    room_number: str = Field(default="TBA", description="Classroom, Lab, or Lecture Hall code, e.g. LH-101, or TBA")
    faculty_name: Optional[str] = Field(default=None, description="Faculty full name if assigned, e.g. 'Dr. Rajesh Sharma'")
    faculty_id: Optional[str] = Field(default=None, description="Faculty ID if assigned, e.g. FAC101")
    course_title: Optional[str] = Field(default=None, description="Course name if present, e.g. 'Operating Systems'")

    @field_validator("department")
    @classmethod
    def clean_department(cls, v: str) -> str:
        v_clean = v.strip().upper()
        return v_clean or "CSE"

    @field_validator("day_of_week")
    @classmethod
    def clean_day(cls, v: str) -> str:
        cleaned = v.strip().capitalize()
        for day in VALID_DAYS:
            if day.lower() == cleaned.lower():
                return day
        return cleaned

    @field_validator("course_code")
    @classmethod
    def clean_course_code(cls, v: str) -> str:
        cleaned = re.sub(r"\s+", "", v.strip().upper())
        return cleaned

    @field_validator("room_number")
    @classmethod
    def clean_room(cls, v: str) -> str:
        return v.strip().upper()


class ValidatedSlot(BaseModel):
    """Diagnostic wrapper for TimetableSlot containing validation results."""
    slot: TimetableSlot
    is_valid: bool = True
    errors: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        data = self.slot.model_dump()
        data["is_valid"] = self.is_valid
        data["errors"] = self.errors
        data["warnings"] = self.warnings
        return data


class IngestedDocumentMetadata(BaseModel):
    """Metadata container for cataloged campus documents with multi-version lineage tracking."""
    document_id: str = Field(..., description="Unique document ID, e.g. 'DOC-101' or hash prefix")
    filename: str = Field(..., description="Original filename")
    category: str = Field(default="general", description="Category: circulars, policies, syllabi, schedules, faculty, handbooks")
    department: str = Field(default="ALL", description="Department code or 'ALL'")
    file_hash: str = Field(..., description="SHA-256 hash for deduplication")
    drive_view_url: str = Field(default="", description="Clickable Google Drive preview URL")
    doc_version: int = Field(default=1, ge=1, description="Document revision version counter")
    academic_scheme: str = Field(default="2026_SCHEME", description="Academic scheme")
    is_corrigendum: bool = Field(default=False, description="Whether this document is an official corrigendum/amendment")
    supersedes_doc_id: Optional[str] = Field(default=None, description="Document ID this amendment replaces")
    is_latest_corrigendum: bool = Field(default=True, description="Whether this is the latest amendment in the lineage chain")
    effective_date: Optional[str] = Field(default=None, description="Effective date (YYYY-MM-DD)")
    valid_until: Optional[str] = Field(default=None, description="Expiry date / TTL (YYYY-MM-DD)")
    is_active: bool = Field(default=True, description="Active status flag")
