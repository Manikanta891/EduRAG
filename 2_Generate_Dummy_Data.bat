@echo off
title EduRAG - Step 2: Generate Dynamic Dummy Data
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] .venv not found. Please run 1_Setup_Env_And_API_Keys.bat first.
    pause
    exit /b 1
)

".venv\Scripts\python.exe" "%~dp0handover_scripts\generate_dummy_data.py"
if errorlevel 1 (
    echo.
    echo [ERROR] Dummy data generation failed.
    pause
    exit /b 1
)
echo.
pause
