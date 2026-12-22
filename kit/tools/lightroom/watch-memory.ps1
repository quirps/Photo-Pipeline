param(
    [int]$MinFreeVirtualMB = 2500,
    [int]$StartTimeoutMinutes = 30,
    [int]$PollSeconds = 2
)
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$out = Join-Path $root "out"
$statusPath = Join-Path $out "status.txt"
$logPath = Join-Path $out "logs\memory-guard.log"
$stopFlag = Join-Path $root "stop.flag"

function Log([string]$msg) {
    $line = "[{0}] {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $msg
    Add-Content -LiteralPath $logPath -Value $line -ErrorAction SilentlyContinue
}

function Get-Status {
    if (Test-Path -LiteralPath $statusPath) {
        return (Get-Content -LiteralPath $statusPath -ErrorAction SilentlyContinue | Out-String).Trim()
    }
    return ""
}

$deadline = (Get-Date).AddMinutes($StartTimeoutMinutes)
while ((Get-Date) -lt $deadline) {
    $s = Get-Status
    if ($s -match "running:") { break }
    Start-Sleep -Seconds $PollSeconds
}
if ((Get-Status) -notmatch "running:") {
    exit 0
}

Log "guarding batch (min free virtual ${MinFreeVirtualMB}MB)"
$lrGone = 0
while ($true) {
    $s = Get-Status
    if ($s -match "Batch stopped|Batch done|Batch failed") {
        Log "batch ended; guard exiting"
        break
    }
    $os = Get-CimInstance Win32_OperatingSystem
    $freeVirtual = [math]::Round($os.FreeVirtualMemory / 1024)
    $freePhysical = [math]::Round($os.FreePhysicalMemory / 1024)
    $lr = Get-Process -Name Lightroom -ErrorAction SilentlyContinue
    if (-not $lr) {
        $lrGone++
        if ($lrGone -ge 15) {
            Log "Lightroom process gone; guard exiting"
            break
        }
    } else {
        $lrGone = 0
    }
    if ($freeVirtual -lt $MinFreeVirtualMB) {
        Set-Content -LiteralPath $stopFlag -Value "" -ErrorAction SilentlyContinue
        Log "LOW MEMORY: free virtual ${freeVirtual}MB (free physical ${freePhysical}MB) < ${MinFreeVirtualMB}MB; wrote stop.flag"
        break
    }
    Start-Sleep -Seconds $PollSeconds
}
