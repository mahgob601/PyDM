"""Two (or more) internet lines at once.

Finds this PC's working internet connections (Wi-Fi, Ethernet, a phone's USB or Wi-Fi hotspot)
so one download can use all of them: each connection PyDM opens is bound to one line's local
address, and Windows sends it out through that adapter.

Safety rules:
  * a VPN is never bypassed: while any VPN adapter is up, only the normal route is used
    (otherwise downloads could leave through the plain connection, outside the VPN)
  * virtual adapters (Hyper-V/WSL, VirtualBox, VMware, Docker, loopback) are never used
  * a line is only used after a real connection through it reaches the internet
  * nothing about the system's routing is changed
"""
import re
import socket
import threading
import time

from .log import log

try:
    import psutil
except ImportError:
    psutil = None

VPN_NAMES = re.compile(r"vpn|wireguard|\bwg\d|\btun\d*|\btap\b|tap-|openvpn|tailscale|zerotier|"
                       r"nordlynx|proton|mullvad|anyconnect|fortinet|forticlient|globalprotect|"
                       r"pangp|cisco|wintun|ppp\d|ipsec|cloudflare\s*warp|warp", re.I)
VIRTUAL_NAMES = re.compile(r"vethernet|hyper-v|wsl|virtualbox|vbox|vmware|vmnet|docker|"
                           r"loopback|bluetooth|isatap|teredo|npcap|pseudo|\blo\b|^lo\d*$|"
                           r"veth|br-|virbr", re.I)
CHECK_HOSTS = (("1.1.1.1", 443), ("8.8.8.8", 443))
_cache = {"t": 0, "lines": None, "vpn": None}
_lock = threading.Lock()


class Line:
    def __init__(self, name, ip, default=False):
        self.name, self.ip, self.default = name, ip, default
        self.ok = None
        self.reason = ""

    def as_dict(self):
        return {"name": self.name, "ip": self.ip, "default": self.default, "ok": self.ok,
                "reason": self.reason}

    def __repr__(self):
        return f"Line({self.name!r}, {self.ip}, default={self.default}, ok={self.ok})"


def default_ip():
    """Local address of the normal route to the internet (no packets are sent)."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return None


def reaches_internet(ip, timeout=3.0):
    for host in CHECK_HOSTS:
        try:
            with socket.create_connection(host, timeout=timeout, source_address=(ip, 0)):
                return True
        except OSError:
            continue
    return False


def detect(check=True, max_age=60):
    """(lines, vpn_name): usable lines (default first) and the name of an active VPN, if any."""
    with _lock:
        if _cache["lines"] is not None and time.time() - _cache["t"] < max_age:
            return _cache["lines"], _cache["vpn"]
    lines, vpn = [], None
    dip = default_ip()
    if psutil is None:
        return [], None
    stats = psutil.net_if_stats()
    for name, addrs in psutil.net_if_addrs().items():
        st = stats.get(name)
        if not st or not st.isup:
            continue
        ipv4 = [a.address for a in addrs if a.family == socket.AF_INET]
        if not ipv4:
            continue
        if VPN_NAMES.search(name):
            vpn = vpn or name
            continue
        if VIRTUAL_NAMES.search(name):
            continue
        for ip in ipv4:
            if ip.startswith(("127.", "169.254.")):
                continue
            lines.append(Line(name, ip, default=(ip == dip)))
    if dip and not any(ln.default for ln in lines):
        vpn = vpn or "unknown adapter"          # the normal route goes through something hidden
    lines.sort(key=lambda ln: not ln.default)
    if check:
        threads = []
        for ln in lines:
            def run(line=ln):
                line.ok = reaches_internet(line.ip)
                if not line.ok:
                    line.reason = "no internet through it"
            threads.append(threading.Thread(target=run, daemon=True))
            threads[-1].start()
        for t in threads:
            t.join(8)
    with _lock:
        _cache.update(t=time.time(), lines=lines, vpn=vpn)
    return lines, vpn


def extra_lines(settings):
    """Bindable addresses to add next to the normal route, or [] when the feature must stay
    off (setting off, a proxy in use, a VPN up, or only one working line)."""
    if not settings.get("multi_line"):
        return []
    if (settings.get("proxy") or "").strip():
        return []
    lines, vpn = detect()
    if vpn:
        log.info("two lines: off while a VPN is active (%s), so nothing bypasses it", vpn)
        return []
    skip = set(settings.get("multi_line_skip") or [])
    extras = [ln for ln in lines if not ln.default and ln.ok and ln.name not in skip]
    if extras and any(ln.default and ln.ok for ln in lines):
        return [ln.ip for ln in extras]
    return []


def forget():
    with _lock:
        _cache.update(t=0, lines=None, vpn=None)
