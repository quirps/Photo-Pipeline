[CmdletBinding()]
param(
    [switch]$NoStart,
    [switch]$SkipCleanup
)

$ErrorActionPreference = "Stop"
$Repo = Split-Path -Parent $PSScriptRoot
$Install = Join-Path $env:LOCALAPPDATA "PhotoPipeline"
$Venv = Join-Path $Install "venv"
$ServerDir = Join-Path $Install "server"
$ExtensionDir = Join-Path $Install "extension"
$ToolsDir = Join-Path $Install "tools"
$Startup = [Environment]::GetFolderPath("Startup")

function Write-Step([string]$Message) { Write-Host ("[update] " + $Message) }

if (-not (Test-Path (Join-Path $Install ".installed"))) {
    throw "No install found at $Install. Run deploy\install.ps1 first."
}
if (-not (Test-Path (Join-Path $Venv "Scripts\python.exe"))) {
    throw "The installed Python environment is missing. Run install.ps1 -Force to repair."
}

Write-Step "Stopping the server"
Get-CimInstance Win32_Process |
    Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -and $_.CommandLine -like "*$Install*" -and $_.Name -in @("python.exe", "powershell.exe") } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

Write-Step "Copying code. Storage, cleanup, data, and the Chrome profile stay."
foreach ($folder in @("server", "tools", "extension")) {
    $source = Join-Path $Repo $folder
    if (-not (Test-Path $source)) { throw "Missing $folder in the update package." }
    $target = Join-Path $Install $folder
    New-Item -ItemType Directory -Path $target -Force | Out-Null
    $savedApk = $null
    if ($folder -eq "server") {
        # The capture app APK ships in the kit (server\static\capture-app.apk)
        # and is copied below, so the normal /capture-app.apk endpoint serves the
        # freshly built build after a pull + update. Only preserve an installed
        # APK when the kit does NOT ship one (older checkout / work-built APK).
        $apkPath = Join-Path $target "static\capture-app.apk"
        $kitApk = Join-Path $source "static\capture-app.apk"
        if ((Test-Path $apkPath) -and -not (Test-Path $kitApk)) {
            $savedApk = Join-Path $env:TEMP ("pp-capture-app-" + [guid]::NewGuid().ToString("N") + ".apk")
            Copy-Item $apkPath $savedApk -Force
        }
        Get-ChildItem $target -Force | Where-Object { $_.Name -notin @("storage", "diag", "__pycache__") } | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    } else {
        Get-ChildItem $target -Force | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    }
    Copy-Item -Path (Join-Path $source "*") -Destination $target -Recurse -Force
    if ($savedApk) {
        $apkDir = Join-Path $target "static"
        $apkDest = Join-Path $apkDir "capture-app.apk"
        if (-not (Test-Path $apkDest)) {
            # Only restore a locally-added APK when the kit did not ship one.
            New-Item -ItemType Directory -Path $apkDir -Force | Out-Null
            Copy-Item $savedApk $apkDest -Force
            Write-Step "Preserved server\static\capture-app.apk"
        } else {
            Write-Step "Using the APK shipped in the kit"
        }
        Remove-Item $savedApk -Force -ErrorAction SilentlyContinue
    }
}
Remove-Item -Path (Join-Path $ServerDir "storage") -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item -Path (Join-Path $ServerDir "__pycache__") -Recurse -Force -ErrorAction SilentlyContinue

$fixtureSource = Join-Path $Repo "fixtures"
if (Test-Path $fixtureSource) {
    $fixtureTarget = Join-Path $Install "fixtures"
    Remove-Item $fixtureTarget -Recurse -Force -ErrorAction SilentlyContinue
    Copy-Item -Path $fixtureSource -Destination $fixtureTarget -Recurse -Force
}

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
foreach ($name in @("start-server.ps1", "start-capture-https.ps1", "uninstall.ps1", "hotkey.ps1")) {
    $source = Join-Path $PSScriptRoot $name
    if (Test-Path $source) { Copy-Item $source (Join-Path $Install $name) -Force }
}

$venvPython = Join-Path $Venv "Scripts\python.exe"
Write-Step "Checking server packages"
& $venvPython -m pip install --disable-pip-version-check --progress-bar off -r (Join-Path $ServerDir "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "Package installation failed." }
if (-not $SkipCleanup) {
    $cleanupReq = Join-Path $ServerDir "requirements-cleanup.txt"
    if (Test-Path $cleanupReq) {
        & $venvPython -m pip install --disable-pip-version-check --progress-bar off -r $cleanupReq
    }
}

@{ version = "0.3.0"; updated = (Get-Date).ToString("o") } |
    ConvertTo-Json |
    Set-Content -Path (Join-Path $Install ".installed") -Encoding UTF8

Write-Step "Code updated. Data preserved."
Write-Step "Reload the extension in chrome://extensions so Chrome picks up new extension files."

if (-not $NoStart) {
    $serverVbs = Join-Path $Startup "PhotoPipeline-server.vbs"
    if (Test-Path $serverVbs) {
        & wscript.exe $serverVbs
        $deadline = (Get-Date).AddSeconds(60)
        $health = $null
        while ((Get-Date) -lt $deadline) {
            try { $health = Invoke-RestMethod -Uri "http://127.0.0.1:8787/health" -TimeoutSec 2; break }
            catch { Start-Sleep -Milliseconds 750 }
        }
        if ($health) { Write-Step "Server ready on port 8787." }
        else { Write-Step "Server did not answer. See server.log in $Install." }
    } else {
        Write-Step "Startup entry missing. Run deploy\install.ps1." 
    }
}



