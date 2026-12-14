param(
    [switch]$MinimizedWindows
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$VenvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
$PilotData = Join-Path $ProjectRoot ".pilot\demo"
$FrontendDir = Join-Path $ProjectRoot "frontend"

if (-not (Test-Path $VenvPython)) {
    Write-Host "[ERROR] .venv not found. Run 1_Setup_Env_And_API_Keys.bat first." -ForegroundColor Red
    exit 1
}
if (-not (Test-Path $PilotData)) {
    Write-Host "[ERROR] .pilot\demo not found. Run 1_Setup_Env_And_API_Keys.bat first." -ForegroundColor Red
    exit 1
}

$WinStyle = if ($MinimizedWindows) { "Minimized" } else { "Normal" }

# Backend startup command (single worker required for embedded ChromaDB & BM25)
# Uses real system today date so dynamic dummy data dates align with 'today'.
$BackendCmd = @"
Set-Location '$ProjectRoot'
`$env:SQLITE_DB_PATH = '$PilotData\edurag.db'
`$env:CHROMA_DB_PATH = '$PilotData\chroma'
`$env:EMBEDDING_CACHE_DB_PATH = '$PilotData\embedding_cache.db'
`$env:BM25_INDEX_PATH = '$PilotData\indices\bm25.joblib'
Remove-Item Env:EDURAG_PILOT_DATE -ErrorAction SilentlyContinue
Write-Host '=== EduRAG Backend API (http://127.0.0.1:8000) ===' -ForegroundColor Cyan
& '$VenvPython' -m uvicorn src.api.main:app --host 127.0.0.1 --port 8000
"@

$FrontendCmd = @"
Set-Location '$FrontendDir'
Write-Host '=== EduRAG Frontend UI (http://127.0.0.1:5173) ===' -ForegroundColor Cyan
npm.cmd run dev -- --host 127.0.0.1
"@

Write-Host "Starting Backend API (port 8000) and Frontend UI (port 5173)..." -ForegroundColor Yellow
$backendProc = Start-Process powershell -ArgumentList "-NoExit", "-NoProfile", "-Command", $BackendCmd -WindowStyle $WinStyle -PassThru
$frontendProc = Start-Process powershell -ArgumentList "-NoExit", "-NoProfile", "-Command", $FrontendCmd -WindowStyle $WinStyle -PassThru

# Wait for both ports to respond
$maxWaitSeconds = 45
$elapsed = 0
$ready = $false
while ($elapsed -lt $maxWaitSeconds) {
    Start-Sleep -Seconds 2
    $elapsed += 2
    $apiUp = $false
    $uiUp = $false
    try {
        $c1 = New-Object System.Net.Sockets.TcpClient("127.0.0.1", 8000)
        $c1.Close()
        $apiUp = $true
    } catch {}
    try {
        $c2 = New-Object System.Net.Sockets.TcpClient("127.0.0.1", 5173)
        $c2.Close()
        $uiUp = $true
    } catch {}

    if ($apiUp -and $uiUp) {
        $ready = $true
        break
    }
    Write-Host "  Waiting for servers... ($elapsed s)" -ForegroundColor DarkGray
}

if ($ready) {
    Write-Host "Both servers are UP! Opening http://127.0.0.1:5173 in your browser..." -ForegroundColor Green
    Start-Process "http://127.0.0.1:5173"
} else {
    Write-Host "[WARN] Servers took longer than $maxWaitSeconds s. Check the Backend/Frontend windows." -ForegroundColor DarkYellow
}

return @{
    BackendPid = $backendProc.Id
    FrontendPid = $frontendProc.Id
}
