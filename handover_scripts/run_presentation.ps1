$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$CredsDir = Join-Path $ProjectRoot "credentials"
$AdminCredCsv = Join-Path $CredsDir "admin-credentials.csv"
$StudentCredCsv = Join-Path $CredsDir "srkr-student-credentials.csv"

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  EduRAG - Presentation Mode Launcher" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host ""

& (Join-Path $PSScriptRoot "launch_servers.ps1") -MinimizedWindows | Out-Null

Write-Host ""
Write-Host "============================================================" -ForegroundColor Green
Write-Host "  EduRAG is LIVE for Presentation!" -ForegroundColor Green
Write-Host "============================================================" -ForegroundColor Green
Write-Host "  - Web App URL        : http://127.0.0.1:5173"
Write-Host "  - Backend API        : http://127.0.0.1:8000"
Write-Host "  - Credentials Folder : $CredsDir"
Write-Host ""
Write-Host "  --- DEMO LOGINS (from credentials\ folder) ---" -ForegroundColor Cyan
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
Write-Host "  TIP: Keep the two minimized PowerShell server windows open"
Write-Host "       during your demo. Close them when you are finished."
Write-Host ""
