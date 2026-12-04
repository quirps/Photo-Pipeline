[CmdletBinding()]
param(
    [switch]$SkipRembg,
    [switch]$SkipTests
)

$ErrorActionPreference = "Stop"
$Repo = Split-Path -Parent $PSScriptRoot
Set-Location $Repo

$Venv = Join-Path $Repo ".venv"

function Write-Step([string]$Message) {
    Write-Host ("[setup] " + $Message)
}

function Find-Python {
    $candidates = New-Object System.Collections.Generic.List[string]
    $pyenvRoots = @($env:PYENV_ROOT, $env:PYENV) | Where-Object { $_ }
    foreach ($root in $pyenvRoots) {
        $versionsDir = Join-Path $root "versions"
        if (Test-Path $versionsDir) {
            Get-ChildItem $versionsDir -Directory | Sort-Object Name -Descending | ForEach-Object {
                $candidates.Add((Join-Path $_.FullName "python.exe"))
            }
        }
    }
    $roots = @()
    if ($env:LOCALAPPDATA) { $roots += (Join-Path $env:LOCALAPPDATA "Programs\Python") }
    if ($env:ProgramFiles) { $roots += (Join-Path $env:ProgramFiles "Python") }
    $pf86 = ${env:ProgramFiles(x86)}
    if ($pf86) { $roots += (Join-Path $pf86 "Python") }
    foreach ($root in $roots) {
        if (Test-Path $root) {
            Get-ChildItem $root -Directory | Sort-Object Name -Descending | ForEach-Object {
                $candidates.Add((Join-Path $_.FullName "python.exe"))
            }
        }
    }
    $command = Get-Command python -ErrorAction SilentlyContinue
    if ($command -and $command.Source) { $candidates.Add($command.Source) }
    foreach ($candidate in ($candidates | Select-Object -Unique)) {
        if (-not (Test-Path $candidate)) { continue }
        $raw = & $candidate -c "import sys; print(sys.version_info[0] * 100 + sys.version_info[1])" 2>$null
        if ($LASTEXITCODE -eq 0 -and $raw -and [int]$raw -ge 310) { return $candidate }
    }
    throw "Python 3.10 or newer was not found."
}

if (-not (Test-Path (Join-Path $Venv "Scripts\python.exe"))) {
    $python = Find-Python
    Write-Step ("Creating .venv with " + $python)
    & $python -m venv $Venv
    if ($LASTEXITCODE -ne 0) { throw "Could not create .venv." }
}

$vpy = Join-Path $Venv "Scripts\python.exe"

function Install-Requirements([string]$Path) {
    $uv = Get-Command uv -ErrorAction SilentlyContinue
    if ($uv) {
        & $uv.Source pip install --python $vpy -r $Path
    } else {
        & $vpy -m pip install --disable-pip-version-check --progress-bar off -r $Path
    }
    if ($LASTEXITCODE -ne 0) { throw "Package install failed: $Path" }
}

Write-Step "Installing base packages."
Install-Requirements (Join-Path $Repo "server\requirements.txt")

Write-Step "Installing test packages."
Install-Requirements (Join-Path $Repo "tools\requirements-dev.txt")

if (-not $SkipRembg) {
    Write-Step "Installing cleanup packages. The first run downloads several hundred MB."
    try {
        Install-Requirements (Join-Path $Repo "server\requirements-cleanup.txt")
    } catch {
        Write-Step "Cleanup package install failed. Supplied masks or GrabCut still work."
    }
}

if (-not $SkipTests) {
    Write-Step "Running the synthetic cleanup test."
    & $vpy (Join-Path $Repo "tools\smoke_test.py")
    if ($LASTEXITCODE -ne 0) { throw "Synthetic cleanup test failed." }

    Write-Step "Running the API test."
    & $vpy (Join-Path $Repo "tools\test_api.py")
    if ($LASTEXITCODE -ne 0) { throw "API test failed." }

    Write-Step "Running the judge parser test."
    & $vpy (Join-Path $Repo "tools\test_judge.py")
    if ($LASTEXITCODE -ne 0) { throw "Judge test failed." }
}

Write-Step "Setup complete."
Write-Host ""
Write-Host "Start the review server:"
Write-Host "  $vpy -m uvicorn app:app --app-dir server --host 127.0.0.1 --port 8787"
Write-Host ""
Write-Host "Run a batch:"
Write-Host "  $vpy tools\batch_test.py --input C:\path\to\photos --judge rule"
Write-Host ""
Write-Host "Review:"
Write-Host "  http://127.0.0.1:8787/review"
