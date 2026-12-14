$ErrorActionPreference = "Stop"

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  EduRAG Handover - Step 1: Environment & API Keys Setup" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host ""

$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

# 1. Check Python & Node.js
Write-Host "[1/5] Checking Python and Node.js..." -ForegroundColor Yellow
try {
    $pyVer = python --version 2>&1
    Write-Host "  Found $pyVer" -ForegroundColor Green
} catch {
    Write-Host "  [ERROR] Python is not installed or not in PATH." -ForegroundColor Red
    Write-Host "  Install Python 3.11+ from https://www.python.org/downloads/ (check 'Add to PATH')."
    exit 1
}

try {
    $nodeVer = node --version 2>&1
    Write-Host "  Found Node.js $nodeVer" -ForegroundColor Green
} catch {
    Write-Host "  [ERROR] Node.js is not installed or not in PATH." -ForegroundColor Red
    Write-Host "  Install Node.js LTS from https://nodejs.org/"
    exit 1
}

# 2. Create Python Virtual Environment (.venv)
Write-Host ""
Write-Host "[2/5] Setting up Python virtual environment (.venv)..." -ForegroundColor Yellow
$VenvDir = Join-Path $ProjectRoot ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"

if (-not (Test-Path $VenvPython)) {
    Write-Host "  Creating .venv..."
    python -m venv $VenvDir
    if ($LASTEXITCODE -ne 0) { exit 1 }
    Write-Host "  .venv created." -ForegroundColor Green
} else {
    Write-Host "  .venv already exists. Reusing it." -ForegroundColor Green
}

Write-Host "  Installing Python dependencies from requirements.txt (this may take a few minutes)..."
& $VenvPython -m pip install --upgrade pip --quiet
& $VenvPython -m pip install -r (Join-Path $ProjectRoot "requirements.txt")
if ($LASTEXITCODE -ne 0) {
    Write-Host "  [ERROR] Failed to install Python dependencies." -ForegroundColor Red
    exit 1
}
Write-Host "  Python dependencies installed." -ForegroundColor Green

# 3. Install Frontend Dependencies
Write-Host ""
Write-Host "[3/5] Setting up Frontend dependencies (frontend/node_modules)..." -ForegroundColor Yellow
$FrontendDir = Join-Path $ProjectRoot "frontend"
$NodeModules = Join-Path $FrontendDir "node_modules"
if (-not (Test-Path $NodeModules)) {
    Push-Location $FrontendDir
    try {
        npm.cmd ci
        if ($LASTEXITCODE -ne 0) { throw "npm ci failed" }
    } finally {
        Pop-Location
    }
    Write-Host "  Frontend dependencies installed." -ForegroundColor Green
} else {
    Write-Host "  frontend\node_modules already exists. Skipping npm ci." -ForegroundColor Green
}

# 4. Configure .env with Groq & Google AI Studio (Gemini Embeddings) API Keys
Write-Host ""
Write-Host "[4/5] Configuring .env (Groq LLM + Google AI Studio Embeddings)..." -ForegroundColor Yellow
$EnvFile = Join-Path $ProjectRoot ".env"
$EnvExample = Join-Path $ProjectRoot ".env.example"

if (-not (Test-Path $EnvFile)) {
    Copy-Item $EnvExample $EnvFile
    Write-Host "  Created .env from .env.example." -ForegroundColor Green
} else {
    Write-Host "  Found existing .env file." -ForegroundColor Green
}

$envLines = Get-Content $EnvFile

function Get-EnvValue($lines, $key) {
    foreach ($line in $lines) {
        if ($line -match "^\s*$key\s*=\s*(.*)$") {
            return $Matches[1].Trim().Trim('"').Trim("'")
        }
    }
    return ""
}

function Set-EnvValue($filePath, $key, $newValue) {
    $content = Get-Content $filePath
    $updated = $false
    $newContent = foreach ($line in $content) {
        if ($line -match "^\s*$key\s*=") {
            $updated = $true
            "$key=`"$newValue`""
        } else {
            $line
        }
    }
    if (-not $updated) {
        $newContent += "$key=`"$newValue`""
    }
    Set-Content -Path $filePath -Value $newContent -Encoding UTF8
}

$currentGroq = Get-EnvValue $envLines "GROQ_API_KEY"
$currentGemini = Get-EnvValue $envLines "GEMINI_API_KEY"

$needsGroq = [string]::IsNullOrWhiteSpace($currentGroq) -or ($currentGroq -eq "your_groq_api_key_here")
$needsGemini = [string]::IsNullOrWhiteSpace($currentGemini) -or ($currentGemini -eq "your_gemini_api_key_here")

Write-Host ""
Write-Host "  --- API Key Guide ---" -ForegroundColor Cyan
Write-Host "  1) GROQ_API_KEY   : Used for fast LLM chat & routing."
Write-Host "                      Get it free at: https://console.groq.com/keys"
Write-Host "  2) GEMINI_API_KEY : Used for Google AI Studio Embeddings (gemini-embedding-001)."
Write-Host "                      Get it free at: https://aistudio.google.com/apikey"
Write-Host ""

if ($needsGroq) {
    $groqInput = Read-Host "  Paste your GROQ_API_KEY (or press Enter to skip for now)"
    if (-not [string]::IsNullOrWhiteSpace($groqInput)) {
        Set-EnvValue $EnvFile "GROQ_API_KEY" $groqInput.Trim()
        Write-Host "  Saved GROQ_API_KEY to .env." -ForegroundColor Green
    } else {
        Write-Host "  [WARN] GROQ_API_KEY not set. Chat will not work until you add it to .env." -ForegroundColor DarkYellow
    }
} else {
    Write-Host "  GROQ_API_KEY is already configured in .env." -ForegroundColor Green
    $changeGroq = Read-Host "  Do you want to replace GROQ_API_KEY? (y/N)"
    if ($changeGroq -match "^[yY]") {
        $groqInput = Read-Host "  Paste new GROQ_API_KEY"
        if (-not [string]::IsNullOrWhiteSpace($groqInput)) {
            Set-EnvValue $EnvFile "GROQ_API_KEY" $groqInput.Trim()
            Write-Host "  Updated GROQ_API_KEY." -ForegroundColor Green
        }
    }
}

if ($needsGemini) {
    $geminiInput = Read-Host "  Paste your GEMINI_API_KEY from AI Studio (or press Enter to skip for now)"
    if (-not [string]::IsNullOrWhiteSpace($geminiInput)) {
        Set-EnvValue $EnvFile "GEMINI_API_KEY" $geminiInput.Trim()
        Write-Host "  Saved GEMINI_API_KEY to .env." -ForegroundColor Green
    } else {
        Write-Host "  [WARN] GEMINI_API_KEY not set. Dense vector embeddings will not work until you add it to .env." -ForegroundColor DarkYellow
    }
} else {
    Write-Host "  GEMINI_API_KEY is already configured in .env." -ForegroundColor Green
    $changeGemini = Read-Host "  Do you want to replace GEMINI_API_KEY? (y/N)"
    if ($changeGemini -match "^[yY]") {
        $geminiInput = Read-Host "  Paste new GEMINI_API_KEY"
        if (-not [string]::IsNullOrWhiteSpace($geminiInput)) {
            Set-EnvValue $EnvFile "GEMINI_API_KEY" $geminiInput.Trim()
            Write-Host "  Updated GEMINI_API_KEY." -ForegroundColor Green
        }
    }
}

Write-Host ""
Write-Host "  Verifying API keys (Groq & Gemini Embeddings)..." -ForegroundColor Yellow
& $VenvPython (Join-Path $PSScriptRoot "check_api_keys.py")

# 5. Provision Isolated Pilot Data Store (.pilot/demo) & Sync Guaranteed Working Credentials
Write-Host ""
Write-Host "[5/5] Provisioning local pilot store (.pilot/demo) & syncing logins..." -ForegroundColor Yellow
$PilotData = Join-Path $ProjectRoot ".pilot\demo"
$PilotPrivate = Join-Path $env:LOCALAPPDATA "EduRAG"
New-Item -ItemType Directory -Force -Path $PilotPrivate | Out-Null
$PilotCredentials = Join-Path $PilotPrivate "demo-credentials.csv"
$ActiveLoginsFile = Join-Path $PilotPrivate "active-demo-logins.csv"

# Remove stale demo-credentials.csv only when .pilot\demo does not exist yet
# (src.provision uses O_EXCL and fails if the target CSV already exists).
if (-not (Test-Path (Join-Path $PilotData ".edurag-pilot"))) {
    if (Test-Path $PilotCredentials) {
        Remove-Item $PilotCredentials -Force
    }
    & $VenvPython -m src.provision --data-dir $PilotData setup --credentials $PilotCredentials
    if ($LASTEXITCODE -ne 0) {
        Write-Host "  [ERROR] Pilot provisioning failed." -ForegroundColor Red
        exit 1
    }
} else {
    Write-Host "  Existing .pilot\demo store found. Ensuring accounts are provisioned..."
    $tempSetupCsv = Join-Path $PilotPrivate ("setup-" + [guid]::NewGuid().ToString("N").Substring(0,8) + ".csv")
    & $VenvPython -m src.provision --data-dir $PilotData setup --credentials $tempSetupCsv
    if ($LASTEXITCODE -ne 0) {
        Write-Host "  [ERROR] Pilot setup check failed." -ForegroundColor Red
        exit 1
    }
    if ((Test-Path $tempSetupCsv) -and -not (Test-Path $PilotCredentials)) {
        Move-Item $tempSetupCsv $PilotCredentials -Force
    } elseif (Test-Path $tempSetupCsv) {
        Remove-Item $tempSetupCsv -Force -ErrorAction SilentlyContinue
    }
}

# Always sync credentials from the workspace credentials\ folder into .pilot\demo
# so admin-credentials.csv and srkr-student-credentials.csv work immediately.
Write-Host "  Syncing credentials from workspace credentials\ folder..."
& $VenvPython (Join-Path $PSScriptRoot "sync_credentials_from_folder.py")
if ($LASTEXITCODE -ne 0) {
    Write-Host "  [ERROR] Failed to sync credentials from credentials\ folder." -ForegroundColor Red
    exit 1
}

$WorkspaceCredsDir = Join-Path $ProjectRoot "credentials"
$AdminCredCsv = Join-Path $WorkspaceCredsDir "admin-credentials.csv"
$StudentCredCsv = Join-Path $WorkspaceCredsDir "srkr-student-credentials.csv"

Write-Host ""
Write-Host "============================================================" -ForegroundColor Green
Write-Host "  Step 1 Complete!" -ForegroundColor Green
Write-Host "============================================================" -ForegroundColor Green
Write-Host "  - Python venv         : .venv"
Write-Host "  - Pilot database      : .pilot\demo"
Write-Host "  - Credentials folder  : $WorkspaceCredsDir"
Write-Host ""
Write-Host "  --- ACTIVE LOGINS (from credentials\ folder) ---" -ForegroundColor Cyan
if (Test-Path $AdminCredCsv) {
    foreach ($r in (Import-Csv $AdminCredCsv)) {
        Write-Host ("    {0,-14} | {1,-8} | Password: {2}" -f $r.username, $r.role, $r.password) -ForegroundColor White
    }
}
if (Test-Path $StudentCredCsv) {
    $stuRows = Import-Csv $StudentCredCsv | Select-Object -First 3
    foreach ($r in $stuRows) {
        Write-Host ("    {0,-14} | {1,-8} | Password: {2}" -f $r.username, $r.role, $r.password) -ForegroundColor White
    }
    Write-Host "    ... (see credentials\srkr-student-credentials.csv for all students)" -ForegroundColor DarkGray
}
Write-Host ""
Write-Host "  NEXT STEP: Double-click '2_Generate_Dummy_Data.bat'" -ForegroundColor Cyan
