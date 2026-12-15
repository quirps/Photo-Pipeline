#requires -Version 5.1
<#
.SYNOPSIS
  Start, stop, or schedule the PhotoPipeline servers (09:00-17:00).

.DESCRIPTION
  Controls the main FastAPI server (port 8787) and the HTTPS capture proxy
  (port 8788). "schedule" registers two hidden tasks:
    PhotoPipeline-Start  - daily 09:00 and at logon (guarded to 09:00-17:00)
    PhotoPipeline-Stop   - daily 17:00

.EXAMPLES
  powershell -ExecutionPolicy Bypass -File .\server-hours.ps1 -Action start
  powershell -ExecutionPolicy Bypass -File .\server-hours.ps1 -Action stop
  powershell -ExecutionPolicy Bypass -File .\server-hours.ps1 -Action status
  powershell -ExecutionPolicy Bypass -File .\server-hours.ps1 -Action schedule
  powershell -ExecutionPolicy Bypass -File .\server-hours.ps1 -Action unschedule
#>
param(
  [Parameter(Mandatory = $true)]
  [ValidateSet("start", "stop", "status", "startifhours", "schedule", "unschedule")]
  [string]$Action,
  [int]$StartHour = 9,
  [int]$StopHour = 17
)

$ErrorActionPreference = "Continue"
$Root = if ($PSScriptRoot) { $PSScriptRoot } else { (Get-Location).Path }
$ServerDir = Join-Path $Root "server"
$Log = Join-Path $Root "server.log"
$HiddenLauncher = Join-Path $Root "server-hours-hidden.vbs"
$VenvPython = Join-Path $Root "venv\Scripts\python.exe"
$Python = if (Test-Path $VenvPython) { $VenvPython } else { (Get-Command python.exe -ErrorAction SilentlyContinue).Source }
$MainPort = 8787
$CapturePort = 8788

function Test-Port([int]$Port) {
  try { return [bool](Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) } catch { return $false }
}

function Write-Log([string]$Text) {
  try { "[$(Get-Date -Format o)] $Text" | Out-File -Append -Encoding utf8 $Log } catch { }
}

function Start-Main {
  if (Test-Port $MainPort) { Write-Host "Main server already on $MainPort."; return }
  if (-not $Python -or -not (Test-Path $Python)) { throw "Python environment not found." }
  $env:PIPELINE_STORAGE = Join-Path $Root "storage"
  $env:PIPELINE_CLEANUP_ROOT = Join-Path $Root "cleanup"
  $env:PIPELINE_DAILY_ROOT = Join-Path $Root "daily"
  $env:PIPELINE_DAILY_EXTRA_SOURCES = Join-Path $env:USERPROFILE "Documents\Temp"
  $env:PIPELINE_STAGE_EXTERNAL = "1"
  $env:PIPELINE_STAGE_FALLBACK = "0"
  $env:PORT = "$MainPort"
  Write-Log "starting main server on $MainPort"
  Start-Process -FilePath $Python `
    -ArgumentList @("-m", "uvicorn", "app:app", "--host", "0.0.0.0", "--port", "$MainPort") `
    -WorkingDirectory $ServerDir -WindowStyle Hidden | Out-Null
  for ($i = 0; $i -lt 60; $i++) {
    Start-Sleep -Milliseconds 500
    try {
      $health = Invoke-RestMethod "http://127.0.0.1:$MainPort/health" -TimeoutSec 2
      if ($health.ok) { Write-Host "Main server is up."; return }
    } catch { }
  }
  Write-Host "Main server did not report healthy."
}

function Start-Capture {
  if (Test-Port $CapturePort) { Write-Host "Capture proxy already on $CapturePort."; return }
  if (-not $Python -or -not (Test-Path $Python)) { throw "Python environment not found." }
  Write-Log "starting capture HTTPS proxy on $CapturePort"
  Start-Process -FilePath $Python -ArgumentList @("capture_https.py") `
    -WorkingDirectory $ServerDir -WindowStyle Hidden | Out-Null
}

function Invoke-DailyFinalize {
  try {
    $body = @{} | ConvertTo-Json
    $result = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:$MainPort/api/daily/finalize" -ContentType "application/json" -Body $body -TimeoutSec 180
    if ($result.ok) { Write-Log "daily batch finalized: $($result.zip) ($($result.files) images)"; return }
  } catch {
    Write-Log "daily finalize via server failed: $($_.Exception.Message)"
  }
  $script = Join-Path $Root "server\daily_batch.py"
  if ($Python -and (Test-Path $Python) -and (Test-Path $script)) {
    try {
      $env:PIPELINE_DAILY_ROOT = Join-Path $Root "daily"
      & $Python $script zip | Out-Null
      Write-Log "daily batch finalized via CLI"
    } catch {
      Write-Log "daily finalize CLI failed: $($_.Exception.Message)"
    }
  }
}

function Stop-MainAndCapture {
  Invoke-DailyFinalize
  $patterns = @(
    'uvicorn\s+app:app.*--port\s+8787',
    'capture_https\.py',
    'start-server\.ps1',
    'start-capture-https\.ps1',
    'server-start\.bat',
    'server-start\.ps1'
  )
  $procs = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
    $cmd = [string]$_.CommandLine
    foreach ($pattern in $patterns) { if ($cmd -match $pattern) { return $true } }
    return $false
  }
  foreach ($proc in $procs) {
    try { Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue; Write-Log "stopped $($proc.ProcessId) $($proc.Name)" } catch { }
  }
  foreach ($port in @($MainPort, $CapturePort)) {
    $conn = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
    foreach ($owner in ($conn.OwningProcess | Select-Object -Unique)) {
      if ($owner -and $owner -ne $PID) {
        try { Stop-Process -Id $owner -Force -ErrorAction SilentlyContinue; Write-Log "stopped port $port owner $owner" } catch { }
      }
    }
  }
  Write-Host "PhotoPipeline servers stopped."
}

function Show-Status {
  foreach ($port in @($MainPort, $CapturePort)) {
    $conn = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
    if ($conn) {
      $owner = ($conn.OwningProcess | Select-Object -First 1)
      $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$owner" -ErrorAction SilentlyContinue
      "Port {0}: listening (pid {1}, {2})" -f $port, $owner, ($proc.Name)
    } else {
      "Port {0}: not listening" -f $port
    }
  }
}

function Write-HiddenLauncher {
  $ps = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
  $script = if ($PSCommandPath) { $PSCommandPath } else { Join-Path $Root "server-hours.ps1" }
  $content = @"
Set sh = CreateObject("WScript.Shell")
sh.Run """$ps"" -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File ""$script"" -Action " & WScript.Arguments(0), 0, False
"@
  Set-Content -Path $HiddenLauncher -Value $content -Encoding ASCII
}

function Register-Hours {
  $wscript = Join-Path $env:SystemRoot "System32\wscript.exe"
  Write-HiddenLauncher
  $startTr = '"' + $wscript + '" //B //Nologo "' + $HiddenLauncher + '" startifhours'
  $stopTr = '"' + $wscript + '" //B //Nologo "' + $HiddenLauncher + '" stop'
  $startAt = "{0:00}:00" -f $StartHour
  $stopAt = "{0:00}:00" -f $StopHour
  $duration = "{0:00}:00" -f ($StopHour - $StartHour)

  # Daily tasks do not need elevation. Repetition every 30 minutes during the
  # work window means a machine that was off at 09:00 still starts soon after
  # it comes back up.
  # Extension removal is intentionally NOT scheduled: it opens/closes Chrome.
  # Remove the stale task if an older build registered it.
  & schtasks.exe /Delete /TN "PhotoPipeline-Start" /F 2>$null | Out-Null
  & schtasks.exe /Delete /TN "PhotoPipeline-Stop" /F 2>$null | Out-Null
  & schtasks.exe /Delete /TN "PhotoPipeline-ExtensionRemove" /F 2>$null | Out-Null
  $out1 = & schtasks.exe /Create /TN "PhotoPipeline-Start" /TR $startTr /SC DAILY /ST $startAt /RI 30 /DU $duration /F 2>&1
  $out2 = & schtasks.exe /Create /TN "PhotoPipeline-Stop" /TR $stopTr /SC DAILY /ST $stopAt /F 2>&1
  if ($LASTEXITCODE -ne 0) {
    $out1 | ForEach-Object { Write-Host $_ }
    $out2 | ForEach-Object { Write-Host $_ }
    throw "Could not register PhotoPipeline scheduled tasks."
  }
  Write-Host ("Scheduled PhotoPipeline-Start ({0}-{1}, every 30 min) and PhotoPipeline-Stop ({1})." -f $startAt, $stopAt)
}

function Unregister-Hours {
  foreach ($name in @("PhotoPipeline-Start", "PhotoPipeline-Stop", "PhotoPipeline-ExtensionRemove")) {
    try { Unregister-ScheduledTask -TaskName $name -Confirm:$false -ErrorAction Stop; Write-Host "Removed $name." } catch { }
  }
}

switch ($Action) {
  "start" { Start-Main; Start-Capture; Show-Status }
  "stop" { Stop-MainAndCapture; Show-Status }
  "status" { Show-Status }
  "startifhours" {
    $hour = (Get-Date).Hour
    if ($hour -ge $StartHour -and $hour -lt $StopHour) { Start-Main; Start-Capture }
    else { Stop-MainAndCapture }
  }
  "schedule" { Register-Hours }
  "unschedule" { Unregister-Hours }
}
