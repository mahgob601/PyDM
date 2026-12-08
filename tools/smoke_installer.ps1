# Installs the freshly built setup the way users get it, checks it end to end, exercises the
# real self-update path, then uninstalls. Exits non-zero on the first failure.
#   powershell -ExecutionPolicy Bypass -File tools\smoke_installer.ps1 [-Python python]
param([string]$Python = "python")
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$root = Split-Path -Parent $PSScriptRoot
$setup = Get-ChildItem (Join-Path $root "build\installer\PyDM-Setup-*.exe") | Select-Object -First 1
if (-not $setup) { throw "no installer in build\installer" }
$setup = $setup.FullName
$tmp = if ($env:RUNNER_TEMP) { $env:RUNNER_TEMP } else { $env:TEMP }
$dir = Join-Path $tmp "PyDM smoke install"
$fails = @()
function Check($name, $ok, $info = "") {
    if ($ok) { Write-Host "PASS $name $info" } else { Write-Host "FAIL $name $info"; $script:fails += $name }
}
function RunAndWait($file, $argList, $seconds = 300) {
    # Start-Process -Wait waits for the whole process tree: setup starts PyDM, which never exits.
    $p = Start-Process $file -ArgumentList $argList -PassThru
    if (-not $p.WaitForExit($seconds * 1000)) { $p | Stop-Process -Force; throw "$file timed out after ${seconds}s" }
    return $p
}
function PyDMProcs { @(Get-Process PyDM -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$dir*" }) }

# --- fresh install (per-user, silent) ----------------------------------------------------
Get-Process PyDM -ErrorAction SilentlyContinue | Stop-Process -Force
$log1 = Join-Path $tmp "pydm-install.log"
$p = RunAndWait $setup @("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CURRENTUSER",
    "/DIR=`"$dir`"", "/TASKS=startup,desktopicon", "/LOG=`"$log1`"")
Check "installer exits cleanly" ($p.ExitCode -eq 0) "exit $($p.ExitCode)"
$exe = Join-Path $dir "PyDM.exe"
Check "PyDM.exe installed" (Test-Path $exe)
Check "bundled ffmpeg installed" (Test-Path (Join-Path $dir "ffmpeg\ffmpeg.exe"))
Check "ffmpeg license shipped" (Test-Path (Join-Path $dir "ffmpeg\LICENSE.txt"))
Check "bundled Deno (YouTube) installed" (Test-Path (Join-Path $dir "deno\deno.exe"))
Check "bundled speech engine (search inside videos) installed" (Test-Path (Join-Path $dir "whisper\whisper-cli.exe"))
Check "speech engine license shipped" (Test-Path (Join-Path $dir "whisper\LICENSE.txt"))
Check "uninstaller present" (Test-Path (Join-Path $dir "unins000.exe"))
$st = Join-Path $tmp "pydm-selftest.json"
$p = Start-Process $exe -ArgumentList @("--selftest", "`"$st`"") -PassThru -Wait
$stj = if (Test-Path $st) { Get-Content $st -Raw | ConvertFrom-Json } else { $null }
Check "installed app loads the torrent engine" ($stj -and $stj.torrent_session) "$($stj | ConvertTo-Json -Compress)"
$chrome = Get-Content (Join-Path $dir "browser-extension\manifest.json") -Raw | ConvertFrom-Json
Check "Chrome extension folder (MV3)" ($chrome.manifest_version -eq 3)
$fx = Get-Content (Join-Path $dir "browser-extension-firefox\manifest.json") -Raw
Check "Firefox extension folder" ($fx -match "gecko")
$run = (Get-ItemProperty "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run" -Name PyDM -ErrorAction SilentlyContinue).PyDM
Check "starts at sign-in (tray)" ($run -like "*PyDM.exe*--hidden*") "$run"
$lnk = Join-Path ([Environment]::GetFolderPath("Programs")) "PyDM.lnk"
Check "Start menu shortcut" (Test-Path $lnk)
Check "desktop shortcut" (Test-Path (Join-Path ([Environment]::GetFolderPath("Desktop")) "PyDM.lnk"))

# --- installed app works -----------------------------------------------------------------
$enc = & (Join-Path $dir "ffmpeg\ffmpeg.exe") -hide_banner -encoders 2>$null | Out-String
Check "bundled ffmpeg can make MP3" ($enc -match "libmp3lame")
$deadline = (Get-Date).AddSeconds(20)
while (-not (PyDMProcs) -and (Get-Date) -lt $deadline) { Start-Sleep 1 }
Check "setup started PyDM afterwards" ([bool](PyDMProcs))
Start-Sleep 8
Check "PyDM keeps running" ([bool](PyDMProcs))

$srvDir = Join-Path $tmp "pydm-smoke-srv"
New-Item -ItemType Directory -Force $srvDir | Out-Null
$payload = Join-Path $srvDir "payload.bin"
$bytes = New-Object byte[] (12MB); (New-Object Random 7).NextBytes($bytes); [IO.File]::WriteAllBytes($payload, $bytes)
$port = Get-Random -Minimum 20000 -Maximum 40000
$srv = Start-Process $Python -ArgumentList "-m", "http.server", "$port", "--bind", "127.0.0.1", "--directory", "`"$srvDir`"" -PassThru -WindowStyle Hidden
Start-Sleep 2
$out = Join-Path $tmp "pydm-smoke-out"
Remove-Item -Recurse -Force $out -ErrorAction SilentlyContinue
$c = RunAndWait $exe @("--cli", "http://127.0.0.1:$port/payload.bin", "-o", "`"$out`"") 120
$got = Join-Path $out "payload.bin"
$same = (Test-Path $got) -and ((Get-FileHash $got).Hash -eq (Get-FileHash $payload).Hash)
Check "installed PyDM.exe downloads a file intact" ($c.ExitCode -eq 0 -and $same) "exit $($c.ExitCode)"
Stop-Process -Id $srv.Id -Force -ErrorAction SilentlyContinue

# --- real YouTube through the installed app (GitHub's IPs are sometimes bot-checked: warn only)
$yt = "https://www.youtube.com/watch?v=jNQXAC9IVRw"          # "Me at the zoo", 19 s
$env:PYDM_TEST_DENO = Join-Path $dir "deno\deno.exe"
$res = & $Python -c @"
import sys, os
sys.path.insert(0, r'$root')
from pydm.core import media
media.js_runtime = lambda: ('deno', os.environ['PYDM_TEST_DENO'])
try:
    info = media.resolve('$yt')
    print('FORMATS', len(info['formats']), max((f.get('height') or 0) for f in info['formats']))
except Exception as e:
    print('ERROR', e)
"@ 2>&1 | Out-String
if ($res -match "FORMATS (\d+) (\d+)") {
    Check "YouTube formats found with bundled Deno" ([int]$Matches[1] -ge 3 -and [int]$Matches[2] -ge 240) $res.Trim()
    $ytOut = Join-Path $tmp "pydm-yt"
    Remove-Item -Recurse -Force $ytOut -ErrorAction SilentlyContinue
    $c = RunAndWait $exe @("--cli", $yt, "--video", "-q", "360", "-o", "`"$ytOut`"") 300
    $file = Get-ChildItem $ytOut -File -ErrorAction SilentlyContinue | Where-Object { $_.Length -gt 100KB } | Select-Object -First 1
    Check "installed PyDM.exe downloads a YouTube video" ($c.ExitCode -eq 0 -and $file) "exit $($c.ExitCode) $($file.Name) $($file.Length)"
} elseif ($res -match "confirm you.re not a bot|Sign in to confirm|HTTP Error 429") {
    Write-Host "WARN YouTube bot-checked this machine; skipped: $($res.Trim())"
} else {
    Check "YouTube formats found with bundled Deno" $false $res.Trim()
    Write-Host "--- yt-dlp -v -F diagnostics"
    & $Python -m yt_dlp -v -F --js-runtimes "deno:$env:PYDM_TEST_DENO" $yt 2>&1 | Select-Object -Last 45
    & $Python -m pip show yt-dlp yt-dlp-ejs 2>&1 | Select-String "Name|Version"
}

# --- search inside videos: real speech -> bundled whisper -> real model (checksum) -> search
$speech = Join-Path $tmp "pydm-speech"
New-Item -ItemType Directory -Force $speech | Out-Null
$wav = Join-Path $speech "lecture.wav"
Add-Type -AssemblyName System.Speech
$tts = New-Object System.Speech.Synthesis.SpeechSynthesizer
$tts.SetOutputToWaveFile($wav)
$tts.Speak("Welcome back everyone. Today we will talk about gradient descent. The learning rate decides how big each step is.")
$tts.Dispose()
$vid = Join-Path $speech "lecture.mp4"
& (Join-Path $dir "ffmpeg\ffmpeg.exe") -v error -y -f lavfi -i "color=c=0x224488:s=640x360:r=10" -i $wav -shortest -c:v mpeg4 -c:a aac $vid
$env:PYDM_TEST_WHISPER = Join-Path $dir "whisper\whisper-cli.exe"
$env:PYDM_TEST_FFMPEG = Join-Path $dir "ffmpeg\ffmpeg.exe"
$sr = & $Python -c @"
import sys, os, time
sys.path.insert(0, r'$root')
from pydm.core import transcript as tr
t0 = time.time()
tr.download_model('base')
segs, lang = tr.transcribe(r'$vid', os.environ['PYDM_TEST_FFMPEG'], os.environ['PYDM_TEST_WHISPER'], tr.model_file('base'))
idx = tr.TranscriptIndex(os.path.join(r'$speech', 't.db'))
idx.add(r'$vid', segs, lang, 'base')
hits = idx.search('gradient')
print('TEXT', ' | '.join(s[2] for s in segs))
print('HITS', len(hits), hits[0][2] if hits else -1, lang, round(time.time() - t0))
"@ 2>&1 | Out-String
Write-Host $sr.Trim()
Check "search inside videos: real speech transcribed by the bundled engine and found" ($sr -match "HITS [1-9]\d* (\d+) ") $(if ($Matches) { "at $([int]$Matches[1] / 1000)s" })

# --- torrents: a real public torrent (Debian's installer) from real people, then removed
$tr = & $Python -c @"
import sys, os, re, time, urllib.request
sys.path.insert(0, r'$root')
from pydm.core import engine, torrent
base = 'https://cdimage.debian.org/debian-cd/current/amd64/bt-cd/'
page = urllib.request.urlopen(base, timeout=30).read().decode()
name = re.findall(r'href="(debian-[\d.]+-amd64-netinst\.iso\.torrent)"', page)[0]
data = urllib.request.urlopen(base + name, timeout=30).read()
m = engine.Manager(persist=False)
m.update_settings({'download_dir': r'$tmp\pydm-torrent', 'use_categories': False, 'torrent_seed_ratio': 0, 'torrent_seed_minutes': 0})
d = m.add_torrent(data, source_url=base + name)
t0 = time.time()
while time.time() - t0 < 240 and d.bytes_done < 8 * 2**20 and d.status != 'Error':
    m.schedule(); time.sleep(0.5)
print('TORRENT', name, d.status, d.error, d.bytes_done >> 20, 'MB', (d.torrent or {}).get('peers'), 'peers', round(time.time() - t0))
m.remove(d, delete_files=True); time.sleep(2); m.shutdown()
"@ 2>&1 | Out-String
Write-Host $tr.Trim()
Check "torrents: real Debian torrent downloads from real peers" ($tr -match "TORRENT \S+ \w+ +(\d+) MB" -and [int]$Matches[1] -ge 8)

# --- phone remote: firewall rule for the local network (CI runs elevated, so no UAC prompt)
& $Python -c "import sys, time; sys.path.insert(0, r'$root'); from pydm.core import remote as r; r.request_firewall_rule(9615); time.sleep(5); sys.exit(0 if r.firewall_rule_ok(9615) else 1)"
Check "phone remote: Windows Firewall rule added (local network only)" ($LASTEXITCODE -eq 0)
$rule = netsh advfirewall firewall show rule name="PyDM remote (TCP 9615)" | Out-String
Check "firewall rule limited to the local subnet" ($rule -match "LocalSubnet") ($rule -split "`n" | Select-String "RemoteIP|LocalPort" | Out-String).Trim()
netsh advfirewall firewall delete rule name="PyDM remote (TCP 9615)" | Out-Null

# --- wake to download: a real Windows wake timer, and the power plan setting is readable
$wk = & $Python -c "import sys, datetime as d; sys.path.insert(0, r'$root'); from pydm.core import power as p; t = p.WakeTimer(); ok = t.arm(d.datetime.now() + d.timedelta(hours=6)); t.cancel(); print('ARM', ok, p.wake_timers_state())" 2>&1 | Out-String
Check "wake to download: Windows wake timer arms and cancels" ($wk -match "ARM True") $wk.Trim()

# --- self-update path: the exact code 'Install now' runs ----------------------------------
$old = (PyDMProcs)[0]
if ($old) {
    $log2 = Join-Path $tmp "pydm-update.log"
    & $Python -c "import sys; sys.path.insert(0, r'$root'); from pydm.core.updater import launch_installer; launch_installer(r'$setup', $($old.Id))"
    Check "update helper started" ($LASTEXITCODE -eq 0)
    Start-Sleep 3
    Check "update waits for PyDM to quit" ([bool](Get-Process -Id $old.Id -ErrorAction SilentlyContinue))
    Stop-Process -Id $old.Id                      # what 'Install now' does: PyDM quits
    $deadline = (Get-Date).AddSeconds(150)
    $new = $null
    while ((Get-Date) -lt $deadline) {
        Start-Sleep 2
        $new = PyDMProcs | Where-Object { $_.Id -ne $old.Id } | Select-Object -First 1
        $busy = Get-Process | Where-Object { $_.Path -like "*PyDM-Setup*" -or $_.Path -like "*\is-*.tmp\*" }
        if ($new -and -not $busy) { break }
    }
    Check "update installs in place and PyDM restarts" ([bool]$new) "$($new.Path)"
    Check "still one install, same folder" (Test-Path $exe)
} else {
    Check "self-update path (needs a running PyDM)" $false
}

# --- uninstall ---------------------------------------------------------------------------
PyDMProcs | Stop-Process -Force
Start-Sleep 2
$u = RunAndWait (Join-Path $dir "unins000.exe") @("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART")
$deadline = (Get-Date).AddSeconds(60)
while ((Test-Path $exe) -and (Get-Date) -lt $deadline) { Start-Sleep 1 }   # uninstaller re-spawns itself
Start-Sleep 3
Check "uninstaller exits cleanly" ($u.ExitCode -eq 0) "exit $($u.ExitCode)"
Check "program files removed" (-not (Test-Path $exe))
$run = (Get-ItemProperty "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run" -Name PyDM -ErrorAction SilentlyContinue).PyDM
Check "sign-in startup removed" (-not $run)
Check "Start menu shortcut removed" (-not (Test-Path $lnk))

if ($fails.Count) {
    Write-Host "--- install log (tail)"; Get-Content $log1 -Tail 40 -ErrorAction SilentlyContinue
    throw "$($fails.Count) smoke check(s) failed: $($fails -join '; ')"
}
Write-Host "All installer smoke checks passed"
