@echo off
setlocal
set "DIR=%~dp0"
set "SCRIPT=%DIR%lightness_dump.py"
set "PP_PY=%LOCALAPPDATA%\PhotoPipeline\venv\Scripts\python.exe"

if exist "%PP_PY%" (
  "%PP_PY%" "%SCRIPT%" %*
  goto :done
)

where python >nul 2>nul
if %errorlevel%==0 (
  python "%SCRIPT%" %*
  goto :done
)

where py >nul 2>nul
if %errorlevel%==0 (
  py -3 "%SCRIPT%" %*
  goto :done
)

echo Python was not found. Install Python 3.9+ and run: pip install -r "%DIR%requirements.txt"
exit /b 1

:done
