param(
    [switch]$SkipBackup,
    [switch]$IncludeCatalogData,
    [switch]$SkipMemoryGuard,
    [int]$MinFreeMB = 1500,
    [int]$MinFreeVirtualMB = 2500,
    [int]$KeepBackups = 2
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$py = Join-Path $env:LOCALAPPDATA "PhotoPipeline\venv\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = "python" }

$os = Get-CimInstance Win32_OperatingSystem
$freeMB = [math]::Round($os.FreePhysicalMemory / 1024)
Write-Output "free RAM: $freeMB MB"
if ($freeMB -lt $MinFreeMB) {
    Write-Warning "Low free RAM ($freeMB MB < $MinFreeMB MB). Close browsers/Teams before the Lightroom batch; Chrome was crashing from resource exhaustion."
} else {
    Write-Output "RAM headroom: OK"
}

$heavy = Get-Process -ErrorAction SilentlyContinue |
    Where-Object { $_.ProcessName -match '^(chrome|msedge|firefox|Lightroom|Teams|ms-teams)$' } |
    Sort-Object WorkingSet64 -Descending |
    Select-Object -First 8 ProcessName, Id, @{n = 'MB'; e = { [math]::Round($_.WorkingSet64 / 1MB) } }
if ($heavy) {
    Write-Output "heavy apps currently open:"
    $heavy | Format-Table -AutoSize | Out-String | Write-Output
}

$lr = Get-Process -Name Lightroom -ErrorAction SilentlyContinue
if ($lr) {
    Write-Output "Lightroom is running (catalog backup will be an online snapshot)."
} else {
    Write-Output "Lightroom is closed (best time for a cold backup)."
}

if (-not $SkipBackup) {
    $backupArgs = @((Join-Path $root "backup_catalog.py"), "--keep", $KeepBackups, "--label", "prebatch")
    if (-not $IncludeCatalogData) { $backupArgs += "--no-catalog-data" }
    & $py @backupArgs
    if ($LASTEXITCODE -ne 0) { throw "catalog backup failed" }
}

& $py (Join-Path $root "check_catalog.py")
if ($LASTEXITCODE -ne 0) {
    Write-Warning "Catalog check found issues; resolve before running the batch."
    exit 1
}

if (-not $lr) {
    $tmp = Join-Path $root "out\tmp"
    if (Test-Path $tmp) {
        Get-ChildItem $tmp -Force -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
        Write-Output "cleared stale out\tmp"
    }
}

if (-not $SkipMemoryGuard) {
    $guard = Join-Path $root "watch-memory.ps1"
    $already = Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" |
        Where-Object { $_.CommandLine -and $_.CommandLine -like "*watch-memory.ps1*" }
    if (-not $already) {
        Start-Process powershell -WindowStyle Hidden -ArgumentList @(
            "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$guard`"",
            "-MinFreeVirtualMB", $MinFreeVirtualMB
        )
        Write-Output "memory guard started: auto-writes stop.flag if free virtual memory drops below ${MinFreeVirtualMB}MB"
    } else {
        Write-Output "memory guard already running"
    }
}

Write-Output ""
Write-Output "Ready. Start the batch from Lightroom: Library > Plug-in Extras > Export AI Background Masks (Test)..."
Write-Output "Tip: keep the preview browser closed while the batch runs; open http://127.0.0.1:8790 afterward to review."
