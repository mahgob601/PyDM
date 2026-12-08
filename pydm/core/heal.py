"""Self-healing downloads: find damaged parts of a file and fetch only those again.

  * After a crash or power cut, the end of each piece written just before may never have
    reached the disk. On resume PyDM compares a small sample just before each piece's stopping point with the
    server and steps back to good data (`check_resume`).
  * Many big download sites publish a metalink file (.meta4) with a fingerprint for every few
    MB. With it, a damaged part is found exactly and only that part is downloaded again
    (`find_pieces`, `bad_pieces`).
  * ZIP archives carry a fingerprint (CRC) for every file inside: a damaged member's bytes are
    downloaded again on their own (`bad_zip_ranges`).
  * A mirror is spot-checked against the main server before it's used (`same_data`).
"""
import base64
import binascii
import hashlib
import os
import random
import re
import struct
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zlib

from .log import log

SAMPLE = 64 * 1024                      # bytes compared at each resume point
STEPS = (SAMPLE, 1 << 20, 4 << 20, 16 << 20, 64 << 20)    # how far back to look for good data
MAX_META = 4 * 1024 * 1024              # metalink files bigger than this are ignored
PIECE_ALGOS = {"sha-256": "sha256", "sha-1": "sha1", "sha256": "sha256", "sha1": "sha1",
               "sha-512": "sha512", "md5": "md5"}


# ------------------------------------------------------------------------------ helpers
def fetch_range(opener, url, headers, start, length, timeout=20):
    """Bytes [start, start+length) from the server, or None if it won't give exactly that."""
    req = urllib.request.Request(url, headers={**headers, "Range":
                                               f"bytes={start}-{start + length - 1}"})
    try:
        with opener.open(req, timeout=timeout) as r:
            if r.status != 206:
                return None
            m = re.match(r"bytes\s+(\d+)-", r.headers.get("Content-Range") or "")
            if not m or int(m.group(1)) != start:
                return None
            return r.read(length + 1)[:length]
    except Exception:  # noqa: BLE001
        return None


def read_local(path, start, length):
    try:
        with open(path, "rb") as f:
            f.seek(start)
            return f.read(length)
    except OSError:
        return b""


# ------------------------------------------------------------------------------ resume check
def check_resume(path, segments, fetch, max_checks=24):
    """`segments`: objects with .start/.done (.pos = start+done). `fetch(start, n)` returns
    server bytes. Rewinds pieces whose last bytes on disk don't match the server.
    Returns the number of bytes that will be downloaded again."""
    try:
        size = os.path.getsize(path)
    except OSError:
        return 0
    rewound = 0
    checked = 0
    for seg in sorted(segments, key=lambda s: s.start):
        if seg.done <= 0:
            continue
        pos = seg.start + seg.done
        if pos > size:                                   # the file was cut short
            good = max(seg.start, size)
            rewound += pos - good
            seg.done = good - seg.start
            pos = good
        if seg.done <= 0 or checked >= max_checks:
            continue
        checked += 1
        good_end = None
        for back in STEPS:
            a = max(seg.start, pos - back)
            n = min(SAMPLE, pos - a)
            if n <= 0:
                break
            remote = fetch(a, n)
            if remote is None:                           # can't check: trust what's there
                good_end = pos
                break
            if read_local(path, a, n) == remote:
                good_end = a + n if back > SAMPLE else pos
                break
            if a == seg.start:
                good_end = seg.start
                break
        if good_end is None:
            good_end = seg.start
        if good_end < pos:
            rewound += pos - good_end
            seg.done = good_end - seg.start
            log.warning("self-heal: %d KB before %d didn't match the server — fetching again",
                        (pos - good_end) // 1024, pos)
    return rewound


# ------------------------------------------------------------------------------ mirrors
def same_data(fetch_a, fetch_b, total, samples=3):
    """Spot-check two servers at a few random places. True / False / None (couldn't tell)."""
    if not total or total < SAMPLE:
        return None
    rnd = random.Random(total)
    spots = [0, total - SAMPLE] + [rnd.randrange(0, total - SAMPLE) for _ in range(samples - 2)]
    seen = False
    for off in spots[:samples]:
        a, b = fetch_a(off, 4096), fetch_b(off, 4096)
        if a is None or b is None:
            continue
        seen = True
        if a != b:
            return False
    return True if seen else None


# ------------------------------------------------------------------------------ metalink
def parse_metalink(text, filename=None):
    """-> {"length": n, "algo": "sha256", "hashes": [...], "file_hash": (algo, hex)} or None."""
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return None
    files = [e for e in root.iter() if e.tag.split("}")[-1] == "file"]
    pick = None
    for f in files:
        name = f.get("name", "")
        if filename is None or os.path.basename(name) == filename:
            pick = f
            break
    if pick is None and len(files) == 1:
        pick = files[0]
    if pick is None:
        return None
    out = {}
    for el in pick:
        tag = el.tag.split("}")[-1]
        if tag == "hash" and el.get("type", "").lower() in PIECE_ALGOS and el.text:
            algo = PIECE_ALGOS[el.get("type").lower()]
            if "file_hash" not in out or algo == "sha256":
                out["file_hash"] = (algo, el.text.strip().lower())
        elif tag == "pieces":
            algo = PIECE_ALGOS.get(el.get("type", "").lower())
            try:
                length = int(el.get("length", "0"))
            except ValueError:
                continue
            hashes = [h.text.strip().lower() for h in el if h.tag.split("}")[-1] == "hash"
                      and h.text]
            if algo and length > 0 and hashes:
                if "algo" not in out or algo == "sha256":
                    out.update(algo=algo, length=length, hashes=hashes)
        elif tag == "size" and (el.text or "").strip().isdigit():
            out["size"] = int(el.text.strip())
    return out if ("hashes" in out or "file_hash" in out) else None


def metalink_urls(url, link_header=None):
    """Where a metalink for `url` may be: the server's Link header, then url.meta4 / .metalink."""
    out = []
    for part in (link_header or "").split(","):
        if "describedby" in part and "metalink" in part:
            m = re.search(r"<([^>]+)>", part)
            if m:
                out.append(urllib.parse.urljoin(url, m.group(1)))
    base = url.split("#")[0].split("?")[0]
    out += [base + ".meta4", base + ".metalink"]
    return list(dict.fromkeys(out))


def find_pieces(url, filename, opener, headers, link_header=None, total=None, timeout=8):
    """Look for published piece fingerprints for this download."""
    host = urllib.parse.urlsplit(url).hostname
    for mu in metalink_urls(url, link_header):
        if urllib.parse.urlsplit(mu).hostname != host and \
                not (link_header and mu in (link_header or "")):
            continue
        try:
            req = urllib.request.Request(mu, headers=headers)
            with opener.open(req, timeout=timeout) as r:
                if r.status != 200:
                    continue
                data = r.read(MAX_META + 1)
        except Exception:  # noqa: BLE001
            continue
        if len(data) > MAX_META or b"<" not in data[:200]:
            continue
        info = parse_metalink(data, filename)
        if info and (not total or not info.get("size") or info["size"] == total):
            info["source"] = mu
            return info
    return None


def digest_header(value):
    """RFC 3230 'Digest: SHA-256=<base64>' -> ("sha256", hex) or None."""
    for part in (value or "").split(","):
        algo, _, b64 = part.strip().partition("=")
        if algo.lower() in ("sha-256", "sha256") and b64:
            try:
                return "sha256", binascii.hexlify(base64.b64decode(b64.strip())).decode()
            except (binascii.Error, ValueError):
                return None
    return None


def bad_pieces(path, info, cancel=None):
    """Byte ranges [(start, end_inclusive)] whose fingerprint doesn't match."""
    length, algo, hashes = info["length"], info["algo"], info["hashes"]
    bad = []
    with open(path, "rb") as f:
        for i, want in enumerate(hashes):
            if cancel and cancel():
                break
            data = f.read(length)
            if not data:
                bad.append((i * length, (i + 1) * length - 1))
                continue
            if hashlib.new(algo, data).hexdigest() != want:
                bad.append((i * length, i * length + len(data) - 1))
    return merge(bad)


def merge(ranges):
    out = []
    for a, b in sorted(ranges):
        if out and a <= out[-1][1] + 1:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


# ------------------------------------------------------------------------------ zip
def _central_directory(f, size):
    tail = min(size, 65536 + 22)
    f.seek(size - tail)
    data = f.read(tail)
    i = data.rfind(b"PK\x05\x06")
    if i < 0:
        return None
    cd_size, cd_off = struct.unpack("<II", data[i + 12:i + 20])
    if cd_off == 0xFFFFFFFF:                         # zip64: let the general checks handle it
        return None
    f.seek(cd_off)
    cd = f.read(cd_size)
    entries, p = [], 0
    while p + 46 <= len(cd) and cd[p:p + 4] == b"PK\x01\x02":
        method, _, _, crc, csize, usize, nlen, xlen, clen = struct.unpack(
            "<HHHIIIHHH", cd[p + 10:p + 34])
        off = struct.unpack("<I", cd[p + 42:p + 46])[0]
        name = cd[p + 46:p + 46 + nlen].decode("utf-8", "replace")
        entries.append({"name": name, "method": method, "crc": crc, "csize": csize,
                        "usize": usize, "off": off})
        p += 46 + nlen + xlen + clen
    return entries, cd_off


def bad_zip_ranges(path, cancel=None, max_bytes=8 << 30):
    """For a .zip: byte ranges of members whose data doesn't match their CRC. None = can't
    tell (not a zip we can read, zip64, encrypted …)."""
    try:
        size = os.path.getsize(path)
        if size > max_bytes:
            return None
        with open(path, "rb") as f:
            cd = _central_directory(f, size)
            if not cd:
                return None
            entries, cd_off = cd
            starts = sorted(e["off"] for e in entries) + [cd_off]
            bad = []
            for e in entries:
                if cancel and cancel():
                    return None
                nxt = next(s for s in starts if s > e["off"])
                f.seek(e["off"])
                head = f.read(30)
                if head[:4] != b"PK\x03\x04":
                    bad.append((e["off"], nxt - 1))
                    continue
                flags = struct.unpack("<H", head[6:8])[0]
                if flags & 1:                         # encrypted: can't check
                    continue
                nlen, xlen = struct.unpack("<HH", head[26:30])
                f.seek(e["off"] + 30 + nlen + xlen)
                crc, left = 0, e["csize"]
                d = zlib.decompressobj(-15) if e["method"] == 8 else None
                if e["method"] not in (0, 8):
                    continue
                try:
                    while left > 0:
                        chunk = f.read(min(1 << 20, left))
                        if not chunk:
                            break
                        left -= len(chunk)
                        crc = zlib.crc32(d.decompress(chunk) if d else chunk, crc)
                    if d:
                        crc = zlib.crc32(d.flush(), crc)
                    ok = crc == e["crc"] and left == 0
                except zlib.error:
                    ok = False
                if not ok:
                    bad.append((e["off"], nxt - 1))
            return merge(bad)
    except (OSError, struct.error, StopIteration):
        return None


def compare_files(a, b, block=1 << 20):
    """Offsets of the blocks that differ between two files (for the repair report)."""
    diff = []
    with open(a, "rb") as fa, open(b, "rb") as fb:
        off = 0
        while True:
            x, y = fa.read(block), fb.read(block)
            if not x and not y:
                break
            if x != y:
                diff.append(off)
            off += block
    return diff
