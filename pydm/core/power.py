"""Keep the computer awake while downloads are running."""
import os
import shutil
import subprocess
import sys


class SleepInhibitor:
    def __init__(self):
        self.active = False
        self.proc = None

    def set(self, on):
        on = bool(on)
        if on == self.active:
            return
        self.active = on
        try:
            if sys.platform.startswith("win"):
                import ctypes
                ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
                ctypes.windll.kernel32.SetThreadExecutionState(
                    ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0))
            elif on:
                if sys.platform == "darwin" and shutil.which("caffeinate"):
                    cmd = ["caffeinate", "-i", "-w", str(os.getpid())]
                elif shutil.which("systemd-inhibit"):
                    cmd = ["systemd-inhibit", "--what=sleep:idle", "--who=PyDM",
                           "--why=Downloading files", "--mode=block", "sleep", "infinity"]
                else:
                    return
                self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL)
            elif self.proc:
                self.proc.terminate()
                self.proc = None
        except Exception:  # noqa: BLE001 — never let power management break downloads
            self.proc = None


# --------------------------------------------------------------------------- wake to download
"""Wake the PC from sleep for the scheduled start, then put it back to sleep when the queue
is done — but only if nobody has touched the PC since it woke (someone at the keyboard keeps
it awake). Windows only: a waitable timer with fResume=True (the "wake timer"), which works
when the power plan allows wake timers ("Allow wake timers" = Enable)."""
import datetime as _dt
import re as _re
import threading as _th
import time as _time

WAKE_EARLY = 45            # seconds before the start time, so Wi-Fi is up when the queue starts
SLEEP_GRACE = 90           # seconds of "going back to sleep" notice (any input cancels it)
_RTCWAKE = ["powercfg", "/q", "SCHEME_CURRENT", "SUB_SLEEP", "RTCWAKE"]
WAKE_STATES = {0: "off", 1: "on", 2: "important only"}


def is_windows():
    return sys.platform.startswith("win")


def next_occurrence(hhmm, now=None):
    """Next datetime at HH:MM (later today, else tomorrow)."""
    now = now or _dt.datetime.now()
    h, m = (int(x) for x in hhmm.split(":"))
    at = now.replace(hour=h, minute=m, second=0, microsecond=0)
    return at if at > now else at + _dt.timedelta(days=1)


def parse_wake_setting(text):
    """powercfg output → {"ac": 0|1|2, "dc": 0|1|2} (None where it isn't listed)."""
    out = {"ac": None, "dc": None}
    for key, label in (("ac", "AC"), ("dc", "DC")):
        m = _re.search(rf"Current {label} Power Setting Index:\s*0x([0-9a-fA-F]+)", text or "")
        if m:
            out[key] = int(m.group(1), 16)
    return out


def wake_timers_state():
    """Whether Windows lets timers wake the PC, on mains (ac) and on battery (dc)."""
    if not is_windows():
        return {"ac": None, "dc": None}
    try:
        r = subprocess.run(_RTCWAKE, capture_output=True, text=True, timeout=10,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return parse_wake_setting(r.stdout)
    except (OSError, subprocess.SubprocessError):
        return {"ac": None, "dc": None}


def allow_wake_timers():
    """Turn on 'Allow wake timers' for the active power plan (one admin prompt)."""
    if not is_windows():
        return False
    import ctypes
    cmd = ("/c powercfg /setacvalueindex SCHEME_CURRENT SUB_SLEEP RTCWAKE 1 & "
           "powercfg /setdcvalueindex SCHEME_CURRENT SUB_SLEEP RTCWAKE 1 & "
           "powercfg /setactive SCHEME_CURRENT")
    return ctypes.windll.shell32.ShellExecuteW(None, "runas", "cmd.exe", cmd, None, 0) > 32


def idle_seconds():
    """Seconds since the last keyboard/mouse input (Windows), else None."""
    if not is_windows():
        return None
    import ctypes
    from ctypes import wintypes

    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]
    li = LASTINPUTINFO()
    li.cbSize = ctypes.sizeof(li)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(li)):
        return None
    return (ctypes.windll.kernel32.GetTickCount() - li.dwTime) / 1000.0


def go_to_sleep():
    """Put the PC to sleep (not hibernate)."""
    if not is_windows():
        return False
    import ctypes
    return bool(ctypes.windll.powrprof.SetSuspendState(False, False, False))


class WakeTimer:
    """One Windows wake timer. arm(datetime) / cancel(). Harmless elsewhere (returns False)."""

    def __init__(self):
        self.handle = None
        self.armed_for = None
        self.lock = _th.Lock()

    def arm(self, when):
        if not is_windows():
            return False
        import ctypes
        k32 = ctypes.windll.kernel32
        with self.lock:
            if self.handle is None:
                self.handle = k32.CreateWaitableTimerW(None, True, None)
                if not self.handle:
                    return False
            # absolute due time: 100 ns ticks since 1601-01-01 UTC
            ts = when.timestamp()
            due = ctypes.c_longlong(int((ts + 11644473600) * 10_000_000))
            ok = bool(k32.SetWaitableTimer(ctypes.c_void_p(self.handle), ctypes.byref(due), 0,
                                           None, None, True))
            self.armed_for = when if ok else None
            return ok

    def cancel(self):
        if not is_windows() or self.handle is None:
            return
        import ctypes
        with self.lock:
            ctypes.windll.kernel32.CancelWaitableTimer(ctypes.c_void_p(self.handle))
            self.armed_for = None


class WakeScheduler:
    """Keeps the wake timer armed for the next scheduled start and decides when to sleep again.

    tick() is called every second with the manager's state. `woke` becomes True when the PC
    comes back from sleep within a few minutes of the armed time (the clock jumped: the
    process was suspended). After the queue finishes in such a session, and only if there has
    been no keyboard/mouse input since the wake, it asks to sleep (after a notice period)."""

    def __init__(self, timer=None, clock=_time.time, idle=idle_seconds, sleeper=go_to_sleep):
        self.timer = timer or WakeTimer()
        self.clock, self.idle, self.sleeper = clock, idle, sleeper
        self.woke = False
        self.woke_at = None
        self.sleep_at = None            # when the "going back to sleep" notice runs out
        self._last_tick = clock()
        self._cfg = None

    def configure(self, enabled, start_hhmm, now=None):
        cfg = (enabled, start_hhmm)
        if cfg == self._cfg and (not enabled or self.timer.armed_for):
            return self.timer.armed_for
        self._cfg = cfg
        if not enabled:
            self.timer.cancel()
            return None
        when = next_occurrence(start_hhmm, now) - _dt.timedelta(seconds=WAKE_EARLY)
        if when <= (now or _dt.datetime.now()):
            when = next_occurrence(start_hhmm, now) + _dt.timedelta(days=1) - \
                _dt.timedelta(seconds=WAKE_EARLY)
        return when if self.timer.arm(when) else None

    def tick(self, busy, sleep_after=True, now=None):
        """busy: downloads running or queued. Returns 'notice' while counting down to sleep,
        'sleep' when it just asked Windows to sleep, else None."""
        t = self.clock()
        gap, self._last_tick = t - self._last_tick, t
        armed = self.timer.armed_for
        if gap > 20 and armed is not None:           # we were asleep: did our timer wake us?
            if abs(t - armed.timestamp()) < 600:
                self.woke, self.woke_at = True, armed.timestamp()
                self.sleep_at = None
                self._cfg = None                     # re-arm for tomorrow on next configure
        if not (self.woke and sleep_after):
            return None
        idle = self.idle()
        since_wake = t - (self.woke_at or t)
        if idle is not None and idle < since_wake - 5:
            self.woke = False                        # someone is using the PC: stay awake
            self.sleep_at = None
            return None
        if busy:
            self.sleep_at = None
            return None
        if self.sleep_at is None:
            self.sleep_at = t + SLEEP_GRACE
            return "notice"
        if t >= self.sleep_at:
            self.woke, self.sleep_at = False, None
            self.sleeper()
            return "sleep"
        return "notice"
