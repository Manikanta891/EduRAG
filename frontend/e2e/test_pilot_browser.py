"""Browser acceptance against Vite, FastAPI, and an isolated SQLite database."""

import os
import re

import pytest

from tests.verification.conftest import expire_sessions, pilot, web  # noqa: F401
from tests.verification.pilot_server import ADMIN, PARTIAL, STUDENT_A, STUDENT_B
from tests.verification.test_pilot_http import CLASS_KIND, SEAT_KIND, SEAT_SCOPE, class_csv, seat_csv

playwright = pytest.importorskip("playwright.sync_api")


@pytest.fixture
def browser():
    with playwright.sync_playwright() as driver:
        launch = {}
        if channel := os.environ.get("EDURAG_PLAYWRIGHT_CHANNEL"):
            launch["channel"] = channel
        instance = driver.chromium.launch(**launch)
        try:
            yield instance
        finally:
            instance.close()


def sign_in(page, base, pilot, username):
    page.goto(base)
    page.get_by_label("Username", exact=True).fill(username)
    page.get_by_label("Password", exact=True).fill(pilot.passwords[username])
    page.get_by_role("button", name="Sign in", exact=True).click()


def upload_preview(admin, filename, csv, *, kind=SEAT_KIND, audience=SEAT_SCOPE):
    if not admin.get_by_label("Schedule file", exact=True).is_visible():
        admin.get_by_role("button", name="Upload schedule", exact=True).click()
    admin.get_by_label("Schedule type").select_option(kind)
    admin.get_by_label("Department").fill("CSE")
    admin.get_by_label("Semester").select_option("1")
    admin.locator('input[name="audience"]').fill(audience)
    admin.get_by_label("Schedule file", exact=True).set_input_files({
        "name": filename, "mimeType": "text/csv", "buffer": csv,
    })
    if kind == SEAT_KIND:
        # Exercise an explicit mapping choice and verify the parsed room below.
        mapping = admin.get_by_role("button", name="Column mapping")
        playwright.expect(mapping).to_be_visible()
        room = admin.get_by_role("combobox", name="Room source column")
        if not room.is_visible():
            mapping.click()
        room.select_option("room_number")
    admin.get_by_role("button", name="Preview schedule").click()
    playwright.expect(admin.get_by_role("region", name="Parsed schedule rows")).to_be_visible()


def publish(admin):
    admin.get_by_role("button", name="Publish schedule", exact=True).click()
    admin.get_by_role("button", name="Confirm publish", exact=True).click()


def assert_live(admin, filename):
    status = admin.get_by_text("Currently live:", exact=False)
    playwright.expect(status).to_contain_text(filename)


def assert_seat(page, room, desk, *, refresh=False):
    if refresh:
        page.get_by_role("link", name="Dashboard").click()
        page.get_by_role("button", name="Refresh dashboard").click()
    region = page.get_by_role("region", name="Exam seating", exact=True)
    playwright.expect(region).to_contain_text(room)
    playwright.expect(region).to_contain_text(desk)
    page.get_by_role("button", name="My exam seat", exact=True).click()
    verified = page.get_by_role("region", name="Verified exam seating")
    playwright.expect(verified).to_contain_text(room)
    playwright.expect(verified).to_contain_text(desk)
    return verified


def test_admin_student_seating_and_scoped_source(browser, web, pilot):
    admin, a, b = [browser.new_context(viewport={"width": 1440, "height": 960}).new_page() for _ in range(3)]
    sign_in(admin, web, pilot, ADMIN)
    playwright.expect(admin.get_by_role("heading", name="Admin workspace")).to_be_visible()
    admin.get_by_role("button", name="Schedules", exact=True).click()
    admin.get_by_role("button", name="Upload schedule", exact=True).click()
    upload_preview(admin, "original.csv", seat_csv("Room 101", "Desk-A-01"))
    playwright.expect(admin.get_by_role("region", name="Parsed schedule rows")).to_contain_text("Room 101")
    publish(admin)
    assert_live(admin, "original.csv")

    sign_in(a, web, pilot, STUDENT_A)
    assert_seat(a, "Room 101", "Desk-A-01")
    sources = a.get_by_role("region", name="Official Sources")
    source_button = sources.get_by_role("button", name=SEAT_SCOPE)
    playwright.expect(source_button).to_have_attribute("aria-pressed", "true")
    source_button.click()
    source_link = sources.get_by_role("link", name="Open source")
    playwright.expect(source_link).to_have_attribute("href", re.compile(r"/api/student/schedules/SCHEDULE_"))
    with a.expect_popup() as opened:
        source_link.click()
    popup = opened.value
    result = popup.locator("body")
    playwright.expect(result).to_contain_text("Desk-A-01")
    playwright.expect(result).not_to_contain_text("Desk-B-02")
    popup.close()

    sign_in(b, web, pilot, STUDENT_B)
    verified_b = assert_seat(b, "Room 202", "Desk-B-02")
    playwright.expect(verified_b).not_to_contain_text("Desk-A-01")

    upload_preview(admin, "correction.csv", seat_csv("Room 103", "Desk-A-03"))
    publish(admin)
    assert_live(admin, "correction.csv")
    assert_seat(a, "Room 103", "Desk-A-03", refresh=True)
    admin.get_by_role("button", name="Back to versions").click()
    admin.get_by_role("group", name=re.compile(r"Actions for original\.csv")).get_by_role("button", name="Restore", exact=True).click()
    admin.get_by_role("button", name="Confirm restore", exact=True).click()
    assert_live(admin, "original.csv")
    assert_seat(a, "Room 101", "Desk-A-01", refresh=True)

    upload_preview(admin, "failed.csv", seat_csv("Room 109", "FAIL_COMMIT"))
    publish(admin)
    playwright.expect(admin.get_by_role("alert")).to_contain_text("previously published schedule remains live")
    playwright.expect(admin.get_by_role("region", name="Parsed schedule rows")).to_contain_text("FAIL_COMMIT")
    assert_live(admin, "original.csv")
    assert_seat(a, "Room 101", "Desk-A-01", refresh=True)

    upload_preview(admin, "classes.csv", class_csv("LH-111"), kind=CLASS_KIND, audience="A")
    publish(admin)
    assert_live(admin, "classes.csv")
    upload_preview(admin, "failed-classes.csv", class_csv("FAIL_INDEX"), kind=CLASS_KIND, audience="A")
    publish(admin)
    playwright.expect(admin.get_by_role("alert")).to_contain_text("previously published schedule remains live")
    assert_live(admin, "classes.csv")


def test_admin_records_on_mobile(browser, web, pilot):
    admin = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True).new_page()
    sign_in(admin, web, pilot, ADMIN)
    admin.get_by_role("button", name="Records", exact=True).click()
    student_table = admin.get_by_role("region", name="Students records")
    playwright.expect(student_table).to_contain_text(STUDENT_A)
    admin.get_by_role("searchbox", name="Search students").fill(STUDENT_B)
    playwright.expect(student_table).to_contain_text(STUDENT_B)
    playwright.expect(student_table).not_to_contain_text(STUDENT_A)
    student_table.get_by_role("button", name=re.compile("^Edit")).click()
    form = admin.get_by_role("dialog", name="Edit student")
    form.get_by_label("Full name").fill("Updated student")
    form.get_by_role("button", name="Save record").click()
    playwright.expect(student_table).to_contain_text("Updated student")
    assert admin.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

    admin.get_by_role("combobox", name="Record type").select_option(SEAT_KIND)
    admin.get_by_role("button", name="Add seat assignment", exact=True).click()
    form = admin.get_by_role("dialog", name="Add seat assignment")
    for label, value in {
        "Department": "CSE", "Semester": "1", "Exam name": SEAT_SCOPE, "Student ID": STUDENT_A,
        "Course code": "CS101", "Exam date": "2026-11-18", "Block": "Block A", "Room": "Room 201",
        "Desk": "Desk-A-01", "Reporting time": "09:00 AM",
    }.items():
        form.get_by_label(label, exact=True).fill(value)
    form.get_by_role("button", name="Review draft").click()
    playwright.expect(admin.get_by_role("region", name="Parsed schedule rows")).to_contain_text("Room 201")
    publish(admin)
    assert_live(admin, "Record update")
    admin.get_by_role("button", name="Records", exact=True).click()
    playwright.expect(admin.get_by_role("region", name="Exam seating records")).to_contain_text("Room 201")

    admin.get_by_role("combobox", name="Record type").select_option("documents")
    admin.get_by_role("button", name="Add document").click()
    form = admin.get_by_role("dialog", name="Add document")
    form.get_by_label("Title", exact=True).fill("CS102 syllabus")
    form.get_by_label("Category", exact=True).select_option("syllabi")
    form.get_by_label("Department", exact=True).fill("CSE")
    form.get_by_label("Semester", exact=True).fill("1")
    form.get_by_label("Document file").set_input_files({
        "name": "CS102.txt", "mimeType": "text/plain", "buffer": b"CS102 covers Boolean algebra.",
    })
    form.get_by_role("button", name="Save record").click()
    admin.get_by_role("button", name="View CS102 syllabus").click()
    playwright.expect(admin.get_by_role("region", name="Indexed content")).to_contain_text("Boolean algebra")


def test_admin_can_publish_local_notice_from_notices(browser, web, pilot):
    admin = browser.new_page(viewport={"width": 1280, "height": 800})
    sign_in(admin, web, pilot, ADMIN)
    admin.get_by_role("button", name="Notices", exact=True).click()
    admin.get_by_role("button", name="Upload notice", exact=True).click()
    playwright.expect(admin.get_by_role("heading", name="Published notices")).not_to_be_visible()
    admin.get_by_label("Notice file", exact=True).set_input_files({
        "name": "library-hours.txt", "mimeType": "text/plain", "buffer": b"The library now closes at 5 PM.",
    })
    admin.get_by_label("Display title (optional)", exact=True).fill("Library opening hours")
    admin.get_by_role("button", name="Publish notice", exact=True).click()
    notices = admin.get_by_role("region", name="Published notices")
    playwright.expect(notices).to_contain_text("Library opening hours")
    notices.get_by_role("button", name="View Library opening hours").click()
    playwright.expect(admin.get_by_role("region", name="Indexed content")).to_contain_text("closes at 5 PM")


def test_admin_upload_detects_class_timetable_scope(browser, web, pilot):
    admin = browser.new_page()
    sign_in(admin, web, pilot, ADMIN)
    admin.get_by_role("button", name="Schedules", exact=True).click()
    admin.get_by_role("button", name="Upload schedule", exact=True).click()
    admin.get_by_label("Schedule type").select_option(CLASS_KIND)
    section = admin.locator('input[name="audience"]')
    semester = admin.get_by_role("combobox", name="Semester", exact=True)
    semester.select_option("2")
    section.fill("1")
    admin.get_by_label("Schedule file", exact=True).set_input_files({
        "name": "01-CSE-1-ALL.csv", "mimeType": "text/csv",
        "buffer": b"section,department,semester,day_of_week,period_slot,course_code,faculty_id,room_number\r\n"
                  b'ALL,CSE,1,Monday,"09:00 AM - 10:00 AM",CS101,,LH-111\r\n',
    })
    playwright.expect(admin.get_by_label("Department", exact=True)).to_have_value("CSE")
    playwright.expect(semester).to_have_value("1")
    playwright.expect(section).to_have_value("ALL")
    playwright.expect(admin.get_by_text("Detected in file · CSE · Semester 1 · All sections (ALL)")).to_be_visible()

    section.fill("1")
    admin.get_by_role("button", name="Preview schedule").click()
    playwright.expect(admin.get_by_role("alert")).to_contain_text('The spreadsheet contains section "ALL". The preview is set to "1".')
    section.fill("ALL")
    admin.get_by_role("button", name="Preview schedule").click()
    playwright.expect(admin.get_by_role("region", name="Parsed schedule rows")).to_contain_text("LH-111")


def test_srkr_cohort_picker_and_schedule_removal(browser, web, pilot):
    admin = browser.new_page()
    sign_in(admin, web, pilot, ADMIN)
    admin.get_by_role("button", name="Schedules", exact=True).click()
    admin.get_by_role("button", name="Upload schedule", exact=True).click()
    admin.get_by_label("Schedule file", exact=True).set_input_files({
        "name": "weekly_class_routines_srkr.csv", "mimeType": "text/csv", "buffer": (
            b"Class_Cohort,Department,Year,Day,Time_Slot,Course_Code,Course_Title,Classroom\n"
            b"CSE_Year_3_Sem_5_Sec_A,CSE,3,Monday,09:00 AM - 10:00 AM,CS3101,Databases,GCC-201\n"
            b"ECE_Year_3_Sem_5_Sec_E,ECE,3,Monday,09:00 AM - 10:00 AM,EC3101,Signals,ECE-204\n"
        ),
    })
    admin.get_by_label("Cohort from SRKR file").select_option(label="ECE · Semester 5 · Section E")
    admin.get_by_role("button", name="Preview schedule").click()
    rows = admin.get_by_role("region", name="Parsed schedule rows")
    playwright.expect(rows).to_contain_text("EC3101")
    playwright.expect(rows).not_to_contain_text("CS3101")
    publish(admin)
    assert_live(admin, "weekly_class_routines_srkr.csv")
    admin.get_by_role("button", name="Remove live schedule").click()
    admin.get_by_role("button", name="Review removal").click()
    admin.get_by_role("button", name="Publish removal", exact=True).click()
    admin.get_by_role("button", name="Confirm publish", exact=True).click()
    playwright.expect(admin.get_by_text("There are now no live rows for this scope.")).to_be_visible()


def test_admin_credentials_download_and_quota_editor(browser, web, pilot):
    admin = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True).new_page()
    sign_in(admin, web, pilot, ADMIN)
    admin.get_by_role("button", name="Credentials & quotas", exact=True).click()
    table = admin.get_by_role("region", name="Student credentials and quotas")
    playwright.expect(table).to_contain_text(STUDENT_A)
    admin.get_by_role("searchbox", name="Search students", exact=True).fill(STUDENT_A)
    playwright.expect(table.get_by_role("button", name="Edit quota", exact=True)).to_have_count(1)
    table.get_by_role("button", name="Edit quota", exact=True).click()
    dialog = admin.get_by_role("dialog", name="Edit daily quota", exact=True)
    dialog.get_by_label("Queries used", exact=True).fill("0")
    dialog.get_by_label("Daily query limit", exact=True).fill("7")
    dialog.get_by_role("button", name="Save quota", exact=True).click()
    playwright.expect(table).to_contain_text("7 (custom)")
    table.get_by_role("button", name="Reset password", exact=True).click()
    confirmation = admin.get_by_role("dialog", name="Reset student password?", exact=True)
    confirmation.get_by_role("button", name="Reset password", exact=True).click()
    generated = admin.get_by_role("dialog", name="Generated student credentials", exact=True)
    playwright.expect(generated).to_contain_text(STUDENT_A)
    with admin.expect_download() as download:
        generated.get_by_role("button", name="Download credentials CSV").click()
    assert STUDENT_A in download.value.path().read_text(encoding="utf-8")
    generated.get_by_role("button", name="Close", exact=True).click()
    admin.get_by_role("button", name="Dashboard", exact=True).click()
    playwright.expect(admin.get_by_role("region", name="Campus record counts")).to_contain_text("Student logins")
    assert admin.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_mobile_stream_scroll_remove_and_expire(browser, web, pilot):
    page = browser.new_context(
        viewport={"width": 390, "height": 844}, device_scale_factor=2,
        is_mobile=True, has_touch=True,
    ).new_page()
    sign_in(page, web, pilot, STUDENT_A)
    page.get_by_role("link", name="Chat", exact=True).click()
    composer = page.get_by_role("textbox", name="Message", exact=True)
    playwright.expect(composer).to_be_in_viewport()
    starting_box = composer.bounding_box()
    composer.fill("Send a long verification answer.")
    composer.press("Enter")
    scroller = page.locator(".chat-scroll")
    end_distance = "(el) => el.scrollHeight - el.clientHeight - el.scrollTop"
    last = page.get_by_text(re.compile(r"^Initial answer paragraph 30\."))
    playwright.expect(last).to_be_in_viewport()
    assert scroller.evaluate(end_distance) < 64

    composer.fill("Send a follow-up verification answer.")
    composer.press("Shift+Enter")
    playwright.expect(composer).to_have_value("Send a follow-up verification answer.\n")
    composer.press("Enter")
    playwright.expect(page.get_by_role("button", name="Stop response")).to_be_visible()
    scroller.evaluate("(el) => { el.scrollTop = 12; }")
    playwright.expect(page.get_by_role("button", name="Latest reply")).to_be_visible()
    playwright.expect(page.get_by_text(re.compile(r"^Follow-up answer paragraph 30\."))).to_be_attached()
    playwright.expect(page.get_by_role("button", name="Stop response")).to_have_count(0)
    assert abs(scroller.evaluate("(el) => el.scrollTop") - 12) <= 8
    page.get_by_role("button", name="Latest reply").click()
    assert scroller.evaluate(end_distance) < 64
    new_box = composer.bounding_box()
    assert abs(starting_box["y"] - new_box["y"]) <= 4

    composer.fill("Send an interrupted verification answer.")
    page.get_by_role("button", name="Send message").click()
    playwright.expect(page.get_by_text("Response incomplete", exact=True)).to_be_visible()
    playwright.expect(page.get_by_text(PARTIAL, exact=True)).to_be_visible()
    session_url = page.url
    page.reload()
    playwright.expect(page.get_by_text("Response incomplete", exact=True)).to_be_visible()

    page.get_by_role("button", name="Chat history", exact=True).click()
    page.get_by_role("button", name=re.compile(r"^Remove chat:")).click()
    dialog = page.get_by_role("dialog", name="Remove this chat?")
    playwright.expect(dialog).to_contain_text("restricted audit record")
    dialog.get_by_role("button", name="Remove chat", exact=True).click()
    playwright.expect(dialog).to_have_count(0)
    page.goto(session_url)
    playwright.expect(page.get_by_role("alert")).to_be_visible()
    expire_sessions(pilot, STUDENT_A)
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    playwright.expect(page.get_by_text("Your session expired.", exact=False)).to_be_visible()

