"""Local endpoint the browser extension talks to.

Hardening:
  * binds to 127.0.0.1 only
  * Host header must be 127.0.0.1/localhost (defeats DNS-rebinding attacks)
  * requests must carry an extension Origin; ordinary web pages are rejected
  * each extension must be approved once in the app (pairing) before it can add downloads
  * JSON only, body size capped, per-origin rate limit
"""
import hmac
import json
import os
import queue
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .util import APP_DIR, APP_NAME, VERSION, is_http_url

HANDOFF_FILE = os.path.join(APP_DIR, "handoff.key")


def read_handoff_key():
    try:
        with open(HANDOFF_FILE, encoding="ascii") as f:
            return f.read().strip()
    except OSError:
        return ""


def hand_off(port, link, timeout=5):
    """A second PyDM (started by clicking a magnet link) passes the link to the running one."""
    import urllib.request
    key = read_handoff_key()
    if not key:
        return False
    req = urllib.request.Request(f"http://127.0.0.1:{int(port)}/handoff",
                                 data=json.dumps({"link": link}).encode(),
                                 headers={"Content-Type": "application/json",
                                          "X-PyDM-Key": key})
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=timeout) as r:
            return r.status == 200
    except OSError:
        return False

EXT_SCHEMES = ("chrome-extension://", "moz-extension://", "safari-web-extension://")
RATE_LIMIT = 30          # requests per origin per minute
XRAY_RATE_LIMIT = 90     # link X-ray hover checks per minute (separate budget)


class Bridge:
    def __init__(self, port, manager):
        self.port = port
        self.manager = manager
        self.inbox = queue.Queue()          # download requests for the UI
        self.pair_requests = queue.Queue()  # origins awaiting approval
        self._pending = {}                  # origin -> [Event, allowed]
        self._denied = set()
        self._hits = {}
        self._lock = threading.Lock()
        self.server = None
        self.last_contact = 0.0

    # ------------------------------------------------------------ trust
    def is_trusted(self, origin):
        return origin in self.manager.settings.get("trusted_origins", [])

    def resolve_pairing(self, origin, allowed):
        with self._lock:
            entry = self._pending.pop(origin, None)
            if not allowed:
                self._denied.add(origin)
        if allowed and not self.is_trusted(origin):
            trusted = list(self.manager.settings.get("trusted_origins", [])) + [origin]
            self.manager.update_settings({"trusted_origins": trusted})
        if entry:
            entry[1] = allowed
            entry[0].set()

    def _await_pairing(self, origin, timeout=90):
        with self._lock:
            if origin in self._denied:
                return False
            entry = self._pending.get(origin)
            if entry is None:
                entry = self._pending[origin] = [threading.Event(), False]
                self.pair_requests.put(origin)
        entry[0].wait(timeout)
        return entry[1]

    def _rate_ok(self, origin, bucket="", limit=RATE_LIMIT):
        now = time.monotonic()
        key = origin + bucket
        with self._lock:
            if len(self._hits) > 1000:            # bounded: forget idle origins
                self._hits = {k: v for k, v in self._hits.items() if v and now - v[-1] < 60}
            hits = [t for t in self._hits.get(key, []) if now - t < 60]
            ok = len(hits) < limit
            if ok:
                hits.append(now)
            self._hits[key] = hits
            return ok

    # ------------------------------------------------------------ server
    def _new_handoff_key(self):
        """Only programs running as this Windows user can read it (their own profile)."""
        self.handoff_key = secrets.token_urlsafe(32)
        try:
            os.makedirs(APP_DIR, exist_ok=True)
            tmp = HANDOFF_FILE + ".tmp"
            with open(tmp, "w", encoding="ascii") as f:
                f.write(self.handoff_key)
            if os.name == "posix":
                os.chmod(tmp, 0o600)
            os.replace(tmp, HANDOFF_FILE)
        except OSError:
            self.handoff_key = ""

    def start(self):
        bridge = self
        self._new_handoff_key()

        class Handler(BaseHTTPRequestHandler):
            server_version = "PyDM"
            sys_version = ""
            timeout = 30                      # a stalled client can't hold a thread forever

            def _host_ok(self):
                host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
                return host in ("127.0.0.1", "localhost", "::1")

            def _origin(self):
                o = self.headers.get("Origin") or ""
                return o if o.startswith(EXT_SCHEMES) else None

            def _reply(self, code, body=None):
                payload = json.dumps(body or {}).encode()
                self.send_response(code)
                origin = self._origin()
                if origin:
                    self.send_header("Access-Control-Allow-Origin", origin)
                    self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                    self.send_header("Access-Control-Allow-Headers", "Content-Type")
                    self.send_header("Vary", "Origin")
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(payload)

            def _guard(self):
                if not self._host_ok():
                    self._reply(421, {"ok": False, "error": "bad host"})
                    return None
                origin = self._origin()
                if not origin:
                    self._reply(403, {"ok": False, "error": "forbidden"})
                    return None
                xr = self.path == "/xray"          # hover checks: own budget, never starve /add
                if not bridge._rate_ok(origin, "|xray" if xr else "",
                                       XRAY_RATE_LIMIT if xr else RATE_LIMIT):
                    self._reply(429, {"ok": False, "error": "rate limited"})
                    return None
                return origin

            def do_OPTIONS(self):
                if self._host_ok() and self._origin():
                    self._reply(204)
                else:
                    self._reply(403)

            def do_GET(self):
                origin = self._guard()
                if not origin:
                    return
                if self.path == "/ping":
                    bridge.last_contact = time.time()
                    self._reply(200, {"app": APP_NAME, "version": VERSION,
                                      "paired": bridge.is_trusted(origin)})
                else:
                    self._reply(404, {"ok": False})

            def _handoff(self):
                """Links passed on by a second copy of PyDM (magnet link / .torrent opened)."""
                key = self.headers.get("X-PyDM-Key") or ""
                if not self._host_ok() or self.headers.get("Origin") or not bridge.handoff_key or \
                        not hmac.compare_digest(key.encode(), bridge.handoff_key.encode()):
                    return self._reply(403, {"ok": False})
                try:
                    length = min(int(self.headers.get("Content-Length") or 0), 64 * 1024)
                    data = json.loads(self.rfile.read(length))
                    link = str(data.get("link") or "")[:8192]
                except (ValueError, AttributeError):
                    return self._reply(400, {"ok": False})
                from .torrent import is_magnet
                ok = is_magnet(link) or is_http_url(link) or (
                    link.lower().endswith(".torrent") and os.path.isfile(link))
                if not ok:
                    return self._reply(400, {"ok": False})
                bridge.inbox.put({"type": "open", "link": link})
                self._reply(200, {"ok": True})

            def do_POST(self):
                if self.path == "/handoff":
                    return self._handoff()
                origin = self._guard()
                if not origin:
                    return
                if self.path == "/ping":
                    bridge.last_contact = time.time()
                    return self._reply(200, {"app": APP_NAME, "version": VERSION,
                                             "paired": bridge.is_trusted(origin)})
                if self.path not in ("/add", "/batch", "/media", "/xray"):
                    return self._reply(404, {"ok": False})
                if "application/json" not in (self.headers.get("Content-Type") or ""):
                    return self._reply(415, {"ok": False})
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    length = 0
                if length <= 0 or length > 2 * 1024 * 1024:
                    return self._reply(413, {"ok": False})
                try:
                    data = json.loads(self.rfile.read(length))
                    assert isinstance(data, dict)
                except (ValueError, AssertionError):
                    return self._reply(400, {"ok": False})
                def s(key, limit, src=data):
                    v = src.get(key)
                    return str(v)[:limit] if v else None
                ref = s("referrer", 8192)
                ref = ref if is_http_url(ref or "") else None
                if self.path == "/xray":
                    # hover check: only for an extension the user already approved (never a
                    # pairing prompt from hovering), answered directly
                    if not bridge.is_trusted(origin):
                        return self._reply(403, {"ok": False, "error": "not paired"})
                    url = str(data.get("url", ""))[:8192]
                    from .xray import xray
                    res = xray(url, bridge.manager, cookies=s("cookies", 16384), referrer=ref)
                    bridge.last_contact = time.time()
                    return self._reply(200, res)
                if self.path == "/add":
                    url = str(data.get("url", ""))[:8192]
                    from .torrent import is_magnet
                    if not (is_http_url(url) or is_magnet(url)):
                        return self._reply(400, {"ok": False, "error": "invalid url"})
                    item = {"type": "add", "url": url, "referrer": ref,
                            "cookies": s("cookies", 16384), "filename": s("filename", 255),
                            "size": data.get("size") if isinstance(data.get("size"), int)
                            else None}
                elif self.path == "/batch":
                    links = data.get("links")
                    if not isinstance(links, list) or not links:
                        return self._reply(400, {"ok": False, "error": "no links"})
                    clean = []
                    for ln in links[:5000]:
                        u = str(ln.get("url") if isinstance(ln, dict) else ln)[:8192]
                        if is_http_url(u):
                            clean.append(u)
                    if not clean:
                        return self._reply(400, {"ok": False, "error": "no valid links"})
                    item = {"type": "batch", "links": clean, "referrer": ref}
                else:
                    page = str(data.get("page_url", ""))[:8192]
                    if not is_http_url(page):
                        return self._reply(400, {"ok": False, "error": "invalid page"})
                    cands = []
                    for c in (data.get("candidates") or [])[:50]:
                        if isinstance(c, dict) and is_http_url(str(c.get("url", ""))):
                            cands.append({"url": str(c["url"])[:8192],
                                          "type": str(c.get("type", ""))[:40],
                                          "size": c.get("size") if isinstance(c.get("size"), int)
                                          else None})
                    item = {"type": "media", "page_url": page, "title": s("title", 300),
                            "candidates": cands, "cookies": s("cookies", 16384),
                            "referrer": ref or page}
                if not bridge.is_trusted(origin) and not bridge._await_pairing(origin):
                    return self._reply(403, {"ok": False, "error": "not approved in PyDM"})
                bridge.last_contact = time.time()
                item["origin"] = origin
                bridge.inbox.put(item)
                self._reply(200, {"ok": True})

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        if self.server:
            self.server.shutdown()
