#requires -Version 5.1
<#
.SYNOPSIS
  Add, remove, or inspect the unpacked PhotoPipeline Chrome extension.

.DESCRIPTION
  Chrome 137+ disables --load-extension, so this uses the DevTools Protocol
  Extensions domain (loadUnpacked / uninstall). Because the profile cannot be
  changed while Chrome is running, Add/Remove close Chrome, perform the action,
  then relaunch Chrome if it was running.

.EXAMPLES
  powershell -ExecutionPolicy Bypass -File .\chrome-extension.ps1 -Action status
  powershell -ExecutionPolicy Bypass -File .\chrome-extension.ps1 -Action add
  powershell -ExecutionPolicy Bypass -File .\chrome-extension.ps1 -Action remove
#>
param(
  [Parameter(Mandatory = $true)]
  [ValidateSet("add", "remove", "status")]
  [string]$Action,

  [string]$ExtensionPath = "",

  [int]$Port = 9222,
  [switch]$NoRestart,
  [switch]$LeaveClosed,
  [switch]$Headless,
  [switch]$Force
)

$ErrorActionPreference = "Stop"

$Root = if ($PSScriptRoot) { $PSScriptRoot } else { (Get-Location).Path }
if (-not $ExtensionPath) { $ExtensionPath = Join-Path $Root "extension" }
$Chrome = @(
  "$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
  "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
  "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $Chrome) { throw "Google Chrome was not found." }
$UserData = Join-Path $env:LOCALAPPDATA "Google\Chrome\User Data"
$Prefs = Join-Path $UserData "Default\Secure Preferences"
$NameMatch = "Photo Pipeline Filler"

function Get-InstalledExtension {
  if (-not (Test-Path $Prefs)) { return $null }
  try {
    $data = Get-Content -LiteralPath $Prefs -Raw | ConvertFrom-Json
  } catch {
    return $null
  }
  $settings = $data.extensions.settings
  if (-not $settings) { return $null }
  foreach ($prop in $settings.PSObject.Properties) {
    $entry = $prop.Value
    $path = [string]$entry.path
    $name = [string]$entry.manifest.name
    if (-not $name -and $path -and (Test-Path (Join-Path $path "manifest.json"))) {
      try { $name = [string](Get-Content -LiteralPath (Join-Path $path "manifest.json") -Raw | ConvertFrom-Json).name } catch { }
    }
    if ($name -eq $NameMatch -or ($path -and ($path -match 'PhotoPipeline|Photo-Pipeline'))) {
      return [pscustomobject]@{
        Id      = $prop.Name
        Name    = $name
        Path    = $path
        Version = [string]$entry.manifest.version
      }
    }
  }
  return $null
}

function Stop-Chrome {
  $alive = Get-Process chrome -ErrorAction SilentlyContinue
  if (-not $alive) { return }
  foreach ($proc in $alive) {
    try { if ($proc.MainWindowHandle -ne 0) { [void]$proc.CloseMainWindow() } } catch { }
  }
  for ($i = 0; $i -lt 80; $i++) {
    if (-not (Get-Process chrome -ErrorAction SilentlyContinue)) { break }
    Start-Sleep -Milliseconds 250
  }
  Get-Process chrome -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
  Start-Sleep -Milliseconds 600
}

function Start-DebugChrome {
  $args = @(
    "--user-data-dir=$UserData",
    "--profile-directory=Default",
    "--remote-debugging-port=$Port",
    "--enable-unsafe-extension-debugging",
    "--no-first-run",
    "--no-default-browser-check"
  )
  if ($Headless) {
    $args += @("--headless=new", "--disable-gpu")
  } else {
    $args += "--restore-last-session"
  }
  $proc = Start-Process -FilePath $Chrome -ArgumentList $args -PassThru
  for ($i = 0; $i -lt 80; $i++) {
    Start-Sleep -Milliseconds 250
    try { return (Invoke-RestMethod "http://127.0.0.1:$Port/json/version" -TimeoutSec 2) } catch { }
  }
  try { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue } catch { }
  throw "Chrome did not expose a debugging port on $Port."
}

function Invoke-Cdp {
  param($Socket, [int]$Id, [string]$Method, $Params)
  $payload = @{ id = $Id; method = $Method; params = $Params } | ConvertTo-Json -Depth 10 -Compress
  $bytes = [Text.Encoding]::UTF8.GetBytes($payload)
  $segment = New-Object ArraySegment[byte] -ArgumentList @(, $bytes)
  $Socket.SendAsync($segment, [System.Net.WebSockets.WebSocketMessageType]::Text, $true, [Threading.CancellationToken]::None).GetAwaiter().GetResult() | Out-Null
  while ($true) {
    $buffer = New-Object byte[] 131072
    $stream = New-Object System.IO.MemoryStream
    do {
      $result = $Socket.ReceiveAsync((New-Object ArraySegment[byte] -ArgumentList @(, $buffer)), [Threading.CancellationToken]::None).GetAwaiter().GetResult()
      $stream.Write($buffer, 0, $result.Count)
    } while (-not $result.EndOfMessage)
    $message = ([Text.Encoding]::UTF8.GetString($stream.ToArray()) | ConvertFrom-Json)
    if ($message.id -eq $Id) { return $message }
  }
}

$installed = Get-InstalledExtension

if ($Action -eq "status") {
  if ($installed) {
    "Installed: $($installed.Name) $($installed.Version)"
    "  id:   $($installed.Id)"
    "  path: $($installed.Path)"
  } else {
    "Not installed (no unpacked PhotoPipeline extension in the Default profile)."
  }
  return
}

if ($Action -eq "add" -and $installed) {
  "Already installed: $($installed.Name) $($installed.Version) at $($installed.Path)"
  return
}
if ($Action -eq "remove" -and -not $installed) {
  "Not installed; nothing to remove."
  return
}

$wasRunning = [bool](Get-Process chrome -ErrorAction SilentlyContinue)
if ($wasRunning -and -not $Force) {
  Write-Host "Chrome must close to $Action the extension. Save your work first."
  $answer = Read-Host "Close Chrome and continue? [y/N]"
  if ($answer -notmatch '^(?i)y') { Write-Host "Cancelled."; return }
}

if ($Action -eq "add") {
  $resolved = (Resolve-Path -LiteralPath $ExtensionPath).Path
  if (-not (Test-Path (Join-Path $resolved "manifest.json"))) {
    throw "No manifest.json in $resolved"
  }
} else {
  $resolved = $null
}

Write-Host "Closing Chrome..."
Stop-Chrome

try {
  Write-Host "Starting Chrome with extension debugging..."
  $version = Start-DebugChrome
  $socket = New-Object System.Net.WebSockets.ClientWebSocket
  $socket.ConnectAsync([Uri]$version.webSocketDebuggerUrl, [Threading.CancellationToken]::None).GetAwaiter().GetResult()

  if ($Action -eq "add") {
    $response = Invoke-Cdp -Socket $socket -Id 1 -Method "Extensions.loadUnpacked" -Params @{ path = $resolved }
    if ($response.error) { throw ($response.error.message) }
    Write-Host "Added extension $($response.result.id) from $resolved"
  } else {
    Start-Sleep -Seconds 2
    $list = Invoke-Cdp -Socket $socket -Id 2 -Method "Extensions.getExtensions" -Params @{}
    $target = $null
    if (-not $list.error) {
      foreach ($entry in ($list.result.extensions)) {
        if ($entry.name -eq $NameMatch -or ([string]$entry.path) -match 'PhotoPipeline|Photo-Pipeline') {
          $target = $entry
        }
      }
    }
    # Headless Chrome may not instantiate an unpacked extension, but uninstall
    # by the profile id still removes it.
    $targetId = if ($target) { $target.id } elseif ($installed) { $installed.Id } else { $null }
    if (-not $targetId) { throw "The extension was not found in the profile." }
    $response = Invoke-Cdp -Socket $socket -Id 3 -Method "Extensions.uninstall" -Params @{ id = $targetId }
    if ($response.error) { throw ($response.error.message) }
    Write-Host "Removed extension $targetId"
  }

  $null = $socket.CloseAsync([System.Net.WebSockets.WebSocketCloseStatus]::NormalClosure, "done", [Threading.CancellationToken]::None).GetAwaiter().GetResult()
} finally {
  if ($LeaveClosed) {
    Write-Host "Closing Chrome (leaving it closed)..."
    Stop-Chrome
  } elseif (-not $NoRestart) {
    Write-Host "Closing debugging Chrome..."
    Stop-Chrome
    if ($wasRunning) {
      Write-Host "Reopening Chrome..."
      Start-Process -FilePath $Chrome -ArgumentList @("--restore-last-session") | Out-Null
    }
  }
}
