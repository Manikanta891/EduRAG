$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$DummyDir = Join-Path $ProjectRoot "handover_dummy_data"
$CredsDir = Join-Path $ProjectRoot "credentials"
$AdminCredCsv = Join-Path $CredsDir "admin-credentials.csv"
$StudentCredCsv = Join-Path $CredsDir "srkr-student-credentials.csv"

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  EduRAG Handover - Step 3: Ingest & Test Walkthrough" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host ""

if (-not (Test-Path $DummyDir)) {
    Write-Host "[WARN] handover_dummy_data folder not found!" -ForegroundColor DarkYellow
    Write-Host "Please run 2_Generate_Dummy_Data.bat first so you have files to ingest."
    exit 1
}

# Start Backend + Frontend
& (Join-Path $PSScriptRoot "launch_servers.ps1") | Out-Null

Write-Host ""
Write-Host "------------------------------------------------------------" -ForegroundColor Yellow
Write-Host "  ACTIVE LOGIN CREDENTIALS (from credentials\ folder)" -ForegroundColor Yellow
Write-Host "------------------------------------------------------------" -ForegroundColor Yellow
Write-Host "  App URL          : http://127.0.0.1:5173"
Write-Host "  Dummy Data Dir   : $DummyDir"
Write-Host "  Credentials Dir  : $CredsDir"
if (Test-Path $AdminCredCsv) {
    foreach ($r in (Import-Csv $AdminCredCsv)) {
        Write-Host ("  {0,-14} | {1,-8} | Password: {2}" -f $r.username, $r.role, $r.password) -ForegroundColor White
    }
}
if (Test-Path $StudentCredCsv) {
    foreach ($r in (Import-Csv $StudentCredCsv | Select-Object -First 3)) {
        Write-Host ("  {0,-14} | {1,-8} | Password: {2}" -f $r.username, $r.role, $r.password) -ForegroundColor White
    }
    Write-Host "  ... (see credentials\srkr-student-credentials.csv for all students)" -ForegroundColor DarkGray
}
Write-Host ""
Read-Host "Press ENTER once you are logged in as 'pilot-admin' at http://127.0.0.1:5173"

# Loop 1: Student & Faculty Directories -> Ask Timetable Question (No Answer)
Write-Host ""
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  LOOP 1/5: Import Students & Faculty -> Verify No Timetable" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  1. INGEST in Admin -> Records -> Students -> 'Import CSV':"
Write-Host "     $DummyDir\01_directories\students.csv"
Write-Host "  2. INGEST in Admin -> Records -> Faculty -> 'Import CSV':"
Write-Host "     $DummyDir\01_directories\faculty.csv"
Write-Host "  3. TEST IN STUDENT LOGIN (open an Incognito/Private browser window):"
Write-Host "     - Sign in as '24B91A05U0' (password printed above)."
Write-Host "     - Ask in Chat: 'Tell me about my class timetable.'"
Write-Host "       [EXPECT NO ANSWER] -> No class timetable is uploaded yet." -ForegroundColor Red
Read-Host "Press ENTER after verifying Loop 1 to continue"

# Loop 2: Class Timetables -> Draft (No Answer) -> Publish -> New Chat (Got Info) -> Ask Exam (No Answer)
Write-Host ""
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  LOOP 2/5: Class Timetables -> Draft vs Published" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  1. INGEST (DRAFT) in Admin -> Schedules -> Upload schedule -> Class Timetable:"
Write-Host "     $DummyDir\02_schedules\class_routines\CSE_S5_a.csv (leave as DRAFT first)"
Write-Host "  2. TEST ON NEW CHAT (as 24B91A05U0):"
Write-Host "     - Ask: 'Tell me about my class timetable.'"
Write-Host "       [EXPECT NO ANSWER] -> Unpublished drafts are hidden from students." -ForegroundColor Red
Write-Host "  3. PUBLISH CSE_S5_a.csv in Admin Schedules (repeat for CSE_S5_b, ECE_S5_a, ECE_S5_b)."
Write-Host "  4. TEST ON NEW CHAT (as 24B91A05U0):"
Write-Host "     - Start a NEW CHAT and ask: 'Tell me about my class timetable.'"
Write-Host "       [GOT INFO] -> Shows your published Monday-Saturday class timetable." -ForegroundColor Green
Write-Host "  5. PREPARE NEXT LOOP (on a NEW CHAT):"
Write-Host "     - Ask: 'When is my Mid-2 CS3101 exam and where is my seat?'"
Write-Host "       [EXPECT NO ANSWER] -> No exam timetable/seating uploaded yet." -ForegroundColor Red
Read-Host "Press ENTER after verifying Loop 2 to continue"

# Loop 3: Exam Timetables & Seating -> Publish -> New Chat (Got Info) -> Ask Notice (No Answer)
Write-Host ""
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  LOOP 3/5: Exam Timetables & Seating (Past / Today / Future)" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  1. INGEST & PUBLISH Exam Timetables from:"
Write-Host "     $DummyDir\02_schedules\exam_schedules\ (start with CSE_S5_mid_2.csv, then mid_1, semester_exam, etc.)"
Write-Host "  2. INGEST & PUBLISH Exam Seating from:"
Write-Host "     $DummyDir\02_schedules\seating_arrangements\ (matching CSE_S5_mid_2.csv, etc.)"
Write-Host "  3. TEST ON NEW CHAT (as 24B91A05U0):"
Write-Host "     - Start a NEW CHAT and ask: 'When is my Mid-2 CS3101 exam and where is my seat?'"
Write-Host "       [GOT INFO] -> Returns today's date, GCC Block, GCC-101, Desk-01." -ForegroundColor Green
Write-Host "     - Ask: 'Where is 24B91A05X0 (CSE B) sitting?'"
Write-Host "       [BLOCKED] -> Cross-student seat privacy prevents seeing other students' seats." -ForegroundColor Red
Write-Host "     - Check Student Seating for Mid-1 / Lab Internal (ARCHIVED_PAST_CYCLE)."
Write-Host "       [HIDDEN] -> Archived past cycle rows are hidden from active student seating." -ForegroundColor Red
Write-Host "  4. PREPARE NEXT LOOP (on a NEW CHAT):"
Write-Host "     - Ask: 'Where is today's AI & RAG Systems Tech Talk?'"
Write-Host "       [EXPECT NO ANSWER] -> Notice is not published yet." -ForegroundColor Red
Read-Host "Press ENTER after verifying Loop 3 to continue"

# Loop 4: Notices & Corrigendum -> Publish -> New Chat (Got Info) -> Ask Syllabus (No Answer)
Write-Host ""
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  LOOP 4/5: Notices & Corrigendum Lineage" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  1. INGEST & PUBLISH today's notice in Admin -> Notices -> Upload notice:"
Write-Host "     $DummyDir\04_notices\*_046_*.txt (Department: ALL)"
Write-Host "  2. TEST ON NEW CHAT (as 24B91A05U0):"
Write-Host "     - Start a NEW CHAT and ask: 'Where is today's AI & RAG Systems Tech Talk?'"
Write-Host "       [GOT INFO] -> Says Seminar Hall 1 at 04:30 PM." -ForegroundColor Green
Write-Host "  3. INGEST & PUBLISH CORRIGENDUM:"
Write-Host "     - Upload $DummyDir\04_notices\*_047_ALL.txt, select notice #046 under 'Corrects a published notice', and Publish."
Write-Host "     - Start a NEW CHAT and ask: 'Where is today's AI & RAG Systems Tech Talk?'"
Write-Host "       [GOT UPDATED INFO] -> Now shows Main Auditorium." -ForegroundColor Green
Write-Host "  4. PREPARE NEXT LOOP (on a NEW CHAT):"
Write-Host "     - Ask: 'What is in Unit 2 of CS3101 R23 syllabus?'"
Write-Host "       [EXPECT NO ANSWER] -> Syllabus document is not uploaded yet." -ForegroundColor Red
Read-Host "Press ENTER after verifying Loop 4 to continue"

# Loop 5: Documents (Syllabi, Policies, Practice) -> New Chat (Got Info) + RBAC Check
Write-Host ""
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  LOOP 5/5: Documents (Syllabi/Policies) & RBAC Check" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  1. INGEST in Admin -> Records -> Documents -> 'Add document':"
Write-Host "     $DummyDir\03_documents\syllabi\CS3101_R23_syllabus.txt (Category: Syllabi, Dept: CSE, Sem: 5, R23)"
Write-Host "     (Also upload remaining syllabi, policies, and practice banks.)"
Write-Host "  2. TEST ON NEW CHAT (as 24B91A05U0):"
Write-Host "     - Start a NEW CHAT and ask: 'What is in Unit 2 of CS3101 R23 syllabus?'"
Write-Host "       [GOT INFO] -> Cites Unit 2 from the uploaded syllabus." -ForegroundColor Green
Write-Host "  3. NEGATIVE TEST (Role-Based Access Control):"
Write-Host "     - While logged in as Student 24B91A05U0, navigate to http://127.0.0.1:5173/admin"
Write-Host "       [BLOCKED] -> Access is denied / redirected (403 for admin APIs)." -ForegroundColor Red
Write-Host ""
Write-Host "============================================================" -ForegroundColor Green
Write-Host "  ALL DATA INGESTED & VERIFIED!" -ForegroundColor Green
Write-Host "============================================================" -ForegroundColor Green
Write-Host "  Your .pilot\demo database now holds all verified data."
Write-Host "  During your presentation, close these windows and simply run:"
Write-Host "    4_Presentation_Run.bat" -ForegroundColor Cyan
