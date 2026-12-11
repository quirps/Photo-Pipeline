@echo off
setlocal EnableExtensions EnableDelayedExpansion

rem %~dp0 always includes a trailing backslash (e.g., C:\app\)
set "INSTALL=%~dp0"
if "%INSTALL:~-1%"=="\" set "INSTALL=%INSTALL:~0,-1%"

set "LOG=%INSTALL%\server.log"
set "PYTHON=%INSTALL%\venv\Scripts\python.exe"

if not exist "%PYTHON%" (
    call :log_msg "ERROR: Python environment missing. Run install.ps1 again."
    echo Python environment missing. Run install.ps1 again. >&2
    exit /b 1
)

set "PIPELINE_STORAGE=%INSTALL%\storage"
set "PIPELINE_CLEANUP_ROOT=%INSTALL%\cleanup"
rem Offload rembg wash to the home PC via git (kit/tools/stage_bus.py). Set to 0 to stage locally.
set "PIPELINE_STAGE_EXTERNAL=1"
rem Never run the CPU-heavy wash here as a stuck-relay fallback; stage on the home server.
set "PIPELINE_STAGE_FALLBACK=0"
set "PORT=8787"

if not exist "%INSTALL%\server" (
    call :log_msg "ERROR: Server directory missing at %INSTALL%\server"
    echo Server directory missing at "%INSTALL%\server". >&2
    exit /b 1
)

pushd "%INSTALL%\server" >nul 2>&1
if errorlevel 1 (
    call :log_msg "ERROR: Failed to change directory to %INSTALL%\server"
    exit /b 1
)

for /f "tokens=1-4 delims=/ " %%a in ("%date%") do set "DATESTR=%%a-%%b-%%c"
call :log_msg "[%DATE% %TIME%] starting server on port %PORT%"

"%PYTHON%" -m uvicorn app:app --host 0.0.0.0 --port %PORT% >> "%LOG%" 2>&1
set "EXIT_CODE=%ERRORLEVEL%"

popd >nul 2>&1

if not "%EXIT_CODE%"=="0" (
    call :log_msg "[%DATE% %TIME%] uvicorn exited with code %EXIT_CODE%"
    exit /b %EXIT_CODE%
)

exit /b 0

:log_msg
>> "%LOG%" echo %~1
exit /b 0