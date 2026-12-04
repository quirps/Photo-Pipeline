[CmdletBinding()]
param(
    [switch]$NoStart,
    [switch]$AutoOpen,
    [switch]$SkipCleanup,
    [switch]$Force
)

$ErrorActionPreference = "Stop"

$Repo = Split-Path -Parent $PSScriptRoot
$Install = Join-Path $env:LOCALAPPDATA "PhotoPipeline"
$Storage = Join-Path $Install "storage"
$Venv = Join-Path $Install "venv"
$ServerDir = Join-Path $Install "server"
$ExtensionDir = Join-Path $Install "extension"
$ToolsDir = Join-Path $Install "tools"
$ProfileDir = Join-Path $Install "chrome"
$Startup = [Environment]::GetFolderPath("Startup")
$Desktop = [Environment]::GetFolderPath("Desktop")

function Write-Step([string]$Message) {
    Write-Host ("[install] " + $Message)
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
    foreach ($name in @("python", "python3")) {
        $command = Get-Command $name -ErrorAction SilentlyContinue
        if ($command -and $command.Source) { $candidates.Add($command.Source) }
    }
    foreach ($candidate in ($candidates | Select-Object -Unique)) {
        if (-not (Test-Path $candidate)) { continue }
        $raw = & $candidate -c "import sys; print(sys.version_info[0] * 100 + sys.version_info[1])" 2>$null
        if ($LASTEXITCODE -eq 0 -and $raw -and [int]$raw -ge 310) { return $candidate }
    }
    throw "Python 3.10 or newer was not found. Install it from python.org, then run install.ps1 again."
}

function Find-Chrome {
    $candidates = @()
    if ($env:ProgramFiles) { $candidates += (Join-Path $env:ProgramFiles "Google\Chrome\Application\chrome.exe") }
    $pf86 = ${env:ProgramFiles(x86)}
    if ($pf86) { $candidates += (Join-Path $pf86 "Google\Chrome\Application\chrome.exe") }
    if ($env:LOCALAPPDATA) { $candidates += (Join-Path $env:LOCALAPPDATA "Google\Chrome\Application\chrome.exe") }
    foreach ($candidate in $candidates) {
        if (Test-Path $candidate) { return $candidate }
    }
    throw "Google Chrome was not found. Install Chrome, then run install.ps1 again."
}

foreach ($folder in @("server", "extension", "deploy")) {
    if (-not (Test-Path (Join-Path $Repo $folder))) {
        throw "Missing $folder folder. Run install.ps1 from the project deploy folder."
    }
}

Write-Step "Stopping any previous install"
Get-CimInstance Win32_Process |
    Where-Object {
        $_.ProcessId -ne $PID -and $_.CommandLine -and $_.CommandLine -like "*$Install*" -and
        $_.Name -in @("python.exe", "chrome.exe", "powershell.exe")
    } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

if (Test-Path $Install) {
    $existing = @(Get-ChildItem (Join-Path $Install "storage") -File -ErrorAction SilentlyContinue)
    $existing += @(Get-ChildItem (Join-Path $Install "cleanup") -Directory -ErrorAction SilentlyContinue)
    if ($existing.Count -gt 0 -and -not $Force) {
        throw "An existing install with photos or staged items is at $Install. Run deploy\update.ps1 to update without wiping data, or install.ps1 -Force to wipe it."
    }
    Write-Step "Replacing $Install"
    try {
        Remove-Item $Install -Recurse -Force -ErrorAction Stop
    } catch {
        throw "Could not replace $Install. Close the server and the Batch Imaging window, then run install.ps1 again."
    }
}

New-Item -ItemType Directory -Path $Install -Force | Out-Null
New-Item -ItemType Directory -Path $ServerDir, $ExtensionDir, $ToolsDir, $ProfileDir, $Storage -Force | Out-Null

Copy-Item -Path (Join-Path $Repo "server\*") -Destination $ServerDir -Recurse -Force
Copy-Item -Path (Join-Path $Repo "extension\*") -Destination $ExtensionDir -Recurse -Force
Copy-Item -Path (Join-Path $Repo "tools\*") -Destination $ToolsDir -Recurse -Force
$fixtureSource = Join-Path $Repo "fixtures"
if (Test-Path $fixtureSource) {
    $fixtureTarget = Join-Path $Install "fixtures"
    Remove-Item $fixtureTarget -Recurse -Force -ErrorAction SilentlyContinue
    Copy-Item -Path $fixtureSource -Destination $fixtureTarget -Recurse -Force
}
foreach ($name in @("start-server.ps1", "uninstall.ps1", "hotkey.ps1")) {
    Copy-Item -Path (Join-Path $Repo ("deploy\" + $name)) -Destination (Join-Path $Install $name) -Force
}
Remove-Item -Path (Join-Path $ServerDir "storage") -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item -Path (Join-Path $ServerDir "__pycache__") -Recurse -Force -ErrorAction SilentlyContinue

$modelSource = Join-Path $Repo "models\u2net\u2net.onnx"
if (Test-Path $modelSource) {
    $modelDir = Join-Path $env:USERPROFILE ".rembg\models\u2net"
    $modelTarget = Join-Path $modelDir "u2net.onnx"
    if (-not (Test-Path $modelTarget)) {
        New-Item -ItemType Directory -Path $modelDir -Force | Out-Null
        Copy-Item -Path $modelSource -Destination $modelTarget -Force
        Write-Step "Installed the offline segmentation model."
    }
}

$python = Find-Python
Write-Step ("Using " + $python)
& $python -m venv $Venv
if ($LASTEXITCODE -ne 0) { throw "Could not create the virtual environment." }

$venvPython = Join-Path $Venv "Scripts\python.exe"
Write-Step "Installing server packages. The first run downloads about 60 MB."
& $venvPython -m pip install --disable-pip-version-check --progress-bar off -r (Join-Path $ServerDir "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "Package installation failed. See the pip output above." }

if (-not $SkipCleanup) {
    $cleanupReq = Join-Path $ServerDir "requirements-cleanup.txt"
    if (Test-Path $cleanupReq) {
        Write-Step "Installing cleanup packages. The first run downloads several hundred MB."
        & $venvPython -m pip install --disable-pip-version-check --progress-bar off -r $cleanupReq
        if ($LASTEXITCODE -ne 0) {
            Write-Step "Cleanup package install failed. Supplied masks or GrabCut still work."
        }
    }
}

@{ version = "0.3.0"; installed = (Get-Date).ToString("o") } |
    ConvertTo-Json |
    Set-Content -Path (Join-Path $Install ".installed") -Encoding UTF8

$chrome = Find-Chrome
$shortcutPath = Join-Path $Desktop "Batch Imaging.lnk"
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = $chrome
$shortcut.Arguments = '--user-data-dir="' + $ProfileDir + '" --app=http://127.0.0.1:8787/ --window-size=1440,900 --no-first-run --no-default-browser-check --disable-features=Translate'
$shortcut.WorkingDirectory = $Install
$shortcut.IconLocation = $chrome + ",0"
$shortcut.Description = "Camera batch imaging pipeline"
$shortcut.Save()

$serverVbs = Join-Path $Startup "PhotoPipeline-server.vbs"
$hotkeyVbs = Join-Path $Startup "PhotoPipeline-hotkey.vbs"

$serverVbsContent = @"
Set sh = CreateObject("WScript.Shell")
sh.Run "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""$Install\start-server.ps1""", 0, False
"@

$hotkeyVbsContent = @"
Set sh = CreateObject("WScript.Shell")
sh.Run "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""$Install\hotkey.ps1""", 0, False
"@

Set-Content -Path $serverVbs -Value $serverVbsContent -Encoding ASCII
Set-Content -Path $hotkeyVbs -Value $hotkeyVbsContent -Encoding ASCII

try {
    if (-not (Get-NetFirewallRule -DisplayName "Photo Pipeline 8787" -ErrorAction SilentlyContinue)) {
        New-NetFirewallRule -DisplayName "Photo Pipeline 8787" -Direction Inbound -Action Allow -Protocol TCP -LocalPort 8787 -Profile Private -ErrorAction Stop | Out-Null
        Write-Step "Firewall rule added for private networks."
    }
} catch {
    Write-Step "Firewall rule not added. Allow port 8787 on private networks if the phone cannot connect."
}

if (-not $NoStart) {
    Write-Step "Starting the server and the uninstall hotkey"
    & wscript.exe $serverVbs
    & wscript.exe $hotkeyVbs

    $deadline = (Get-Date).AddSeconds(60)
    $health = $null
    while ((Get-Date) -lt $deadline) {
        try {
            $health = Invoke-RestMethod -Uri "http://127.0.0.1:8787/health" -TimeoutSec 2
            break
        } catch {
            Start-Sleep -Milliseconds 750
        }
    }

    if (-not $health) {
        Write-Step "Server did not answer on port 8787. Last log lines:"
        $log = Join-Path $Install "server.log"
        if (Test-Path $log) { Get-Content $log -Tail 20 }
    } else {
        Write-Step ("Server ready. Frames: " + $health.count)
        if ($AutoOpen) { Start-Process $shortcutPath }
    }
}

Write-Step "Installed at $Install"
Write-Step "Open 'Batch Imaging' on the desktop."
Write-Step "Phone upload: http://<this-PC-LAN-IP>:8787/mobile on the same Wi-Fi."
Write-Step "Uninstall from any window with Ctrl+Alt+Shift+X."
Write-Step ""
Write-Step "One-time extension load (Chrome no longer auto-loads extensions):"
Write-Step "  1. The extension folder opened for you."
Write-Step "  2. In Chrome open chrome://extensions and turn on Developer mode."
Write-Step "  3. Choose Load unpacked and select:"
Write-Step ("     " + $ExtensionDir)
Write-Step "  4. Open https://np.swedemom.com/hub/Account/BulkImagingPage and use the Pipeline fill button."
try {
    Start-Process explorer.exe $ExtensionDir
    Start-Process $chrome "chrome://extensions/"
} catch {
    Write-Step "Open those two locations by hand."
}



