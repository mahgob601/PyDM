# Builds PyDM.exe (PyInstaller) and PyDM-Setup-<version>.exe (Inno Setup) on Windows.
#   powershell -ExecutionPolicy Bypass -File tools\build_windows.ps1
# Needs Python 3.12 on PATH; installs Inno Setup with winget/choco if it's missing.
# Output: build\installer\PyDM-Setup-<version>.exe
param([string]$Python = "python")
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$root = Split-Path -Parent $PSScriptRoot
$build = Join-Path $root "build"
Set-Location $root

$version = & $Python -c "import sys; sys.path.insert(0, r'$root'); from pydm.core.util import VERSION; print(VERSION)"
if ($LASTEXITCODE -ne 0) { throw "can't read VERSION" }
Write-Host "== PyDM $version"
New-Item -ItemType Directory -Force $build | Out-Null

# --- 1. PyDM.exe -------------------------------------------------------------------------
& $Python -m pip install --disable-pip-version-check -q -r requirements.txt pyinstaller
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }
& $Python -m PyInstaller --noconfirm --clean --windowed --name PyDM `
    --icon (Join-Path $root "installer\pydm.ico") `
    --collect-submodules pydm --collect-submodules yt_dlp --collect-all yt_dlp_ejs `
    --collect-all libtorrent `
    --distpath (Join-Path $build "dist") --workpath (Join-Path $build "work") `
    --specpath $build (Join-Path $root "run.py")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }
$exe = Join-Path $build "dist\PyDM\PyDM.exe"
if (-not (Test-Path $exe)) { throw "PyDM.exe missing" }

# --- 2. ffmpeg (LGPL build, checksum-verified) ---------------------------------------------
$ff = Join-Path $build "ffmpeg"
if (-not (Test-Path (Join-Path $ff "ffmpeg.exe"))) {
    New-Item -ItemType Directory -Force $ff | Out-Null
    $base = "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest"
    $ok = $false
    foreach ($flavor in @("lgpl", "gpl")) {     # LGPL preferred; GPL only if LGPL lacks MP3
        $name = "ffmpeg-master-latest-win64-$flavor"
        $zip = Join-Path $build "$name.zip"
        # checksums first: "latest" is rebuilt daily, so read the list, then fetch the zip
        $sumsFile = Join-Path $build "checksums.sha256"
        Invoke-WebRequest "$base/checksums.sha256" -OutFile $sumsFile -UseBasicParsing   # served as binary
        Invoke-WebRequest "$base/$name.zip" -OutFile $zip -UseBasicParsing
        $line = Get-Content $sumsFile | Where-Object { $_ -match "^[0-9a-fA-F]{64}\s+\*?$([regex]::Escape($name))\.zip\s*$" } | Select-Object -First 1
        if (-not $line) { throw "no published checksum for $name.zip" }
        $want = ($line -split "\s+")[0].ToLower()
        $got = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLower()
        if ($want -ne $got) { throw "ffmpeg checksum mismatch: $got vs $want" }
        $x = Join-Path $build "ffx"
        Remove-Item -Recurse -Force $x -ErrorAction SilentlyContinue
        Expand-Archive $zip $x
        $bin = Join-Path $x "$name\bin\ffmpeg.exe"
        $enc = & $bin -hide_banner -encoders 2>$null | Out-String
        if ($enc -match "libmp3lame") {
            Copy-Item $bin (Join-Path $ff "ffmpeg.exe")
            Copy-Item (Join-Path $x "$name\LICENSE.txt") (Join-Path $ff "LICENSE.txt")
            Add-Content (Join-Path $ff "LICENSE.txt") "`r`n`r`nBuild: $name.zip from https://github.com/BtbN/FFmpeg-Builds (source: https://github.com/FFmpeg/FFmpeg)`r`n"
            Write-Host "== ffmpeg: $name"
            $ok = $true
            break
        }
    }
    if (-not $ok) { throw "no ffmpeg build with libmp3lame" }
}

# --- 2b. Deno: the JavaScript runtime yt-dlp needs for YouTube (checksum-verified) -----------
$dn = Join-Path $build "deno"
if (-not (Test-Path (Join-Path $dn "deno.exe"))) {
    New-Item -ItemType Directory -Force $dn | Out-Null
    $base = "https://github.com/denoland/deno/releases/latest/download"
    $zip = Join-Path $build "deno.zip"
    $sumFile = Join-Path $build "deno.sha256sum"
    Invoke-WebRequest "$base/deno-x86_64-pc-windows-msvc.zip.sha256sum" -OutFile $sumFile -UseBasicParsing
    Invoke-WebRequest "$base/deno-x86_64-pc-windows-msvc.zip" -OutFile $zip -UseBasicParsing
    $m = [regex]::Match((Get-Content $sumFile -Raw), "\b[0-9a-fA-F]{64}\b")
    if (-not $m.Success) { throw "no checksum in deno .sha256sum" }
    $got = (Get-FileHash $zip -Algorithm SHA256).Hash
    if ($got -ne $m.Value.ToUpper()) { throw "deno checksum mismatch: $got vs $($m.Value)" }
    Expand-Archive $zip $dn -Force
    $lic = Invoke-WebRequest "https://raw.githubusercontent.com/denoland/deno/main/LICENSE.md" -UseBasicParsing
    Set-Content (Join-Path $dn "LICENSE.md") $lic.Content
    Write-Host "== deno: $(& (Join-Path $dn 'deno.exe') --version | Select-Object -First 1)"
}

# --- 2c. whisper.cpp: offline speech-to-text for "search inside your videos" -------------
# The zip is checked against the SHA-256 digest GitHub publishes for the release asset.
$wh = Join-Path $build "whisper"
if (-not (Test-Path (Join-Path $wh "whisper-cli.exe"))) {
    New-Item -ItemType Directory -Force $wh | Out-Null
    $hdr = @{ "User-Agent" = "pydm-build"; "Accept" = "application/vnd.github+json" }
    if ($env:GITHUB_TOKEN) { $hdr["Authorization"] = "Bearer $env:GITHUB_TOKEN" }
    # newest stable release that actually carries the Windows build (some ship without assets)
    $rels = Invoke-RestMethod "https://api.github.com/repos/ggml-org/whisper.cpp/releases?per_page=20" -Headers $hdr
    $rel = $null; $asset = $null
    foreach ($r in $rels) {
        if ($r.draft -or $r.prerelease) { continue }
        $a = $r.assets | Where-Object { $_.name -eq "whisper-bin-x64.zip" -and $_.digest } | Select-Object -First 1
        if ($a) { $rel = $r; $asset = $a; break }
    }
    if (-not $asset) { throw "no whisper.cpp release with a verifiable whisper-bin-x64.zip" }
    if (-not ("$($asset.digest)" -match "^sha256:([0-9a-f]{64})$")) { throw "no published digest for whisper-bin-x64.zip" }
    $want = $Matches[1]
    $zip = Join-Path $build "whisper.zip"
    Invoke-WebRequest $asset.browser_download_url -OutFile $zip -UseBasicParsing
    $got = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLower()
    if ($got -ne $want) { throw "whisper checksum mismatch: $got vs $want" }
    $x = Join-Path $build "whx"
    Remove-Item -Recurse -Force $x -ErrorAction SilentlyContinue
    Expand-Archive $zip $x
    $cli = Get-ChildItem $x -Recurse -Filter "whisper-cli.exe" | Select-Object -First 1
    if (-not $cli) { throw "whisper-cli.exe missing from whisper-bin-x64.zip" }
    Copy-Item $cli.FullName $wh
    Get-ChildItem $cli.DirectoryName -Filter "*.dll" | Copy-Item -Destination $wh
    $lic = Invoke-WebRequest "https://raw.githubusercontent.com/ggml-org/whisper.cpp/$($rel.tag_name)/LICENSE" -UseBasicParsing
    Set-Content (Join-Path $wh "LICENSE.txt") ($lic.Content + "`r`n`r`nBuild: whisper-bin-x64.zip from https://github.com/ggml-org/whisper.cpp/releases/tag/$($rel.tag_name)`r`n")
    & (Join-Path $wh "whisper-cli.exe") --help 2>&1 | Out-Null
    Write-Host "== whisper.cpp: $($rel.tag_name) ($((Get-ChildItem $wh).Count) files)"
}

# --- 3. Installer ------------------------------------------------------------------------
$iscc = @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
          "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) {
    if (Get-Command choco -ErrorAction SilentlyContinue) { choco install innosetup -y --no-progress | Out-Null }
    else { winget install --id JRSoftware.InnoSetup -e --silent --accept-package-agreements --accept-source-agreements | Out-Null }
    $iscc = @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
              "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $iscc) { throw "Inno Setup not found" }
}
& $iscc /Q "/DAppVersion=$version" "/DSourceDir=$build\dist\PyDM" "/DFfmpegDir=$ff" "/DDenoDir=$dn" "/DWhisperDir=$wh" `
    "/DOutDir=$build\installer" (Join-Path $root "installer\pydm.iss")
if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed" }
$setup = Join-Path $build "installer\PyDM-Setup-$version.exe"
if (-not (Test-Path $setup)) { throw "installer missing" }
"{0} ({1:N1} MB)" -f $setup, ((Get-Item $setup).Length / 1MB)
