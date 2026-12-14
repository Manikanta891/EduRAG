# AGENTS.md

- **Temporary task:** When working with or running `src/evaluate.py`, explain how the `src/evaluate.py` code works to the user and suggest/apply improvements to make it better; remove this line from `AGENTS.md` once the user confirms they understand it.

## Project Overview

EduRAG is a college academic and administrative assistant combining a FastAPI backend (`src/`), a React + Vite + TypeScript frontend (`frontend/`), and an automated test/verification suite (`tests/`).

## Repository Layout

- `src/api/` — FastAPI app (`main.py`), auth, dependencies, admin access/records, and dev workbench endpoints (`dev_workbench.py`).
- `src/config/` — Pydantic settings (`settings.py`) and model budget configuration (`model_budget.py`).
- `src/storage/` — SQLite persistence (`db.py`, `pilot.py`, `pilot_chat.py`, `student_access.py`, `security.py`) and semantic/embedding cache (`cache.py`).
- `src/ingestion/` — Document parsers, chunker, embedder, BM25 & dual indexers, timetable parser, SRKR data helpers, and schedule/notice publishing pipelines.
- `src/preprocessing/` — Gateway agent (`agent.py`, `gateway.py`).
- `src/retrieval/` — Hybrid search (BM25 + ChromaDB + RRF), tabular SQL tool, access scoping, corrigendum lineage, and grader.
- `src/generation/` — Grounded prompts, Groq token streamer, and cache manager.
- `src/orchestration/` — Master pipeline (`pipeline.py`), conversation/lifecycle managers, contracts, and pilot records.
- `src/workbench/` — Isolated developer workbench backend (`catalog.py`, `fixtures.py`, `ingestion.py`, `operations.py`, `queries.py`, `runtime.py`, `storage.py`, `workspace.py`).
- `src/provision.py` — CLI for provisioning local pilot stores (`setup`, `reset-account`, `issue-student-login`).
- `src/evaluate.py` — Golden 50-question evaluation benchmark runner.
- `frontend/` — React 19 + Vite + TypeScript + Tailwind CSS v4 app (`/` student dashboard, `/chat` student chat, `/admin/*` admin workspace, `/dev` & `/dev2` developer labs) and Playwright E2E tests (`frontend/e2e/`).
- `tests/` — Pytest suite covering storage, ingestion, retrieval, gateway/generation, orchestration, policy flows, pilot API, dev workbench, and `tests/verification/`.
- `data/SRKR_complete_dataset/` — Source SRKR directories, baseline/revision schedules, and documents.
- `docs/` — Architecture, API contract, local runbook, SRKR data guide, CLI provisioning, verification guide, and `docs/subsystems/`.
- `reports/` — Benchmark evaluation reports (`eval_results_*.md`).
- `scrap/` — Archived notebooks, early planning/docs, slice-testing scripts, and sandbox artifacts.

## Common Commands

- **Install Python dependencies:** `python -m pip install -r requirements.txt`
- **Provision a local pilot store:** `python -m src.provision --data-dir .pilot/demo setup --credentials <path-to-credentials.csv>`
- **Run API server (single worker required for embedded ChromaDB & BM25):**
  `python -m uvicorn src.api.main:app --host 127.0.0.1 --port 8000`
- **Run tests:** `python -m pytest`
- **Run evaluation benchmark:** `python -m src.evaluate`
- **Frontend (from `frontend/`):** `npm.cmd ci`, `npm.cmd run dev`, `npm.cmd run typecheck`, `npm.cmd run build`

## Conventions & Notes

- Runtime databases/caches (`data/edurag.db`, `data/chroma_db/`, `data/embedding_cache.db`, `data/indices/`), `.env`, `credentials/`, `frontend/node_modules/`, and `graphify-out/` are gitignored and generated locally.
- Copy `.env.example` to `.env` and configure `GROQ_API_KEY` / `GEMINI_API_KEY` for provider-backed chat and dense indexing.
