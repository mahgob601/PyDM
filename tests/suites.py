"""All PyDM test suites. Each suite is a function taking the runner context `t`."""
import base64
import hashlib
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
IS_WIN = sys.platform.startswith("win")


def md5(p):
    h = hashlib.md5()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def same(a, b):
    return os.path.exists(a) and os.path.exists(b) and md5(a) == md5(b)


# --------------------------------------------------------------------------- core engine & security
def suite_core(t):
    from pydm.core import security
    from pydm.core.bridge import Bridge
    from pydm.core.util import expand_pattern, safe_filename
    m = t.manager("core")
    B = t.url("core")
    sha = hashlib.sha256(open(t.p("srv/big.zip"), "rb").read()).hexdigest()
    ds = {"ok": m.add(B + "big.zip", checksum=("sha256", sha)),
          "bad": m.add(B + "small.pdf", checksum=("sha256", "0" * 64)),
          "disguised": m.add(B + "invoice.pdf"), "expired": m.add(B + "expired.zip"),
          "double": m.add(B + "report.pdf.exe"), "404": m.add(B + "nope.zip")}
    m.update_settings({"max_active": 6})
    for d in ds.values():
        t.wait(m, d)
    lvl = {k: (d.security or {}).get("level") for k, d in ds.items()}
    t.check("multi-connection download intact + checksum verified",
            ds["ok"].status == "Completed" and same(ds["ok"].path, t.p("srv/big.zip"))
            and "verified" in ds["ok"].security["findings"][0]["text"])
    t.check("wrong checksum flagged as danger", lvl["bad"] == "danger")
    t.check("exe disguised as .pdf flagged", lvl["disguised"] == "danger")
    t.check("web page saved as .zip flagged", lvl["expired"] == "caution")
    t.check("double extension flagged", lvl["double"] == "danger")
    t.check("404 gives a clear error, no retry", ds["404"].status == "Error" and not
            ds["404"].retry_at, ds["404"].error)
    from pydm.core.util import content_disposition_filename as cdf
    t.check("Content-Disposition: filename* (UTF-8) wins over ASCII fallback",
            cdf("attachment; filename=\"download\"; filename*=UTF-8''%D8%AA%D9%82.pdf")
            == "\u062a\u0642.pdf" and cdf('attachment; filename="a \\"q\\".zip"') == 'a "q".zip'
            and cdf("attachment; filename*=iso-8859-1'en'%A3.pdf") == "\u00a3.pdf"
            and cdf("attachment") is None)
    t.check("batch pattern expansion", expand_pattern("http://x/img[08-11].jpg")[-1] ==
            "http://x/img11.jpg" and len(expand_pattern("http://x/[a-c]/f[1-3]")) == 9)
    t.check("right-to-left trick removed and flagged",
            safe_filename("invoice‮fdp.exe") == "invoicefdp.exe" and
            security.pre_download_findings("invoice‮fdp.exe", "http://x/")[0]["level"]
            == "danger")
    d = m.add(B + "big.zip", filename="refresh.zip")
    t.wait_running(m, d, 0.6)
    m.pause(d)
    t.wait(m, d)
    m.refresh_url(d, B + "movie.mp4")
    m.resume(d)
    t.wait(m, d)
    t.check("new address for a different file is refused", d.status == "Error" and
            "different file" in d.error, d.error)
    m.refresh_url(d, B + "big.zip?mirror=2")
    m.resume(d)
    t.wait(m, d)
    t.check("new address for the same file resumes", d.status == "Completed" and
            same(d.path, t.p("srv/big.zip")))
    port = t.free_port()
    br = Bridge(port, m)
    br.start()

    def post(origin, host=None, url=B + "song.mp3"):
        h = {"Content-Type": "application/json", "Host": host or f"127.0.0.1:{port}"}
        if origin:
            h["Origin"] = origin
        req = urllib.request.Request(f"http://127.0.0.1:{port}/add",
                                     data=json.dumps({"url": url}).encode(), headers=h)
        try:
            return urllib.request.urlopen(req, timeout=5).status
        except urllib.error.HTTPError as e:
            return e.code
    t.check("bridge: no-origin / website / DNS-rebinding requests rejected",
            (post(None), post("https://evil.com"), post("chrome-extension://abc", "evil.com"))
            == (403, 403, 421))
    threading.Timer(0.5, lambda: br.resolve_pairing(br.pair_requests.get(), True)).start()
    first = post("chrome-extension://abc")
    t.check("bridge: pairing approval then trusted", first == 200 and
            post("chrome-extension://abc") == 200)
    threading.Timer(0.5, lambda: br.resolve_pairing(br.pair_requests.get(), False)).start()
    t.check("bridge: denied extension stays blocked",
            post("chrome-extension://zzz") == 403 and post("chrome-extension://zzz") == 403)
    br.stop()


# --------------------------------------------------------------------------- reliability
def suite_preview(t):
    """Instant preview: play while downloading; seeking fetches that part first."""
    import urllib.request
    from pydm.core.preview import PreviewServer, can_preview
    m = t.manager("preview")
    src = open(t.p("srv/f100.bin"), "rb").read()
    d = m.add(t.url("cdn") + "f100.bin", filename="movie.mp4", connections=4, auto_tune=False)
    t.wait_running(m, d, 1.0)
    t.check("preview offered for a video that's downloading", can_preview(d), d.status)
    pv = PreviewServer(m)
    url = pv.stream_url(d)

    def get(rng):
        t0 = time.time()
        with urllib.request.urlopen(urllib.request.Request(url, headers={"Range": rng}),
                                    timeout=60) as r:
            return r.status, r.read(256 * 1024), time.time() - t0
    st, b, dt = get("bytes=0-")
    t.check("preview: plays from the start right away", st == 206 and b == src[:len(b)] and
            dt < 3, f"{dt:.2f}s")
    have = d.downloaded
    off = 90 * 1_000_000
    st, b, dt = get(f"bytes={off}-")
    t.check("preview: jump to 90% fetches that part first (seconds, not minutes)",
            st == 206 and b == src[off:off + len(b)] and dt < 5 and d.preview_seeks >= 1,
            f"{dt:.2f}s with {have / 2**20:.0f} MB downloaded, seeks={d.preview_seeks}")
    st, b, dt = get("bytes=-65536")
    t.check("preview: end of file (MP4 index) arrives fast too",
            st == 206 and b == src[-65536:] and dt < 5, f"{dt:.2f}s")
    bad = urllib.request.Request(url.replace(pv.secret, "x" * len(pv.secret)))
    try:
        urllib.request.urlopen(bad, timeout=5)
        ok = False
    except urllib.error.HTTPError as e:
        ok = e.code == 404
    t.check("preview: needs the per-session secret, only on 127.0.0.1",
            ok and url.startswith("http://127.0.0.1:"))
    t.wait(m, d, 200)
    st, b, dt = get("bytes=1000-")
    t.check("preview keeps working after the download completes and is renamed",
            d.status == "Completed" and b == src[1000:1000 + len(b)], d.status)
    pv.stop()


def suite_phone(t):
    """Share-to-PC: links posted to the private ntfy inbox topic become downloads."""
    import json as _json
    import queue as _queue
    import threading as _th
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from pydm.core import inbox

    subs, published = [], []

    class Ntfy(BaseHTTPRequestHandler):           # enough of ntfy: publish + JSON stream
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def do_POST(self):
            topic = self.path.strip("/")
            body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
            tags = [x for x in (self.headers.get("Tags") or "").split(",") if x]
            ev = {"id": f"m{len(published)}", "event": "message", "topic": topic,
                  "message": body, "title": self.headers.get("Title", ""), "tags": tags}
            published.append(ev)
            for q in list(subs):
                q.put(ev)
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def do_GET(self):
            q = _queue.Queue()
            subs.append(q)
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.end_headers()
            self.wfile.write(b'{"event":"open"}\n')
            self.wfile.flush()
            try:
                while True:
                    try:
                        ev = q.get(timeout=1)
                    except _queue.Empty:
                        self.wfile.write(b'{"event":"keepalive"}\n')
                    else:
                        self.wfile.write(_json.dumps(ev).encode() + b"\n")
                    self.wfile.flush()
            except OSError:
                subs.remove(q)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Ntfy)
    srv.daemon_threads = True
    _th.Thread(target=srv.serve_forever, daemon=True).start()
    server = f"http://127.0.0.1:{srv.server_address[1]}"
    m = t.manager("phone")
    topic = inbox.new_topic()
    t.check("inbox topic is long and random", len(topic) >= 24 and topic != inbox.new_topic(),
            topic)
    ib = inbox.Inbox(m, server, topic)
    inbox.ALLOW_PRIVATE = True                     # the test servers live on 127.0.0.1
    ib.start()
    t0 = time.time()
    while ib.state != "listening" and time.time() - t0 < 10:
        time.sleep(0.05)

    def share(text):
        import urllib.request
        urllib.request.urlopen(urllib.request.Request(f"{server}/{topic}", data=text.encode(),
                                                      method="POST"), timeout=5).read()
    url = t.url("core") + "small.pdf"
    share(f"Check this out {url} thanks!")         # how share sheets send text + link
    t0 = time.time()
    d = None
    while time.time() - t0 < 15 and d is None:
        d = m.find_url(url)
        time.sleep(0.1)
    t.check("link shared from the phone starts a download on the PC", d is not None and
            d.source == "phone", d and d.status)
    if d:
        t.wait(m, d, 60)
        t.check("shared download completes intact", d.status == "Completed" and
                md5(d.path) == md5(t.p("srv/small.pdf")), d.status)
    time.sleep(1)
    acks = [e for e in published if inbox.ACK_TAG in e["tags"]]
    t.check("phone gets a confirmation, and PyDM ignores its own confirmations",
            len(acks) == 1 and len(m.downloads) == 1, f"{len(acks)} acks, {len(m.downloads)} downloads")
    share(f"again {url}")
    time.sleep(2)
    t.check("the same link twice doesn't download twice", len(m.downloads) == 1,
            f"{len(m.downloads)} downloads")
    share("just some text, no link")
    time.sleep(1.5)
    t.check("a message without a link is answered, not downloaded",
            len(m.downloads) == 1 and any("no link" in e["title"] for e in published))
    inbox.ALLOW_PRIVATE = False
    n_before = len(m.downloads)
    share("look http://192.168.1.1/backup.zip and http://127.0.0.1:9/x.bin")
    time.sleep(1.5)
    inbox.ALLOW_PRIVATE = True
    t.check("security: links into the home network are refused from outside",
            len(m.downloads) == n_before and any("refused" in e["title"] for e in published))
    from pydm.core import torrent as _tor
    if _tor.available():
        share(f"check this magnet:?xt=urn:btih:{'cd' * 20}&dn=Shared+From+Phone")
        time.sleep(1.5)
        dt = m.find_torrent("cd" * 20)
        t.check("security: a magnet from the phone waits, paused, until you start it on the PC",
                dt is not None and dt.status == "Paused" and
                any("waiting" in e["title"].lower() for e in published),
                dt and dt.status)
        if dt:
            m.remove(dt)
    t.check("inbox remembers where it was (no repeats after restart)",
            m.settings.get("share_since") == ib.since and ib.since)
    try:
        inbox.Inbox(m, "http://ntfy.example.com", topic).start()
        plain = True
    except ValueError:
        plain = False
    t.check("inbox refuses plain-http ntfy servers on the internet", not plain)
    ib.stop()
    srv.shutdown()

    # ---- send to phone: signed per-file links on the phone remote
    import socket as _so
    import urllib.request as _ur
    from pydm.core import remote
    with _so.socket() as _s:
        _s.bind(("127.0.0.1", 0))
        port = _s.getsockname()[1]
    rs = remote.RemoteServer(m, port, lan=False, token=remote.new_token())
    rs.start()
    src = open(t.p("srv/small.pdf"), "rb").read()
    link = rs.file_link(d)
    with _ur.urlopen(link, timeout=10) as r:
        body, cd = r.read(), r.headers.get("Content-Disposition", "")
    t.check("send to phone: the QR link downloads the finished file intact",
            body == src and "attachment" in cd and "filename*=UTF-8''" in cd, cd)
    with _ur.urlopen(_ur.Request(link, headers={"Range": "bytes=100-"}), timeout=10) as r:
        t.check("send to phone: resumes mid-file (Range)", r.status == 206 and
                r.read() == src[100:])

    def status(u):
        try:
            with _ur.urlopen(u, timeout=10) as r:
                return r.status
        except _ur.HTTPError as e:
            return e.code
    sig = link.split("&s=")[1]
    forged = link.replace(sig, ("0" if sig[0] != "0" else "1") + sig[1:])
    expired = rs.file_link(d, hours=-1)
    t.check("send to phone: forged or expired links are refused",
            status(forged) == 403 and status(expired) == 403)
    sec = dict(d.security or {})
    d.security = dict(sec, level="danger")
    fresh = rs.file_link(d)
    t.check("send to phone: files flagged as dangerous are never sent", status(fresh) == 404)
    d.security = sec
    api = _ur.Request(f"http://127.0.0.1:{port}/api/downloads",
                      headers={"Authorization": "Bearer " + rs.token})
    with _ur.urlopen(api, timeout=10) as r:
        items = __import__("json").loads(r.read())["downloads"]
    save = next((i.get("save") for i in items if i["id"] == d.id), None)
    t.check("phone page offers 'Save to phone' for finished files",
            bool(save) and status(f"http://127.0.0.1:{port}{save}") == 200, save)
    rs.stop()


def suite_xray(t):
    """Link X-ray: what's behind a link, from its first 4 KB."""
    from pydm.core import xray
    m = t.manager("xray")
    xray._cache.clear()
    xray.ALLOW_PRIVATE = False
    r = xray.xray(t.url("core") + "f100.bin", m)
    t.check("x-ray never probes this PC or the local network", not r["ok"] and
            "Local" in r.get("error", ""), r)
    xray.ALLOW_PRIVATE = True
    try:
        before = t.metrics.get("_x", 0)
        r = xray.xray(t.url("core") + "f100.bin", m)
        t.check("x-ray: real size, name and resumable from a 4 KB probe",
                r["ok"] and r["size"] == os.path.getsize(t.p("srv/f100.bin")) and
                r["name"] == "f100.bin" and r["resumable"] and r["level"] == "safe",
                {k: r.get(k) for k in ("name", "size_text", "level", "checked_ms")})
        r = xray.xray(t.url("core") + "invoice.pdf", m)
        t.check("x-ray: catches a program disguised as a PDF before you click",
                r["ok"] and r["level"] == "danger" and r["real"] == "Windows program",
                {k: r.get(k) for k in ("verdict", "real", "findings")})
        r = xray.xray(t.url("site") + "page.html", m)
        t.check("x-ray: says when a link opens a web page, not a file", r["ok"] and r["page"])
        r = xray.xray(t.url("core") + "nope.zip", m)
        t.check("x-ray: broken links explained", not r["ok"] and "404" in r["error"], r)
        d = m.add(t.url("core") + "f100.bin", filename="speed.bin")
        t.wait(m, d, 60)
        xray._cache.clear()
        r = xray.xray(t.url("core") + "f100.bin", m)
        t.check("x-ray: estimates download time from this PC's real speed",
                r["ok"] and r["eta"] is not None and r["eta_text"], r.get("eta_text"))
        t0 = time.time()
        r2 = xray.xray(t.url("core") + "f100.bin", m)
        t.check("x-ray: repeat hovers answered from cache", r2 is r and time.time() - t0 < 0.01)
        # a "public" link that redirects into the local network is refused mid-way
        xray.ALLOW_PRIVATE = False
        real = xray.is_private_host
        xray.is_private_host = lambda h: h == "localhost"
        try:
            port = t.url("core").split(":")[2].strip("/")
            r = xray.xray(t.url("core") + f"to?u=http://localhost:{port}/f100.bin", m)
        finally:
            xray.is_private_host = real
        t.check("security: x-ray refuses a redirect into the local network",
                not r["ok"] and "local network" in r.get("error", ""), r)
    finally:
        xray.ALLOW_PRIVATE = False


def suite_wake(t):
    """Wake to download: timer arming, the power-plan check, and when to sleep again."""
    import datetime as _dt
    from pydm.core import power as P
    D = _dt.datetime
    t.check("next start: later today, else tomorrow",
            P.next_occurrence("03:00", D(2026, 1, 1, 1, 0)) == D(2026, 1, 1, 3, 0) and
            P.next_occurrence("03:00", D(2026, 1, 1, 4, 0)) == D(2026, 1, 2, 3, 0))
    sample = ("Power Setting GUID: bd3b718a-0680-4d9d-8ab2-e1d2b4ac806d  (Allow wake timers)\n"
              "    Current AC Power Setting Index: 0x00000001\n"
              "    Current DC Power Setting Index: 0x00000002\n")
    t.check("reads Windows' 'Allow wake timers' setting",
            P.parse_wake_setting(sample) == {"ac": 1, "dc": 2} and
            P.parse_wake_setting("") == {"ac": None, "dc": None})

    class Timer:
        armed_for = None

        def arm(self, when):
            self.armed_for = when
            return True

        def cancel(self):
            self.armed_for = None
    clock = {"t": D(2026, 1, 1, 23, 0).timestamp()}
    idle = {"s": 3600.0}
    slept = []
    w = P.WakeScheduler(Timer(), clock=lambda: clock["t"], idle=lambda: idle["s"],
                        sleeper=lambda: slept.append(1) or True)
    when = w.configure(True, "03:00", now=D(2026, 1, 1, 23, 0))
    t.check("wake timer armed a little before the start time",
            when == D(2026, 1, 2, 3, 0) - _dt.timedelta(seconds=P.WAKE_EARLY), when)
    clock["t"] = when.timestamp() + 2                    # PC was asleep; the timer woke it
    t.check("knows it woke the PC (not you)", w.tick(busy=True) is None and w.woke)
    clock["t"] += 600
    r1 = w.tick(busy=False)                              # queue finished, nobody around
    clock["t"] += P.SLEEP_GRACE + 1
    idle["s"] += 600 + P.SLEEP_GRACE + 1
    r2 = w.tick(busy=False)
    t.check("queue done + nobody touched the PC: notice, then back to sleep",
            r1 == "notice" and r2 == "sleep" and slept == [1], f"{r1} {r2} {slept}")
    # second night: someone starts using the PC after it wakes -> it stays awake
    w.configure(True, "03:00", now=D(2026, 1, 2, 3, 30))
    clock["t"] = w.timer.armed_for.timestamp() + 2
    idle["s"] = 9999
    w.tick(busy=True)
    clock["t"] += 300
    idle["s"] = 4                                        # mouse moved 4 s ago
    r = w.tick(busy=False)
    t.check("someone at the PC after it woke: it stays awake", r is None and not w.woke and
            slept == [1])
    w2 = P.WakeScheduler(Timer(), clock=lambda: clock["t"], idle=lambda: 9999.0,
                         sleeper=lambda: slept.append(2))
    clock["t"] += 50
    w2.tick(busy=False)
    clock["t"] += 3600
    t.check("a PC you woke yourself is never put to sleep", w2.tick(busy=False) is None and
            2 not in slept)
    t.check("turning the option off cancels the wake timer",
            w.configure(False, "03:00") is None and w.timer.armed_for is None)
    if P.is_windows():
        real = P.WakeTimer()
        at = D.now() + _dt.timedelta(hours=6)
        ok = real.arm(at)
        real.cancel()
        t.check("Windows: real wake timer can be armed and cancelled", ok)
        st = P.wake_timers_state()
        t.check("Windows: power plan wake-timer setting is readable",
                st["ac"] in (0, 1, 2), st)
        t.check("Windows: idle time is readable", isinstance(P.idle_seconds(), float))


def suite_slides(t):
    """Lecture → PDF: one page per slide; a moving webcam corner and a flip back don't count."""
    if not t.ff:
        t.skip("lecture to pdf", "ffmpeg not found")
        return
    import subprocess as _sp
    from pydm.core import slides
    vid = os.path.join(t.dir("slides"), "lecture.mp4")
    _sp.run([t.ff, "-v", "error", "-y",
             "-f", "lavfi", "-i", "smptebars=s=640x360:d=8",
             "-f", "lavfi", "-i", "rgbtestsrc=s=640x360:d=8",
             "-f", "lavfi", "-i", "color=c=0x224488:s=640x360:d=8",
             "-f", "lavfi", "-i", "pal75bars=s=640x360:d=8",
             "-f", "lavfi", "-i", "smptebars=s=640x360:d=6",
             "-f", "lavfi", "-i", "color=c=yellow:s=48x48:d=38",
             "-filter_complex", "[0][1][2][3][4]concat=n=5:v=1:a=0,format=yuv420p,fps=25[s];"
             "[s][5]overlay=x='560+20*sin(t*3)':y='290+10*cos(t*2)':shortest=1[v]",
             "-map", "[v]", "-c:v", "libx264", "-preset", "veryfast", vid],
            capture_output=True, check=True)
    t0 = time.time()
    pdf, n = slides.make_pdf(vid, t.ff)
    import re as _re
    with open(pdf, "rb") as fh:
        pages = len(_re.findall(rb"/Type\s*/Page[^s]", fh.read()))
    t.check("lecture → PDF: 4 slides, webcam corner and flip-back ignored",
            n == 4 and pages == 4 and pdf.endswith(" - slides.pdf"),
            f"{n} slides, {pages} pages in {time.time() - t0:.1f}s")
    still = os.path.join(t.dir("slides"), "talk.mp4")
    _sp.run([t.ff, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=640x360:d=10",
             "-pix_fmt", "yuv420p", still], capture_output=True, check=True)
    try:
        slides.make_pdf(still, t.ff)
        ok = False
    except slides.SlidesError as e:
        ok = "slide" in str(e).lower()
    t.check("lecture → PDF: constantly moving video says it has no slides", ok)


def suite_search(t):
    """Search inside your videos: transcripts, safe search, verified model, jump to the second."""
    if not t.ff:
        t.skip("search inside videos", "ffmpeg not found")
        return
    import hashlib as _hl
    import subprocess as _sp
    import urllib.request as _ur
    from pydm.core import preview, transcript as tr
    base = t.dir("search")
    vids = []
    for name, secs in (("deep learning lecture.mp4", 9), ("boosting talk.mkv", 6)):
        v = os.path.join(base, name)
        _sp.run([t.ff, "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s=320x180:d={secs}",
                 "-f", "lavfi", "-i", f"sine=f=440:d={secs}", "-shortest", "-pix_fmt", "yuv420p",
                 "-c:a", "aac", v], capture_output=True, check=True)
        vids.append(v)
    fake = os.path.join(ROOT, "tests", "fake_whisper.py")
    if IS_WIN:
        launcher = os.path.join(base, "whisper-cli.bat")
        with open(launcher, "w") as fh:
            fh.write(f'@"{sys.executable}" "{fake}" %*\n')
    else:
        launcher = os.path.join(base, "whisper-cli")
        with open(launcher, "w") as fh:
            fh.write(f'#!/bin/sh\nexec "{sys.executable}" "{fake}" "$@"\n')
        os.chmod(launcher, 0o755)

    # a small stand-in model with a pinned checksum, served by the local test server
    blob = os.urandom(300_000)
    with open(t.p("srv/ggml-test.bin"), "wb") as fh:
        fh.write(blob)
    real = (tr.MODELS, tr.MODEL_DIR, tr.MODEL_BASE, tr.REQUIRE_HTTPS)
    tr.MODELS = {"base": ("ggml-test.bin", len(blob), _hl.sha256(blob).hexdigest(), "test"),
                 "bad": ("ggml-test.bin", len(blob), "0" * 64, "wrong checksum"),
                 "small": ("ggml-test.bin", len(blob) - 10, "0" * 64, "too big")}
    tr.MODEL_DIR = os.path.join(base, "models")
    tr.MODEL_BASE = t.url("raw")
    try:
        try:
            tr.download_model("base")
            t.check("security: speech model refused over plain HTTP", False)
        except tr.TranscriptError as e:
            t.check("security: speech model refused over plain HTTP", "HTTPS" in str(e), str(e))
        tr.REQUIRE_HTTPS = False                          # local test server is plain HTTP
        for key, what in (("bad", "a model with the wrong checksum"),
                          ("small", "a model larger than expected")):
            try:
                tr.download_model(key)
                ok, why = False, "accepted"
            except tr.TranscriptError as e:
                ok, why = not os.path.exists(tr.model_file(key)) and not any(
                    f.endswith(".part") for f in os.listdir(tr.MODEL_DIR)), str(e)
            t.check(f"security: refuses {what}, leaves nothing behind", ok, why)
        dbp = os.path.join(base, "t.db")
        idx = tr.TranscriptIndex(dbp)
        settings = {"whisper_path": launcher, "transcribe_model": "base",
                    "transcribe_language": "auto"}
        q = tr.Transcriber(lambda: settings, lambda: t.ff, idx)
        jobs = [q.add(v) for v in vids]
        t0 = time.time()
        while q.busy() and time.time() - t0 < 120:
            time.sleep(0.2)
        t.check("model downloads once (checksum verified), both videos transcribed",
                tr.model_ready("base") and all(j.state == "Done" for j in jobs),
                [(j.state, j.error) for j in jobs])
        t.check("noise markers like [Music] are dropped", all(j.found == 3 for j in jobs),
                [j.found for j in jobs])
        hits = idx.search("gradient")
        t.check("search finds the word in both videos at the right second",
                len(hits) == 2 and all(h[2] == 2000 for h in hits), hits)
        hit = idx.search("backprop")
        t.check("search as you type (word prefix), stemming",
                len(hit) == 1 and hit[0][1] == "deep learning lecture.mp4" and
                len(idx.search("studies")) == 1, hit)
        t.check("exact phrase in quotes", len(idx.search('"gradient descent"')) == 1 and
                not idx.search('"descent gradient"'))
        t.check("Arabic speech is searchable", len(idx.search("العصبية")) == 2)
        weird = ['foo" OR 1=1 --', "NEAR(a b)", "*", "-x", "a:b", "'); DROP TABLE videos;--",
                 '"', "seg MATCH", "^lecture", "{text}: gradient"]
        errs = []
        for w in weird:
            try:
                idx.search(w)
            except Exception as e:  # noqa: BLE001
                errs.append(f"{w}: {e}")
        t.check("security: search text can't inject query syntax", not errs and
                len(idx.videos()) == 2 and len(idx.search("{gradient}: (descent)")) == 1, errs)
        from pydm.ui.searchvideos import snippet_html
        sn = [h[4] for h in idx.search("script")]
        t.check("security: transcript text is escaped before it's shown",
                sn and "<script" not in snippet_html(sn[0]).replace("<b ", "") and
                "&lt;" in snippet_html(sn[0]) and "<b " in snippet_html(sn[0]),
                snippet_html(sn[0]))
        t.check("already-indexed videos are skipped; a changed file is redone",
                q.add(vids[0]) is None and idx.has(vids[0]))
        with open(vids[1], "ab") as fh:
            fh.write(b"\0" * 10)
        t.check("…a changed file counts as not indexed", not idx.has(vids[1]))
        os.environ["PYDM_FAKE_SLOW"] = "1"
        try:
            j = q.add(vids[1], force=True)
            t0 = time.time()
            while j.state != "Listening" and time.time() - t0 < 30:
                time.sleep(0.1)
            seen = j.state
            q.cancel(j)
            t0 = time.time()
            while not j.done and time.time() - t0 < 10:
                time.sleep(0.1)
            t.check("stop works while it's listening", seen == "Listening" and
                    j.state == "Cancelled" and time.time() - t0 < 5, (seen, j.state))
        finally:
            os.environ.pop("PYDM_FAKE_SLOW", None)
        srt = tr.to_srt([(a, b, x) for a, b, x in idx.segments(vids[0])])
        t.check("subtitles export", srt.startswith("1\n00:00:00,000 --> 00:00:01,500\n"), srt[:60])

        # jump to the exact second through the preview server
        class M:
            def get(self, _):
                return None
        srv = preview.PreviewServer(M())
        opened = []
        import webbrowser
        real_open = webbrowser.open
        webbrowser.open = opened.append
        real_vlc = preview.vlc_path
        preview.vlc_path = lambda: None
        try:
            srv.open_at(vids[0], 63.7)
            url = opened[-1]
            page = _ur.urlopen(url.split("#")[0], timeout=5).read().decode()
            lf = next(iter(srv.local.values()))
            data = _ur.urlopen(_ur.Request(srv.stream_url(lf), headers={"Range": "bytes=0-99"}),
                               timeout=5)
            body = data.read()
            with open(vids[0], "rb") as fh:
                same = fh.read(100) == body
            t.check("clicking a result plays from that second",
                    url.endswith("#t=63") and "location.hash" in page and data.status == 206
                    and same, url)
            bad = url.replace(srv.secret, "x" * len(srv.secret)).split("#")[0]
            try:
                _ur.urlopen(bad, timeout=5)
                code = 200
            except Exception as e:  # noqa: BLE001
                code = getattr(e, "code", 0)
            t.check("security: player links need the secret", code == 404, code)
        finally:
            webbrowser.open = real_open
            preview.vlc_path = real_vlc
            srv.stop()
        idx.close()
    finally:
        tr.MODELS, tr.MODEL_DIR, tr.MODEL_BASE, tr.REQUIRE_HTTPS = real


def suite_torrents(t):
    """Torrents: real local swarms (a seeder session + PyDM), privacy and safety rules."""
    from pydm.core import torrent
    if not torrent.available():
        t.skip("torrents", "libtorrent not installed")
        return
    import hashlib as _hl
    import socket as _so
    import types as _ty
    import urllib.request as _ur
    import libtorrent as lt
    from pydm.core import netlines, preview
    torrent.TEST_LOCAL = True
    torrent.TORRENT_DIR = t.dir("torrent-state")
    base = t.dir("swarm")

    def make(name, files, piece=256 * 1024):
        root = os.path.join(base, "seed-" + name)
        for rel, data in files.items():
            p = os.path.join(root, name, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "wb") as fh:
                fh.write(data)
        fs = lt.file_storage()
        for rel in sorted(files):
            fs.add_file(os.path.join(name, rel), len(files[rel]))
        ct = lt.create_torrent(fs, piece)
        lt.set_piece_hashes(ct, root)
        data = lt.bencode(ct.generate())
        return root, data, lt.torrent_info(lt.bdecode(data))

    def session(rate=0):
        s_ = lt.session({"listen_interfaces": "127.0.0.1:0", "enable_dht": False,
                         "enable_lsd": False, "enable_upnp": False, "enable_natpmp": False,
                         "allow_multiple_connections_per_ip": True, "upload_rate_limit": rate,
                         "enable_incoming_utp": False, "enable_outgoing_utp": False,
                         "alert_mask": 0})
        if rate:      # libtorrent doesn't limit "local" peers by default; these must obey it
            f = lt.ip_filter()
            f.add_rule("0.0.0.0", "255.255.255.255", 1 << lt.session.global_peer_class_id)
            s_.set_peer_class_filter(f)
        return s_

    def seed(root, ti, rate=0):
        s = session(rate)
        p = lt.add_torrent_params()
        p.ti, p.save_path = ti, root
        h = s.add_torrent(p)
        t0 = time.time()
        while not h.status().is_seeding and time.time() - t0 < 20:
            time.sleep(0.05)
        return s, h

    def run(m, d, limit=90, until=None):
        t0 = time.time()
        while time.time() - t0 < limit:
            m.schedule()
            if until and until():
                break
            if not until and d.status in ("Completed", "Error"):
                break
            time.sleep(0.1)
        return time.time() - t0

    def sha(p):
        with open(p, "rb") as fh:
            return _hl.sha256(fh.read()).hexdigest()

    lecture = os.urandom(12 * 2**20)
    root, data, ti = make("Course", {"lecture.mp4": lecture, "notes.txt": b"notes " * 3000,
                                     "extra/slides.pdf": os.urandom(3 * 2**20)})
    ses1, _ = seed(root, ti)
    port = ses1.listen_port()
    ih = torrent._hash_of(ti)
    magnet = f"magnet:?xt=urn:btih:{ih}&dn=Course&x.pe=127.0.0.1:{port}"

    # 1. a magnet link: the file list comes from the other peer, then everything downloads
    m = t.manager("tor1", torrent_seed_ratio=0, torrent_seed_minutes=0)
    d = m.add_torrent(magnet)
    took = run(m, d)
    got = os.path.join(m.settings["download_dir"], "Course", "lecture.mp4")
    t.check("magnet link: file list from the swarm, every file downloaded and intact",
            d.status == "Completed" and os.path.isfile(got) and sha(got) ==
            _hl.sha256(lecture).hexdigest() and d.torrent.get("count") == 3,
            f"{d.status} {d.error} in {took:.1f}s")
    t.check("torrent report: pieces verified, nothing alarming",
            d.security and d.security["level"] in ("safe", "info") and
            "fingerprints" in d.security["findings"][0]["text"], d.security)
    t.check("the same magnet again isn't added twice", m.add_torrent(magnet) is d)
    t.check("not shared afterwards when sharing is set to 0", not d.torrent.get("seeding"))

    # 2. a .torrent file, only some files picked
    m2 = t.manager("tor2", torrent_seed_ratio=0, torrent_seed_minutes=0)
    idx = {p: i for i, p, _ in torrent.file_list(ti)}
    want = idx[os.path.join("Course", "notes.txt")]
    d2 = m2.add_torrent(data, files=[want], peers=None)
    d2.torrent["peer_hints"] = [f"127.0.0.1:{port}"]
    run(m2, d2)
    folder = os.path.join(m2.settings["download_dir"], "Course")
    lec2 = os.path.join(folder, "lecture.mp4")
    t.check(".torrent file: only the files you picked are downloaded",
            d2.status == "Completed" and os.path.isfile(os.path.join(folder, "notes.txt")) and
            (not os.path.exists(lec2) or os.path.getsize(lec2) < len(lecture) // 2) and
            d2.total == 3000 * 6, f"{d2.status} {d2.error} total={d2.total}")

    # 3. pause, quit, start again: carries on from where it was (resume data, no re-download)
    big = os.urandom(24 * 2**20)
    rootb, datab, tib = make("Big", {"big.bin": big})
    ses2, _ = seed(rootb, tib, rate=3 * 2**20)
    portb = ses2.listen_port()
    m3 = t.manager("tor3", torrent_seed_ratio=0, torrent_seed_minutes=0)
    d3 = m3.add_torrent(datab)
    d3.torrent["peer_hints"] = [f"127.0.0.1:{portb}"]
    run(m3, d3, 30, until=lambda: d3.bytes_done > 6 * 2**20)
    m3.pause(d3)
    t.wait(m3, d3, 15)
    had = d3.bytes_done
    state = d3.to_dict()
    m3.shutdown()
    resumed = os.path.isfile(os.path.join(torrent.TORRENT_DIR, d3.torrent["ih"] + ".fastresume"))
    from pydm.core.engine import Download
    m3b = t.manager("tor3", torrent_seed_ratio=0, torrent_seed_minutes=0)
    d3b = Download.from_dict(state, m3b)
    m3b.downloads.append(d3b)
    m3b.resume(d3b)
    run(m3b, d3b, 20, until=lambda: d3b.status == "Downloading" and d3b.bytes_done > 0)
    start_at = d3b.bytes_done
    run(m3b, d3b, 60)
    t.check("pause, restart PyDM, resume: carries on where it stopped",
            resumed and 6 * 2**20 < had < 20 * 2**20 and start_at >= had * 0.9 and
            d3b.status == "Completed"
            and sha(torrent.main_file_path(d3b)) == _hl.sha256(big).hexdigest(),
            f"paused at {had >> 20} MB, resumed at {start_at >> 20} MB, {d3b.status} {d3b.error}")
    m3b.shutdown()

    # 4. VPN only: waits without a VPN, runs bound to it, pauses when it drops
    real = (netlines.detect, torrent.TorrentSession._vpn_ip)
    vpn = {"on": False}
    netlines.detect = lambda check=True, max_age=60: ([], "WireGuard Tunnel" if vpn["on"]
                                                       else None)
    torrent.TorrentSession._vpn_ip = staticmethod(lambda name: "127.0.0.1" if name else None)
    try:
        m4 = t.manager("tor4", torrent_vpn_only=True, torrent_seed_ratio=0,
                       torrent_seed_minutes=0)
        d4 = m4.add_torrent(datab)
        d4.torrent["peer_hints"] = [f"127.0.0.1:{portb}"]
        run(m4, d4, 4, until=lambda: False)
        waited = d4.status == "Waiting for VPN" and d4.bytes_done == 0
        vpn["on"] = True
        run(m4, d4, 20, until=lambda: d4.bytes_done > 3 * 2**20)
        bound = m4._torrents._bound_to
        got_some = d4.bytes_done
        vpn["on"] = False
        run(m4, d4, 3, until=lambda: False)
        a = d4.bytes_done
        run(m4, d4, 3, until=lambda: False)
        stalled = d4.bytes_done - a < 256 * 1024 and d4.status == "Waiting for VPN"
        t.check("security: VPN only — waits with no VPN, runs bound to the VPN, stops when "
                "it drops", waited and got_some > 3 * 2**20 and bound == "127.0.0.1" and stalled,
                f"waited={waited} got={got_some >> 20}MB bound={bound} stalled={stalled}")
        m4.shutdown()
    finally:
        netlines.detect, torrent.TorrentSession._vpn_ip = real[0], staticmethod(real[1])

    # 5. sharing: another downloader gets it from PyDM, and sharing stops at the ratio
    m5 = t.manager("tor5", torrent_seed_ratio=1.0, torrent_seed_minutes=0)
    rootc, datac, tic = make("Share", {"share.bin": os.urandom(4 * 2**20)})
    ses3, _ = seed(rootc, tic)
    d5 = m5.add_torrent(datac)
    d5.torrent["peer_hints"] = [f"127.0.0.1:{ses3.listen_port()}"]
    run(m5, d5)
    del ses3                                  # only PyDM has it now
    sharing = d5.torrent.get("seeding")
    leech = session()
    p = lt.add_torrent_params()
    p.ti, p.save_path = tic, t.dir("leech")
    lh = leech.add_torrent(p)
    lh.connect_peer(("127.0.0.1", m5._torrents.port))
    t0 = time.time()
    while time.time() - t0 < 40 and not lh.status().is_seeding:
        time.sleep(0.2)
    t0 = time.time()
    while time.time() - t0 < 10 and d5.torrent.get("seeding"):
        time.sleep(0.2)
    t.check("sharing: another person downloads it from PyDM, then sharing stops at ratio 1",
            sharing and lh.status().is_seeding and not d5.torrent.get("seeding") and
            (d5.torrent.get("uploaded") or 0) >= d5.total, f"uploaded "
            f"{(d5.torrent.get('uploaded') or 0) >> 20} MB, seeding={d5.torrent.get('seeding')}")
    m5.shutdown()

    # 6. watch while it downloads: the player's spot is fetched first
    vid = os.urandom(16 * 2**20)
    rootv, datav, tiv = make("Film", {"film.mp4": vid})
    ses4, _ = seed(rootv, tiv, rate=2 * 2**20)
    m6 = t.manager("tor6", torrent_seed_ratio=0, torrent_seed_minutes=0)
    d6 = m6.add_torrent(datav, sequential=True)
    d6.torrent["peer_hints"] = [f"127.0.0.1:{ses4.listen_port()}"]
    run(m6, d6, 20, until=lambda: d6.bytes_done > 2**20)

    class M:
        def get(self, i):
            return m6.get(i)

        def resume(self, _):
            pass
    srv = preview.PreviewServer(M())
    try:
        url = srv.stream_url(d6)
        off = 12 * 2**20
        t0 = time.time()
        body = _ur.urlopen(_ur.Request(url, headers={"Range": f"bytes={off}-{off + 99999}"}),
                           timeout=40).read()
        took6 = time.time() - t0
        t.check("watch while downloading: jumping ahead fetches that part first",
                body == vid[off:off + 100000] and d6.status != "Completed" and
                d6.bytes_done < 10 * 2**20,
                f"{took6:.1f}s, still {d6.status} at {d6.bytes_done >> 20} MB")
    finally:
        srv.stop()
        m6.shutdown()

    # 7. safety: hidden programs, paths, local-network hints
    rootm, datam, tim = make("Holiday Movie", {"Holiday.Movie.2026.mkv": os.urandom(300_000),
                                               "codec.exe": b"MZ" + os.urandom(5000)})
    ses5, _ = seed(rootm, tim)
    m7 = t.manager("tor7", torrent_seed_ratio=1, torrent_seed_minutes=10)
    d7 = m7.add_torrent(datam)
    d7.torrent["peer_hints"] = [f"127.0.0.1:{ses5.listen_port()}"]
    run(m7, d7)
    t.check("security: a program hidden among videos is flagged as a threat, and not shared",
            d7.security and d7.security["level"] == "danger" and
            not d7.torrent.get("seeding"), (d7.security or {}).get("findings"))
    m7.shutdown()
    evil = lt.bencode({"info": {"name": "pack", "piece length": 16384,
                                "pieces": b"\0" * 20, "files": [
                                    {"length": 10, "path": ["..", "..", "evil.bat"]},
                                    {"length": 10, "path": ["C:", "Windows", "x.dll"]}]}})
    try:
        eti = torrent.parse_torrent(evil)
        torrent.check_paths(t.dir("evilsave"), eti)
        inside = all(".." not in p.split(os.sep) and not os.path.isabs(p)
                     for _, p, _ in torrent.file_list(eti))
    except torrent.TorrentError:
        inside = True
    t.check("security: a torrent can't put files outside the download folder", inside)
    torrent.TEST_LOCAL = False
    try:
        m8 = t.manager("tor8")
        dm = m8.add_torrent(f"magnet:?xt=urn:btih:{'ab' * 20}&dn=x&x.pe=192.168.1.7:6881"
                            "&x.pe=8.8.8.8:6881&tr=http://192.168.1.1/announce"
                            "&tr=https://tracker.example.org/announce", start=False)
        atp = torrent.strip_local(lt.parse_magnet_uri(dm.torrent["magnet"]))
        t.check("security: magnet hints into your home network are dropped",
                dm.torrent["peer_hints"] == ["8.8.8.8:6881"] and
                [str(p[0]) for p in atp.peers] == ["8.8.8.8"] and
                atp.trackers == ["https://tracker.example.org/announce"],
                (dm.torrent["peer_hints"], atp.peers, atp.trackers))
    finally:
        torrent.TEST_LOCAL = True
    for bad in ("magnet:?dn=nohash", "magnet:?xt=urn:btih:zzzz", "http://x/y"):
        try:
            m8.add_torrent(bad)
            ok = False
        except torrent.TorrentError:
            ok = True
        if not ok:
            break
    t.check("bad magnet links are refused", ok)
    rm = m.find_torrent(ih)
    m.remove(rm, delete_files=True)
    time.sleep(1.5)
    t.check("remove + delete files deletes the torrent's files",
            not os.path.exists(os.path.join(m.settings["download_dir"], "Course", "lecture.mp4")))
    m.shutdown()
    m2.shutdown()
    m8.shutdown()
    del ses1, ses2, ses4, ses5


def suite_heal(t):
    """Self-healing: damaged parts are found and only those are downloaded again."""
    import base64 as _b64
    import hashlib as _hl
    import zipfile as _zf
    from pydm.core import heal
    src = t.p("srv/f100.bin")
    with open(src, "rb") as fh:
        blob = fh.read()
    good = _hl.sha256(blob).hexdigest()

    def sha(p):
        with open(p, "rb") as fh:
            return _hl.sha256(fh.read()).hexdigest()

    # 1. piece fingerprints (metalink): a bad proxy flips two bytes; only those parts come again
    name = "heal_pieces.bin"
    with open(t.p("srv/" + name), "wb") as fh:
        fh.write(blob)
    plen = 4 << 20
    hashes = "".join(f"<hash>{_hl.sha256(blob[i:i + plen]).hexdigest()}</hash>"
                     for i in range(0, len(blob), plen))
    with open(t.p("srv/" + name + ".meta4"), "w") as fh:
        fh.write('<?xml version="1.0"?><metalink xmlns="urn:ietf:params:xml:ns:metalink">'
                 f'<file name="{name}"><size>{len(blob)}</size><hash type="sha-256">{good}'
                 f'</hash><pieces length="{plen}" type="sha-256">{hashes}</pieces></file>'
                 '</metalink>')
    m = t.manager("heal1")
    d = m.add(t.url("bad") + name, connections=8, auto_tune=False)
    t.wait(m, d, 180)
    fixed = [h for h in d.healed if h["what"] == "pieces"]
    t.check("self-healing: 2 damaged bytes found by piece fingerprints, only 8 MB fetched again",
            d.status == "Completed" and sha(d.path) == good and fixed and
            fixed[0]["bytes"] == 2 * plen and fixed[0]["parts"] == 2,
            f"{d.status} {d.error} healed={d.healed}")
    texts = " ".join(f["text"] for f in (d.security or {}).get("findings", []))
    t.check("…and the report says so (and the file matches the website's fingerprint)",
            "Self-healing: 2 damaged parts" in texts and "Checksum verified" in texts and
            d.security["level"] != "danger", texts[:300])

    # 2. no piece fingerprints, but a known checksum: downloaded again once, report says where
    name = "heal_redo.bin"
    with open(t.p("srv/" + name), "wb") as fh:
        fh.write(blob)
    m2 = t.manager("heal2")
    d2 = m2.add(t.url("bad") + name, connections=8, auto_tune=False, checksum=("sha256", good))
    t.wait(m2, d2, 240)
    redo = [h for h in d2.healed if h["what"] == "redo"]
    t.check("self-healing: checksum mismatch -> downloaded once more, bad spots reported",
            d2.status == "Completed" and sha(d2.path) == good and redo and
            redo[0]["differed"] == 2 and d2.security["level"] != "danger",
            f"{d2.status} {d2.error} healed={d2.healed}")

    # 3. a zip: a damaged member is found by its CRC and fetched on its own
    zname = "heal.zip"
    with _zf.ZipFile(t.p("srv/" + zname), "w", _zf.ZIP_STORED) as z:
        for i in range(5):
            z.writestr(f"part{i}.bin", blob[i * 16_000_000:(i + 1) * 16_000_000])
    zgood = sha(t.p("srv/" + zname))
    m3 = t.manager("heal3", extract_archives=False)
    d3 = m3.add(t.url("bad") + zname, connections=8, auto_tune=False)
    t.wait(m3, d3, 180)
    zfix = [h for h in d3.healed if h["what"] == "zip"]
    t.check("self-healing: a zip member that failed its CRC was fetched again on its own",
            d3.status == "Completed" and sha(d3.path) == zgood and zfix and
            zfix[0]["bytes"] < 40_000_000, f"{d3.status} {d3.error} healed={d3.healed}")

    # 4. power cut: the end of what was written never reached the disk
    name = "heal_resume.bin"
    with open(t.p("srv/" + name), "wb") as fh:
        fh.write(blob)
    m4 = t.manager("heal4")
    d4 = m4.add(t.url("core") + name, connections=4, auto_tune=False)
    t.wait_running(m4, d4, 6)
    m4.pause(d4)
    t.wait(m4, d4, 20)
    torn = 0
    with open(d4.temp_path, "r+b") as fh:
        for seg in d4.segments:
            if seg.done > 400_000:
                fh.seek(seg.pos - 300_000)
                fh.write(b"\0" * 300_000)           # what a crash leaves behind
                torn += 1
    m4.resume(d4)
    t.wait(m4, d4, 120)
    rs = [h for h in d4.healed if h["what"] == "resume"]
    t.check("self-healing: after a crash, the torn ends of each piece are fetched again",
            torn >= 2 and d4.status == "Completed" and sha(d4.path) == good and rs and
            rs[0]["bytes"] >= torn * 300_000, f"torn={torn} {d4.status} healed={d4.healed}")

    # 5. a mirror that serves different data with the same size is not used
    os.makedirs(t.p("srv2"), exist_ok=True)
    other = bytearray(blob)
    for off in range(0, len(other), 7_000_000):
        other[off] ^= 0x55
    with open(t.p("srv2/f100.bin"), "wb") as fh:
        fh.write(other)
    m5 = t.manager("heal5")
    d5 = m5.add(t.url("core") + "f100.bin", mirrors=[t.url("other") + "f100.bin"],
                connections=8, auto_tune=False)
    t.wait(m5, d5, 180)
    t.check("self-healing: a mirror serving different data is caught and skipped",
            d5.status == "Completed" and sha(d5.path) == good and
            d5.mirror_status.get(t.url("other") + "f100.bin") == "serves different data",
            d5.mirror_status)

    # 6. tamper alert: same link, same size, different contents than last time
    from pydm.core.history import History
    hist = History(os.path.join(t.dir("hist"), "h.db"))
    m6 = t.manager("heal6")
    m6.history = hist
    name = "heal_tamper.bin"
    with open(t.p("srv/" + name), "wb") as fh:
        fh.write(blob[:5_000_000])
    a = m6.add(t.url("raw") + name)
    t.wait(m6, a, 60)
    with open(t.p("srv/" + name), "wb") as fh:
        fh.write(bytes(x ^ 1 for x in blob[:5_000_000]))
    b = m6.add(t.url("raw") + name)
    t.wait(m6, b, 60)
    txt = " ".join(f["text"] for f in (b.security or {}).get("findings", []))
    t.check("tamper alert: the same link gave a different file this time",
            a.status == b.status == "Completed" and "different file on" in txt, txt[:200])

    # 7. the parsers
    with open(t.p("srv/heal_pieces.bin.meta4")) as fh:
        meta = heal.parse_metalink(fh.read(), "heal_pieces.bin")
    t.check("metalink parsing (pieces + whole-file hash)",
            meta["length"] == plen and meta["file_hash"] == ("sha256", good))
    t.check("RFC 3230 Digest header understood", heal.digest_header(
        "SHA-256=" + _b64.b64encode(bytes.fromhex(good)).decode()) == ("sha256", good))


def suite_hardening(t):
    """Security review regressions (4.5)."""
    from pydm.core import updater
    from pydm.core.util import is_private_host
    cases = {"::ffff:127.0.0.1": True, "0.0.0.0": True, "224.0.0.1": True, "127.1": True,
             "2130706433": True, "[::1]": True, "169.254.169.254": True, "10.1.2.3": True,
             "8.8.8.8": False, "1.1.1.1": False}
    bad = {h: is_private_host(h) for h, want in cases.items() if is_private_host(h) != want}
    t.check("local-network detection: mapped IPv6, 0.0.0.0, multicast, odd IPv4 forms", not bad,
            bad)
    urls = {"https://github.com/x": True, "http://127.0.0.1:8000/m.json": True,
            "http://127.0.0.1.evil.com/m.json": False, "http://example.com/m.json": False,
            "file:///C:/x.exe": False, "http://127.0.0.1@evil.com/x": False}
    wrong = {u: updater._secure_url(u) for u, w in urls.items() if updater._secure_url(u) != w}
    t.check("updates: only HTTPS (look-alike 127.0.0.1 hosts refused)", not wrong, wrong)
    import inspect
    from pydm.core import bridge, preview, remote
    srcs = [inspect.getsource(m.Bridge.start) if m is bridge else inspect.getsource(m)
            for m in (bridge, remote, preview)]
    t.check("local servers drop stalled clients (socket timeouts)",
            all(re.search(r"\n\s+timeout = \d+", s_) for s_ in srcs))
    from pydm.core import transcript as tr
    t.check("speech models are pinned by SHA-256 and fetched over HTTPS",
            tr.MODEL_BASE.startswith("https://") and all(
                re.fullmatch(r"[0-9a-f]{64}", v[2]) for v in tr.MODELS.values()))


def suite_lines(t):
    """Two internet lines at once: speed adds up, and safety rules keep it off when it should be."""
    import socket as _so
    import types as _ty
    from pydm.core import netlines

    def run(lines):
        m = t.manager(f"lines{len(lines)}")
        d = m.add(t.url("perip") + "f100.bin", filename=f"l{len(lines)}.bin", connections=8,
                  auto_tune=False, start=False)
        d._test_lines = lines
        m.resume(d)
        t0 = time.time()
        t.wait(m, d, 150)
        el = time.time() - t0
        share = {s.bind or "normal": s.bytes for s in d.sources}
        return d, d.total / el / 2**20 if d.status == "Completed" else 0, share
    d1, one, _ = run([])
    d2, two, share = run(["127.0.0.2"])
    t.metrics["one internet line"] = round(one, 1)
    t.metrics["two internet lines"] = round(two, 1)
    t.check("two internet lines: nearly double speed, both lines carry data, file intact",
            two > one * 1.6 and min(share.values()) > 0.3 * d2.total and
            md5(d2.path) == md5(t.p("srv/f100.bin")),
            f"{one:.1f} → {two:.1f} MB/s, split {[round(v / 2**20) for v in share.values()]} MB")
    t.check("downloads without extra lines are unchanged", d1.status == "Completed" and
            not d1.lines_used)

    def fake(adapters):
        Addr = _ty.SimpleNamespace
        netlines.psutil = _ty.SimpleNamespace(
            net_if_addrs=lambda: {n: [Addr(family=_so.AF_INET, address=ip)]
                                  for n, ip, up in adapters},
            net_if_stats=lambda: {n: Addr(isup=up) for n, ip, up in adapters})
        netlines.forget()
    real_psutil, real_def, real_reach = netlines.psutil, netlines.default_ip, \
        netlines.reaches_internet
    try:
        netlines.default_ip = lambda: "192.168.1.20"
        netlines.reaches_internet = lambda ip, timeout=3.0: True
        on = {"multi_line": True}
        fake([("Wi-Fi", "192.168.1.20", True), ("Ethernet", "10.0.0.5", True),
              ("vEthernet (WSL)", "172.20.0.1", True), ("VirtualBox Host-Only", "192.168.56.1",
                                                        True)])
        t.check("finds the second real line, skips virtual adapters",
                netlines.extra_lines(on) == ["10.0.0.5"], netlines.extra_lines(on))
        t.check("off unless you turn it on", netlines.extra_lines({}) == [])
        t.check("off when a proxy is set (it would bypass the proxy)",
                netlines.extra_lines(dict(on, proxy="http://proxy:8080")) == [])
        fake([("Wi-Fi", "192.168.1.20", True), ("Ethernet", "10.0.0.5", True),
              ("WireGuard Tunnel", "10.8.0.2", True)])
        t.check("security: never bypasses a VPN — off while one is connected",
                netlines.extra_lines(on) == [])
        fake([("Wi-Fi", "192.168.1.20", True), ("Ethernet", "10.0.0.5", True),
              ("ProtonVPN", "10.2.0.2", False)])
        t.check("a VPN that's installed but disconnected doesn't block it",
                netlines.extra_lines(on) == ["10.0.0.5"])
        netlines.default_ip = lambda: "10.99.0.7"   # normal route via an adapter we can't see
        fake([("Wi-Fi", "192.168.1.20", True), ("Ethernet", "10.0.0.5", True)])
        t.check("security: normal route through an unknown adapter counts as a VPN",
                netlines.extra_lines(on) == [])
        netlines.default_ip = lambda: "192.168.1.20"
        netlines.reaches_internet = lambda ip, timeout=3.0: ip != "10.0.0.5"
        fake([("Wi-Fi", "192.168.1.20", True), ("Ethernet", "10.0.0.5", True)])
        t.check("a line without internet isn't used", netlines.extra_lines(on) == [])
    finally:
        netlines.psutil, netlines.default_ip, netlines.reaches_internet = \
            real_psutil, real_def, real_reach
        netlines.forget()


def suite_reliability(t):
    # every connection goes silent mid-transfer (socket stays open): the watchdog must
    # reconnect long before the 60 s socket timeout configured here
    hm = t.manager("stall", timeout=60)
    h = hm.add(t.url("hang") + "f100.bin", connections=4, auto_tune=False)
    t0 = time.time()
    t.wait(hm, h, 120)
    el = time.time() - t0
    t.check("silent server: all connections redialed within seconds, file intact",
            h.status == "Completed" and h.stalls >= 1 and el < 30 and
            md5(h.path) == md5(t.p("srv/f100.bin")),
            f"{h.status} in {el:.0f}s, {h.stalls} stall recoveries, error={h.error}")
    h2 = hm.add(t.url("hang_some") + "f100.bin", filename="some.bin", connections=4,
                auto_tune=False)
    t0 = time.time()
    t.wait(hm, h2, 120)
    el = time.time() - t0
    t.check("some connections go silent: replaced, full speed, file intact",
            h2.status == "Completed" and h2.conn_restarts >= 2 and el < 20 and
            md5(h2.path) == md5(t.p("srv/f100.bin")),
            f"{h2.status} in {el:.0f}s, {h2.conn_restarts} connections replaced")
    h3 = hm.add(t.url("solo") + "f100.bin", filename="solo.bin", connections=4,
                auto_tune=True)
    t0 = time.time()
    t.wait(hm, h3, 150)
    el = time.time() - t0
    t.check("server punishes parallel connections: backs off to 1 and finishes",
            h3.status == "Completed" and h3.backoff and h3.target == 1 and el < 80 and
            md5(h3.path) == md5(t.p("srv/f100.bin")),
            f"{h3.status} in {el:.0f}s, backoff={h3.backoff}, target={h3.target}, "
            f"stalls={h3.stalls}, tuning={h3.tuning}")
    from pydm.core.util import human_time
    t.check("time left never shows nonsense while stalled",
            human_time(3e13) == "" and human_time(float("nan")) == "")
    m = t.manager("reliability", post_command=(
        'cmd /c copy nul "{folder}\\POST_{name}"' if IS_WIN else "touch {folder}/POST_{name}"))
    V = t.url("vid")
    g = m.add(V + "good.zip", extract=True)
    e = m.add(V + "evil.zip", extract=True)
    t.wait(m, g)
    t.wait(m, e)
    t.check("safe archive extracted", g.extracted_to and sorted(os.listdir(g.extracted_to)) ==
            ["data", "docs"])
    t.check("zip-slip archive refused, nothing escaped",
            any("Unsafe path" in f["text"] for f in e.security["findings"]) and
            not os.path.exists(os.path.join(os.path.dirname(t.dir("reliability")), "escape.txt")))
    time.sleep(1.5)
    t.check("post-download command ran", os.path.exists(os.path.join(os.path.dirname(g.path),
                                                                     "POST_good.zip")))
    if os.path.exists(t.p("vid/pack.7z")):
        s7 = m.add(V + "pack.7z", extract=True)
        t.wait(m, s7)
        t.check("7-Zip archive extracted", s7.extracted_to and os.path.exists(
            os.path.join(s7.extracted_to, "inner", "hello.txt")))
    s = m.add(V + "f100.bin", sequential=True, connections=4, auto_tune=False,
              filename="seq.bin")
    t.wait_running(m, s, 3)
    with s.lock:
        started = [x.start for x in s.segments if x.done > 0]
    t.check("streaming order downloads from the start", started and
            max(started) < 100_000_000 * 0.3, f"{len(started)} pieces started")
    m.pause(s)
    t.wait(m, s)
    src = t.p("vid/change.bin")
    shutil.copy(t.p("srv/f100.bin"), src)
    c = m.add(V + "change.bin", connections=4, auto_tune=False)
    t.wait_running(m, c, 2)
    m.pause(c)
    t.wait(m, c)
    with open(src, "r+b") as f:
        f.write(b"CHANGED")
    os.utime(src, (time.time() + 100, time.time() + 100))
    m.resume(c)
    t.wait(m, c)
    t.check("file changed while paused → restarted, new content", c.status == "Completed" and
            open(c.path, "rb").read(7) == b"CHANGED")
    port = t.free_port()
    p = t.start_bench("vid", port, "--per-conn", "3000")
    r = m.add(f"http://127.0.0.1:{port}/f100.bin", connections=4, auto_tune=False,
              filename="retry.bin")
    t.wait_running(m, r, 2.5)
    p.kill()
    p.wait()
    while r.is_running():
        m.schedule()
        time.sleep(0.1)
    kept = r.downloaded
    t.check("server dies → retry scheduled, progress kept", r.status == "Error" and r.retry_at
            and kept > 0, f"{r.error} · kept {kept // 2**20} MB")
    time.sleep(3)
    p2 = t.start_bench("vid", port, "--per-conn", "3000")
    t.wait(m, r, 200)
    t.check("server back → download finishes intact", r.status == "Completed" and
            same(r.path, t.p("srv/f100.bin")))
    p2.kill()


# --------------------------------------------------------------------------- features
def suite_features(t):
    from pydm.core import bandwidth, checksums, grabber, notify, remote, updater
    from pydm.core.bridge import Bridge
    from pydm.core.history import History
    m = t.manager("features")
    m.history = History(os.path.join(t.dir("features"), "h.db"))
    F = f"ftp://alice:s3cr3t@127.0.0.1:{t.ports['ftp']}/"
    d = m.add(F + "f100.bin", auto_tune=False, connections=8)
    el = t.wait(m, d)
    t.check("FTP multi-connection with login", d.status == "Completed" and
            same(d.path, t.p("srv/f100.bin")), f"{el:.1f}s, {len(d.segments)} parts")
    d2 = m.add(f"ftp://alice:wrong@127.0.0.1:{t.ports['ftp']}/big.zip")
    t.wait(m, d2)
    t.check("FTP wrong password → clear error", d2.status == "Error" and not d2.retry_at,
            d2.error)
    d4 = m.add(F + "f100.bin", connections=6, auto_tune=False, filename="ftp_resume.bin")
    t.wait_running(m, d4, 3)
    m.pause(d4)
    t.wait(m, d4)
    part = d4.downloaded
    m.resume(d4)
    t.wait(m, d4)
    t.check("FTP pause/resume", d4.status == "Completed" and 0 < part < 100_000_000 and
            same(d4.path, t.p("srv/f100.bin")), f"paused at {part // 2**20} MB")
    V = t.url("vid")
    d = m.add(V + "files/a.zip")
    t.wait(m, d)
    t.check("checksum found in SHA256SUMS and verified",
            any("verified automatically" in x["text"] for x in d.security["findings"]))
    d = m.add(V + "docs/manual.pdf")
    t.wait(m, d)
    t.check("checksum found in .sha256 sidecar and verified",
            any("verified automatically" in x["text"] for x in d.security["findings"]))
    t.check("checksum parser formats", checksums.parse("SHA256 (x.iso) = " + "a" * 64, "x.iso")
            == {"sha256": "a" * 64} and checksums.parse("d" * 64 + "  other.iso", "x.iso") == {})
    d = m.add(V + "files/a.zip", filename="a_copy.zip")
    t.wait(m, d)
    t.check("duplicate detected by hash",
            any("identical file" in x["text"] for x in d.security["findings"]))
    st = m.history.stats()
    t.check("history statistics", st["all"]["count"] >= 4 and len(st["daily"]) == 14)
    items = grabber.grab(V + "page.html", m.opener, depth=2)
    names = [i["url"].rsplit("/", 1)[-1] for i in items]
    t.check("page grabber: depth 2, same-site, de-duplicated", "deep.mp3" in names and
            "lvl3.iso" in names and names.count("a.zip") == 1, ", ".join(names))
    s = {"speed_rules": [{"days": list(range(7)), "start": "00:00", "end": "23:59",
                          "kbps": 300}]}
    t.check("time-of-day speed rule", bandwidth.Governor(s, lambda: 0, net_counter=None)
            .effective_limit() == 300 * 1024)
    clock, total, own = [0.0], [0], [0.0]
    g3 = bandwidth.Governor({"yield_to_apps": True}, lambda: own[0], net_counter=lambda:
                            total[0], clock=lambda: clock[0])
    for _ in range(20):
        clock[0] += 0.5
        total[0] += 5_000_000
        own[0] = 10_000_000
        g3.effective_limit()
    alone = g3.effective_limit()
    for _ in range(10):
        clock[0] += 0.5
        total[0] += 7_000_000
        lim = g3.effective_limit()
    t.check("yield to other apps", alone == 0 and 0 < lim < 10_000_000)
    try:
        import psutil
        before = psutil.net_io_counters().bytes_recv
        t.check("psutil network counters work here (needed for 'yield')", before > 0)
    except ImportError:
        t.check("psutil installed", False, "pip install psutil")
    tok = remote.new_token()
    rport = t.free_port()
    rs = remote.RemoteServer(m, rport, lan=False, token=tok)
    rs.start()

    def call(path, body=None, token=None):
        h = {"Content-Type": "application/json"}
        if token:
            h["Authorization"] = "Bearer " + token
        req = urllib.request.Request(f"http://127.0.0.1:{rport}{path}", headers=h,
                                     data=json.dumps(body).encode() if body else None)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, {}
    rr = urllib.request.urlopen(f"http://127.0.0.1:{rport}/")
    t.check("remote: page served with strict CSP",
            "script-src 'self'" in rr.headers["Content-Security-Policy"])
    t.check("remote: API requires the token", call("/api/downloads")[0] == 401 and
            call("/api/downloads", token=tok)[0] == 200)
    code, j = call("/api/add", {"url": V + "files/b.zip"}, tok)
    t.check("remote: add from phone", code == 200 and m.get(j.get("id", "")) is not None)
    for _ in range(9):
        call("/api/downloads", token="wrong")
    t.check("remote: lockout after repeated wrong tokens", call("/api/downloads",
                                                                token=tok)[0] == 429)
    rs.stop()
    upd = t.dir("updates")
    tools = os.path.join(ROOT, "tools", "sign_release.py")
    subprocess.run([sys.executable, tools, "keygen"], cwd=upd, capture_output=True, check=True)
    with open(os.path.join(upd, "Setup.exe"), "wb") as f:
        f.write(os.urandom(300000))
    uport = t.free_port()
    subprocess.run([sys.executable, tools, "sign", "Setup.exe", "9.9",
                    f"http://127.0.0.1:{uport}/Setup.exe", "notes", "--key", "release_key.pem",
                    "--out", "manifest.json"], cwd=upd,
                   capture_output=True, check=True)
    from cryptography.hazmat.primitives import serialization
    key = serialization.load_pem_private_key(open(os.path.join(upd, "release_key.pem"),
                                                  "rb").read(), None)
    pub = base64.b64encode(key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
    us = t.start_bench(upd, uport)
    time.sleep(1)
    man = updater.check(f"http://127.0.0.1:{uport}/manifest.json", pub)
    t.check("updates: valid signed manifest accepted", man and man["version"] == "9.9")
    t.check("updates: '4.1' and '4.1.0' are the same version (no update loop)",
            updater.parse_version("4.1") == updater.parse_version("v4.1.0") and
            updater.parse_version("4.1.1") > updater.parse_version("4.1"))
    from pydm import release
    t.check("updates: official build points at signed GitHub releases",
            release.UPDATE_URL.startswith("https://github.com/") and
            len(base64.b64decode(release.PUBLIC_KEY)) == 32)
    orig = open(os.path.join(upd, "manifest.json"), "rb").read()
    open(os.path.join(upd, "manifest.json"), "wb").write(orig.replace(b"9.9", b"9.8"))
    try:
        updater.check(f"http://127.0.0.1:{uport}/manifest.json", pub)
        ok = False
    except updater.UpdateError as e:
        ok = "signature" in str(e)
    t.check("updates: tampered manifest refused", ok)
    open(os.path.join(upd, "manifest.json"), "wb").write(orig)
    d = m.add(man["url"], checksum=("sha256", man["sha256"]), source="update")
    t.wait(m, d)
    t.check("updates: installer verified against signed SHA-256", d.status == "Completed" and
            "verified" in d.security["findings"][0]["text"])
    us.kill()
    got = []

    class N(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            got.append((self.path, self.headers.get("Title"),
                        self.rfile.read(int(self.headers["Content-Length"])).decode()))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass
    nport = t.free_port()
    ns = http.server.HTTPServer(("127.0.0.1", nport), N)
    threading.Thread(target=ns.serve_forever, daemon=True).start()
    ok = notify.send(f"http://127.0.0.1:{nport}", "pydm-topic", "Download complete ✓", "x.mp4")
    t.check("phone notification (ntfy) sent", ok and got and got[0][0] == "/pydm-topic")
    ns.shutdown()
    bport = t.free_port()
    br = Bridge(bport, m)
    br.start()
    m.settings["trusted_origins"] = ["chrome-extension://ok"]

    def bpost(path, body):
        req = urllib.request.Request(f"http://127.0.0.1:{bport}{path}",
                                     data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json",
                                              "Origin": "chrome-extension://ok"})
        try:
            return urllib.request.urlopen(req, timeout=5).status
        except urllib.error.HTTPError as e:
            return e.code
    c1 = bpost("/batch", {"links": [V + "files/a.zip", "javascript:x"]})
    c2 = bpost("/media", {"page_url": V + "page.html", "candidates": [{"url": V +
                                                                        "movie720.mp4"}]})
    t.check("bridge: batch + video endpoints", c1 == 200 and c2 == 200 and br.inbox.qsize() == 2)
    br.stop()


# --------------------------------------------------------------------------- streams
def suite_hls(t):
    m = t.manager("hls")
    V, S = t.url("vid"), t.url("vid_slow")
    cases = [("plain .ts", V + "hls_plain/index.m3u8", None, "video720"),
             ("AES-128 explicit IV", V + "hls_enc/index.m3u8", None, "video720"),
             ("AES-128 implicit IV", V + "hls_impl/index.m3u8", None, "video720"),
             ("fMP4", V + "hls_fmp4/index.m3u8", None, "video720"),
             ("master → best + separate audio", V + "master/master.m3u8", None, "video720"),
             ("master → 360p", V + "master/master.m3u8", 400, "video360")]
    for label, url, h, want in cases:
        d = m.add_stream(url, title=label.split()[0].replace("→", ""), height=h)
        t.wait(m, d)
        info = t.probe(d.path) if d.status == "Completed" else None
        t.check(f"HLS {label}", info and info[0] == 30 and "audio" in info[1] and
                want in info[1], f"{d.status} {info} {d.error}")
    d = m.add_stream(V + "drm.m3u8", title="drm")
    t.wait(m, d)
    t.check("HLS DRM stream refused", d.status == "Error" and "DRM" in d.error)
    import pydm.core.hls as H
    orig = H._decryptor
    H._decryptor = lambda: None
    try:
        d = m.add_stream(V + "hls_enc/index.m3u8", title="ffmpeg-decrypt")
        t.wait(m, d)
        info = t.probe(d.path) if d.status == "Completed" else None
        t.check("HLS decryption via ffmpeg (no cryptography pkg)", info and info[0] == 30,
                d.error)
    finally:
        H._decryptor = orig
    d = m.add_stream(S + "master/master.m3u8", title="restart")
    t.wait_running(m, d, 6)
    m.pause(d)
    t.wait(m, d)
    from pydm.core.engine import Download, Manager
    state = [x.to_dict() for x in m.snapshot()]
    m2 = Manager(persist=False)
    m2.update_settings(dict(m.settings))
    for item in state:
        m2.downloads.append(Download.from_dict(item, m2))
    d2 = m2.get(d.id)
    m2.resume(d2)
    t.wait(m2, d2, 300)
    info = t.probe(d2.path) if d2.status == "Completed" else None
    t.check("video+audio job: pause → app restart → resume", info and info[0] == 30 and
            "audio" in info[1], d2.error)


def suite_media(t):
    from pydm.core import media
    m = t.manager("media")
    V = t.url("vid")
    info = media.resolve(V + "page.html")
    opts = media.choices(info)
    d = m.add_media(info, opts[0])
    t.wait(m, d)
    pr = t.probe(d.path) if d.status == "Completed" else None
    t.check("yt-dlp: video on a web page", pr and pr[0] == 30, d.error)
    # only part of a video: 5 s → 9 s, fast (keyframe) and exact cuts
    for exact in (False, True):
        c = m.add_clip(V + "movie720.mp4", "clip", 5, 9, exact=exact)
        t.wait(m, c, 120)
        dur = None
        if c.status == "Completed" and t.ffprobe:
            import subprocess as _sp
            out = _sp.run([t.ffprobe, "-v", "error", "-show_entries", "format=duration",
                           "-of", "csv=p=0", c.path], capture_output=True, text=True).stdout
            dur = float(out.strip() or 0)
        tol = 0.35 if exact else 2.5
        t.check(f"only part of a video ({'exact' if exact else 'fast'} cut): 5s→9s",
                dur is not None and abs(dur - 4) <= tol and "[0m05s-0m09s]" in c.filename,
                f"{c.status} {c.filename} duration={dur} {c.error or ''}")
    # like the Windows install: ffmpeg only in PyDM's own folder, not on PATH
    import shutil as _sh
    own = t.dir("own-ffmpeg")
    for exe in (t.ff, t.ffprobe):
        _sh.copy(exe, own)
    real_path = os.environ.get("PATH", "")
    os.environ["PATH"] = os.environ.get("SystemRoot", "C:\\Windows") + "\\System32" if IS_WIN else os.pathsep.join(   # no ffmpeg anywhere on PATH
        x for x in real_path.split(os.pathsep)
        if not os.path.exists(os.path.join(x, os.path.basename(t.ff))))
    try:
        m.update_settings({"ffmpeg_path": os.path.join(own, os.path.basename(t.ff))})
        from yt_dlp.postprocessor.ffmpeg import FFmpegPostProcessor as _FP
        _FP._version_cache, _FP._features_cache = {None: None}, {}   # forget earlier lookups
        c = m.add_clip(V + "movie720.mp4", "clip-own", 5, 9)
        t.wait(m, c, 120)
        t.check("only part of a video when ffmpeg isn't on PATH (bundled ffmpeg)",
                c.status == "Completed" and os.path.getsize(c.path) > 10_000,
                f"{c.status} {c.error or ''}")
    finally:
        os.environ["PATH"] = real_path
        m.update_settings({"ffmpeg_path": ""})
    try:
        media.check_clip(media.parse_time("2:00"), media.parse_time("1:00"))
        bad = False
    except media.MediaError:
        bad = True
    t.check("clip times: 12:30 / 1:02:03 / 90 understood, end-before-start refused",
            bad and media.parse_time("1:02:03") == 3723 and media.parse_time("12:30") == 750)
    info = media.resolve(V + "master/master.m3u8")
    opts = media.choices(info)
    t.check("yt-dlp: stream qualities listed", [o["label"] for o in opts][:2] == ["720p", "360p"],
            [o["label"] for o in opts])
    syn = {"title": "Merge Test: ünïcode/\\name?", "page_url": None, "formats": [
        {"id": "137", "ext": "mp4", "height": 720, "fps": 30, "vcodec": "avc1", "acodec": "none",
         "tbr": 3000, "size": None, "url": V + "v_only.mp4", "protocol": "https", "headers": {},
         "note": ""},
        {"id": "140", "ext": "m4a", "height": None, "fps": None, "vcodec": "none",
         "acodec": "mp4a", "tbr": 128, "size": None, "url": V + "a_only.m4a",
         "protocol": "https", "headers": {}, "note": ""}]}
    opts = media.choices(syn)
    d = m.add_media(syn, opts[0])
    t.wait(m, d)
    pr = t.probe(d.path) if d.status == "Completed" else None
    t.check("separate video + audio merged (YouTube-style)", pr and "audio" in pr[1] and
            "video720" in pr[1] and not [x for x in m.snapshot() if x.parent_id], d.error)
    d = m.add_media(syn, [o for o in opts if o["kind"] == "mp3"][0])
    t.wait(m, d)
    pr = t.probe(d.path) if d.status == "Completed" else None
    t.check("MP3 conversion", pr and pr[1] == ["audio"] and d.path.endswith(".mp3"), d.error)
    # YouTube adds auto-dubbed audio tracks, often at a higher bitrate than the original
    def atrack(i, lang, tbr, note, pref):
        return {"id": i, "ext": "m4a", "height": None, "fps": None, "vcodec": "none",
                "acodec": "mp4a", "tbr": tbr, "size": None, "url": V + i, "protocol": "https",
                "headers": {}, "note": note, "lang": lang, "lang_pref": pref,
                "original": "original" in note}
    dub = {"title": "dub", "formats": [syn["formats"][0],
           atrack("140-ar", "ar", 160, "Arabic (Egypt), medium", -1),
           atrack("140-en", "en", 129, "English (United States) original (default), medium", 10),
           atrack("140-fr", "fr", 170, "French (France), medium", -1)]}
    picked = {o["kind"]: o["audio"]["id"] for o in media.choices(dub)}
    t.check("video audio: the original language, not a higher-bitrate dub",
            picked.get("merge") == "140-en" and picked.get("audio") == "140-en", picked)
    langs = media.audio_languages(dub)
    t.check("audio languages listed, original first", [c for c, _, _ in langs] ==
            ["en", "ar", "fr"] and langs[0][1] == "English (United States)" and langs[0][2],
            langs)
    t.check("you can pick a dubbed track instead", all(
        o["audio"]["id"] == "140-ar" for o in media.choices(dub, lang="ar") if o["audio"]))
    t.check("single-language videos unchanged", media.audio_languages(syn) == [] and
            media.choices(syn)[0]["audio"]["id"] == "140")
    info = media.resolve(V + "dash/manifest.mpd")
    opts = media.choices(info)
    d = m.add_media(info, opts[0])
    t.wait(m, d)
    pr = t.probe(d.path) if d.status == "Completed" else None
    t.check("DASH stream via yt-dlp", pr and "audio" in pr[1], d.error)
    orig = media.resolve
    media.resolve = lambda url, **kw: {"title": "x", "page_url": url, "formats": [
        {"id": "18", "ext": "mp4", "height": 720, "fps": 30, "vcodec": "avc1", "acodec": "mp4a",
         "tbr": 1, "size": None, "url": V + "fresh_copy.mp4", "protocol": "https",
         "headers": {}, "note": ""}]}
    try:
        d = m.add(V + "expired_link.mp4", filename="expiring.mp4",
                  media={"page_url": "https://video.example/watch?v=1", "format": "18"})
        t.wait(m, d)
        t.check("expired video link refreshed automatically", d.status == "Completed" and
                same(d.path, t.p("vid/fresh_copy.mp4")), d.error)
    finally:
        media.resolve = orig


# --------------------------------------------------------------------------- speed
def suite_speed(t):
    def run(label, url, limit, **kw):
        m = t.manager("speed_" + label, antivirus_scan=False)
        d = m.add(url, **kw)
        t0 = time.time()
        t_xfer = None
        while time.time() - t0 < 300:                 # like t.wait, but note when bytes stop
            m.schedule()
            if t_xfer is None and d.status not in ("Queued", "Downloading", "Connecting"):
                t_xfer = time.time() - t0
            if not d.is_running() and (d.status in ("Completed", "Paused") or
                                       (d.status == "Error" and not d.retry_at)):
                break
            time.sleep(0.02)
        el = time.time() - t0
        if t_xfer:
            t.metrics[label + " · transfer only"] = round((d.total or 0) / t_xfer / 2**20, 1)
        mbps = (d.total or 0) / el / 2**20 if el else 0
        src = t.p("srv/" + url.rsplit("/", 1)[-1])
        ok = d.status == "Completed" and same(d.path, src)
        xfer = (d.total or 0) / t_xfer / 2**20 if t_xfer else 0
        # Raw local gates on the transfer itself; the integrity check after it (SHA-256 read,
        # plus Defender scanning the file on open on Windows) is reported, not gated.
        got = xfer if label.startswith("raw") else mbps
        t.check(f"speed: {label} ≥ {limit} MB/s", ok and got >= limit,
                f"{mbps:.1f} MB/s in {el:.1f}s incl. verification, transfer {xfer:.1f} MB/s, "
                f"{d.tuning}, target {d.target}")
        t.metrics[label] = round(mbps, 1)
        shutil.rmtree(os.path.dirname(d.path), ignore_errors=True)
    run("CDN, 1 MB/s per connection", t.url("cdn") + "f100.bin", 12)
    run("flaky server", t.url("flaky") + "f100.bin", 8)
    run("two mirrors", t.url("mirror1") + "f100.bin", 9, mirrors=[t.url("mirror2") + "f100.bin"])
    run("raw local (disk + engine, transfer)", t.url("raw") + "f400.bin", 80, connections=8,
        auto_tune=False)
    # Baseline without the engine: 8 threads reading the same file into memory and dropping it.
    # If this is slow too, the bench server (not PyDM) is the limit on this machine.
    import concurrent.futures
    import urllib.request
    size = os.path.getsize(t.p("srv/f400.bin"))
    part = size // 8

    def pull(i):
        req = urllib.request.Request(t.url("raw") + "f400.bin", headers={
            "Range": f"bytes={i * part}-{size - 1 if i == 7 else (i + 1) * part - 1}"})
        n = 0
        with urllib.request.urlopen(req, timeout=60) as r:
            while True:
                b = r.read(1 << 20)
                if not b:
                    return n
                n += len(b)
    t0 = time.time()
    with concurrent.futures.ThreadPoolExecutor(8) as ex:
        got = sum(ex.map(pull, range(8)))
    base = got / (time.time() - t0) / 2**20
    t.metrics["bench server alone, 8 readers, no disk"] = round(base, 1)
    # Disk alone, through PyDM's own FileWriter: 8 threads, 8 regions, 256 KB writes.
    from pydm.core.engine import FileWriter, make_sparse
    blob = memoryview(os.urandom(256 * 1024))

    def disk(sparse):
        path = os.path.join(t.dir("speedlab"), f"w_{int(sparse)}.bin")
        open(path, "wb").close()
        if sparse:
            make_sparse(path)
        with open(path, "r+b") as f:
            f.truncate(size)
        fw = FileWriter(path)

        def region(i):
            pos, end = i * part, (size if i == 7 else (i + 1) * part)
            while pos < end:
                n = min(len(blob), end - pos)
                fw.write(pos, blob[:n])
                pos += n
        t0 = time.time()
        with concurrent.futures.ThreadPoolExecutor(8) as ex:
            list(ex.map(region, range(8)))
        fw.close()
        mbps = size / (time.time() - t0) / 2**20
        os.remove(path)
        return mbps
    for sparse in (True, False):
        t.metrics[f"disk alone, FileWriter, {'sparse' if sparse else 'plain'} file"] = \
            round(disk(sparse), 1)
    t.note("speed baseline", f"bench server alone: {base:.1f} MB/s; PyDM raw local: "
                             f"{t.metrics.get('raw local (disk + engine, transfer)')} MB/s")


# --------------------------------------------------------------------------- Windows only
def suite_windows(t):
    if not IS_WIN:
        t.skip("Windows-only checks", "not running on Windows")
        return
    from pydm.core import bandwidth, security
    from pydm.core.power import SleepInhibitor
    S = t.url("site")
    m = t.manager("windows", antivirus_scan=True, mark_of_the_web=True)
    defender = security._find_defender()
    t.check("Microsoft Defender command-line scanner found", bool(defender), defender)
    d = m.add(t.url("vid") + "files/a.zip")
    t.wait(m, d, 300)
    av = (d.security or {}).get("av") or {}
    t.check("Defender scan of a clean file → clean", av.get("status") == "clean",
            av.get("detail"))
    zi = (d.path or "") + ":Zone.Identifier"
    try:
        zone = open(zi, encoding="utf-8").read()
    except OSError as e:
        zone = f"<{e}>"
    t.check("Mark-of-the-Web written (SmartScreen/Office protection)",
            "ZoneId=3" in zone and "HostUrl=" in zone, zone.replace("\r\n", " | "))
    e = m.add(S + "eicar")
    t.wait(m, e, 300)
    sec = e.security or {}
    caught = (sec.get("level") == "danger" and any("threat" in f["text"].lower() or
                                                    "removed" in f["text"].lower()
                                                    for f in sec.get("findings", [])))
    t.check("EICAR test virus caught (scan or real-time protection)",
            caught or (e.status == "Error"), f"{e.status} · {e.error or sec.get('level')} · "
            f"file exists: {bool(e.path and os.path.exists(e.path))}")
    if e.status == "Error":
        t.check("blocked virus: clear antivirus message, never auto-retried",
                "antivirus" in (e.error or "").lower() and not e.retry_at, e.error)
    t.note("EICAR outcome", f"status={e.status}, error={e.error!r}, "
                            f"findings={[f['text'] for f in sec.get('findings', [])]}")
    # pre-allocation: full size up front, plain (not sparse — sparse writes are ~50x slower)
    sp = m.add(t.url("cdn") + "f100.bin", filename="prealloc.bin", connections=4,
               auto_tune=False)                     # throttled: still running when we look
    t.wait_running(m, sp, 1.5)
    try:
        st = os.stat(sp.temp_path)
        attrs, size = st.st_file_attributes, st.st_size
    except (OSError, TypeError) as ex:
        attrs, size = ex, None
    t.check("file pre-allocated to full size, plain NTFS (fast path)",
            size == sp.total and isinstance(attrs, int) and not attrs & 0x200,
            f"attributes={attrs}, size={size}, total={sp.total}, status={sp.status}")
    m.pause(sp)
    t.wait(m, sp)
    # sleep prevention
    inh = SleepInhibitor()
    inh.set(True)
    on = subprocess.run(["powercfg", "/requests"], capture_output=True, text=True).stdout
    inh.set(False)
    off = subprocess.run(["powercfg", "/requests"], capture_output=True, text=True).stdout
    exe = os.path.basename(sys.executable).lower()
    t.check("keeps the PC awake while downloading (powercfg /requests)",
            exe in on.lower() and exe not in off.lower(),
            on.split("SYSTEM:")[1].split("AWAYMODE")[0].strip()[:200] if "SYSTEM:" in on else on[:200])
    t.check("full-screen detection API answers", isinstance(bandwidth.fullscreen_busy(), bool))
    # Windows file-name traps
    names = {}
    for route in ("con", "spaces", "illegal", "dots", "unicode", "rtlo", "long"):
        d = m.add(S + "win/" + route)
        t.wait(m, d, 120)
        names[route] = d
    bad = '<>:"/\\|?*'
    okn = all(d.status == "Completed" and os.path.exists(d.path) for d in names.values())
    t.check("hostile file names download safely", okn,
            " · ".join(f"{k}={d.filename!r}/{d.status}" for k, d in names.items()))
    t.check("reserved name CON is renamed", names["con"].filename.upper() != "CON.TXT",
            names["con"].filename)
    t.check("no illegal characters / trailing dots",
            not any(c in names["illegal"].filename for c in bad) and
            not names["dots"].filename.endswith((".", " ")), f"{names['illegal'].filename!r}, "
            f"{names['dots'].filename!r}")
    t.check("'report.pdf      .exe' collapsed and flagged",
            names["spaces"].filename == "report.pdf.exe" and
            names["spaces"].security["level"] == "danger")
    t.check("Arabic/accented names preserved", names["unicode"].filename.startswith("تقرير"),
            names["unicode"].filename)
    t.check("RTLO name cleaned and flagged", names["rtlo"].security["level"] == "danger")
    t.check("very long name shortened", len(names["long"].filename) <= 200)
    ud = os.path.join(t.dir("windows"), "Téléchargements test ✓")
    m2 = t.manager("windows2", download_dir=ud, use_categories=True, antivirus_scan=False)
    d = m2.add(t.url("vid") + "docs/manual.pdf")
    t.wait(m2, d)
    t.check("download folder with spaces + Unicode", d.status == "Completed" and
            d.path.startswith(ud), d.path)
    code = ("import sys,time;sys.path.insert(0,r'%s');from PySide6.QtCore import QLockFile;"
            "l=QLockFile(r'%s');print(l.tryLock(100));sys.stdout.flush();time.sleep(%s)")
    lock = os.path.join(t.dir("windows"), "pydm.lock")
    first = subprocess.Popen([sys.executable, "-c", code % (ROOT, lock, 6)],
                             stdout=subprocess.PIPE, text=True)
    time.sleep(2)
    second = subprocess.run([sys.executable, "-c", code % (ROOT, lock, 0)],
                            capture_output=True, text=True).stdout.strip()
    first.kill()
    t.check("only one copy of PyDM can run", second == "False", second)


# --------------------------------------------------------------------------- GUI + packaging
def suite_gui(t):
    out = t.out_dir
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "gui_harness.py"),
                        t.url("vid"), t.url("vid_slow"), out, t.dir("gui")],
                       capture_output=True, text=True, timeout=240,
                       env=dict(os.environ, **({} if IS_WIN else {"QT_QPA_PLATFORM": "offscreen"})))
    try:
        res = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        res = {}
    t.check("app window, dialogs and settings render", res.get("shots", 0) >= 8,
            f"{res.get('shots')} screenshots · {r.stderr[-300:] if r.returncode else ''}")
    for k, v in res.get("checks", {}).items():
        t.check(k, v[0], v[1])
    home = t.dir("apphome")
    env = dict(os.environ, USERPROFILE=home, HOME=home)
    if not IS_WIN:
        env["QT_QPA_PLATFORM"] = "offscreen"
    p = subprocess.Popen([sys.executable, "-m", "pydm", "--hidden"], cwd=ROOT, env=env,
                         stderr=subprocess.PIPE, text=True)
    time.sleep(10)
    alive = p.poll() is None
    p.kill()
    err = p.stderr.read()[-400:]
    t.check("real app starts and keeps running (tray mode)", alive and "Traceback" not in err,
            err)


def suite_package(t):
    if not IS_WIN:
        t.skip("Windows .exe build", "not running on Windows")
        return
    build = t.dir("pyinstaller")
    r = subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--windowed",
                        "--name", "PyDM", "--collect-submodules", "pydm",
                        "--collect-submodules", "yt_dlp", "--distpath",
                        os.path.join(build, "dist"), "--workpath", os.path.join(build, "work"),
                        "--specpath", build, os.path.join(ROOT, "run.py")],
                       capture_output=True, text=True, cwd=ROOT, timeout=1800)
    exe = os.path.join(build, "dist", "PyDM", "PyDM.exe")
    t.check("PyInstaller builds PyDM.exe", r.returncode == 0 and os.path.exists(exe),
            r.stderr[-400:] if r.returncode else exe)
    if not os.path.exists(exe):
        return
    size = sum(os.path.getsize(os.path.join(dp, f)) for dp, _d, fs in
               os.walk(os.path.dirname(exe)) for f in fs)
    t.metrics["exe folder MB"] = round(size / 2**20)
    home = t.dir("exehome")
    env = dict(os.environ, USERPROFILE=home)
    p = subprocess.Popen([exe, "--hidden"], env=env)
    time.sleep(12)
    alive = p.poll() is None
    p.kill()
    t.check("PyDM.exe starts and keeps running", alive, f"exit code {p.poll()}")
    outd = t.dir("execli")
    r = subprocess.run([exe, "--cli", t.url("vid") + "docs/manual.pdf", "-o", outd], env=env,
                       timeout=120)
    t.check("PyDM.exe --cli downloads a file", r.returncode == 0 and
            os.path.exists(os.path.join(outd, "manual.pdf")), f"exit {r.returncode}")
    r = subprocess.run([exe, "--cli", t.url("vid") + "page.html", "--video", "-o", outd],
                       env=env, timeout=240)
    t.check("PyDM.exe includes yt-dlp (video page download)", r.returncode == 0 and
            any(f.endswith(".mp4") for f in os.listdir(outd)), f"exit {r.returncode}")
    r = subprocess.run([exe, "--cli", t.url("vid") + "hls_enc/index.m3u8", "-n", "enc.mp4",
                        "-o", outd], env=env, timeout=240)
    t.check("PyDM.exe includes cryptography (encrypted stream)", r.returncode == 0 and
            os.path.exists(os.path.join(outd, "enc.mp4")), f"exit {r.returncode}")


# --------------------------------------------------------------------------- browser extension
def suite_extension(t):
    e2e = os.path.join(ROOT, "tests", "e2e")
    chrome = t.chrome
    if not chrome:
        t.skip("browser extension e2e", "Chrome for Testing not found")
        return
    inbox = os.path.join(t.dir("e2e"), "inbox.jsonl")
    env = dict(os.environ, E2E_EXT=os.path.join(ROOT, "extension"), E2E_DL=t.dir("e2e_dl"),
               E2E_PROFILE=t.dir("e2e_profile"), E2E_INBOX=inbox, E2E_CHROME=chrome,
               E2E_SITE=t.url("site").rstrip("/"), E2E_PYTHON=sys.executable,
               E2E_SERVERS=os.path.join(ROOT, "tests", "servers.py"),
               E2E_SHOTS=t.out_dir)
    r = subprocess.run(["node", "run.mjs"], cwd=e2e, env=env, capture_output=True, text=True,
                       timeout=400)
    lines = [ln for ln in r.stdout.splitlines() if ln.startswith(("PASS", "FAIL"))]
    for ln in lines:
        ok, _, rest = ln.partition(" ")
        name, _, info = rest.partition(" :: ")
        t.check("extension: " + name.strip(), ok == "PASS", info.strip())
    if not lines:
        t.check("extension e2e ran", False, (r.stdout + r.stderr)[-600:])


SUITES = [("core", suite_core), ("reliability", suite_reliability),
          ("preview", suite_preview), ("phone", suite_phone),
          ("xray", suite_xray), ("wake", suite_wake),
          ("slides", suite_slides), ("lines", suite_lines), ("search", suite_search),
          ("hardening", suite_hardening), ("torrents", suite_torrents),
          ("heal", suite_heal),
          ("features", suite_features), ("hls", suite_hls), ("media", suite_media),
          ("windows", suite_windows), ("extension", suite_extension), ("gui", suite_gui),
          ("speed", suite_speed), ("package", suite_package)]
