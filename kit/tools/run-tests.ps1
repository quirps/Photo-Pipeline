# Photo Pipeline test runner
#
# Runs the whole regression suite (pytest + the plain-script gates + the
# extension's node tests). No server, camera, rembg or network is required.
#
#   powershell -ExecutionPolicy Bypass -File kit\tools\run-tests.ps1
#
# Exit code is non-zero if any suite fails.
#
#   -Full  also runs the mandatory end-to-end suite (kit\tools\e2e\run_full.py):
#          real main + stage servers, real rembg, Android emulator + capture APK,
#          headless browser. Slower; see DIRECTIVE-E2E-TESTS.md.

param([switch]$Full)

$ErrorActionPreference = "Stop"

$Kit = Split-Path -Parent $PSScriptRoot
$Repo = Split-Path -Parent $Kit
$script:results = @()
$startedFrom = (Get-Location).Path
Set-Location $Repo

function Resolve-Python {
    if ($env:PP_PYTHON -and (Test-Path $env:PP_PYTHON)) { return $env:PP_PYTHON }
    foreach ($candidate in @(
        (Join-Path $Repo ".venv\Scripts\python.exe"),
        (Join-Path $Kit ".venv\Scripts\python.exe"),
        (Join-Path $Repo "venv\Scripts\python.exe"),
        (Join-Path $Kit "venv\Scripts\python.exe")
    )) {
        if (Test-Path $candidate) { return $candidate }
    }
    return "python"
}

$Python = Resolve-Python
Write-Host "python:  $Python"
Write-Host "repo:    $Repo"

function Run-Step {
    param([string]$Name, [string]$Exe, $CmdArgs)
    Write-Host ""
    Write-Host "== $Name =="
    $start = [System.Diagnostics.Stopwatch]::StartNew()
    & $Exe @CmdArgs
    $code = $LASTEXITCODE
    $start.Stop()
    $script:results += [pscustomobject]@{
        Step = $Name
        Exit = $code
        Seconds = [math]::Round($start.Elapsed.TotalSeconds, 1)
    }
    if ($code -ne 0) { Write-Host "  FAIL ($Name) exit=$code" -ForegroundColor Red }
}

try {
    Run-Step "pytest (kit/tests)" $Python @("-m", "pytest", "kit/tests", "-q")
    Run-Step "pipeline e2e" $Python @((Join-Path $Kit "tools\test_pipeline_e2e.py"))
    Run-Step "fix regressions" $Python @((Join-Path $Kit "tools\test_fixes.py"))
    Run-Step "http api" $Python @((Join-Path $Kit "tools\test_api.py"))
    Run-Step "engine smoke" $Python @((Join-Path $Kit "tools\smoke_test.py"))
    Run-Step "stage service contract" $Python @((Join-Path $Kit "tools\test_stage_service.py"))

    $node = Get-Command node -ErrorAction SilentlyContinue
    if ($node) {
        Run-Step "extension logic (node)" $node.Source @((Join-Path $Kit "extension\tests\pp-logic.test.js"))
    } else {
        Write-Host ""
        Write-Host "== extension logic (node) == SKIPPED (node not found)" -ForegroundColor Yellow
    }

    if ($Full) {
        Run-Step "full e2e (servers + emulator + browser)" $Python @((Join-Path $Kit "tools\e2e\run_full.py"))
    }
} finally {
    Set-Location $startedFrom
}

Write-Host ""
Write-Host "== summary =="
$failed = 0
foreach ($r in $script:results) {
    $status = if ($r.Exit -eq 0) { "ok" } else { "FAIL" }
    Write-Host ("{0,-28} {1,-4} {2,6}s" -f $r.Step, $status, $r.Seconds)
    if ($r.Exit -ne 0) { $failed += 1 }
}
Write-Host ""
if ($failed -gt 0) {
    Write-Host "$failed suite(s) failed." -ForegroundColor Red
    exit 1
}
Write-Host "All suites passed." -ForegroundColor Green
exit 0
