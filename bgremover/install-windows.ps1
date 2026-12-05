# One-command Windows setup for the Batch Background Remover.
#
#   powershell -ExecutionPolicy Bypass -File bgremover\install-windows.ps1
#   ... -SkipRembg        # faster; GrabCut fallback only
#   ... -NoShortcut       # do not create the desktop shortcut
#   ... -Venv C:\path     # use or create a specific venv
#
# Uses uv when it is installed, which avoids Python-version surprises.
param(
  [switch]$SkipRembg,
  [switch]$NoShortcut,
  [string]$Venv = "",
  [string]$Python = ""
)

$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$repo = Split-Path -Parent $here
if (-not (Test-Path (Join-Path $repo "server\stage.py"))) {
  throw "Run this from the photo-pipeline repo. server\stage.py is required."
}
if (-not $Venv) { $Venv = Join-Path $repo ".venv-bgremover" }
$hasUv = [bool](Get-Command uv -ErrorAction SilentlyContinue)

function Test-Installed([string]$path) {
  $py = Join-Path $path "Scripts\python.exe"
  if (-not (Test-Path $py)) { return $false }
  & $py -c "import cv2, fastapi, numpy, PIL" 2>$null
  return ($LASTEXITCODE -eq 0)
}

function Find-Python {
  if ($Python) { return $Python }
  $candidates = @()
  foreach ($name in @("python3.12", "python3.11", "python3", "python")) {
    $cmd = Get-Command $name -ErrorAction SilentlyContinue
    if ($cmd) { $candidates += $cmd.Source }
  }
  $versions = Join-Path $env:USERPROFILE ".pyenv\pyenv-win\versions"
  if (Test-Path $versions) {
    foreach ($dir in Get-ChildItem $versions -Directory) {
      $candidates += (Join-Path $dir.FullName "python.exe")
    }
  }
  foreach ($candidate in $candidates) {
    if (-not $candidate -or -not (Test-Path $candidate)) { continue }
    $major = & $candidate -c "import sys; print(sys.version_info[0]*100+sys.version_info[1])" 2>$null
    if ($LASTEXITCODE -eq 0 -and [int]$major -ge 310) { return $candidate }
  }
  throw "Python 3.10+ not found. Install Python, or install uv (https://astral.sh/uv)."
}

Write-Host "[install] repo $repo"
Write-Host "[install] venv $Venv"

if (-not (Test-Installed $Venv)) {
  if (Test-Path $Venv) { Remove-Item -Recurse -Force $Venv }
  if ($hasUv) {
    $pyArg = if ($Python) { $Python } else { "3.12" }
    Write-Host "[install] creating venv with uv (Python $pyArg)"
    & uv venv $Venv --python $pyArg
    if ($LASTEXITCODE -ne 0) { throw "uv venv failed" }
  } else {
    $pyExe = Find-Python
    Write-Host "[install] creating venv with $pyExe"
    & $pyExe -m venv $Venv
    if ($LASTEXITCODE -ne 0) { throw "python -m venv failed" }
  }
} else {
  Write-Host "[install] venv already has the base dependencies"
}

$vpython = Join-Path $Venv "Scripts\python.exe"
$requirements = Join-Path $here "requirements.txt"
$rembgRequirements = Join-Path $here "requirements-rembg.txt"

if ($hasUv) {
  Write-Host "[install] installing base requirements"
  & uv pip install --quiet --python $vpython -r $requirements
  if ($LASTEXITCODE -ne 0) { throw "uv pip install failed" }
} else {
  Write-Host "[install] installing base requirements"
  & $vpython -m pip install --quiet --upgrade pip
  & $vpython -m pip install --quiet -r $requirements
  if ($LASTEXITCODE -ne 0) { throw "pip install failed" }
}

if (-not $SkipRembg) {
  Write-Host "[install] installing rembg (large; the first image downloads U2Net)"
  if ($hasUv) {
    & uv pip install --quiet --python $vpython -r $rembgRequirements
  } else {
    & $vpython -m pip install --quiet -r $rembgRequirements
  }
  if ($LASTEXITCODE -ne 0) {
    Write-Host "[install] rembg install failed; the GrabCut fallback will be used"
  }
}

& $vpython -c "import cv2, fastapi, numpy; print('[install] deps ok, opencv ' + cv2.__version__)"
if ($LASTEXITCODE -ne 0) { throw "dependency check failed" }

[System.IO.File]::WriteAllText((Join-Path $here ".venv-path.txt"), $Venv)

if (-not $NoShortcut) {
  $desktop = [Environment]::GetFolderPath("Desktop")
  if ($desktop) {
    $lnk = Join-Path $desktop "Batch Background Remover.lnk"
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($lnk)
    $shortcut.TargetPath = Join-Path $here "start-windows.cmd"
    $shortcut.WorkingDirectory = $repo
    $shortcut.Description = "Batch Background Remover"
    $shortcut.Save()
    Write-Host "[install] shortcut $lnk"
  }
}

Write-Host ""
Write-Host "[install] done."
Write-Host "[install] start: $here\start-windows.cmd"
Write-Host "[install] or:    $vpython -m bgremover serve --port 8790"
Write-Host "[install] tip:   no API key is needed; rembg is local and downloads once."
