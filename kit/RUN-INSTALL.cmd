@echo off
setlocal
cd /d "%~dp0"
set "PP=%LOCALAPPDATA%\PhotoPipeline"
if exist "%PP%\.installed" (
  if exist "%PP%\venv\Scripts\python.exe" (
    echo Existing PhotoPipeline install found. Updating code; photos, data, and Chrome profile stay.
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0deploy\update.ps1" %*
  ) else (
    echo Existing install is incomplete. Reinstalling from scratch; existing photos and data will be removed.
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0deploy\install.ps1" -Force %*
  )
) else (
  python -c "import sys;sys.exit(0 if sys.version_info>=(3,10) else 1)" >nul 2>nul
  if errorlevel 1 (
    if exist "%~dp0python-3.11.9-amd64.exe" (
      echo Installing Python 3.11.9 for the current user...
      "%~dp0python-3.11.9-amd64.exe" /quiet InstallAllUsers=0 PrependPath=1 Include_pip=1 Include_test=0
    ) else (
      echo Python 3.10 or newer is required. Install it from python.org and run this again.
      pause
      exit /b 1
    )
  )
  powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0deploy\install.ps1" %*
)
echo.
pause
