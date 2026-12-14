@echo off
title EduRAG - Step 1: Environment & API Keys Setup
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0handover_scripts\setup_env.ps1"
if errorlevel 1 (
    echo.
    echo [ERROR] Setup encountered an issue. Please review the messages above.
    pause
    exit /b 1
)
echo.
pause
