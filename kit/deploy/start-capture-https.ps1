$ErrorActionPreference = "Continue"
$Install = $PSScriptRoot
$Log = Join-Path $Install "capture-https.log"
$Port = 8788

try {
    if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) {
        exit 0
    }
    $python = "C:\Users\SwedeMom\AppData\Local\Programs\Python\Python311\python.exe"
    if (-not (Test-Path $python)) {
        $python = (Get-Command python.exe -ErrorAction Stop).Source
    }
    Set-Location (Join-Path $Install "server")
    "[$(Get-Date -Format o)] starting capture HTTPS proxy on $Port" |
        Out-File -Append -Encoding utf8 $Log
    & $python capture_https.py *>> $Log
} catch {
    "[$(Get-Date -Format o)] " + ($_ | Out-String) |
        Out-File -Append -Encoding utf8 $Log
}
