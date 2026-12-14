# EduRAG Windows Handover & Step-by-Step Guide

Welcome to **EduRAG** — an AI-powered academic and administrative assistant for colleges. This guide is designed so you can set up, test, ingest data, and present the entire system on Windows without needing to know the internal code first.

---

## Quick Overview of the 4-Step Windows Workflow

Run these `.bat` files from the project root in order:

| Step | File to Double-Click | What It Does |
| --- | --- | --- |
| **1** | [`1_Setup_Env_And_API_Keys.bat`](1_Setup_Env_And_API_Keys.bat) | Creates `.venv`, installs Python + Frontend packages, helps you configure **Groq** & **Google AI Studio (Gemini Embeddings)** API keys in `.env`, provisions `.pilot/demo`, and syncs guaranteed-working login passwords. |
| **2** | [`2_Generate_Dummy_Data.bat`](2_Generate_Dummy_Data.bat) | Generates full SRKR-scale datasets in `handover_dummy_data/` anchored to **today's system date** (120 students, 24 faculty, 120 class periods, 48 exam papers, 2,880 seating rows, 60 notices, and 50 documents). |
| **3** | [`3_Test_And_Ingest_Walkthrough.bat`](3_Test_And_Ingest_Walkthrough.bat) | Starts the Backend & Frontend servers, prints your working logins, opens the app, and guides you loop-by-loop to ingest every dataset, verify it in Admin & Student logins, and run positive/negative test cases. |
| **4** | [`4_Presentation_Run.bat`](4_Presentation_Run.bat) | Clean demo-day launcher! Starts the entire system using your already-ingested `.pilot/demo` database and opens `http://127.0.0.1:5173`. |
| **Reset** | [`0_Reset_Data_Keep_Credentials.bat`](0_Reset_Data_Keep_Credentials.bat) | Clears all ingested data, caches, and Chroma/BM25 indices while **preserving and re-syncing** all logins from `credentials/`. |

---

## Step 1: API Keys & Guaranteed Working Logins

1. **Groq API Key (`GROQ_API_KEY`)** — Powers fast LLM chat & routing: <https://console.groq.com/keys>
2. **Gemini API Key (`GEMINI_API_KEY`)** — Powers Google AI Studio embeddings (`models/gemini-embedding-001`): <https://aistudio.google.com/apikey>

`1_Setup_Env_And_API_Keys.bat` automatically provisions `.pilot/demo` and ingests all usernames and passwords from the workspace [`credentials/`](credentials/) folder:
- [`credentials/admin-credentials.csv`](credentials/admin-credentials.csv)
- [`credentials/srkr-student-credentials.csv`](credentials/srkr-student-credentials.csv)

Those exact logins are printed on screen in Steps 1, 3, and 4, and are preserved whenever you run [`0_Reset_Data_Keep_Credentials.bat`](0_Reset_Data_Keep_Credentials.bat).

---

## Step 2: What Dummy Data Gets Generated? (SRKR-Scale)

Running `2_Generate_Dummy_Data.bat` creates `handover_dummy_data/` using your computer's current date:
- `01_directories/` — `students.csv` (120 students: CSE & ECE, Sem 5, Sec A & B) and `faculty.csv` (24 faculty)
- `02_schedules/class_routines/` — 4 CSVs (120 class periods)
- `02_schedules/exam_schedules/` — 10 CSVs across 5 cycles (`lab_internal`, `mid_1`, `mid_2` starting **today**, `lab_external`, `semester_exam`)
- `02_schedules/seating_arrangements/` — 10 CSVs (2,880 seat assignments; past cycles marked `ARCHIVED_PAST_CYCLE`, today/future marked `ACTIVE_CURRENT`)
- `03_documents/` — 18 syllabi, 18 practice banks, 12 policies, 2 service directories
- `04_notices/` — 60 circulars spanning past 45 days, **today** (`#046`), a **corrigendum** (`#047`), and upcoming events

---

## Step 3: Test Cases Reference (What Should & Should Not Work)

### Positive Test Cases (SHOULD WORK)
1. **No Timetable Before Upload:** After importing only students & faculty, student asks *"Tell me about my class timetable."* -> Has no timetable info yet and will not answer.
2. **Published Timetable:** After publishing `CSE_S5_a.csv`, student `24B91A05U0` asks *"What is my Monday class timetable?"* -> Shows Monday slots in `C-301`.
3. **Today & Future Exams + Seating:** Student `24B91A05U0` asks *"When is my Mid-2 CS3101 exam and where is my seat?"* -> Returns today's date, `GCC Block`, `GCC-101`, `Desk-01`.
4. **Corrigendum Lineage:** After publishing notice `#047` as a correction to notice `#046`, asking *"Where is today's AI & RAG Systems Tech Talk?"* reflects the updated venue (`Main Auditorium`).
5. **Syllabus & Policy RAG:** After uploading `CS3101_R23_syllabus.txt` and policies, asking *"What is in Unit 2 of CS3101?"* or *"What is the attendance policy?"* cites the uploaded document.

### Negative / Boundary Test Cases (SHOULD NOT WORK)
1. **Unpublished Drafts:** Upload a schedule and leave it as **Draft** (do not click Publish). Student chat & dashboard must **not** show it.
2. **Cross-Student Privacy:** Logged in as `24B91A05U0` (CSE A), ask *"Where is 24B91A05X0 (CSE B) sitting?"* -> Blocked by row-level student scoping.
3. **Archived Seating:** `Lab Internal` and `Mid-1` seating rows are marked `ARCHIVED_PAST_CYCLE` -> Hidden from active student seating.
4. **Role-Based Access Control (RBAC):** While logged in as a Student, navigate to `http://127.0.0.1:5173/admin` -> Access is denied / blocked.

---

## Project Folder Map (For Reference)

- `src/` — FastAPI backend, RAG pipeline, retrieval, storage, and `provision.py` CLI
- `frontend/` — React + TypeScript + Vite web app
- `docs/` — Detailed technical docs ([architecture.md](docs/architecture.md), [local_runbook.md](docs/local_runbook.md), [srkr_data_guide.md](docs/srkr_data_guide.md))
- `tests/` — Automated `pytest` verification suite
