@echo off
rem One-click Windows setup for session-dial. Safe to rerun.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1"
echo.
pause
