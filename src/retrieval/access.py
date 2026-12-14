"""Audience checks for published campus documents."""

from src.config.settings import get_settings
from src.storage.db import get_current_ist_date

OFFICIAL_CATEGORIES = {
    "general", "policy", "policies", "notice", "notices", "circulars",
    "notices_and_circulars", "syllabi", "syllabus", "lecture_notes",
    "resource_links", "schedules", "class_routines", "exam_schedules",
}
NOTICE_CATEGORIES = {"notice", "notices", "circulars", "notices_and_circulars", "schedules"}


def visible_document(document, profile):
    pilot_date = get_settings().pilot_date
    today = pilot_date.isoformat() if pilot_date else get_current_ist_date()
    return (
        document is not None
        and document["is_active"]
        and (not document["valid_until"] or document["valid_until"] >= today)
        and str(document["category"]).lower() in OFFICIAL_CATEGORIES
        and str(document["department"] or "ALL").upper() in {"ALL", profile["department"].upper()}
        and ("semester" not in document.keys() or document["semester"] is None
             or document["semester"] == profile.get("current_semester"))
        and (not document["section"] or document["section"].casefold() == (profile.get("section") or "").casefold())
    )
