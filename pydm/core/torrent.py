"""Torrents: magnet links and .torrent files, in the same list as everything else.

libtorrent (the engine behind qBittorrent and Deluge) does the BitTorrent work. This module
keeps one libtorrent session for the app and runs each torrent as a PyDM download
(kind = "torrent"): pause, resume, speed limits, scheduling and the security report all work
the same way.

Privacy and safety:
  * Everyone in a torrent can see your IP address. With "torrents only through my VPN" on,
    the session is bound to the VPN adapter (connections can't fall back to the normal line)
    and every torrent pauses the moment the VPN disconnects.
  * No router ports are opened unless you turn that on (UPnP / NAT-PMP).
  * File names inside a torrent are checked: nothing may land outside the download folder.
  * Each file gets the usual checks (disguised programs, hidden characters, Mark of the Web,
    antivirus). Every piece is verified against the torrent's own hashes by libtorrent.
  * Sharing (seeding) stops at the ratio / time you set.
"""
import base64
import binascii
import os
import re
import threading
import time
import urllib.parse

from . import netlines, security
from .log import log
from .util import APP_DIR, VERSION, category_for, human_size, safe_filename

try:
    import libtorrent as lt
except ImportError:                     # optional: everything else works without it
    lt = None

TORRENT_DIR = os.path.join(APP_DIR, "torrents")
MAX_TORRENT_FILE = 20 * 1024 * 1024     # .torrent files bigger than this are refused
TEST_LOCAL = False                      # tests: loopback peers, no DHT / LSD / trackers
STATES = ("Getting info", "Checking", "Downloading", "Waiting for VPN")
VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".avi", ".mov", ".m4v", ".wmv", ".ts", ".mpg", ".flv"}


class TorrentError(Exception):
    pass


def available():
    return lt is not None


# ------------------------------------------------------------------------------ parsing
def is_magnet(url):
    return isinstance(url, str) and url.lower().startswith("magnet:?") and \
        re.search(r"xt=urn:bt(ih|mh):", url, re.I) is not None


def looks_like_torrent_url(url):
    try:
        return urllib.parse.urlsplit(url).path.lower().endswith(".torrent")
    except ValueError:
        return False


def magnet_hash(uri):
    """Info-hash (hex, lower) of a magnet link, or None."""
    m = re.search(r"xt=urn:btih:([0-9a-zA-Z]+)", uri)
    if m:
        h = m.group(1)
        if len(h) == 40 and re.fullmatch(r"[0-9a-fA-F]{40}", h):
            return h.lower()
        if len(h) == 32:
            try:
                return binascii.hexlify(base64.b32decode(h.upper())).decode()
            except (binascii.Error, ValueError):
                return None
    m = re.search(r"xt=urn:btmh:1220([0-9a-fA-F]{64})", uri)
    return m.group(1).lower() if m else None


def magnet_name(uri):
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(uri).query)
    return (q.get("dn") or [""])[0]


def _hash_of(info):
    """Hex id for an lt.torrent_info / handle (v1 hash, or v2 if the torrent is v2-only)."""
    try:
        hs = info.info_hashes()
        if hs.has_v1():
            return str(hs.v1)
        return str(hs.v2)
    except AttributeError:
        return str(info.info_hash())


def parse_torrent(data):
    """Bytes of a .torrent file -> lt.torrent_info. Raises TorrentError."""
    if not available():
        raise TorrentError("Torrent support isn't installed")
    if not data or len(data) > MAX_TORRENT_FILE:
        raise TorrentError("That isn't a valid .torrent file")
    try:
        return lt.torrent_info(lt.bdecode(data))
    except Exception as e:  # noqa: BLE001
        raise TorrentError(f"That isn't a valid .torrent file ({e})") from e


def file_list(ti):
    """[(index, path, size)] of a torrent_info, pad files left out."""
    fs = ti.files()
    out = []
    for i in range(fs.num_files()):
        try:
            if fs.file_flags(i) & fs.flag_pad_file:
                continue
        except AttributeError:
            pass
        out.append((i, fs.file_path(i), fs.file_size(i)))
    return out


def safe_relpath(rel):
    """A path inside a torrent, made safe: no drive, no root, no '..', clean names."""
    parts = re.split(r"[\\/]+", rel)
    clean = [safe_filename(p) for p in parts if p not in ("", ".", "..")]
    return os.path.join(*clean) if clean else "file"


def _public_host(host):
    from .util import is_private_host
    if TEST_LOCAL:
        return True
    try:
        return bool(host) and not is_private_host(host)
    except Exception:  # noqa: BLE001
        return False


def strip_local(atp):
    """Peer hints and trackers that point into your own network are dropped: a magnet link
    from a web page must not make PyDM knock on devices at home."""
    atp.peers = [p for p in atp.peers if _public_host(str(p[0]))]
    atp.trackers = [t for t in atp.trackers
                    if _public_host(urllib.parse.urlsplit(t).hostname or "")]
    return atp


def check_paths(save_dir, ti):
    """Every file must end up inside save_dir. Returns the list of findings for odd names."""
    root = os.path.realpath(save_dir)
    findings = []
    fs = ti.files()
    for i in range(fs.num_files()):
        rel = fs.file_path(i)
        full = os.path.realpath(os.path.join(root, rel))
        if os.path.commonpath([root, full]) != root or os.path.isabs(rel) or \
                ".." in re.split(r"[\\/]", rel):
            raise TorrentError("This torrent tries to save files outside the download folder "
                               "— refused")
        findings += security.name_findings(os.path.basename(rel))
    return findings


# ------------------------------------------------------------------------------ the session
class TorrentSession:
    """One libtorrent session for the whole app."""

    def __init__(self, manager):
        if not available():
            raise TorrentError("Torrent support isn't installed")
        self.m = manager
        self.lock = threading.RLock()
        self.handles = {}               # download id -> handle
        self.resume_waits = {}          # info-hash -> threading.Event
        self.vpn = None                 # VPN adapter name while torrents are bound to it
        self.blocked = ""               # why torrents can't run right now ("" = they can)
        self._bound_to = None
        self.ses = lt.session(self._settings_pack())
        self._stop = threading.Event()
        os.makedirs(TORRENT_DIR, exist_ok=True)
        self.thread = threading.Thread(target=self._loop, name="torrents", daemon=True)
        self.thread.start()

    # ---------------------------------------------------------------- settings
    def _settings_pack(self, bind_ip=None):
        s = self.m.settings
        port = int(s.get("torrent_port") or 0)
        iface = bind_ip or ("127.0.0.1" if TEST_LOCAL else "0.0.0.0")
        pack = {
            "user_agent": f"PyDM/{VERSION} libtorrent/{lt.__version__}",
            "listen_interfaces": f"{iface}:{port}",
            "outgoing_interfaces": bind_ip or "",
            "enable_dht": not TEST_LOCAL,
            "enable_lsd": not TEST_LOCAL,
            "enable_upnp": bool(s.get("torrent_upnp")) and not TEST_LOCAL,
            "enable_natpmp": bool(s.get("torrent_upnp")) and not TEST_LOCAL,
            "alert_mask": int(lt.alert_category.error | lt.alert_category.status |
                              lt.alert_category.storage),
            "dht_bootstrap_nodes": "dht.libtorrent.org:25401,router.bittorrent.com:6881,"
                                   "router.utorrent.com:6881,dht.transmissionbt.com:6881",
            "in_enc_policy": int(lt.enc_policy.enabled),
            "out_enc_policy": int(lt.enc_policy.enabled),
            "upload_rate_limit": int(s.get("torrent_upload_kbps") or 0) * 1024,
            "download_rate_limit": 0,
            "active_downloads": -1, "active_seeds": -1, "active_limit": -1,
            "allow_multiple_connections_per_ip": TEST_LOCAL,
        }
        if TEST_LOCAL:
            pack["enable_incoming_utp"] = pack["enable_outgoing_utp"] = False
        return pack

    def apply_settings(self, bind_ip=None):
        with self.lock:
            self.ses.apply_settings(self._settings_pack(bind_ip))

    def set_download_limit(self, bytes_per_s):
        self.ses.apply_settings({"download_rate_limit": int(max(0, bytes_per_s))})

    @property
    def port(self):
        return self.ses.listen_port()

    # ---------------------------------------------------------------- the VPN gate
    def gate(self):
        """Decide whether torrents may run, and bind to the VPN when that's required.
        Returns "" when they may run, else the reason they can't."""
        s = self.m.settings
        if not s.get("torrent_vpn_only"):
            if self._bound_to:
                self.apply_settings(None)
                self._bound_to = None
            self.blocked = ""
            return ""
        lines, vpn = netlines.detect(max_age=3)
        vpn_ip = self._vpn_ip(vpn)
        if not vpn or not vpn_ip:
            if not self.blocked:
                log.warning("torrents: VPN is off — pausing every torrent")
                self.ses.pause()
            self.blocked = "Waiting for your VPN — torrents only run through it"
            self.vpn = None
            return self.blocked
        if self._bound_to != vpn_ip:
            log.info("torrents: bound to VPN %s (%s)", vpn, vpn_ip)
            self.apply_settings(vpn_ip)
            self._bound_to = vpn_ip
        if self.blocked:
            self.ses.resume()
        self.blocked, self.vpn = "", vpn
        return ""

    @staticmethod
    def _vpn_ip(vpn_name):
        if not vpn_name or netlines.psutil is None:
            return None
        import socket
        for name, addrs in netlines.psutil.net_if_addrs().items():
            if name == vpn_name:
                for a in addrs:
                    if a.family == socket.AF_INET and not a.address.startswith("169.254."):
                        return a.address
        return None

    # ---------------------------------------------------------------- handles
    def _files_path(self, ih):
        return os.path.join(TORRENT_DIR, ih + ".torrent")

    def _resume_path(self, ih):
        return os.path.join(TORRENT_DIR, ih + ".fastresume")

    def save_metadata(self, ih, ti):
        path = self._files_path(ih)
        if not os.path.exists(path):
            try:
                data = lt.bencode(lt.create_torrent(ti).generate())
                with open(path + ".tmp", "wb") as f:
                    f.write(data)
                os.replace(path + ".tmp", path)
            except Exception as e:  # noqa: BLE001
                log.warning("couldn't keep torrent metadata: %s", e)

    def handle_for(self, d):
        """The libtorrent handle for a download, adding it (with resume data) if needed."""
        with self.lock:
            h = self.handles.get(d.id)
            if h is not None and h.is_valid():
                return h
            t = d.torrent
            ih = t["ih"]
            atp = None
            rp = self._resume_path(ih)
            if os.path.exists(rp):
                try:
                    with open(rp, "rb") as f:
                        atp = lt.read_resume_data(f.read())
                except Exception as e:  # noqa: BLE001
                    log.warning("torrent resume data unreadable, rechecking: %s", e)
                    atp = None
            if atp is None:
                fp = self._files_path(ih)
                if os.path.exists(fp):
                    atp = lt.add_torrent_params()
                    with open(fp, "rb") as f:
                        atp.ti = lt.torrent_info(lt.bdecode(f.read()))
                elif t.get("magnet"):
                    atp = strip_local(lt.parse_magnet_uri(t["magnet"]))
                else:
                    raise TorrentError("The torrent's file list is missing — add it again")
            if t.get("magnet") and atp.ti is not None:      # keep the magnet's trackers
                try:
                    mp = strip_local(lt.parse_magnet_uri(t["magnet"]))
                    have = set(atp.trackers)
                    atp.trackers = list(atp.trackers) + [x for x in mp.trackers if x not in have]
                    atp.peers = list(atp.peers) + list(mp.peers)
                except Exception:  # noqa: BLE001
                    pass
            atp.save_path = d.save_dir
            atp.flags &= ~lt.torrent_flags.auto_managed
            atp.flags &= ~lt.torrent_flags.paused
            atp.flags &= ~lt.torrent_flags.duplicate_is_error
            if d.sequential:
                atp.flags |= lt.torrent_flags.sequential_download
            if t.get("files") is not None and atp.ti is not None:
                pr = [0] * atp.ti.num_files()
                for i in t["files"]:
                    if 0 <= i < len(pr):
                        pr[i] = 4
                atp.file_priorities = pr
            extra = []
            for peer in t.get("peer_hints") or []:     # x.pe hints in the magnet
                host, _, port = peer.rpartition(":")
                if port.isdigit() and _public_host(host.strip("[]")):
                    extra.append((host.strip("[]"), int(port)))
            if extra:
                atp.peers = list(atp.peers) + extra
            h = self.ses.add_torrent(atp)
            self.handles[d.id] = h
            if d.speed_limit_kbps:
                h.set_download_limit(int(d.speed_limit_kbps) * 1024)
            return h

    def drop(self, d, delete_files=False):
        with self.lock:
            h = self.handles.pop(d.id, None)
        if h is not None and h.is_valid():
            try:
                self.ses.remove_torrent(h, lt.options_t.delete_files if delete_files else 0)
            except Exception:  # noqa: BLE001
                pass
        ih = (d.torrent or {}).get("ih")
        if ih:
            for p in (self._resume_path(ih), self._files_path(ih)):
                try:
                    os.remove(p)
                except OSError:
                    pass

    def save_resume(self, d, wait=3.0):
        h = self.handles.get(d.id)
        if h is None or not h.is_valid() or not h.status().has_metadata:
            return
        ih = d.torrent["ih"]
        ev = threading.Event()
        self.resume_waits[ih] = ev
        try:
            h.save_resume_data(lt.torrent_handle.save_info_dict)
        except Exception:  # noqa: BLE001
            return
        if wait:
            ev.wait(wait)

    def pause(self, d):
        h = self.handles.get(d.id)
        if h is not None and h.is_valid():
            h.pause()
            self.save_resume(d)

    # ---------------------------------------------------------------- metadata for the picker
    def fetch_metadata(self, magnet, timeout=60, cancel=None):
        """Get a magnet's file list without downloading anything. Returns torrent_info."""
        atp = strip_local(lt.parse_magnet_uri(magnet))
        atp.save_path = TORRENT_DIR
        atp.flags |= lt.torrent_flags.upload_mode
        atp.flags &= ~lt.torrent_flags.auto_managed
        atp.flags &= ~lt.torrent_flags.paused
        ih = magnet_hash(magnet)
        with self.lock:
            for h in self.ses.get_torrents():
                if _hash_of(h) == ih:
                    ti = h.torrent_file()
                    if ti is not None:
                        return ti
        h = self.ses.add_torrent(atp)
        try:
            t0 = time.time()
            while time.time() - t0 < timeout:
                if cancel and cancel():
                    raise TorrentError("Cancelled")
                if h.status().has_metadata:
                    ti = h.torrent_file()
                    self.save_metadata(ih, ti)
                    return ti
                time.sleep(0.25)
            raise TorrentError("Couldn't get the file list — nobody is sharing this torrent "
                               "right now, or your network blocks torrents")
        finally:
            try:
                self.ses.remove_torrent(h)
            except Exception:  # noqa: BLE001
                pass

    # ---------------------------------------------------------------- background loop
    def _loop(self):
        last_save = time.time()
        while not self._stop.wait(0.5):
            try:
                self._alerts()
                self.gate()
                self._seeding()
                if time.time() - last_save > 120:
                    last_save = time.time()
                    for d in list(self.m.snapshot()):
                        if d.kind == "torrent" and d.id in self.handles:
                            self.save_resume(d, wait=0)
            except Exception:  # noqa: BLE001
                log.exception("torrent loop")

    def _alerts(self):
        for a in self.ses.pop_alerts():
            if isinstance(a, lt.save_resume_data_alert):
                try:
                    ih = _hash_of(a.handle)
                    data = lt.write_resume_data_buf(a.params)
                    p = self._resume_path(ih)
                    with open(p + ".tmp", "wb") as f:
                        f.write(data)
                    os.replace(p + ".tmp", p)
                    ev = self.resume_waits.pop(ih, None)
                    if ev:
                        ev.set()
                except Exception as e:  # noqa: BLE001
                    log.warning("torrent resume data not saved: %s", e)
            elif isinstance(a, lt.save_resume_data_failed_alert):
                try:
                    ev = self.resume_waits.pop(_hash_of(a.handle), None)
                    if ev:
                        ev.set()
                except Exception:  # noqa: BLE001
                    pass
            elif isinstance(a, (lt.file_error_alert, lt.torrent_error_alert)):
                log.error("torrent: %s", a.message())

    def _seeding(self):
        """Stop sharing finished torrents at the ratio / time you set."""
        s = self.m.settings
        ratio = float(s.get("torrent_seed_ratio") or 0)
        minutes = float(s.get("torrent_seed_minutes") or 0)
        for d in self.m.snapshot():
            if d.kind != "torrent" or not d.torrent.get("seeding"):
                continue
            h = self.handles.get(d.id)
            if h is None or not h.is_valid():
                d.torrent["seeding"] = False
                continue
            st = h.status()
            d.torrent["uploaded"] = st.all_time_upload
            d.torrent["upload_rate"] = st.upload_rate
            d.torrent["peers"] = st.num_peers
            started = d.torrent.get("seed_started") or time.time()
            done_ratio = ratio > 0 and st.all_time_upload >= ratio * max(1, d.total or 1)
            done_time = minutes > 0 and time.time() - started >= minutes * 60
            if (ratio <= 0 and minutes <= 0) or done_ratio or done_time:
                self.stop_seeding(d)

    def stop_seeding(self, d):
        h = self.handles.get(d.id)
        if h is not None and h.is_valid():
            h.pause()
            self.save_resume(d, wait=0)
        d.torrent["seeding"] = False
        d.torrent["upload_rate"] = 0
        log.info("torrent %s: stopped sharing (%s uploaded)", d.filename,
                 human_size(d.torrent.get("uploaded") or 0))
        self.m.save()

    def seed(self, d):
        """Share a finished torrent again (from the context menu)."""
        h = self.handle_for(d)
        h.resume()
        d.torrent["seeding"] = True
        d.torrent["seed_started"] = time.time()

    def shutdown(self):
        self._stop.set()
        for d in list(self.m.snapshot()):
            if d.kind == "torrent" and d.id in self.handles:
                self.save_resume(d, wait=2)
        try:
            self.ses.pause()
        except Exception:  # noqa: BLE001
            pass


# ------------------------------------------------------------------------------ running one
def _main_file(d, ti):
    """The file the preview player should play: the biggest wanted video, else biggest file."""
    files = [(i, p, s) for i, p, s in file_list(ti)
             if d.torrent.get("files") is None or i in d.torrent["files"]]
    vids = [f for f in files if os.path.splitext(f[1])[1].lower() in VIDEO_EXTS]
    pick = max(vids or files, key=lambda f: f[2], default=None)
    return pick


def apply_metadata(d, ti, sess):
    """First time the file list is known: names, size, safety checks."""
    t = d.torrent
    findings = check_paths(d.save_dir, ti)
    files = file_list(ti)
    wanted = [f for f in files if t.get("files") is None or f[0] in t["files"]]
    t["count"] = len(wanted)
    t["name"] = ti.name()
    d.total = sum(s for _, _, s in wanted)
    d.raw_name = ti.name()
    d.filename = safe_filename(ti.name())
    d.path = os.path.join(d.save_dir, safe_relpath(ti.name()))
    main = _main_file(d, ti)
    if main:
        t["main"] = [main[0], main[1], main[2]]
        d.category = category_for(main[1])
    t["name_findings"] = findings
    sess.save_metadata(t["ih"], ti)
    free = None
    try:
        import shutil
        os.makedirs(d.save_dir, exist_ok=True)
        free = shutil.disk_usage(d.save_dir).free
    except OSError:
        pass
    if free is not None and d.total and free < d.total - (d.bytes_done or 0):
        raise TorrentError(f"Not enough disk space — this torrent needs {human_size(d.total)}")


def main_file_path(d):
    m = (d.torrent or {}).get("main")
    return os.path.join(d.save_dir, safe_relpath(m[1])) if m and d.save_dir else None


def run(d):
    """Body of Download._run for torrents."""
    sess = d.manager.torrent_session()
    t = d.torrent
    if t.get("seeding"):
        t["seeding"] = False
    h = sess.handle_for(d)
    h.resume()
    d.status = "Getting info"
    had_meta = False
    last_save = time.time()
    while not d.stop_event.is_set():
        why = sess.gate()
        if why:
            d.status = "Waiting for VPN"
            d.speed = 0.0
            d.stop_event.wait(1.0)
            continue
        if h.status().paused and not d.stop_event.is_set():
            h.resume()
        st = h.status()
        if st.has_metadata and not had_meta:
            had_meta = True
            apply_metadata(d, h.torrent_file(), sess)
            sess.save_resume(d, wait=0)
        if st.errc and st.errc.value():
            raise TorrentError(f"Torrent error: {st.errc.message()}")
        if st.state == lt.torrent_status.checking_files or \
                st.state == lt.torrent_status.checking_resume_data:
            d.status = "Checking"
        elif not st.has_metadata:
            d.status = "Getting info"
        else:
            d.status = "Downloading"
        d.bytes_done = st.total_wanted_done
        if st.has_metadata:
            d.total = st.total_wanted
        d.speed = float(st.download_rate)
        d.history.append(d.speed)
        t["upload_rate"] = st.upload_rate
        t["uploaded"] = st.all_time_upload
        t["peers"] = st.num_peers
        t["seeds"] = st.num_seeds
        t["availability"] = round(st.distributed_copies, 2) if st.distributed_copies >= 0 \
            else None
        if had_meta and (st.is_finished or st.is_seeding) and \
                st.total_wanted_done >= st.total_wanted:
            sess.save_resume(d, wait=2)
            return True                                 # finished: caller finalizes
        if time.time() - last_save > 60:
            last_save = time.time()
            sess.save_resume(d, wait=0)
        d.stop_event.wait(0.5)
    sess.pause(d)
    d.speed = 0.0
    return False


def finalize(d):
    """Security report for every file, then start sharing (if allowed)."""
    sess = d.manager.torrent_session()
    s = d.manager.settings
    t = d.torrent
    h = sess.handles.get(d.id)
    ti = h.torrent_file() if h is not None and h.is_valid() else None
    findings = list(t.get("name_findings") or [])
    findings.insert(0, security.finding("info", "Every piece was checked against the "
                                                "torrent's own fingerprints."))
    progs, kinds = [], set()
    files = file_list(ti) if ti else []
    wanted = [f for f in files if t.get("files") is None or f[0] in t["files"]]
    origin = t.get("source_url") or t.get("magnet", "")[:1000] or "magnet:"
    for i, rel, size in wanted[:2000]:
        path = os.path.join(d.save_dir, safe_relpath(rel))
        if not os.path.isfile(path):
            continue
        name = os.path.basename(rel)
        if len(wanted) <= 300:
            kind, content = security.content_findings(path, name, "https://torrent/")
            kinds.add(kind)
            for f in content:
                if "program or installer" not in f["text"]:
                    findings.append(dict(f, text=f"{name}: {f['text']}"))
        ext = os.path.splitext(name)[1].lower().lstrip(".")
        if ext in security.DANGEROUS_EXTS:
            progs.append(name)
        if s.get("mark_of_the_web") and origin.startswith("http"):
            security.write_mark_of_the_web(path, origin)
    media = [f for f in wanted if os.path.splitext(f[1])[1].lower() in VIDEO_EXTS |
             {".mp3", ".flac", ".m4a"}]
    if progs and media:
        findings.insert(0, security.finding(
            "danger", f"This torrent hides a program ({progs[0]}) among videos or music — a "
                      "common way malware spreads. Don't run it."))
    elif progs:
        findings.append(security.finding(
            "info", f"Contains programs ({', '.join(progs[:3])}). Run them only if you trust "
                    "where this torrent came from."))
    av = None
    if s.get("antivirus_scan") and d.path and os.path.exists(d.path):
        status, detail = security.antivirus_scan(d.path)
        av = {"status": status, "detail": detail}
        if status in ("threat", "removed"):
            findings.insert(0, security.finding("danger", detail))
        elif status == "clean":
            findings.append(security.finding("info", detail))
    level = security.overall(findings)
    d.security = {"level": level, "findings": findings, "kind": "torrent", "av": av,
                  "vt": None, "motw": bool(s.get("mark_of_the_web")), "checksum": None}
    if len(wanted) == 1 and d.path and os.path.isfile(d.path):
        try:
            d.sha256 = security.compute_hashes(d.path, ["sha256"])["sha256"]
        except OSError:
            pass
    share = (float(s.get("torrent_seed_ratio") or 0) > 0 or
             float(s.get("torrent_seed_minutes") or 0) > 0) and level != "danger"
    if share and h is not None and h.is_valid():
        t["seeding"] = True
        t["seed_started"] = time.time()
    elif h is not None and h.is_valid():
        h.pause()
        t["seeding"] = False
    d.status, d.error, d.finished = "Completed", "", time.time()
    d._emit("threat" if level == "danger" else "completed")


# ------------------------------------------------------------------------------ preview
class TorrentView:
    """The main video of a torrent, shaped like a download for the preview player: it asks
    libtorrent for the pieces at the spot you're watching first."""
    kind = "file"
    resumable = True
    AHEAD = 12                                # pieces fetched with a deadline past the spot

    def __init__(self, d):
        self.d = d
        m = d.torrent.get("main") or [0, d.filename, d.total or 0]
        self.index, self.rel, self.total = m[0], m[1], m[2]
        self.id = d.id
        self.filename = os.path.basename(self.rel)
        self.path = self.temp_path = main_file_path(d)
        self.retry_at = None

    @property
    def status(self):
        return self.d.status

    def is_running(self):
        return self.d.is_running()

    def _h(self):
        s = self.d.manager._torrents if self.d.manager else None
        h = s.handles.get(self.d.id) if s else None
        return h if h is not None and h.is_valid() and h.status().has_metadata else None

    def _geom(self, h):
        ti = h.torrent_file()
        fs = ti.files()
        return fs.file_offset(self.index), ti.piece_length()

    def available_from(self, off):
        if self.status == "Completed":
            return max(0, self.total - off)
        h = self._h()
        if h is None or off >= self.total:
            return 0
        fo, plen = self._geom(h)
        p = (fo + off) // plen
        n = h.torrent_file().num_pieces()
        while p < n and h.have_piece(p):
            p += 1
        return max(0, min(p * plen, fo + self.total) - (fo + off))

    def prioritize(self, off):
        h = self._h()
        if h is None or self.status == "Completed":
            return
        fo, plen = self._geom(h)
        first = (fo + off) // plen
        n = h.torrent_file().num_pieces()
        for k, p in enumerate(range(first, min(n, first + self.AHEAD))):
            if not h.have_piece(p):
                h.set_piece_deadline(p, 200 + k * 150)


def can_preview(d):
    m = (d.torrent or {}).get("main")
    return bool(m) and os.path.splitext(m[1])[1].lower() in VIDEO_EXTS | {".mp3", ".m4a",
                                                                           ".flac", ".ogg"}
