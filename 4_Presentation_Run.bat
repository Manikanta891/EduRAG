@echo off
title EduRAG - Presentation Launcher
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0handover_scripts\run_presentation.ps1"
echo.
pause
