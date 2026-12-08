# PyDM — the fast, safe download manager for Windows

PyDM is a download manager in the spirit of Internet Download Manager, rebuilt for speed and
safety, and it does a lot that IDM can't:

- **Faster downloads:** up to 32 connections per file, tuned automatically, with several mirrors at once
- **Videos from YouTube and 1,800+ sites:** up to 4K, MP3, or just the part you want
- **Watch while it downloads:** jump anywhere in the video and PyDM fetches that part first
- **Torrents:** magnet links and .torrent files in the same list, with a "only through my VPN" switch
- **Self-healing downloads:** damaged parts are found and only those are downloaded again
- **Search inside your videos:** type a word and jump to the second it was said, all offline
- **Lecture to PDF:** turn a recorded lecture into a PDF of its slides
- **Two internet lines at once:** Wi-Fi + Ethernet, or Wi-Fi + phone hotspot, added together
- **Link X-ray:** hover a link in Chrome to see what's really behind it before you click
- **Your phone as a remote:** share links to your PC from anywhere, and send files back with a QR code
- **Wakes your PC to download** overnight, then puts it back to sleep
- **Security checks on everything:** disguised programs, fake names, antivirus scan, signed updates

**[⬇ Download the latest version](https://github.com/mahgob601/PyDM/releases/latest)**

---

## Contents
- [Install](#install)
- [Connect your browser](#connect-your-browser)
- [Features](#features)
- [Search inside your videos](#search-inside-your-videos)
- [Torrents](#torrents)
- [Self-healing downloads](#self-healing-downloads)
- [Two internet lines at once](#two-internet-lines-at-once)
- [Phone setup](#phone-setup)
- [Wake to download](#wake-to-download)
- [Security](#security)
- [Speed](#speed)
- [Command line](#command-line)
- [For developers](#for-developers)
- [What's new](#whats-new)

## Install
1. Download **PyDM-Setup-x.y.exe** from [Releases](https://github.com/mahgob601/PyDM/releases/latest) and run it.
2. Windows may show "Windows protected your PC" because the installer isn't code-signed yet. Click **More info → Run anyway**.

What you get:
- **No admin rights needed:** PyDM installs for your account. Choose "all users" on the first page if you prefer.
- **Video works out of the box:** ffmpeg (HD video, MP3) and Deno (needed for YouTube) are included.
- **Start with Windows:** optional, in the tray, so browser downloads are always caught.
- **Automatic, signed updates:** PyDM checks for them on its own, and you can use Settings → Updates → **Update now**. Every update is signed, and the installer is verified before it runs.
- **Clean uninstall:** you choose whether to keep your settings and history.

## Connect your browser
**Chrome, Edge or Brave**
1. Open `chrome://extensions` and turn on **Developer mode**.
2. Click **Load unpacked** and choose the `browser-extension` folder. (Start menu → **PyDM browser extension (folder)** opens it.)
3. PyDM asks you once to approve the extension.

**Firefox:** load the `browser-extension-firefox` folder from `about:debugging` → This Firefox → Load Temporary Add-on.

After PyDM updates, open `chrome://extensions` and click the reload ↻ button on PyDM so the extension updates too.

## Features

### ⚡ Speed and reliability
- **Auto-tuned connections:** up to 32 per file. PyDM adds connections while the speed keeps rising and stops when it doesn't.
- **Work stealing:** a connection that finishes early takes over from the slowest one, so there's no slow last 5%.
- **Several mirrors at once:** more connections go to the faster servers.
- **Two internet lines at once:** with Wi-Fi and Ethernet (or a phone hotspot) connected, big downloads use both and the speeds add up.
- **Struggling servers:** silent or slow connections are replaced in about 2 seconds. If every connection stalls, PyDM reconnects after 10 seconds, and if a server keeps punishing parallel connections, it continues with one, like a browser would.
- **Remembers each server's connection limit.**
- **Resumes after anything:** a crash, a restart, a Wi-Fi drop, or a link that expired (paste the new one).
- **Automatic retry:** network errors are retried with growing waits, and progress is never lost.
- **Bandwidth:** global and per-download speed limits, and time rules such as "1 MB/s on weekdays 9–5". PyDM gives way when another app (a call, streaming) needs the connection, and goes quiet during full-screen games or presentations.
- **Disk full:** reported clearly, and you can resume after freeing space.

### 🎬 Video
- **YouTube and 1,800+ sites** through yt-dlp, with a quality picker (4K … 360p, audio only, MP3).
- **HD video and audio** are downloaded in parallel and merged without re-encoding.
- **Streams:** HLS (.m3u8, including AES-encrypted, fMP4 and separate audio tracks) and DASH (.mpd).
- **Expired video links** are refreshed automatically partway through a download.
- **Only part of a video:** "from 12:30 to 15:00", with a fast cut on keyframes or an exact cut.
- **Instant preview:** play a video or song while it downloads, in your browser or in VLC (for MKV and the like). Jump anywhere and PyDM fetches that part first.
- **Search inside your videos:** finished videos are turned into text on your PC, so you can search what was said and jump to that exact second.
- **Lecture → PDF:** one page per slide, with the time each slide appeared. Webcam corners and flipping back to an earlier slide don't make duplicates.
- DRM-protected content is refused.

### 🌐 Browser extension
- **Catches downloads automatically** using the browser's real file name, type and size, so links like `/download?id=123` work too. Cookies and the referrer are passed along, so downloads that need you to be signed in work.
- **Your rules:** a minimum size, which file types to catch, sites to never or always catch on, and "let the browser handle it for 5 minutes".
- **Link X-ray:** hover a file link to see its real name, size and type, what the file actually is, a safety verdict and how long it would take. Hold **Alt** to check any link.
- **Video button** over players on any page, and a counter on the toolbar icon for videos found.
- **Popup:** connection status, videos on the page, and a link grabber with type filters.
- **Right-click menu:** download a link, a media file, the page's video, or every link.
- **Never gets in the way:** if PyDM isn't running, the browser downloads normally, and private windows are never caught.

### 📱 Phone
- **Phone remote:** see, pause, resume and add downloads from your phone over Wi-Fi, logging in with a QR code.
- **Share links to your PC from anywhere:** in YouTube, Chrome or any app, tap Share → ntfy, and your PC starts the download and confirms it. It works on mobile data too.
- **Send files to your phone:** a finished file gets a QR code. Scan it and the file downloads straight to your phone over Wi-Fi.
- **Notifications:** through the free ntfy app, when downloads finish, fail or are flagged as threats.

### 🗂 Organizing
- **Queue:** move downloads up or down, and limit how many run at once.
- **Batch downloads** from patterns such as `file[001-150].jpg`.
- **Site grabber:** finds every file on a page (and pages it links to), with filters.
- **Automatic categories:** Video, Music, Documents, Compressed, Programs.
- **History and statistics:** a daily chart, top sites, your fastest download and threats caught. PyDM also warns when you already have a file.
- **Automatic checksums:** finds the publisher's `SHA256SUMS` or `.sha256` file and verifies against it.
- **After a download:** extract archives safely, or run a command. PyDM can also quit when the whole queue is done.
- **Scheduler:** start and pause times, and wake the PC from sleep.
- **FTP/FTPS** with several connections and resume, plus proxies and custom headers.

## Search inside your videos
1. Click **Search videos** (Ctrl+Shift+F).
2. Click **Make my finished downloads searchable**, or **Add videos…** for files you already have.
   To do it for every new video, turn on **Make every finished video searchable automatically**.
3. Type a word or a "quoted phrase" and click a result: the video plays from that second.

Everything runs on your PC with whisper.cpp, and nothing is uploaded. The first time, PyDM downloads
the speech model (60 MB to 574 MB, depending on the accuracy you pick) and refuses it unless its
SHA-256 matches the published one. Choose **Better** for Arabic or strong accents. A video takes about
a fifth of its length on a modern PC. You can also right-click any finished video → **Make searchable**.

## Torrents
Paste a magnet link (or press **Ctrl+O** for a .torrent file), pick the files you want and click
**Download**. Clicking a magnet link or downloading a .torrent file in Chrome opens it in PyDM too.
On Windows you can make PyDM the app for magnet links in Settings → **Torrents**.

- **Pick files:** see what's inside first and download only the parts you want.
- **Watch while it downloads:** turn on "Download in order", then use Preview. Jumping ahead
  fetches that part first.
- **Sharing:** after it finishes, PyDM shares the torrent until you've uploaded 1× its size or
  for 60 minutes, whichever comes first. Change both in Settings → Torrents, or right-click →
  **Stop sharing**.
- **Privacy:** everyone sharing a torrent can see your IP address. Turn on **Only through my
  VPN**: torrents are tied to the VPN connection, so they can't fall back to your normal internet,
  and they pause the moment the VPN drops. No router ports are opened unless you allow it.
- **Safety:** every piece is checked against the torrent's own fingerprints, file names can't
  escape the download folder, and a program hidden among videos is flagged as a threat (and never
  shared). Magnet links shared from your phone wait, paused, until you start them on the PC.

Use it for things you're allowed to download: Linux images, game updates, public-domain films,
course material shared that way.

## Self-healing downloads
PyDM checks what arrived and fetches only the damaged parts again, with no button to press:

- **After a crash or power cut:** on resume, the last bytes written before the stop are compared
  with the server, and anything that didn't reach the disk properly is downloaded again.
- **Piece fingerprints:** many big download sites (Debian, openSUSE, LibreOffice, Fedora mirrors)
  publish a fingerprint for every few MB. PyDM finds them, so a corrupted part (a bad proxy, a
  flaky mirror) is found exactly and only that part is downloaded again.
- **ZIP files:** every file inside a zip carries its own CRC. A damaged one is downloaded again
  on its own.
- **Checksum mismatch:** when the file doesn't match a published checksum and there's no way to
  tell which part is wrong, PyDM downloads it once more and tells you where the first copy differed.
- **Mirrors** are spot-checked against the main server; one serving different data is skipped.
- **Tamper alert:** if a link you downloaded before gives you a different file with the same name
  and size, the security report tells you.

The security report lists everything that was repaired.

## Two internet lines at once
Settings → **Speed** → **Use all my internet connections at once**. Then connect a second line,
for example an Ethernet cable as well as Wi-Fi, or your phone by USB with tethering on. The page
shows which lines PyDM found. Each line gets its own connections and the faster one gets more.

It turns itself off while a VPN or a proxy is on, so a download never goes around them, and a line
without internet is never used. It only helps when the two lines are separate connections (two
providers, or Wi-Fi plus your phone's mobile data).

## Phone setup
**Phone remote (same Wi-Fi)**
1. Settings → **Remote & phone** → turn on **Enable remote control** and **Allow phones on my Wi-Fi** → **Save changes**.
2. Click **Allow through Windows Firewall**. Windows asks for permission once, and the rule only lets in devices on your own network.
3. Scan the QR code with your phone.

**Share links from your phone, from anywhere**
1. Install **ntfy** on your phone (Android).
2. Settings → Remote & phone → turn on **Send links from my phone to PyDM**, then subscribe to the topic it shows in ntfy (or scan its code).
3. In any app: **Share → ntfy → that topic**.

**Send a file to your phone:** select a finished download → **Send to phone** → scan the QR code.
The link works for 24 hours, for that one file, on your Wi-Fi only.

## Wake to download
1. Settings → **Scheduler** → turn on the scheduler, set a start time, and turn on **Wake my PC from sleep to start**.
2. If the page says Windows blocks wake timers, click **Allow wake timers**.
3. Put the PC to **sleep** (not shut down).

The PC wakes about 45 seconds before the start time and downloads the queue. When it's done, PyDM
shows a 90-second notice and puts the PC back to sleep, unless you touch the mouse or keyboard, in
which case it stays awake. Laptops should stay plugged in with the lid open.

## Security
**Before and after each download**
- Programs disguised as documents are caught by reading the file's first bytes. Link X-ray catches them before you even click.
- Double extensions (`report.pdf.exe`, `report.pdf      .exe`) and hidden right-to-left characters (`invoice‮fdp.exe`) are flagged.
- Microsoft Defender (or ClamAV) scans each download, and an optional VirusTotal lookup checks its fingerprint. A virus that's blocked is never re-downloaded.
- Downloaded files get Windows' "this came from the internet" mark, and archives are extracted safely (no zip bombs, no files escaping their folder).
- HTTPS is enforced: TLS 1.2+, certificate checks always on, and secure-to-insecure redirects blocked.

**Around PyDM itself**
- Each browser extension must be approved once. Web pages can't talk to PyDM.
- The phone remote uses a 256-bit secret, locks out repeated wrong attempts, and sets strict security headers. File links are signed and expire.
- Updates must carry an Ed25519 signature and match the signed SHA-256.
- The extension's on-page buttons and X-ray cards are sealed off from the page, so a website can't read them or press them for you.
- Link X-ray never touches your own network, even when a link redirects there, and links shared from outside can't point into your home network.
- The speech engine and its model are verified by checksum. The engine runs offline, and search text can't be used to inject queries.
- Every local server drops clients that stall, so a stuck connection can't tie it up.
- Torrents: file names can't leave the download folder; magnet links can't make PyDM contact
  devices on your home network; torrents can be locked to your VPN.
- The phone remote uses plain HTTP on your Wi-Fi. On a network you don't trust, such as a café, keep it off.
- Cookies and secret headers are never written to disk, and the diagnostic log blanks tokens and passwords.

## Speed
100 MB file against a test server that simulates real-world conditions, compared with a plain multi-connection downloader (v2):

| Scenario | Plain (v2) | PyDM |
|---|---|---|
| Server caps each connection at 1 MB/s (typical CDN) | 7.6 MB/s | **17.6 MB/s** (2.3×) |
| Flaky server: 25 % of connections stall | 5.1–5.4 MB/s | **12.9–15.3 MB/s** (~2.7×) |
| Server rejects more than 12 connections | 7.6 MB/s | **10.0 MB/s** (learns the limit) |
| Two mirrors, each capped at 6 MB/s | 5.8 MB/s | **11.6 MB/s** (2×) |

How PyDM does it:
- Connections are kept alive and reused, so there's no repeated TCP/TLS handshake.
- Work is stolen from whichever piece will take *longest* to finish.
- Slow connections are re-dialled.
- Data is read into preallocated buffers and written with positional writes; on Windows each connection gets its own file handle.
- Sockets use 4 MB receive buffers.
- A global connection budget keeps your router happy.

## Command line
```
PyDM.exe --cli URL                                  # auto-tuned connections
PyDM.exe --cli URL -m MIRROR1 -m MIRROR2            # several servers at once
PyDM.exe --cli https://youtu.be/… --video -q 1080   # a video, up to 1080p
PyDM.exe --cli https://youtu.be/… --from 12:30 --to 15:00   # only that part
PyDM.exe --cli https://…/master.m3u8 -n talk.mp4    # a stream
PyDM.exe --cli ftp://user:pass@host/file.iso -x --checksum sha256:<hash>
```
From source, use `python -m pydm` instead of `PyDM.exe`.

## For developers
**Run from source**
```
pip install -r requirements.txt
python run.py                 # or: python -m pydm   (--hidden = start in the tray)
```
Install ffmpeg as well (`winget install ffmpeg`) for HD video and MP3.

**Build the Windows installer**
```
powershell -ExecutionPolicy Bypass -File tools\build_windows.ps1     # PyDM.exe + ffmpeg + Deno + Inno Setup
powershell -ExecutionPolicy Bypass -File tools\smoke_installer.ps1   # install, run, update, uninstall
```
Output: `build\installer\PyDM-Setup-<version>.exe`.

**Publish a release**
1. Bump `VERSION` in `pydm/core/util.py`, commit and push.
2. GitHub → **Actions → release → Run workflow**, and tick **Publish**. Leave it unticked for a dry run.

The workflow does the rest on GitHub's Windows machines:
- builds PyDM.exe and the installer;
- installs it and runs the smoke test (download, YouTube, firewall rule, wake timer, self-update, uninstall);
- signs `latest.json` with the `RELEASE_SIGNING_KEY` secret, which must match `PUBLIC_KEY` in `pydm/release.py`;
- publishes the release and checks the live update feed.

**Tests**
```
python tests/run_all.py                          # everything
python tests/run_all.py --suites core,preview    # a selection
```
132 automated checks, all run against local test servers that imitate real-world trouble: slow and capped CDNs, servers that refuse extra connections or go silent, flaky mirrors, encrypted streams, malicious archives and file names. The `extension` suite drives a real Chrome with the extension loaded. The `windows` suite covers Defender, the Mark-of-the-Web, file preallocation, hostile file names and sleep prevention. Each release also runs the installer smoke test on a clean Windows machine.

**Diagnostics:** `%USERPROFILE%\.pydm\logs\pydm.log`, or Settings → Updates → **Copy diagnostics**.

## What's new
**4.6**
- Torrents: magnet links and .torrent files, file picker, watch while downloading, sharing limits, "only through my VPN"
- Self-healing downloads: crash-damaged data, piece fingerprints (metalink), zip CRC repair, checksum re-download, mirror spot-checks, tamper alerts

**4.5.3**
- After PyDM updates, the browser buttons in tabs that were already open say "refresh this page" instead of silently doing nothing

**4.5.2**
- Downloading part of a video works with the ffmpeg that comes with PyDM (it wrongly said ffmpeg wasn't installed)
- The page title no longer gets cut off on narrow windows; extra buttons shrink to icons instead

**4.5.1**
- YouTube videos with several audio tracks download in their original language (not an auto-dubbed one), and you can pick another language in the Video window

**4.5**
- Search inside your videos (offline speech-to-text, jump to the second)
- Lecture to PDF of the slides
- Two internet lines at once
- Security review: the extension's on-page UI is sealed off from pages, X-ray refuses redirects into your network, local servers time out stalled clients, and update URLs are checked strictly

**4.4**
- Link X-ray in Chrome
- Wake to download
- Send files to your phone
- Instant preview
- Share links from your phone
- Download only part of a video
- Stalled servers handled better (back off to one connection)
- Remote status in Settings, an Update now button, and a diagnostic log

**4.2**
- YouTube works again (Deno bundled)
- Silent connections are replaced in seconds
- Phone remote reachable through Windows Firewall

**4.1**
- Windows installer
- Signed automatic updates

**4.0**
- Browser extension
- Video downloader
- Site grabber
- Phone remote and notifications
- History and statistics
- FTP

