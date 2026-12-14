# EduRAG frontend

Use Node.js 22.12 or newer. From this directory, install dependencies and start the Vite development server.

```powershell
npm.cmd ci
npm.cmd run dev
```

Open `http://127.0.0.1:5173` and sign in using credentials from the pilot provisioning command. Vite forwards relative `/api` requests to FastAPI at `http://127.0.0.1:8000`. If the backend or an isolated fixture listens elsewhere, set the target before starting Vite:

```powershell
$env:EDURAG_API_TARGET = 'http://127.0.0.1:8010'
npm.cmd run dev
```

## Scripts

```powershell
npm.cmd run typecheck
npm.cmd run build
npm.cmd run preview
```

Browser end-to-end tests live in [`e2e/test_pilot_browser.py`](e2e/test_pilot_browser.py).

## Routes

- `/` — Student dashboard
- `/chat` — Student conversations
- `/admin` — Admin workspace (records, schedules, notices, student access, database)
- `/dev` — Developer pipeline lab (`DevLab`)
- `/dev2` — Backend experiment workbench (`DevWorkbench`)
