# EduRAG

An AI-powered academic and administrative assistant for colleges, delivering grounded answers from uploaded documents (syllabi, practice banks, policies, class timetables, exam schedules, seating arrangements, and official notices) with strict role-based access control.

---

## Key Features

- **Hybrid Retrieval (RRF):** Combines dense semantic search (**ChromaDB** + Google AI Studio `models/gemini-embedding-001`), sparse lexical search (**BM25**), and structured **SQLite** queries.
- **Fast Grounded Generation:** Streams cited responses using **Groq** (`openai/gpt-oss-120b` / `openai/gpt-oss-20b`) with semantic caching and strict source grounding.
- **Draft -> Review -> Publish Workflow:** Admins upload CSV timetables and seating arrangements as drafts, preview parsed rows, and publish or restore live versions safely.
- **Row-Level Student Scoping & RBAC:** Students can only access their own exam seating and department/semester/section-scoped schedules, documents, and notices; admin routes are strictly isolated.
- **Notice Corrigendum Lineage:** Official correction notices supersede earlier notices while preserving version lineage.
- **One-Click Windows Handover Suite:** Automated `.bat` / PowerShell scripts for environment setup, API key verification, dynamic SRKR-scale test data generation, guided ingestion walkthroughs, and demo-day launching.

---

## Tech Stack

- **Backend:** Python 3.11+, FastAPI, Uvicorn (single worker), SQLite, ChromaDB, BM25 (`joblib`), Groq SDK, Google GenAI SDK (`models/gemini-embedding-001`, 3,072-dim)
- **Frontend:** React 19, TypeScript, Vite, Tailwind CSS v4
- **Testing & Evaluation:** `pytest`, Playwright E2E (`frontend/e2e/`), 50-question golden evaluation benchmark (`src/evaluate.py`)

---

## Windows Quick Start (Recommended for Handover)

Double-click these files from the project root in order (see [`HANDOVER_GUIDE.md`](HANDOVER_GUIDE.md) for full details):

| Step | Script | Purpose |
| --- | --- | --- |
| **1** | [`1_Setup_Env_And_API_Keys.bat`](1_Setup_Env_And_API_Keys.bat) | Creates `.venv`, installs Python & frontend dependencies, configures & verifies `GROQ_API_KEY` and `GEMINI_API_KEY` in `.env`, provisions `.pilot/demo`, and syncs logins from `credentials/`. |
| **2** | [`2_Generate_Dummy_Data.bat`](2_Generate_Dummy_Data.bat) | Generates SRKR-scale test datasets in `handover_dummy_data/` anchored to today's system date (120 students, 24 faculty, 120 class periods, 48 exam papers, 2,880 seating rows, 60 notices, and 50 documents). |
| **3** | [`3_Test_And_Ingest_Walkthrough.bat`](3_Test_And_Ingest_Walkthrough.bat) | Launches the backend & frontend servers, prints active logins, and walks you loop-by-loop through ingesting data and verifying positive & negative test cases. |
| **4** | [`4_Presentation_Run.bat`](4_Presentation_Run.bat) | Clean demo-day launcher using your already-ingested `.pilot/demo` database; opens `http://127.0.0.1:5173`. |
| **Reset** | [`0_Reset_Data_Keep_Credentials.bat`](0_Reset_Data_Keep_Credentials.bat) | Clears all ingested data, caches, and Chroma/BM25 indices while preserving and re-syncing `credentials/`. |

---

## Workspace Structure

- [`src/`](src/): FastAPI backend (`api`), config (`config`), SQLite & cache persistence (`storage`), document/schedule ingestion (`ingestion`), gateway (`preprocessing`), hybrid retrieval (`retrieval`), grounded streaming (`generation`), orchestration (`orchestration`), developer workbench (`workbench`), provisioning CLI (`provision.py`), and benchmark runner (`evaluate.py`).
- [`frontend/`](frontend/): React + Vite + TypeScript web app (`/` student dashboard, `/chat` student chat, `/admin/*` admin workspace, `/dev` & `/dev2` developer labs) and Playwright E2E tests (`frontend/e2e/`).
- [`handover_scripts/`](handover_scripts/): PowerShell and Python automation powering the `.bat` handover workflow.
- [`credentials/`](credentials/): Demo admin and student login CSVs (`admin-credentials.csv`, `srkr-student-credentials.csv`).
- [`data/`](data/): Source `SRKR_complete_dataset/`. Local runtime stores (`edurag.db`, `chroma_db/`, `embedding_cache.db`, `indices/`) are generated locally and gitignored.
- [`tests/`](tests/): Automated `pytest` suite covering storage, ingestion, retrieval, gateway/generation, policy flows, orchestration, pilot API, dev workbench, and `tests/verification/`.
- [`reports/`](reports/): Evaluation benchmark scorecards (`eval_results_*.md`).

---

## Manual Setup & Developer Commands

1. **Install dependencies & configure `.env`:**
   ```powershell
   python -m pip install -r requirements.txt
   Copy-Item .env.example .env
   ```
   Set `GROQ_API_KEY` and `GEMINI_API_KEY` in `.env` (see [`.env.example`](.env.example)).

2. **Provision a local pilot store:**
   ```powershell
   python -m src.provision --data-dir .pilot/demo setup --credentials .\.pilot\demo-credentials.csv
   ```

3. **Run the backend & frontend:**
   ```powershell
   # Single worker required for embedded ChromaDB & BM25
   python -m uvicorn src.api.main:app --host 127.0.0.1 --port 8000
   ```
   ```powershell
   Set-Location frontend
   npm.cmd ci
   npm.cmd run dev -- --host 127.0.0.1
   ```

4. **Run tests & evaluation:**
   ```powershell
   python -m pytest
   python -m src.evaluate
   ```
