"""Link X-ray: what's behind a link, before you click it.

Asks the server for the first 4 KB only (a Range request; for a server that ignores Range,
the connection is closed after 4 KB). From that: the real file name (Content-Disposition,
redirects), size, type, what the bytes really are (an .exe named .pdf is caught), a safety
verdict and how long the download would take here.

Never probes this computer or the local network (a hover must not poke the router), and
never follows a link to a page: only http(s) GETs that ask for 4 KB.
"""
import re
import threading
import time
import urllib.parse
import urllib.request

from . import security
from .log import log, safe_url
from .util import (DEFAULT_UA, category_for, content_disposition_filename, ext_of,
                   filename_from_url, human_size, human_time, is_http_url, is_private_host,
                   safe_filename)

HEAD_BYTES = 4096
CACHE_SECONDS = 600
ALLOW_PRIVATE = False        # tests only: their servers live on 127.0.0.1
_cache = {}
_lock = threading.Lock()

TYPE_LABEL = {"Video": "Video", "Music": "Audio", "Compressed": "Archive",
              "Documents": "Document", "Programs": "Program", "Images": "Image"}


def _cached(url):
    with _lock:
        hit = _cache.get(url)
        if hit and time.time() - hit[0] < CACHE_SECONDS:
            return hit[1]
    return None


def _store(url, res):
    with _lock:
        if len(_cache) > 500:
            for k, _ in sorted(_cache.items(), key=lambda kv: kv[1][0])[:250]:
                _cache.pop(k, None)
        _cache[url] = (time.time(), res)


def typical_speed(manager):
    """Bytes/s this PC usually gets: the best of recent finished downloads (None if unknown)."""
    rates = []
    for d in getattr(manager, "downloads", [])[-40:]:
        if d.status == "Completed" and d.elapsed and d.elapsed > 1 and d.downloaded > 4 << 20:
            rates.append(d.downloaded / d.elapsed)
    if not rates:
        return None
    rates.sort()
    return rates[len(rates) * 3 // 4]          # upper quartile: what a good run looks like


def _opener(manager):
    """Like the download opener, but every redirect target is checked as well: a hover must
    never be bounced into this PC or the local network."""
    from .engine import BlockedError, SafeRedirectHandler, build_opener

    class NoLocal(SafeRedirectHandler):
        handler_order = 400                     # runs before the opener's own redirect handler
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            full = urllib.parse.urljoin(req.full_url, newurl)
            host = urllib.parse.urlsplit(full).hostname or ""
            if not ALLOW_PRIVATE and is_private_host(host):
                raise BlockedError("Redirects into the local network — not checked")
            return super().redirect_request(req, fp, code, msg, headers, newurl)
    s = dict(manager.settings) if manager else {}
    op = build_opener(s)
    op.add_handler(NoLocal(s.get("block_downgrade_redirects", True)))
    return op


def xray(url, manager=None, cookies=None, referrer=None, opener=None, timeout=8):
    if not is_http_url(url):
        return {"ok": False, "error": "Not a web link"}
    hit = _cached(url)
    if hit is not None:
        return hit
    host = urllib.parse.urlsplit(url).hostname or ""
    try:
        private = is_private_host(host)
    except Exception:  # noqa: BLE001
        private = True
    if private and not ALLOW_PRIVATE:
        return {"ok": False, "error": "Local-network link — not checked"}
    headers = {"User-Agent": (manager.settings.get("user_agent") if manager else None)
               or DEFAULT_UA, "Range": f"bytes=0-{HEAD_BYTES - 1}",
               "Accept-Encoding": "identity"}
    if cookies:
        headers["Cookie"] = cookies
    if referrer and is_http_url(referrer):
        headers["Referer"] = referrer
    opener = opener or _opener(manager)
    t0 = time.time()
    try:
        with opener.open(urllib.request.Request(url, headers=headers), timeout=timeout) as r:
            final, status, h = r.geturl(), r.status, r.headers
            head = r.read(HEAD_BYTES)
    except urllib.error.HTTPError as e:
        res = {"ok": False, "error": f"The server answered {e.code}"
               + (" — you may need to sign in" if e.code in (401, 403) else
                  " — the link looks broken" if e.code in (404, 410) else "")}
        _store(url, res)
        return res
    except Exception as e:  # noqa: BLE001
        if "local network" in str(e):
            return {"ok": False, "error": "Redirects into the local network — not checked"}
        return {"ok": False, "error": "Couldn't reach the server"}
    total, resumable = None, False
    if status == 206:
        m = re.search(r"/(\d+)\s*$", h.get("Content-Range", ""))
        if m:
            total, resumable = int(m.group(1)), True
    else:
        cl = (h.get("Content-Length") or "").strip()
        total = int(cl) if cl.isdigit() else None
    raw = (content_disposition_filename(h.get("Content-Disposition"))
           or filename_from_url(final) or filename_from_url(url) or "")
    name = safe_filename(raw) if raw else "download"
    ctype = (h.get_content_type() or "").lower()
    kind = security.sniff_bytes(head)
    if kind == "html" or (ctype == "text/html" and not ext_of(name)):
        res = {"ok": True, "page": True, "name": name, "final_url": final,
               "level": "info", "verdict": "Opens a web page, not a file",
               "findings": [], "redirected": final != url}
        _store(url, res)
        return res
    findings = [f for f in security.pre_download_findings(raw, final)
                if "local network" not in f["text"]]   # local links never get this far
    _, more = security.kind_findings(kind, name, final)
    findings += [f for f in more if f["level"] != "info"]
    seen_http, unique = False, []
    for f in findings:                          # name + content checks can both flag http
        if "unencrypted HTTP" in f["text"]:
            if seen_http:
                continue
            seen_http = True
        unique.append(f)
    findings = unique
    level = security.overall(findings) if findings else "safe"
    cat = category_for(name)
    speed = typical_speed(manager) if manager else None
    eta = total / speed if total and speed else None
    verdict = {"danger": "Don't open this", "caution": "Be careful"}.get(
        level, "Looks fine" if kind or ext_of(name) else "Unknown type")
    res = {"ok": True, "page": False, "name": name, "size": total,
           "size_text": human_size(total) if total else "size unknown",
           "type": TYPE_LABEL.get(cat, cat or "File"), "ext": ext_of(name), "mime": ctype,
           "real": security.KIND_LABEL.get(kind, kind) if kind else None,
           "resumable": resumable, "level": level, "verdict": verdict,
           "findings": [f["text"] for f in findings][:3],
           "eta": eta, "eta_text": (("about " + human_time(eta)) if eta and eta >= 1 else
                                    "a moment" if eta else None),
           "final_url": final, "redirected": final != url,
           "host": urllib.parse.urlsplit(final).hostname,
           "checked_ms": int((time.time() - t0) * 1000)}
    log.info("x-ray %s: %s %s %s", safe_url(url), name, res["size_text"], level)
    _store(url, res)
    return res
