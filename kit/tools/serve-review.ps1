$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$key = $env:PIPELINE_DEEPSEEK_API_KEY

if (-not $key) {
  $auth = Join-Path $env:USERPROFILE ".local\share\opencode\auth.json"
  if (Test-Path -LiteralPath $auth) {
    try { $key = (Get-Content -LiteralPath $auth -Raw | ConvertFrom-Json).deepseek.key } catch { $key = $null }
  }
}

if (-not $key) {
  foreach ($file in @("C:\Users\Joe\Documents\Playground\AIUniversity\.env", "C:\Users\Joe\Documents\Playground\MyProfessor\.env")) {
    if (Test-Path -LiteralPath $file) {
      $line = Get-Content -LiteralPath $file | Where-Object { $_ -match '^\s*DEEPSEEK_API_KEY\s*=' } | Select-Object -First 1
      if ($line) { $key = ($line -split '=', 2)[1].Trim().Trim('"').Trim("'") }
    }
  }
}

if (-not $key) { throw "No DeepSeek key found in the opencode auth file or the known .env files." }

$env:PIPELINE_DEEPSEEK_API_KEY = $key
if (-not $env:PIPELINE_DEEPSEEK_MODEL) { $env:PIPELINE_DEEPSEEK_MODEL = "deepseek-flash" }

& (Join-Path $root ".venv\Scripts\python.exe") -m uvicorn app:app --app-dir server --host 0.0.0.0 --port 8787
