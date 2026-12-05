$ErrorActionPreference = "Stop"
$here = $PSScriptRoot
$root = Resolve-Path (Join-Path $here "..\..")
$canon = Join-Path $root "android\app\src\com\photopipeline\relay\CanonPtp.java"
$ptplog = Join-Path $root "android\app\src\com\photopipeline\relay\PtpLog.java"
$out = Join-Path $here "out"
if (Test-Path $out) { Remove-Item $out -Recurse -Force }
New-Item -ItemType Directory -Path $out | Out-Null

$sources = @()
$sources += (Get-ChildItem (Join-Path $here "src") -Recurse -Filter *.java | ForEach-Object { $_.FullName })
$sources += $canon
$sources += $ptplog

& javac -encoding UTF-8 -d $out $sources
if ($LASTEXITCODE -ne 0) { throw "javac failed" }
& java -cp $out TestPtp
if ($LASTEXITCODE -ne 0) { throw "PTP simulator test failed" }
