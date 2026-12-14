@echo off
title EduRAG - Clear Data (Keep Credentials)
cd /d "%~dp0"

echo ============================================================
echo   EduRAG - Clear All Data (Keeping Credentials)
echo ============================================================
echo.
echo   IMPORTANT: Please close any running EduRAG Backend/Frontend
echo   server windows before continuing!
echo.
set /p confirm="Are you sure you want to clear all ingested data? (y/N): "
if /i not "%confirm%"=="y" (
    echo Cancelled.
    pause
    exit /b 0
)

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] .venv not found. Please run 1_Setup_Env_And_API_Keys.bat first.
    pause
    exit /b 1
)

".venv\Scripts\python.exe" "%~dp0handover_scripts\clear_data_keep_credentials.py"
if errorlevel 1 (
    echo.
    echo [ERROR] Failed to clear data. See message above.
    pause
    exit /b 1
)
echo.
pause
