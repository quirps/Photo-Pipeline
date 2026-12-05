$ErrorActionPreference = "Stop"
$app = $PSScriptRoot
$sdk = Join-Path $env:LOCALAPPDATA "Android\Sdk"
$build = Join-Path $app "build"
$bt = Join-Path $sdk "build-tools\35.0.0"
$androidJar = Join-Path $sdk "platforms\android-35\android.jar"
$out = Join-Path $app "pipeline-relay.apk"
$keystore = Join-Path $app "pipeline.keystore"
$versionName = "0.2.11"
$versionCode = 13
$serverVersion = Join-Path $app "..\..\server\static\version.txt"

if (-not (Test-Path $bt)) { throw "Android build-tools 35.0.0 not found at $bt" }
if (-not (Test-Path $androidJar)) { throw "android.jar not found at $androidJar" }

if (Test-Path $build) { Remove-Item $build -Recurse -Force }
New-Item -ItemType Directory -Path $build, "$build\gen", "$build\classes", "$build\dex" -Force | Out-Null

Write-Host "[apk] aapt2 compile"
& "$bt\aapt2.exe" compile --dir (Join-Path $app "res") -o "$build\res.zip"
if ($LASTEXITCODE -ne 0) { throw "aapt2 compile failed" }

Write-Host "[apk] aapt2 link"
& "$bt\aapt2.exe" link `
    -o "$build\unsigned.apk" `
    -I $androidJar `
    --manifest (Join-Path $app "AndroidManifest.xml") `
    -R "$build\res.zip" `
    --java "$build\gen" `
    --min-sdk-version 26 `
    --target-sdk-version 35 `
    --version-code $versionCode `
    --version-name $versionName `
    --auto-add-overlay
if ($LASTEXITCODE -ne 0) { throw "aapt2 link failed" }

Write-Host "[apk] javac"
$sources = @()
$sources += (Get-ChildItem (Join-Path $app "src") -Recurse -Filter *.java | ForEach-Object { $_.FullName })
$sources += (Get-ChildItem "$build\gen" -Recurse -Filter *.java -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName })
& javac -nowarn -source 11 -target 11 -classpath $androidJar -d "$build\classes" $sources
if ($LASTEXITCODE -ne 0) { throw "javac failed" }

Write-Host "[apk] d8"
$classes = @(Get-ChildItem "$build\classes" -Recurse -Filter *.class | ForEach-Object { $_.FullName })
& "$bt\d8.bat" --release --min-api 26 --lib $androidJar --output "$build\dex" $classes
if ($LASTEXITCODE -ne 0) { throw "d8 failed" }

Write-Host "[apk] add dex"
Copy-Item "$build\unsigned.apk" "$build\with-dex.apk" -Force
& (Join-Path $app "..\..\.venv\Scripts\python.exe") -c "import zipfile,sys; p=sys.argv[1]; d=sys.argv[2]; z=zipfile.ZipFile(p,'a',zipfile.ZIP_DEFLATED); z.write(d,arcname='classes.dex'); z.close()" "$build\with-dex.apk" "$build\dex\classes.dex"

Write-Host "[apk] zipalign"
& "$bt\zipalign.exe" -f 4 "$build\with-dex.apk" "$build\aligned.apk"
if ($LASTEXITCODE -ne 0) { throw "zipalign failed" }

if (-not (Test-Path $keystore)) {
    Write-Host "[apk] creating debug keystore"
    & keytool -genkeypair -keystore $keystore -alias pipeline -storepass pipeline -keypass pipeline -dname "CN=Pipeline Relay" -keyalg RSA -validity 10000 -noprompt | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "keytool failed" }
}

Write-Host "[apk] sign"
if (Test-Path $out) { Remove-Item $out -Force }
& "$bt\apksigner.bat" sign --ks $keystore --ks-pass pass:pipeline --key-pass pass:pipeline --out $out "$build\aligned.apk"
if ($LASTEXITCODE -ne 0) { throw "apksigner failed" }

& "$bt\apksigner.bat" verify --print-certs $out | Select-Object -First 6
Set-Content -Path $serverVersion -Value "$versionName $versionCode" -Encoding ASCII
$size = [math]::Round((Get-Item $out).Length / 1KB, 1)
Write-Host "[apk] built $out (${size} KB), server/static/version.txt = $versionName $versionCode"
