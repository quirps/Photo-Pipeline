$ErrorActionPreference = "Stop"
$Install = $PSScriptRoot
$Log = Join-Path $Install "server.log"

try {
    $python = Join-Path $Install "venv\Scripts\python.exe"
    if (-not (Test-Path $python)) {
        throw "Python environment missing. Run install.ps1 again."
    }
    $env:PIPELINE_STORAGE = Join-Path $Install "storage"
    $env:PIPELINE_CLEANUP_ROOT = Join-Path $Install "cleanup"
    $env:PIPELINE_DAILY_ROOT = Join-Path $Install "daily"
    $env:PIPELINE_DAILY_EXTRA_SOURCES = Join-Path $env:USERPROFILE "Documents\Temp"
    # Offload the rembg wash to the home PC via git (kit/tools/stage_bus.py).
    # Set to "0" to stage locally again. See kit/docs/offload-home.md.
    $env:PIPELINE_STAGE_EXTERNAL = "1"
    # Never run the CPU-heavy wash on this PC as a "stuck relay" fallback;
    # staging must happen on the home server. Frames stay queued until relayed.
    $env:PIPELINE_STAGE_FALLBACK = "0"
    $env:PORT = "8787"
    Set-Location (Join-Path $Install "server")
    "[$(Get-Date -Format o)] starting server on port $env:PORT" | Out-File -Append -Encoding utf8 $Log
    $ErrorActionPreference = "Continue"
    & $python -m uvicorn app:app --host 0.0.0.0 --port $env:PORT *>> $Log
} catch {
    "[$(Get-Date -Format o)] " + ($_ | Out-String) | Out-File -Append -Encoding utf8 $Log
}
