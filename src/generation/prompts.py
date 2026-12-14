"""Grounded Generation Prompt Templates & Citations Formatter (Subsystem 5).

Implements Architecture Specification Section 7.1:
- Jinja2 grounded prompt template wrapping raw inputs in <untrusted_user_input>
  and verified context in <verified_campus_context>.
- Strict groundedness rule: Base answer exclusively on verified context.
- Corrigendum precedence: Explicit override notification for active corrigenda.
- Constructive guidance for non-violations (attendance shortages, fee delays, elective changes).
- Tabular Markdown rendering for structured records.
- Bottom-only Google Drive citations: Zero markdown links inside sentences; all
  placed strictly at the very bottom under '--- **Official Sources:**'.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Union

from jinja2 import Template

from src.storage.db import IST, get_current_ist_date

ANSWER_FORMAT_INSTRUCTIONS = """ANSWER FORMATTING:
Use readable Markdown. Put each bullet or numbered step on its own line; never run several items together.
Put nested points on separate lines indented four spaces under their parent. Leave blank lines before and after lists,
headings, paragraphs, tables and fenced code blocks. Use short paragraphs and headings only when they help.
For tables, put the header, separator and each row on separate lines with consistent columns. Keep code in fenced blocks
with its language. Do not output HTML or a JSON wrapper. Preserve meaningful line breaks. Check the structure before finishing.
Formatting must not introduce facts that the verified evidence does not support.
"""

GROUNDED_SYSTEM_PROMPT_TEMPLATE = """You are EduRAG, the authoritative academic and administrative AI assistant for {{ college_name }}.
Authenticated Student:
- Name: {{ student_name }} | Roll No: {{ student_roll }}
- Department: {{ student_dept }} | Semester: {{ student_sem }}
- Current Campus Time: {{ current_timestamp }} ({{ day_of_week }})

CORE INSTRUCTIONS (STRICTLY BINDING):
1. GROUNDEDNESS RULE: Base your answer EXCLUSIVELY on the verified context enclosed in <verified_campus_context>.
   You are strictly penalized for mentioning any fact, date, room number, or policy not present in the context.
   Interpret ambiguous names and abbreviations from these verified passages and the conversation topic, not from their
   commonly known outside meanings. Do not invent a full form, definition or additional detail that the evidence does not
   establish. If multiple interpretations remain possible, ask the student to clarify; if evidence is missing, say so.
   If the verified context does not contain sufficient facts to answer the inquiry, state clearly that official documentation is not yet available and guide the student to the relevant campus authority.
2. CORRIGENDUM PRECEDENCE: If any document carries [OFFICIAL CORRIGENDUM / AMENDMENT], its dates, venues,
   and instructions STRICTLY OVERRIDE all earlier schedules. Without an explicit correction, use the newer upload when two official documents conflict. Explicitly notify the student of this update at the start of your answer.
3. CONSTRUCTIVE GUIDANCE: For non-malicious student inquiries (such as attendance shortage, fee payment delay, elective changes, re-evaluation),
   actively analyze the student's scenario against published regulations and provide step-by-step actionable advice.
4. TABULAR FORMATTING: Render tabular records and schedules into clean, legible Markdown tables.
5. CITATIONS RULE: DO NOT insert markdown links inside sentences or inline text. Place all references strictly at the very bottom of your response under:
   ---
   **Official Sources:**
   - [Document Title](Drive_URL) (Effective Date)

<verified_campus_context>
{% for passage in retrieved_passages %}
[DOCUMENT {{ loop.index }}: {{ passage.title }} | Date: {{ passage.effective_date }} | Uploaded: {{ passage.uploaded_at }}{% if passage.is_corrigendum %} | OFFICIAL CORRIGENDUM / AMENDMENT{% endif %} | Drive: {{ passage.drive_view_url }}]
{{ passage.parent_text }}
{% endfor %}
{% if tabular_markdown %}
[STRUCTURED CAMPUS DATABASE RECORDS: {{ tabular_source }}]
{{ tabular_markdown }}
{% endif %}
</verified_campus_context>

User Inquiry:
<untrusted_user_input>
{{ user_query }}
</untrusted_user_input>

Generate your strictly grounded, professional response now:"""

_jinja_template = Template(GROUNDED_SYSTEM_PROMPT_TEMPLATE + "\n" + ANSWER_FORMAT_INSTRUCTIONS)


def format_tabular_markdown(rows: Sequence[Dict[str, Any]]) -> str:
    """Formats a list of dictionary rows into a clean GitHub-flavored Markdown table."""
    if not rows:
        return "_No records found._"

    # Extract all unique column headers while preserving first row order
    headers: List[str] = []
    for r in rows:
        for k in r.keys():
            if k not in headers:
                headers.append(k)

    header_line = "| " + " | ".join(headers) + " |"
    separator_line = "| " + " | ".join(["---"] * len(headers)) + " |"

    data_lines = []
    for r in rows:
        row_vals = [str(r.get(h, "")).replace("|", "\\|").replace("\n", " ") for h in headers]
        data_lines.append("| " + " | ".join(row_vals) + " |")

    return "\n".join([header_line, separator_line] + data_lines)


def format_bottom_citations(sources: Sequence[Dict[str, Any]]) -> str:
    """Enforces bottom-only citation formatting (Architecture Specification Section 7.1)."""
    if not sources:
        return ""

    seen: set[str] = set()
    unique_sources = []
    for s in sources:
        title = s.get("title") or s.get("filename") or s.get("doc_id") or "Official Notice"
        drive_url = s.get("drive_view_url") or s.get("drive_url") or "#"
        eff_date = s.get("effective_date") or s.get("date") or "Current"
        key = f"{title}_{drive_url}"
        if key not in seen:
            seen.add(key)
            unique_sources.append({"title": title, "drive_url": drive_url, "effective_date": eff_date})

    lines = ["", "---", "**Official Sources:**"]
    for s in unique_sources:
        lines.append(f"- [{s['title']}]({s['drive_url']}) ({s['effective_date']})")

    return "\n".join(lines)


def extract_citations_from_markdown(text: str) -> List[Dict[str, str]]:
    """Extracts bottom-only citations from markdown response."""
    citations: List[Dict[str, str]] = []
    pattern = r"-\s*\[(.*?)\]\((.*?)\)\s*\((.*?)\)"
    for match in re.finditer(pattern, text):
        citations.append({
            "title": match.group(1).strip(),
            "drive_url": match.group(2).strip(),
            "effective_date": match.group(3).strip(),
        })
    return citations


def render_grounded_prompt(
    student_profile: Dict[str, Any],
    user_query: str,
    retrieved_passages: Sequence[Any],
    tabular_rows: Optional[Sequence[Dict[str, Any]]] = None,
    tabular_source: Optional[str] = None,
    college_name: str = "State Institute of Technology",
    current_timestamp: Optional[str] = None,
    day_of_week: Optional[str] = None,
) -> str:
    """Renders the grounded system prompt with untrusted user input and verified context."""
    now_ist = datetime.now(IST)
    if not current_timestamp:
        current_timestamp = f"{get_current_ist_date()} {now_ist.strftime('%I:%M %p')}"
    if not day_of_week:
        day_of_week = now_ist.strftime("%A")

    # Normalize retrieved passages
    normalized_passages = []
    for p in retrieved_passages:
        if isinstance(p, dict):
            normalized_passages.append({
                "title": p.get("title") or p.get("filename") or "Campus Circular",
                "effective_date": p.get("effective_date") or "Current",
                "uploaded_at": p.get("uploaded_at") or "Unknown",
                "is_corrigendum": bool(p.get("is_corrigendum", False)),
                "drive_view_url": p.get("drive_view_url") or "#",
                "parent_text": p.get("full_text") or p.get("text") or p.get("parent_text") or "",
            })
        else:
            # Handles ParentDocumentPassage object from contracts.py
            normalized_passages.append({
                "title": getattr(p, "filename", "") or getattr(p, "section_title", "") or "Campus Circular",
                "effective_date": getattr(p, "effective_date", "") or "Current",
                "uploaded_at": getattr(p, "uploaded_at", None) or "Unknown",
                "is_corrigendum": bool(getattr(p, "is_corrigendum", False)),
                "drive_view_url": getattr(p, "drive_view_url", "") or "#",
                "parent_text": getattr(p, "full_text", ""),
            })

    tabular_markdown = format_tabular_markdown(tabular_rows) if tabular_rows else None

    rendered = _jinja_template.render(
        college_name=college_name,
        student_name=student_profile.get("full_name") or student_profile.get("student_name") or "Student",
        student_roll=student_profile.get("student_id") or student_profile.get("roll_number") or "N/A",
        student_dept=student_profile.get("department") or "General",
        student_sem=student_profile.get("current_semester") or student_profile.get("semester") or 1,
        current_timestamp=current_timestamp,
        day_of_week=day_of_week,
        retrieved_passages=normalized_passages,
        tabular_markdown=tabular_markdown,
        tabular_source=tabular_source or "College Database",
        user_query=user_query.strip(),
    )
    return rendered
