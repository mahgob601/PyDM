"""Search inside your videos: offline transcripts you can search, jumping to the exact second.

Speech is turned into text on this PC by whisper.cpp (bundled with the Windows installer).
Nothing is uploaded. The speech model is downloaded once from Hugging Face and refused unless
its SHA-256 matches the value pinned below. Transcripts go into a local SQLite full-text index.

Security notes:
  * whisper and ffmpeg run as plain argument lists (no shell), on absolute paths.
  * Search text never reaches SQL as syntax: it is split into words and each word is quoted.
  * Transcript text is untrusted (it came from someone's audio). Callers get it with match
    markers as control characters and must HTML-escape before showing it.
"""
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse

from .log import log
from .util import APP_DIR

DB_FILE = os.path.join(APP_DIR, "transcripts.db")
MODEL_DIR = os.path.join(APP_DIR, "models")
MODEL_BASE = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/"
REQUIRE_HTTPS = True                    # tests turn this off for their local server

# key: (file, bytes, sha256, label)
MODELS = {
    "base": ("ggml-base-q5_1.bin", 59707625,
             "422f1ae452ade6f30a004d7e5c6a43195e4433bc370bf23fac9cc591f01a8898",
             "Fast (60 MB) — clear English"),
    "small": ("ggml-small-q5_1.bin", 190085487,
              "ae85e4a935d7a567bd102fe55afc16bb595bdb618e11b2fc7591bc08120411bb",
              "Better (190 MB) — Arabic, accents"),
    "turbo": ("ggml-large-v3-turbo-q5_0.bin", 574041195,
              "394221709cd5ad1f40c46e6031ca61bce88931e6e088c188294c6d5a55ffa7e2",
              "Best (574 MB) — slower"),
}
LANGUAGES = {"auto": "Detect automatically", "en": "English", "ar": "Arabic", "fr": "French",
             "de": "German", "es": "Spanish", "it": "Italian", "tr": "Turkish", "ru": "Russian",
             "hi": "Hindi", "ur": "Urdu", "ja": "Japanese", "zh": "Chinese", "pt": "Portuguese"}
VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".m4v", ".avi", ".wmv", ".flv", ".ts", ".mpg",
              ".mpeg", ".3gp", ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".flac", ".wma"}
HL_START, HL_END = "\x02", "\x03"       # match markers in snippets (escape, then replace)


class TranscriptError(Exception):
    pass


def _app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def whisper_path(settings=None):
    custom = (settings or {}).get("whisper_path")
    if custom and os.path.isfile(custom):
        return custom
    for name in ("whisper-cli.exe", "whisper-cli"):
        cand = os.path.join(_app_dir(), "whisper", name)
        if os.path.isfile(cand):
            return cand
    return shutil.which("whisper-cli")


def can_transcribe(path):
    return bool(path) and os.path.splitext(path)[1].lower() in VIDEO_EXTS


# ------------------------------------------------------------------------------ the model
def model_file(key):
    return os.path.join(MODEL_DIR, MODELS[key][0])


def model_ready(key):
    f = model_file(key)
    return os.path.isfile(f) and os.path.getsize(f) == MODELS[key][1]


def sha256_file(path, cancel=None):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            if cancel and cancel():
                raise TranscriptError("Cancelled")
            h.update(b)
    return h.hexdigest()


def download_model(key, settings=None, cancel=None, progress=None):
    """Fetch the model once; refuse it unless size and SHA-256 match the pinned values."""
    from .engine import build_opener
    name, size, sha, _ = MODELS[key]
    dest = model_file(key)
    if model_ready(key):
        return dest
    url = MODEL_BASE + name
    if REQUIRE_HTTPS and not url.startswith("https://"):
        raise TranscriptError("The speech model must come over HTTPS")
    os.makedirs(MODEL_DIR, exist_ok=True)
    part = dest + ".part"
    opener = build_opener(dict(settings or {}, block_downgrade_redirects=True))
    h = hashlib.sha256()
    got = 0
    try:
        with opener.open(url, timeout=30) as r, open(part, "wb") as f:
            final = r.geturl()
            if REQUIRE_HTTPS and urllib.parse.urlsplit(final).scheme != "https":
                raise TranscriptError("The speech model was redirected away from HTTPS")
            while True:
                if cancel and cancel():
                    raise TranscriptError("Cancelled")
                b = r.read(1 << 18)
                if not b:
                    break
                got += len(b)
                if got > size:
                    raise TranscriptError("The speech model is larger than expected — refused")
                h.update(b)
                f.write(b)
                if progress:
                    progress(got / size)
        if got != size or h.hexdigest() != sha:
            raise TranscriptError("The speech model failed its checksum — refused. "
                                  "Try again later.")
        os.replace(part, dest)
        log.info("speech model %s verified (%s)", name, sha[:12])
        return dest
    except TranscriptError:
        raise
    except Exception as e:
        raise TranscriptError(f"Couldn't download the speech model: {e}") from e
    finally:
        if os.path.exists(part):
            try:
                os.remove(part)
            except OSError:
                pass


# ------------------------------------------------------------------------------ transcribing
def _ts(s):
    """'00:01:02,500' or '00:01:02.500' -> milliseconds."""
    m = re.match(r"(\d+):(\d+):(\d+)[,.](\d+)", s.strip())
    if not m:
        return 0
    h, mi, se, ms = (int(x) for x in m.groups())
    return ((h * 60 + mi) * 60 + se) * 1000 + ms


def parse_json(raw):
    data = json.loads(raw.decode("utf-8", "replace"))
    segs = []
    for item in data.get("transcription") or []:
        off = item.get("offsets") or {}
        stamps = item.get("timestamps") or {}
        a = off.get("from") if isinstance(off.get("from"), int) else _ts(stamps.get("from", ""))
        b = off.get("to") if isinstance(off.get("to"), int) else _ts(stamps.get("to", ""))
        text = " ".join(str(item.get("text") or "").split())
        if text and not re.fullmatch(r"\[.*\]|\(.*\)", text):    # drop "[Music]" etc.
            segs.append((a, b, text))
    lang = ((data.get("result") or {}).get("language") or
            (data.get("params") or {}).get("language") or "")
    return segs, lang


def parse_srt(raw):
    segs = []
    for block in re.split(r"\r?\n\r?\n", raw.decode("utf-8", "replace")):
        lines = block.strip().splitlines()
        for i, ln in enumerate(lines):
            m = re.match(r"\s*(\S+)\s*-->\s*(\S+)", ln)
            if m:
                text = " ".join(" ".join(lines[i + 1:]).split())
                if text:
                    segs.append((_ts(m.group(1)), _ts(m.group(2)), text))
                break
    return segs, ""


def transcribe(media, ffmpeg, whisper, model, language="auto", cancel=None, progress=None,
               threads=None):
    """Returns (segments, language). segments = [(start_ms, end_ms, text)]."""
    if not ffmpeg:
        raise TranscriptError("ffmpeg is needed to read the audio")
    if not whisper:
        raise TranscriptError("The speech engine (whisper) isn't installed")
    media = os.path.abspath(media)
    if not os.path.isfile(media):
        raise TranscriptError("The file is gone")
    language = language if language in LANGUAGES else "auto"
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    work = tempfile.mkdtemp(prefix="pydm-tr-")
    try:
        wav = os.path.join(work, "audio.wav")
        p = subprocess.Popen([ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                              "-i", media, "-vn", "-ac", "1", "-ar", "16000",
                              "-c:a", "pcm_s16le", wav],
                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                             creationflags=flags)
        while p.poll() is None:
            if cancel and cancel():
                p.kill()
                raise TranscriptError("Cancelled")
            time.sleep(0.2)
        err = p.stderr.read().decode("utf-8", "replace")
        if p.returncode != 0 or not os.path.isfile(wav) or os.path.getsize(wav) < 1000:
            raise TranscriptError("This file has no audio PyDM can read" +
                                  (f": {err.strip()[-200:]}" if err.strip() else ""))
        out = os.path.join(work, "out")
        threads = threads or max(1, min(8, (os.cpu_count() or 4) - 1))
        cmd = [whisper, "-m", os.path.abspath(model), "-f", wav, "-l", language,
               "-t", str(threads), "-oj", "-osrt", "-of", out, "-pp"]
        p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                             creationflags=flags)
        tail = []

        def read_err():
            for line in iter(p.stderr.readline, b""):
                s = line.decode("utf-8", "replace")
                m = re.search(r"progress\s*=\s*(\d+)\s*%", s)
                if m and progress:
                    progress(int(m.group(1)) / 100)
                tail.append(s)
                del tail[:-20]
        t = threading.Thread(target=read_err, daemon=True)
        t.start()
        while p.poll() is None:
            if cancel and cancel():
                p.kill()
                raise TranscriptError("Cancelled")
            time.sleep(0.2)
        t.join(5)
        if p.returncode != 0:
            raise TranscriptError("The speech engine failed: " + "".join(tail)[-300:].strip())
        segs, lang = [], ""
        if os.path.isfile(out + ".json"):
            try:
                with open(out + ".json", "rb") as f:
                    segs, lang = parse_json(f.read())
            except ValueError:
                segs = []
        if not segs and os.path.isfile(out + ".srt"):
            with open(out + ".srt", "rb") as f:
                segs, _ = parse_srt(f.read())
        if progress:
            progress(1.0)
        return segs, lang or (language if language != "auto" else "")
    finally:
        shutil.rmtree(work, ignore_errors=True)


def to_srt(segs):
    def f(ms):
        return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"
    return "\n".join(f"{i}\n{f(a)} --> {f(b)}\n{t}\n" for i, (a, b, t) in enumerate(segs, 1))


# ------------------------------------------------------------------------------ the index
def fts_query(q):
    """User text -> a safe FTS5 query. Words only, each quoted; "quotes" make a phrase."""
    q = (q or "").strip()
    words = re.findall(r"\w+", q, re.UNICODE)[:16]
    if not words:
        return None
    if len(words) > 1 and q.startswith('"') and q.endswith('"'):
        return '"' + " ".join(words) + '"'
    parts = [f'"{w}"' for w in words]
    parts[-1] += "*"                       # the last word may still be being typed
    return " ".join(parts)


def norm(path):
    return os.path.normcase(os.path.abspath(path))


class TranscriptIndex:
    def __init__(self, path=DB_FILE):
        self.path = path
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("""CREATE TABLE IF NOT EXISTS videos(
            id INTEGER PRIMARY KEY, path TEXT UNIQUE, name TEXT, size INTEGER, mtime REAL,
            duration INTEGER, lang TEXT, model TEXT, added REAL)""")
        try:
            self.db.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS seg USING fts5(
                text, video_id UNINDEXED, start UNINDEXED, end UNINDEXED,
                tokenize='porter unicode61 remove_diacritics 2')""")
            self.fts = True
        except sqlite3.OperationalError:            # very old SQLite: plain table + LIKE
            self.db.execute("""CREATE TABLE IF NOT EXISTS seg(
                text TEXT, video_id INTEGER, start INTEGER, end INTEGER)""")
            self.fts = False
        self.db.commit()

    def close(self):
        with self.lock:
            self.db.close()

    def add(self, path, segs, lang="", model=""):
        st = os.stat(path)
        key = norm(path)
        with self.lock, self.db:
            row = self.db.execute("SELECT id FROM videos WHERE path=?", (key,)).fetchone()
            if row:
                self.db.execute("DELETE FROM seg WHERE video_id=?", (row[0],))
                self.db.execute("DELETE FROM videos WHERE id=?", (row[0],))
            cur = self.db.execute(
                "INSERT INTO videos(path,name,size,mtime,duration,lang,model,added) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (key, os.path.basename(path), st.st_size, st.st_mtime,
                 max((b for _, b, _ in segs), default=0), lang, model, time.time()))
            vid = cur.lastrowid
            self.db.executemany("INSERT INTO seg(text,video_id,start,end) VALUES(?,?,?,?)",
                                [(t, vid, a, b) for a, b, t in segs])
        return vid

    def has(self, path):
        """Indexed and unchanged since."""
        with self.lock:
            row = self.db.execute("SELECT size, mtime FROM videos WHERE path=?",
                                  (norm(path),)).fetchone()
        if not row or not os.path.exists(path):
            return False
        st = os.stat(path)
        return row[0] == st.st_size and abs(row[1] - st.st_mtime) < 2

    def remove(self, path):
        with self.lock, self.db:
            row = self.db.execute("SELECT id FROM videos WHERE path=?", (norm(path),)).fetchone()
            if row:
                self.db.execute("DELETE FROM seg WHERE video_id=?", (row[0],))
                self.db.execute("DELETE FROM videos WHERE id=?", (row[0],))

    def videos(self):
        with self.lock:
            return self.db.execute("SELECT id, path, name, duration, lang, added FROM videos "
                                   "ORDER BY added DESC").fetchall()

    def segments(self, path):
        with self.lock:
            return self.db.execute(
                "SELECT s.start, s.end, s.text FROM seg s JOIN videos v ON v.id = s.video_id "
                "WHERE v.path=? ORDER BY s.start", (norm(path),)).fetchall()

    def search(self, q, limit=200):
        """[(path, name, start_ms, end_ms, snippet)] — snippet marks matches HL_START/HL_END."""
        if self.fts:
            fq = fts_query(q)
            if not fq:
                return []
            sql = ("SELECT v.path, v.name, s.start, s.end, "
                   "snippet(seg, 0, ?, ?, '…', 14) FROM seg s JOIN videos v ON v.id = s.video_id "
                   "WHERE seg MATCH ? ORDER BY bm25(seg) LIMIT ?")
            args = (HL_START, HL_END, fq, limit)
        else:
            words = re.findall(r"\w+", q or "", re.UNICODE)[:8]
            if not words:
                return []
            esc = [w.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") for w in words]
            sql = ("SELECT v.path, v.name, s.start, s.end, s.text FROM seg s "
                   "JOIN videos v ON v.id = s.video_id WHERE " +
                   " AND ".join("s.text LIKE ? ESCAPE '\\'" for _ in esc) + " LIMIT ?")
            args = tuple(f"%{w}%" for w in esc) + (limit,)
        with self.lock:
            try:
                return self.db.execute(sql, args).fetchall()
            except sqlite3.OperationalError as e:
                log.warning("transcript search failed: %s", e)
                return []


# ------------------------------------------------------------------------------ the queue
class Job:
    def __init__(self, path):
        self.path = path
        self.name = os.path.basename(path)
        self.state = "Waiting"          # Waiting, Downloading model, Reading audio, Listening,
        self.progress = 0.0             # Done, Failed, Cancelled
        self.error = ""
        self.cancelled = False
        self.found = 0

    @property
    def done(self):
        return self.state in ("Done", "Failed", "Cancelled")


class Transcriber:
    """One video at a time in the background: speech recognition uses all CPU cores."""

    def __init__(self, settings_fn, ffmpeg_fn, index=None):
        self.settings_fn = settings_fn
        self.ffmpeg_fn = ffmpeg_fn
        self._index = index
        self.jobs = []
        self.lock = threading.Lock()
        self.cv = threading.Condition(self.lock)
        self.thread = None
        self.finished = []              # jobs finished since the UI last looked

    @property
    def index(self):
        if self._index is None:
            self._index = TranscriptIndex()
        return self._index

    def add(self, path, force=False):
        if not can_transcribe(path) or not os.path.isfile(path):
            return None
        with self.lock:
            for j in self.jobs:
                if norm(j.path) == norm(path) and not j.done:
                    return j
        if not force and self.index.has(path):
            return None
        j = Job(os.path.abspath(path))
        with self.cv:
            self.jobs.append(j)
            del self.jobs[:-200]
            if self.thread is None:
                self.thread = threading.Thread(target=self._run, name="transcribe", daemon=True)
                self.thread.start()
            self.cv.notify()
        return j

    def cancel(self, job):
        job.cancelled = True
        if job.state == "Waiting":
            job.state = "Cancelled"

    def busy(self):
        return any(not j.done for j in self.jobs)

    def pop_finished(self):
        with self.lock:
            out, self.finished = self.finished, []
        return out

    def _next(self):
        with self.cv:
            for _ in range(2):
                for j in self.jobs:
                    if j.state == "Waiting":
                        return j
                self.cv.wait(30)
            self.thread = None                  # idle: end; add() starts a new one
        return None

    def _run(self):
        while True:
            j = self._next()
            if j is None:
                return
            self._do(j)
            with self.lock:
                self.finished.append(j)

    def _do(self, j):
        s = self.settings_fn() or {}
        key = s.get("transcribe_model") if s.get("transcribe_model") in MODELS else "base"

        def cancel():
            return j.cancelled
        try:
            if not model_ready(key):
                j.state = "Downloading model"
                download_model(key, s, cancel,
                               lambda f: setattr(j, "progress", f))
            j.state, j.progress = "Reading audio", 0.0
            whisper = whisper_path(s)

            def prog(f):
                j.state, j.progress = "Listening", f
            segs, lang = transcribe(j.path, self.ffmpeg_fn(), whisper, model_file(key),
                                    s.get("transcribe_language", "auto"), cancel, prog)
            self.index.add(j.path, segs, lang, key)
            j.found = len(segs)
            j.state, j.progress = "Done", 1.0
            log.info("transcribed %s: %d lines (%s)", j.name, len(segs), lang or "?")
        except TranscriptError as e:
            j.state = "Cancelled" if j.cancelled else "Failed"
            j.error = str(e)
        except Exception as e:
            log.exception("transcribe failed")
            j.state, j.error = "Failed", str(e)
