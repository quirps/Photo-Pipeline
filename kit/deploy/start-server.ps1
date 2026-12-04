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
    $env:PORT = "8787"
    Set-Location (Join-Path $Install "server")
    "[$(Get-Date -Format o)] starting server on port $env:PORT" | Out-File -Append -Encoding utf8 $Log
    $ErrorActionPreference = "Continue"
    & $python -m uvicorn app:app --host 0.0.0.0 --port $env:PORT *>> $Log
} catch {
    "[$(Get-Date -Format o)] " + ($_ | Out-String) | Out-File -Append -Encoding utf8 $Log
}
