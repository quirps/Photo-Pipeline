@echo off
setlocal
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0deploy\update.ps1" %*
echo.
echo After the update, open chrome://extensions and click Reload on Photo Pipeline Filler.
pause
