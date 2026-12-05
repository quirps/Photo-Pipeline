# Start, check, or stop the Batch Background Remover on Windows.
#
#   powershell -ExecutionPolicy Bypass -File bgremover\run-windows.ps1
#   ... -NoOpen        # start but do not open Chrome
#   ... -Status        # health and tracked pid
#   ... -Stop          # stop the server this script started
param(
  [int]$Port = 8790,
  [switch]$NoOpen,
  [switch]$Stop,
  [switch]$Status,
  [string]$Venv = ""
)

$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$repo = Split-Path -Parent $here
$jobs = Join-Path $repo ".ai\jobs"
$pidFile = Join-Path $jobs "bgremover-win.pid"
$outLog = Join-Path $jobs "bgremover-win.out.log"
$errLog = Join-Path $jobs "bgremover-win.err.log"
New-Item -ItemType Directory -Force $jobs | Out-Null

if (-not $Venv) {
  $config = Join-Path $here ".venv-path.txt"
  if (Test-Path $config) { $Venv = ([System.IO.File]::ReadAllText($config)).Trim() }
}
if (-not $Venv) { $Venv = Join-Path $repo ".venv-bgremover" }
$vpython = Join-Path $Venv "Scripts\python.exe"

function Test-Health {
  try {
    $response = Invoke-WebRequest "http://127.0.0.1:$Port/health" -UseBasicParsing -TimeoutSec 2
    return ($response.StatusCode -eq 200)
  } catch {
    return $false
  }
}

if ($Stop) {
  $stopped = $false
  if (Test-Path $pidFile) {
    $procId = [int](([System.IO.File]::ReadAllText($pidFile)).Trim())
    $process = Get-Process -Id $procId -ErrorAction SilentlyContinue
    if ($process) {
      $path = ""
      try { $path = $process.Path } catch { $path = "" }
      if (-not $path -or $path -ieq $vpython) {
        Stop-Process -Id $procId -Force
        $stopped = $true
      } else {
        Write-Host "[run] pid $procId is not $vpython; leaving it alone"
      }
    }
    Remove-Item $pidFile -Force -ErrorAction SilentlyContinue
  }
  if ($stopped) { Write-Host "[run] stopped" } else { Write-Host "[run] no tracked server" }
  exit 0
}

if ($Status) {
  $healthy = Test-Health
  $pidText = "-"
  if (Test-Path $pidFile) { $pidText = ([System.IO.File]::ReadAllText($pidFile)).Trim() }
  Write-Host "port=$Port health=$healthy pid=$pidText"
  Write-Host "log=$outLog"
  Write-Host "err=$errLog"
  if (-not $healthy) { exit 1 }
  exit 0
}

if (-not (Test-Path $vpython)) {
  Write-Host "[run] not installed yet; running install-windows.ps1"
  & (Join-Path $here "install-windows.ps1")
  if ($LASTEXITCODE -ne 0) { throw "install failed" }
}

if (-not (Test-Health)) {
  Write-Host "[run] starting server on 127.0.0.1:$Port"
  Write-Host "[run] log $outLog"
  $process = Start-Process -FilePath $vpython `
    -ArgumentList @("-m", "bgremover", "serve", "--host", "127.0.0.1", "--port", "$Port") `
    -WorkingDirectory $repo -WindowStyle Minimized `
    -RedirectStandardOutput $outLog -RedirectStandardError $errLog -PassThru
  [System.IO.File]::WriteAllText($pidFile, [string]$process.Id)

  $ready = $false
  $start = Get-Date
  for ($i = 0; $i -lt 60; $i++) {
    if (Test-Health) { $ready = $true; break }
    if ($i % 5 -eq 0) {
      $elapsed = [int]((Get-Date) - $start).TotalSeconds
      Write-Host "[run] [+${elapsed}s] waiting for health"
    }
    Start-Sleep -Milliseconds 500
  }
  if (-not $ready) {
    Write-Host "[run] server did not become healthy. Last log lines:"
    if (Test-Path $errLog) { Get-Content $errLog -Tail 30 }
    if (Test-Path $outLog) { Get-Content $outLog -Tail 30 }
    exit 1
  }
  $elapsed = [int]((Get-Date) - $start).TotalSeconds
  Write-Host "[run] healthy after ${elapsed}s"
} else {
  Write-Host "[run] server already healthy on :$Port"
}

$url = "http://127.0.0.1:$Port/"
Write-Host "[run] $url"

if (-not $NoOpen) {
  $chrome = @(
    "$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
    "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
    "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe"
  ) | Where-Object { Test-Path $_ } | Select-Object -First 1
  if ($chrome) {
    Start-Process -FilePath $chrome -ArgumentList $url
  } else {
    Start-Process $url
  }
}
