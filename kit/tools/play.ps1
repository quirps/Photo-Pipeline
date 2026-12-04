param(
    [switch]$Refresh,
    [switch]$NoOpen,
    [int]$Limit = 10,
    [ValidateSet("auto", "rule", "llm")]
    [string]$Judge = "auto"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"
$launcher = "C:\Users\Joe\Documents\Playground\AIUniverse\runtime\scripts\start-service.ps1"
$base = "http://127.0.0.1:8787"

function Test-Health {
    try {
        $null = Invoke-RestMethod -Uri "$base/health" -TimeoutSec 3
        return $true
    } catch {
        return $false
    }
}

function Start-Review {
    if (-not (Test-Path -LiteralPath $python)) {
        throw "Missing venv python: $python"
    }
    if (Test-Path -LiteralPath $launcher) {
        & $launcher -Name photo-review -Cwd $root -FilePath $python `
            -ArgumentList @("-m", "uvicorn", "app:app", "--app-dir", "server", "--host", "127.0.0.1", "--port", "8787") `
            -Ports 8787 -HealthUrl "$base/health" -HealthTimeoutSeconds 20 | Out-Host
        return
    }
    Start-Process -FilePath $python `
        -ArgumentList @("-m", "uvicorn", "app:app", "--app-dir", "server", "--host", "127.0.0.1", "--port", "8787") `
        -WorkingDirectory $root -WindowStyle Minimized
    for ($i = 0; $i -lt 20; $i++) {
        if (Test-Health) { return }
        Start-Sleep -Seconds 1
    }
    throw "Review server did not answer /health within 20s."
}

if (-not (Test-Health)) {
    Write-Output "[play] starting review server on $base"
    Start-Review
} else {
    Write-Output "[play] review server already healthy at $base"
}

if ($Refresh) {
    $keyFile = "C:\Users\Joe\.local\share\opencode\auth.json"
    if (Test-Path -LiteralPath $keyFile) {
        try {
            $key = (Get-Content -LiteralPath $keyFile -Raw | ConvertFrom-Json).deepseek.key
            if ($key) { $env:PIPELINE_DEEPSEEK_API_KEY = $key }
        } catch {
            Write-Output "[play] could not read the DeepSeek key; judge may fall back to rule."
        }
    }
    Write-Output "[play] staging the first $Limit photos (judge=$Judge). This takes a minute."
    Push-Location $root
    try {
        & $python -u "tools/batch_test.py" --input "photos" --mode "stage" --limit $Limit --judge $Judge
        if ($LASTEXITCODE -ne 0) { throw "batch exited with $LASTEXITCODE" }
    } finally {
        Pop-Location
    }
}

Write-Output ""
Write-Output "Review cockpit : $base/review          (add ?reset=1 to clear decisions)"
Write-Output "Classic review : $base/review-classic"
Write-Output "Phone intake   : $base/"
Write-Output "Compare slider : drag on the image, or use the Split slider"
Write-Output "Keys           : A approve, H hold, R reject, J/K next/prev, B blink, L loupe, ? help"
Write-Output "Server         : $launcher -Name photo-review -Cwd `"$root`" -Stop"
Write-Output ""

if (-not $NoOpen) {
    Start-Process "$base/review"
    Write-Output "[play] opened $base/review"
}
