[CmdletBinding()]
param(
    [switch]$KeepPhotos,
    [switch]$DryRun,
    [switch]$KeepOpencode,
    [switch]$KeepRembgModel
)

$ErrorActionPreference = "SilentlyContinue"
$ScriptRoot = $PSScriptRoot
$Candidate = $ScriptRoot
if (-not (Test-Path -LiteralPath (Join-Path $Candidate ".installed"))) {
    $Parent = Split-Path $ScriptRoot -Parent
    $Grand = if ($Parent) { Split-Path $Parent -Parent } else { $null }
    if ($Grand -and (Test-Path -LiteralPath (Join-Path $Grand ".installed"))) {
        $Candidate = $Grand
    } elseif ($Grand -and (Test-Path -LiteralPath (Join-Path $Grand "kit\server"))) {
        $Candidate = $Grand
    }
}
$Install = (Resolve-Path -LiteralPath $Candidate -ErrorAction SilentlyContinue).Path
if (-not $Install) { $Install = $Candidate }
$Log = Join-Path $env:TEMP "photopipeline-uninstall.log"

function Note([string]$Message) {
    $line = "[" + (Get-Date -Format o) + "] " + $Message
    Write-Output $line
    if (-not $DryRun) {
        Add-Content -LiteralPath $Log -Value $line -ErrorAction SilentlyContinue
    }
}

function Remove-Tree([string]$Path, [string]$Label) {
    if (-not $Path) { return }
    if (Test-Path -LiteralPath $Path) {
        Note ("Remove " + $Label + ": " + $Path)
        if (-not $DryRun) {
            Remove-Item -LiteralPath $Path -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}

function Remove-File([string]$Path, [string]$Label) {
    if (-not $Path) { return }
    if (Test-Path -LiteralPath $Path) {
        Note ("Remove " + $Label + ": " + $Path)
        if (-not $DryRun) {
            Remove-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
        }
    }
}

if (-not (Test-Path -LiteralPath (Join-Path $Install ".installed")) -and -not (Test-Path -LiteralPath (Join-Path $Install "kit\server"))) {
    throw "No Photo Pipeline installation found at $Install."
}

Note ("Photo Pipeline uninstall root: " + $Install)
if ($DryRun) { Note "Dry run: no files, processes, photos, or firewall rules will be changed." }

$Startup = [Environment]::GetFolderPath("Startup")
$Desktop = [Environment]::GetFolderPath("Desktop")

Note "Stopping pipeline processes"
if (-not $DryRun) {
    $processes = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        if ($_.ProcessId -eq $PID) { return $false }
        $cmd = [string]$_.CommandLine
        $exe = [string]$_.ExecutablePath
        $matchesInstall = ($cmd -and $cmd -like ("*" + $Install + "*")) -or ($exe -and $exe -like ($Install + "*"))
        $matchesStartup = $cmd -and ($cmd -like "*PhotoPipeline-server.vbs*" -or $cmd -like "*PhotoPipeline-hotkey.vbs*")
        $eligible = $_.Name -in @("python.exe", "chrome.exe", "powershell.exe", "pwsh.exe", "node.exe", "opencode.exe", "wscript.exe", "cscript.exe", "cmd.exe")
        ($matchesInstall -or $matchesStartup) -and $eligible
    }
    foreach ($proc in $processes) {
        Note ("Stop process " + $proc.ProcessId + " (" + $proc.Name + ")")
        Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue
    }

    $serviceScripts = @(
        (Join-Path $env:USERPROFILE "Documents\Playground\AIUniverse\runtime\scripts\start-service.ps1"),
        (Join-Path $env:USERPROFILE "AIUniverse\runtime\scripts\start-service.ps1")
    )
    $serviceScript = $serviceScripts | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
    if (-not $serviceScript) {
        $serviceScript = Get-ChildItem -LiteralPath (Join-Path $env:USERPROFILE "Documents") -Recurse -Depth 4 -Filter "start-service.ps1" -ErrorAction SilentlyContinue |
            Where-Object { $_.FullName -match "AIUniverse" } | Select-Object -First 1 -ExpandProperty FullName
    }
    if ($serviceScript) {
        foreach ($jobName in @("photo-pipeline", "bgremover")) {
            Note ("Stop managed service: " + $jobName)
            & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $serviceScript -Name $jobName -Cwd $Install -Stop *> $null
        }
    }

    if (Get-Command Get-ScheduledTask -ErrorAction SilentlyContinue) {
        Get-ScheduledTask -ErrorAction SilentlyContinue | Where-Object {
            $_.TaskName -match "PhotoPipeline|Photo Pipeline|Batch Imaging"
        } | ForEach-Object {
            Note ("Remove scheduled task: " + $_.TaskName)
            Unregister-ScheduledTask -TaskName $_.TaskName -Confirm:$false -ErrorAction SilentlyContinue
        }
    }
    Start-Sleep -Milliseconds 700
} else {
    Note "Dry run: would stop pipeline processes, managed photo-pipeline/bgremover services, and matching scheduled tasks"
}

Note "Removing startup entries, shortcuts, and firewall rules"
foreach ($name in @("PhotoPipeline-server.vbs", "PhotoPipeline-hotkey.vbs")) {
    Remove-File (Join-Path $Startup $name) "startup entry"
}
Remove-File (Join-Path $Desktop "Batch Imaging.lnk") "desktop shortcut"
$programsDir = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs"
if (Test-Path -LiteralPath $programsDir) {
    Get-ChildItem -LiteralPath $programsDir -Recurse -ErrorAction SilentlyContinue | Where-Object {
        $_.Name -match "Batch Imaging|PhotoPipeline|Photo Pipeline"
    } | ForEach-Object {
        Remove-File $_.FullName "Start Menu entry"
    }
}
if (-not $DryRun) {
    Get-NetFirewallRule -ErrorAction SilentlyContinue | Where-Object {
        $_.DisplayName -match "Photo Pipeline 8787|PhotoPipeline|Photo Pipeline"
    } | ForEach-Object {
        Note ("Remove firewall rule: " + $_.DisplayName)
        Remove-NetFirewallRule -Name $_.Name -ErrorAction SilentlyContinue
    }
} else {
    Note "Dry run: would remove firewall rule(s) for Photo Pipeline"
}

if ($KeepPhotos) {
    $pictures = [Environment]::GetFolderPath("MyPictures")
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    foreach ($name in @("storage", "cleanup", "daily")) {
        $source = Join-Path $Install $name
        if (-not (Test-Path -LiteralPath $source)) { continue }
        $destination = Join-Path $pictures ("PhotoPipeline-" + $stamp + "-" + $name)
        Note ("Move " + $name + " to " + $destination)
        if (-not $DryRun) {
            Move-Item -LiteralPath $source -Destination $destination -Force -ErrorAction SilentlyContinue
        }
    }
}

if (-not $KeepRembgModel) {
    Remove-Tree (Join-Path $env:USERPROFILE ".rembg") "rembg model cache"
} else {
    Note "KeepRembgModel set: keeping %USERPROFILE%\.rembg"
}

if (-not $KeepOpencode) {
    Remove-Tree (Join-Path $env:USERPROFILE ".local\share\opencode") "opencode user data/auth"
    Remove-Tree (Join-Path $env:USERPROFILE ".config\opencode") "opencode config"
    Remove-Tree (Join-Path $env:USERPROFILE ".local\state\opencode") "opencode state"
    Remove-Tree (Join-Path $env:LOCALAPPDATA "opencode") "opencode local data"
    Remove-Tree (Join-Path $env:APPDATA "opencode") "opencode roaming data"
} else {
    Note "KeepOpencode set: keeping opencode auth/config"
}

Note "Removing install root including kit, backups, packages, runtime data, logs, and private tools"
if (-not $DryRun) {
    Set-Location -LiteralPath $env:TEMP
    $command = 'timeout /t 2 /nobreak >nul & rmdir /s /q "' + $Install + '"'
    Start-Process -FilePath "cmd.exe" -ArgumentList "/c", $command -WindowStyle Hidden -ErrorAction SilentlyContinue
    Note "Delayed delete scheduled for: $Install"
} else {
    Note ("Dry run: would schedule deletion of " + $Install)
}

Note "Uninstall complete. If the unpacked Chrome extension was loaded in a browser profile outside the install root, remove it from chrome://extensions manually."
