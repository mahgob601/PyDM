"""Windows: open magnet links and .torrent files with PyDM (per user, no admin rights).

Whatever handled them before is remembered and put back when you turn this off.
"""
import json
import os
import sys

from .util import APP_DIR

SAVED = os.path.join(APP_DIR, "assoc-before.json")
KEYS = {"magnet": r"Software\Classes\magnet",
        "torrent": r"Software\Classes\.torrent"}
PROGID = r"Software\Classes\PyDM.Torrent"


def supported():
    return sys.platform.startswith("win") and getattr(sys, "frozen", False)


def _command():
    return f'"{sys.executable}" --open "%1"'


def _read(winreg, path, name=""):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as k:
            return winreg.QueryValueEx(k, name)[0]
    except OSError:
        return None


def _write(winreg, path, name, value):
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, path) as k:
        winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)


def is_registered():
    if not supported():
        return False
    import winreg
    cmd = _read(winreg, KEYS["magnet"] + r"\shell\open\command")
    return bool(cmd) and os.path.normcase(sys.executable) in os.path.normcase(cmd)


def register():
    import winreg
    before = {"magnet_cmd": _read(winreg, KEYS["magnet"] + r"\shell\open\command"),
              "torrent_progid": _read(winreg, KEYS["torrent"])}
    if not os.path.exists(SAVED):
        with open(SAVED, "w", encoding="utf-8") as f:
            json.dump(before, f)
    _write(winreg, KEYS["magnet"], "", "URL:Magnet link")
    _write(winreg, KEYS["magnet"], "URL Protocol", "")
    _write(winreg, KEYS["magnet"] + r"\shell\open\command", "", _command())
    _write(winreg, PROGID, "", "Torrent file")
    _write(winreg, PROGID + r"\shell\open\command", "", _command())
    _write(winreg, KEYS["torrent"], "", "PyDM.Torrent")
    _notify()


def unregister():
    import winreg
    try:
        with open(SAVED, encoding="utf-8") as f:
            before = json.load(f)
    except (OSError, ValueError):
        before = {}
    if before.get("magnet_cmd"):
        _write(winreg, KEYS["magnet"] + r"\shell\open\command", "", before["magnet_cmd"])
    else:
        _delete_tree(winreg, KEYS["magnet"])
    if before.get("torrent_progid"):
        _write(winreg, KEYS["torrent"], "", before["torrent_progid"])
    elif _read(winreg, KEYS["torrent"]) == "PyDM.Torrent":
        _delete_tree(winreg, KEYS["torrent"])
    _delete_tree(winreg, PROGID)
    try:
        os.remove(SAVED)
    except OSError:
        pass
    _notify()


def _delete_tree(winreg, path):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_ALL_ACCESS) as k:
            while True:
                try:
                    sub = winreg.EnumKey(k, 0)
                except OSError:
                    break
                _delete_tree(winreg, path + "\\" + sub)
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
    except OSError:
        pass


def _notify():
    try:
        import ctypes
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)   # assoc changed
    except Exception:  # noqa: BLE001
        pass
