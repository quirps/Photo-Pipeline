[CmdletBinding()]
param(
    [switch]$KeepPhotos
)

$ErrorActionPreference = "SilentlyContinue"
$Install = $PSScriptRoot
$Marker = Join-Path $Install ".installed"
$Log = Join-Path $env:TEMP "photopipeline-uninstall.log"

function Note([string]$Message) {
    Add-Content -Path $Log -Value ("[" + (Get-Date -Format o) + "] " + $Message)
}

if (-not (Test-Path $Marker)) {
    Note "Refusing to run: $Marker not found."
    throw "No installation found at $Install."
}

Note "Stopping pipeline processes"
Get-CimInstance Win32_Process |
    Where-Object {
        $_.ProcessId -ne $PID -and
        $_.CommandLine -and $_.CommandLine -like "*$Install*" -and
        $_.Name -in @("python.exe", "chrome.exe", "powershell.exe")
    } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

Start-Sleep -Milliseconds 500

$Startup = [Environment]::GetFolderPath("Startup")
$Desktop = [Environment]::GetFolderPath("Desktop")

foreach ($name in @("PhotoPipeline-server.vbs", "PhotoPipeline-hotkey.vbs")) {
    Remove-Item -Path (Join-Path $Startup $name) -Force -ErrorAction SilentlyContinue
}

Remove-Item -Path (Join-Path $Desktop "Batch Imaging.lnk") -Force -ErrorAction SilentlyContinue
Remove-NetFirewallRule -DisplayName "Photo Pipeline 8787" -ErrorAction SilentlyContinue

if ($KeepPhotos) {
    $pictures = [Environment]::GetFolderPath("MyPictures")
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    foreach ($name in @("storage", "cleanup")) {
        $source = Join-Path $Install $name
        if (-not (Test-Path $source)) { continue }
        $destination = Join-Path $pictures ("PhotoPipeline-" + $stamp + "-" + $name)
        Move-Item -Path $source -Destination $destination -Force
        Note ("Moved " + $name + " to " + $destination)
    }
}

Note "Removing $Install"
$command = 'ping 127.0.0.1 -n 3 >nul & rmdir /s /q "' + $Install + '"'
Start-Process -FilePath "cmd.exe" -ArgumentList "/c", $command -WindowStyle Hidden
