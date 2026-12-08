"""Dialogs: new download, batch, settings, pairing, confirmation."""
import os
import re
import shutil
import sys
import threading

from PySide6.QtCore import QObject, Qt, QTime, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import (QCheckBox, QMessageBox, QDoubleSpinBox, QApplication, QComboBox, QDialog, QFileDialog, QFrame, QGridLayout,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QPlainTextEdit, QPushButton, QScrollArea, QSpinBox,
                               QStackedWidget, QTimeEdit, QVBoxLayout, QWidget)

from ..core import security
from ..core.engine import DEFAULT_SETTINGS, parse_headers, probe_url
from ..core import inbox, media, notify, remote, updater
from ..core.log import diagnostics, log_dir
from ..core.util import (category_for, describe_error, expand_pattern, human_size,
                         is_http_url, open_path)


def is_download_url(u):
    return is_http_url(u) or (u or "").strip().lower().startswith(("ftp://", "ftps://"))


def qr_pixmap(text, size=180):
    try:
        import qrcode
    except ImportError:
        return None
    qr = qrcode.QRCode(border=2, error_correction=qrcode.constants.ERROR_CORRECT_M)
    qr.add_data(text)
    qr.make(fit=True)
    mat = qr.get_matrix()
    n = len(mat)
    pm = QPixmap(size, size)
    pm.fill(QColor("white"))
    p = QPainter(pm)
    cell = size / n
    for y, row in enumerate(mat):
        for x, on in enumerate(row):
            if on:
                p.fillRect(int(x * cell), int(y * cell), int(cell + 1), int(cell + 1),
                           QColor("black"))
    p.end()
    return pm


DAY_PRESETS = [("Every day", list(range(7))), ("Weekdays", [0, 1, 2, 3, 4]),
               ("Weekends", [5, 6])] + [(n, [i]) for i, n in enumerate(
                   ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"])]
from .theme import C, LEVEL_COLORS, icon, pixmap
from .widgets import Banner, Toggle, tile_pixmap

HASH_LEN = {"md5": 32, "sha1": 40, "sha256": 64, "sha512": 128}


def field_label(text):
    lab = QLabel(text)
    lab.setObjectName("FieldLabel")
    lab.setWordWrap(True)          # wider Windows fonts must wrap, not push the page sideways
    return lab


def hint(text):
    lab = QLabel(text)
    lab.setObjectName("Faint")
    lab.setWordWrap(True)
    return lab


def button(text, kind=None, icon_name=None, color=None):
    b = QPushButton(text)
    if kind:
        b.setObjectName(kind)
    if icon_name:
        b.setIcon(icon(icon_name, color or ("white" if kind == "Primary" else C["text"]), 16))
    b.setCursor(Qt.PointingHandCursor)
    return b


class Dialog(QDialog):
    def __init__(self, parent, title, subtitle="", icon_name=None, icon_color=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.root = QVBoxLayout(self)
        self.root.setContentsMargins(24, 22, 24, 20)
        self.root.setSpacing(14)
        head = QHBoxLayout()
        head.setSpacing(14)
        if icon_name:
            ic = QLabel()
            ic.setFixedSize(40, 40)
            ic.setAlignment(Qt.AlignCenter)
            col = icon_color or C["accent"]
            ic.setPixmap(pixmap(icon_name, col, 20))
            from PySide6.QtGui import QColor
            q = QColor(col)
            ic.setStyleSheet(f"background: rgba({q.red()},{q.green()},{q.blue()},0.15);"
                             f" border-radius: 11px;")
            head.addWidget(ic)
        col = QVBoxLayout()
        col.setSpacing(2)
        t = QLabel(title)
        t.setObjectName("Title")
        t.setStyleSheet("font-size: 18px;")
        col.addWidget(t)
        self.subtitle = QLabel(subtitle)
        self.subtitle.setObjectName("Muted")
        self.subtitle.setWordWrap(True)
        self.subtitle.setVisible(bool(subtitle))
        col.addWidget(self.subtitle)
        head.addLayout(col, 1)
        self.root.addLayout(head)

    def add_buttons(self, *buttons):
        row = QHBoxLayout()
        row.setContentsMargins(0, 6, 0, 0)
        row.addStretch()
        for b in buttons:
            row.addWidget(b)
        self.root.addLayout(row)


# --------------------------------------------------------------------------- confirm
class ConfirmDialog(Dialog):
    def __init__(self, parent, title, text, level="caution", findings=None, ok_text="Continue",
                 cancel_text="Cancel", danger=False, checkbox=None):
        icon_name = {"danger": "shield-alert", "caution": "alert"}.get(level, "check-circle")
        super().__init__(parent, title, text, icon_name, LEVEL_COLORS.get(level, C["info"]))
        self.setMinimumWidth(500)
        for f in findings or []:
            self.root.addWidget(Banner(f["level"], f["text"]))
        self.check = None
        if checkbox:
            self.check = Toggle(checkbox)
            self.root.addWidget(self.check)
        cancel = button(cancel_text, "Ghost")
        cancel.clicked.connect(self.reject)
        ok = button(ok_text, "Danger" if danger else "Primary")
        ok.clicked.connect(self.accept)
        (cancel if danger else ok).setDefault(True)
        self.add_buttons(cancel, ok)

    @classmethod
    def ask(cls, parent, *a, **kw):
        dlg = cls(parent, *a, **kw)
        ok = dlg.exec() == QDialog.Accepted
        return (ok, dlg.check.isChecked()) if dlg.check else ok


class PairingDialog(Dialog):
    def __init__(self, parent, origin):
        super().__init__(parent, "Allow browser extension?",
                         "An extension wants permission to send downloads to PyDM.",
                         "globe", C["accent2"])
        self.setMinimumWidth(500)
        box = QLineEdit(origin)
        box.setReadOnly(True)
        self.root.addWidget(field_label("EXTENSION ID"))
        self.root.addWidget(box)
        self.root.addWidget(Banner("caution", "Only allow this if you just installed the PyDM "
                                              "extension yourself. You can revoke access any "
                                              "time in Settings → Browser."))
        deny = button("Deny", "Ghost")
        deny.clicked.connect(self.reject)
        allow = button("Allow", "Primary", "check")
        allow.clicked.connect(self.accept)
        self.add_buttons(deny, allow)


class SendToPhoneDialog(Dialog):
    """QR code for one finished file: scan it and the phone's browser downloads it."""

    def __init__(self, win, d):
        super().__init__(win, "Send to phone", d.filename, "phone", C["success"])
        self.win, self.d = win, d
        self.setMinimumWidth(520)
        self.holder = QVBoxLayout()
        self.root.addLayout(self.holder)
        self.body_w = None
        close = button("Done", "Primary")
        close.clicked.connect(self.accept)
        self.add_buttons(close)
        self._fill()

    def _fill(self):
        if self.body_w is not None:                  # rebuild from scratch: no leftovers
            self.holder.removeWidget(self.body_w)
            self.body_w.hide()
            self.body_w.deleteLater()
        self.body_w = QWidget()
        self.body = QVBoxLayout(self.body_w)
        self.body.setContentsMargins(0, 0, 0, 0)
        self.holder.addWidget(self.body_w)
        QTimer.singleShot(0, self.adjustSize)
        srv = self.win.remote_srv
        s = self.win.m.settings
        if srv is None or not s["remote_lan"]:
            self.body.addWidget(Banner("info", "Phone access is off. Turn it on to send files "
                                               "to phones on your Wi-Fi (the same switch as the "
                                               "phone remote)."))
            on = button("Turn on phone access", "Primary", "phone")
            on.clicked.connect(self._turn_on)
            self.body.addWidget(on, 0, Qt.AlignLeft)
            return
        link = srv.file_link(self.d, hours=24)
        row = QHBoxLayout()
        qr = QLabel()
        qr.setFixedSize(200, 200)
        pm = qr_pixmap(link, 200)
        if pm:
            qr.setPixmap(pm)
        else:
            qr.setText("Install 'qrcode'\nfor a QR code")
        row.addWidget(qr)
        col = QVBoxLayout()
        size = os.path.getsize(self.d.path) if self.d.path and os.path.exists(self.d.path) else 0
        col.addWidget(hint(f"Scan with your phone's camera ({human_size(size)}). It downloads "
                           "straight to the phone over your Wi-Fi — no app, no cloud, no data "
                           "plan used."))
        box = QLineEdit(link)
        box.setReadOnly(True)
        col.addWidget(box)
        cp = button("Copy link", "Ghost", "copy", C["muted"])
        cp.clicked.connect(lambda: QApplication.clipboard().setText(link))
        col.addWidget(cp, 0, Qt.AlignLeft)
        col.addWidget(hint("The link works for 24 hours, only on your Wi-Fi, and only for "
                           "this file."))
        if remote.firewall_needed() and not remote.firewall_rule_ok(int(s["remote_port"])):
            col.addWidget(Banner("caution", "Windows Firewall may block your phone."))
            fw = button("Allow through Windows Firewall", None, "shield")
            fw.clicked.connect(lambda: remote.request_firewall_rule(int(s["remote_port"])))
            col.addWidget(fw, 0, Qt.AlignLeft)
        col.addStretch()
        row.addLayout(col, 1)
        self.body.addLayout(row)

    def _turn_on(self):
        m = self.win.m
        new = {"remote_enabled": True, "remote_lan": True}
        if not m.settings["remote_token"]:
            new["remote_token"] = remote.new_token()
        m.update_settings(new)
        self.win.apply_remote()
        self._fill()


# --------------------------------------------------------------------------- new download
class _Probe(QObject):
    done = Signal(int, object)


class _TorrentHop:
    def _maybe_torrent(self, text):
        from ..core import torrent
        t = text.strip()
        if torrent.is_magnet(t) or (is_http_url(t) and torrent.looks_like_torrent_url(t)):
            self._to_torrent(t)

    def _to_torrent(self, src):
        win = self.parent()
        if not hasattr(win, "open_torrent"):
            return
        self.reject()
        QTimer.singleShot(0, lambda: win.open_torrent(src, self.referrer, self.cookies,
                                                      self.source))


class NewDownloadDialog(_TorrentHop, Dialog):
    def __init__(self, parent, manager, url="", referrer=None, cookies=None, filename=None,
                 source="manual", origin=None):
        sub = "Paste a link — PyDM checks it before downloading."
        if source == "browser":
            sub = "Sent from your browser" + (f" · {origin}" if origin else "")
        elif source == "clipboard":
            sub = "Link detected on your clipboard."
        super().__init__(parent, "New download", sub, "download")
        self.m = manager
        self.referrer, self.cookies, self.source = referrer, cookies, source
        self.info = None
        self.findings = []
        self._token = 0
        self.setMinimumWidth(640)
        s = manager.settings

        self.root.addWidget(field_label("ADDRESS"))
        row = QHBoxLayout()
        self.url = QLineEdit(url)
        self.url.setPlaceholderText("https://example.com/file.zip")
        self.url.setClearButtonEnabled(True)
        row.addWidget(self.url, 1)
        paste = button("Paste", None, "copy")
        paste.clicked.connect(lambda: self.url.setText(QApplication.clipboard().text().strip()))
        row.addWidget(paste)
        tor = button("Torrent file…", None, "magnet")
        tor.setToolTip("Open a .torrent file (Ctrl+O). Magnet links can be pasted above.")
        tor.clicked.connect(lambda: self._to_torrent(""))
        row.addWidget(tor)
        self.root.addLayout(row)

        card = QFrame()
        card.setObjectName("Panel")
        cl = QHBoxLayout(card)
        cl.setContentsMargins(14, 12, 14, 12)
        cl.setSpacing(14)
        self.tile = QLabel()
        self.tile.setFixedSize(44, 44)
        cl.addWidget(self.tile)
        col = QVBoxLayout()
        col.setSpacing(3)
        self.info_name = QLabel("—")
        self.info_name.setStyleSheet("font-weight: 650; font-size: 14px;")
        self.info_meta = QLabel("Enter a link to check it")
        self.info_meta.setObjectName("Muted")
        col.addWidget(self.info_name)
        col.addWidget(self.info_meta)
        cl.addLayout(col, 1)
        self.root.addWidget(card)

        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        grid.addWidget(field_label("FILE NAME"), 0, 0)
        self.name = QLineEdit(filename or "")
        self.name.setPlaceholderText("Detected automatically")
        grid.addWidget(self.name, 1, 0, 1, 3)
        grid.addWidget(field_label("SAVE TO"), 2, 0)
        self.auto = Toggle("Sort into a category folder automatically")
        self.auto.setChecked(True)
        grid.addWidget(self.auto, 3, 0, 1, 3)
        self.folder = QLineEdit(s["download_dir"])
        grid.addWidget(self.folder, 4, 0, 1, 2)
        browse = button("Browse", None, "folder")
        browse.clicked.connect(self._browse)
        grid.addWidget(browse, 4, 2)
        grid.setColumnStretch(0, 1)
        self.root.addLayout(grid)
        self.auto.toggled.connect(lambda on: (self.folder.setEnabled(not on),
                                              browse.setEnabled(not on)))
        self.folder.setEnabled(False)
        browse.setEnabled(False)

        self.adv_btn = button("Advanced options", "Ghost", "settings", C["muted"])
        self.adv_btn.setCheckable(True)
        self.root.addWidget(self.adv_btn, 0, Qt.AlignLeft)
        self.adv = QWidget()
        ag = QGridLayout(self.adv)
        ag.setContentsMargins(0, 0, 0, 0)
        ag.setHorizontalSpacing(12)
        ag.setVerticalSpacing(8)
        ag.addWidget(field_label("CONNECTIONS"), 0, 0)
        ag.addWidget(field_label("SPEED LIMIT (KB/s, 0 = none)"), 0, 1)
        self.conns = QComboBox()
        self.conns.addItem(f"Auto — up to {s['max_connections']} (fastest)", 0)
        for n in (1, 2, 4, 8, 12, 16, 24, 32, 48, 64):
            self.conns.addItem(f"{n} connection{'s' if n > 1 else ''}", n)
        if not s["auto_connections"]:
            idx = self.conns.findData(int(s["connections"]))
            self.conns.setCurrentIndex(max(0, idx))
        self.limit = QSpinBox()
        self.limit.setRange(0, 10_000_000)
        self.limit.setSingleStep(256)
        ag.addWidget(self.conns, 1, 0)
        ag.addWidget(self.limit, 1, 1)
        ag.addWidget(field_label("VERIFY CHECKSUM"), 2, 0, 1, 2)
        crow = QHBoxLayout()
        self.algo = QComboBox()
        self.algo.addItems(["None", "SHA-256", "SHA-512", "SHA-1", "MD5"])
        self.hash = QLineEdit()
        self.hash.setPlaceholderText("Paste the checksum published by the website")
        crow.addWidget(self.algo)
        crow.addWidget(self.hash, 1)
        ag.addLayout(crow, 3, 0, 1, 2)
        ag.addWidget(field_label("REFERRER"), 4, 0, 1, 2)
        self.ref = QLineEdit(referrer or "")
        ag.addWidget(self.ref, 5, 0, 1, 2)
        ag.addWidget(field_label("CUSTOM HEADERS (one per line, Name: value)"), 6, 0, 1, 2)
        self.headers = QPlainTextEdit()
        self.headers.setFixedHeight(64)
        self.headers.setPlaceholderText("Authorization: Bearer …")
        ag.addWidget(self.headers, 7, 0, 1, 2)
        ag.addWidget(hint("Authorization and Cookie headers are kept in memory only and never "
                          "saved to disk."), 8, 0, 1, 2)
        ag.addWidget(field_label("MIRRORS — same file on other servers (one per line)"), 9, 0, 1, 2)
        self.mirrors = QPlainTextEdit()
        self.mirrors.setFixedHeight(56)
        self.mirrors.setPlaceholderText("https://mirror2.example.com/file.zip")
        ag.addWidget(self.mirrors, 10, 0, 1, 2)
        ag.addWidget(hint("PyDM downloads from all mirrors at once. Each mirror is checked to "
                          "have the same file size; add a checksum to prove they're "
                          "identical."), 11, 0, 1, 2)
        self.stream = Toggle("Streaming order — download from the start so media can be "
                             "previewed early")
        ag.addWidget(self.stream, 12, 0, 1, 2)
        self.extract = Toggle("Extract the archive when finished (safely)")
        self.extract.setChecked(bool(s["extract_archives"]))
        ag.addWidget(self.extract, 13, 0, 1, 2)
        self.adv.setObjectName("Clear")
        self.adv_scroll = QScrollArea()
        self.adv_scroll.setWidgetResizable(True)
        self.adv_scroll.setWidget(self.adv)
        self.adv_scroll.viewport().setObjectName("Clear")
        self.adv_scroll.setFixedHeight(250)
        self.adv_scroll.setVisible(False)
        self.root.addWidget(self.adv_scroll)
        self.adv_btn.toggled.connect(self._toggle_adv)

        self.warn_box = QVBoxLayout()
        self.warn_box.setSpacing(8)
        self.root.addLayout(self.warn_box)

        cancel = button("Cancel", "Ghost")
        cancel.clicked.connect(self.reject)
        self.want_video = False
        self.video_btn = button("Video options", None, "film")
        self.video_btn.clicked.connect(self._to_video)
        later = button("Add to queue", None, "clock")
        later.clicked.connect(lambda: self._submit(False))
        self.start_btn = button("Start download", "Primary", "download")
        self.start_btn.clicked.connect(lambda: self._submit(True))
        self.start_btn.setDefault(True)
        self.add_buttons(cancel, self.video_btn, later, self.start_btn)

        self.probe = _Probe()
        self.probe.done.connect(self._probed)
        self.timer = QTimer(self, singleShot=True, interval=500)
        self.timer.timeout.connect(self._start_probe)
        self.url.textChanged.connect(lambda: self.timer.start())
        self.url.textChanged.connect(self._maybe_torrent)
        self.name.textChanged.connect(self._refresh_warnings)
        self._refresh_tile("Other")
        if url:
            self.timer.start(50)
        else:
            self.url.setFocus()

    def _to_video(self):
        from .extra import VideoDialog
        url = self.url.text().strip()
        self.reject()
        VideoDialog(self.parent(), self.m, url, cookies=self.cookies,
                    referrer=self.referrer, source=self.source).exec()

    def _toggle_adv(self, on):
        self.adv_scroll.setVisible(on)
        self.adjustSize()

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "Choose folder", self.folder.text())
        if d:
            self.folder.setText(d)

    def _refresh_tile(self, category):
        self.tile.setPixmap(tile_pixmap(category, 44))

    def _start_probe(self):
        url = self.url.text().strip()
        self._token += 1
        token = self._token
        self.info = None
        if not is_download_url(url):
            self.info_name.setText("—")
            self.info_meta.setText("Enter an http(s):// or ftp:// link" if url else
                                   "Enter a link to check it")
            self.findings = []
            self._refresh_warnings()
            return
        self.info_meta.setText("Checking link…")
        headers = {"User-Agent": self.m.settings["user_agent"], "Accept-Encoding": "identity"}
        if self.referrer:
            headers["Referer"] = self.referrer
        if self.cookies:
            headers["Cookie"] = self.cookies
        opener, timeout = self.m.opener, min(15, int(self.m.settings["timeout"]))

        def work():
            try:
                if url.lower().startswith(("ftp://", "ftps://")):
                    from ..core import ftp as ftpmod
                    from ..core.engine import ssl_context
                    info = ftpmod.probe(url, timeout, ssl_context())
                else:
                    info = probe_url(url, headers, opener, timeout)
                info["findings"] = security.pre_download_findings(info["raw_name"],
                                                                  info["final_url"])
            except Exception as e:  # noqa: BLE001
                info = {"error": describe_error(e),
                        "findings": security.pre_download_findings(
                            self.name.text() or url.rsplit("/", 1)[-1], url)}
            self.probe.done.emit(token, info)
        threading.Thread(target=work, daemon=True).start()

    def _probed(self, token, info):
        if token != self._token:
            return
        self.findings = info.get("findings", [])
        if "error" in info:
            self.info_name.setText("Couldn't check this link")
            self.info_meta.setText(info["error"] + " — you can still add it.")
            self.info = None
        else:
            self.info = info
            name = self.name.text().strip() or info["name"]
            self.info_name.setText(name)
            bits = [human_size(info["total"]) if info["total"] is not None else "Unknown size",
                    "Resumable · multi-connection" if info["resumable"] else
                    "Single connection · can't resume"]
            if info["final_url"].startswith("https://"):
                bits.append("Secure connection")
            self.info_meta.setText("   ·   ".join(bits))
            self._refresh_tile(category_for(name))
        self._refresh_warnings()

    def _refresh_warnings(self):
        while self.warn_box.count():
            w = self.warn_box.takeAt(0).widget()
            if w:
                w.deleteLater()
        items = list(self.findings)
        custom = self.name.text().strip()
        if custom:
            items = [f for f in items if "extension" not in f["text"] and "hidden" not in f["text"]]
            items += security.name_findings(custom)
        url = self.url.text().strip()
        dup = self.m.find_url(url) if url else None
        if dup:
            items.append({"level": "caution",
                          "text": f"This link is already in your list ({dup.status.lower()})."})
        elif url and self.m.history:
            old = self.m.history.find_url(url)
            if old:
                import time as _t
                items.append({"level": "caution", "text": "You already downloaded this on "
                              f"{_t.strftime('%b %d', _t.localtime(old['finished']))}: "
                              f"{old['path']}"})
        from .extra import looks_like_video
        if url and looks_like_video(url):
            self.want_video = True
            items.append({"level": "info", "text": "This looks like a video page or stream — "
                          "click “Video options” to choose the quality."})
        if self.info and self.info["total"]:
            folder = self.folder.text() if not self.auto.isChecked() else self.m.settings["download_dir"]
            try:
                free = shutil.disk_usage(folder if os.path.isdir(folder) else
                                         os.path.expanduser("~")).free
                if free < self.info["total"]:
                    items.append({"level": "danger", "text": "Not enough free disk space."})
            except OSError:
                pass
        for f in items:
            self.warn_box.addWidget(Banner(f["level"], f["text"]))
        self.adjustSize()

    def _submit(self, start):
        url = self.url.text().strip()
        if not is_download_url(url):
            self._error("Please enter a valid http(s):// or ftp:// link.")
            return
        try:
            headers = parse_headers(self.headers.toPlainText())
        except ValueError as e:
            self._error(str(e))
            return
        checksum = None
        if self.algo.currentIndex() > 0:
            algo = self.algo.currentText().lower().replace("-", "")
            value = re.sub(r"\s", "", self.hash.text()).lower()
            if not re.fullmatch(r"[0-9a-f]+", value or "x") or len(value) != HASH_LEN[algo]:
                self._error(f"A {self.algo.currentText()} checksum is {HASH_LEN[algo]} "
                            "hexadecimal characters.")
                return
            checksum = (algo, value)
        risky = [f for f in self.findings if f["level"] == "danger"]
        if risky and not ConfirmDialog.ask(
                self, "Download anyway?", "PyDM found serious warning signs for this file.",
                "danger", risky, "Download anyway", "Go back", danger=True):
            return
        mirrors = [u for u in self.mirrors.toPlainText().split() if u.strip()]
        bad = [u for u in mirrors if not is_download_url(u)]
        if bad:
            self._error(f"Not a valid mirror link: {bad[0]}")
            return
        name = self.name.text().strip() or None
        ref = self.ref.text().strip() or None
        n = self.conns.currentData()
        self.m.add(url, save_dir=None if self.auto.isChecked() else self.folder.text().strip(),
                   filename=name, referrer=ref if is_http_url(ref or "") else None,
                   cookies=self.cookies, start=start, source=self.source, checksum=checksum,
                   speed_limit_kbps=self.limit.value(), headers=headers,
                   connections=n or None, auto_tune=(n == 0), mirrors=mirrors,
                   sequential=self.stream.isChecked(), extract=self.extract.isChecked())
        self.accept()

    def _error(self, text):
        self.findings = [f for f in self.findings if not f.get("_err")]
        self.findings.append({"level": "danger", "text": text, "_err": True})
        self._refresh_warnings()


# --------------------------------------------------------------------------- batch
class BatchDialog(Dialog):
    def __init__(self, parent, manager, text=""):
        super().__init__(parent, "Batch download",
                         "Paste many links at once, or use a pattern like "
                         "https://site.com/photo[001-150].jpg", "layers")
        self.m = manager
        self.setMinimumWidth(640)
        self.edit = QPlainTextEdit(text)
        self.edit.setPlaceholderText("https://example.com/part1.zip\nhttps://example.com/"
                                     "part2.zip\nhttps://example.com/episode[01-12].mp4")
        self.edit.setMinimumHeight(200)
        self.root.addWidget(self.edit)
        self.count = QLabel()
        self.count.setObjectName("Muted")
        self.root.addWidget(self.count)
        self.auto = Toggle("Sort into category folders automatically")
        self.auto.setChecked(True)
        self.root.addWidget(self.auto)
        self.start = Toggle("Start downloading right away")
        self.start.setChecked(True)
        self.root.addWidget(self.start)
        cancel = button("Cancel", "Ghost")
        cancel.clicked.connect(self.reject)
        self.ok = button("Add downloads", "Primary", "plus")
        self.ok.clicked.connect(self._submit)
        self.add_buttons(cancel, self.ok)
        self.edit.textChanged.connect(self._update)
        self._update()

    def urls(self):
        out, seen = [], set()
        for line in self.edit.toPlainText().split():
            for u in expand_pattern(line.strip()):
                if is_download_url(u) and u not in seen:
                    seen.add(u)
                    out.append(u)
        return out

    def _update(self):
        urls = self.urls()
        dups = sum(1 for u in urls if self.m.find_url(u))
        self.count.setText(f"{len(urls)} link{'s' if len(urls) != 1 else ''} found"
                           + (f" · {dups} already in your list (skipped)" if dups else ""))
        self.ok.setEnabled(len(urls) - dups > 0)
        self.ok.setText(f"Add {len(urls) - dups} downloads" if len(urls) - dups > 0
                        else "Add downloads")

    def _submit(self):
        for u in self.urls():
            if not self.m.find_url(u):
                self.m.add(u, save_dir=None if self.auto.isChecked()
                           else self.m.settings["download_dir"],
                           start=self.start.isChecked(), source="batch")
        self.accept()


# --------------------------------------------------------------------------- settings
class SettingsDialog(QDialog):
    PAGES = [("General", "grid"), ("Speed", "zap"), ("Bandwidth", "gauge"),
             ("Network", "globe"), ("Automation", "refresh"), ("Security", "shield"),
             ("Video", "film"), ("Torrents", "magnet"), ("Scheduler", "calendar"),
             ("Browser", "link"),
             ("Remote & phone", "activity"), ("Updates", "download")]

    def __init__(self, parent, manager, bridge=None, bridge_error=None):
        super().__init__(parent)
        self.m, self.bridge = manager, bridge
        self.setWindowTitle("Settings")
        self.resize(920, 700)
        s = manager.settings
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.nav = QListWidget()
        self.nav.setObjectName("SettingsNav")
        self.nav.setFixedWidth(190)
        for name, ic in self.PAGES:
            self.nav.addItem(QListWidgetItem(icon(ic, C["muted"], 16), name))
        outer.addWidget(self.nav)
        right = QVBoxLayout()
        right.setContentsMargins(28, 24, 28, 20)
        self.stack = QStackedWidget()
        right.addWidget(self.stack, 1)
        btns = QHBoxLayout()
        btns.addStretch()
        cancel = button("Cancel", "Ghost")
        cancel.clicked.connect(self.reject)
        save = button("Save changes", "Primary", "check")
        save.clicked.connect(self._save)
        btns.addWidget(cancel)
        btns.addWidget(save)
        right.addLayout(btns)
        outer.addLayout(right, 1)
        self.nav.currentRowChanged.connect(self.stack.setCurrentIndex)

        # General
        p, lay = self._page("General", "Where files go and how the app behaves.")
        lay.addWidget(field_label("DOWNLOAD FOLDER"))
        row = QHBoxLayout()
        self.dir = QLineEdit(s["download_dir"])
        b = button("Browse", None, "folder")
        b.clicked.connect(lambda: self._pick(self.dir))
        row.addWidget(self.dir, 1)
        row.addWidget(b)
        lay.addLayout(row)
        self.cats = self._toggle(lay, "Sort files into category folders (Video, Music, …)",
                                 s["use_categories"])
        lay.addWidget(field_label("SIMULTANEOUS DOWNLOADS"))
        self.active = self._spin(1, 10, s["max_active"])
        lay.addWidget(self.active, 0, Qt.AlignLeft)
        self.tray = self._toggle(lay, "Keep running in the system tray when the window is "
                                      "closed", s["close_to_tray"])
        self.notify = self._toggle(lay, "Show notifications", s["notifications"])
        self.clip = self._toggle(lay, "Detect download links copied to the clipboard",
                                 s["monitor_clipboard"])
        self.hist = self._toggle(lay, "Keep download history and statistics",
                                 s["history_enabled"])
        lay.addStretch()

        # Speed
        p, lay = self._page("Speed", "How PyDM squeezes the most out of your connection.")
        self.auto = self._toggle(lay, "Auto-tune connections (recommended)",
                                 s["auto_connections"])
        lay.addWidget(hint("Starts with 8 connections and keeps doubling while the speed keeps "
                           "rising. Backs off and remembers the limit when a server pushes back."))
        g = QGridLayout()
        g.setHorizontalSpacing(16)
        g.setVerticalSpacing(8)
        g.addWidget(field_label("MAX PER DOWNLOAD"), 0, 0)
        g.addWidget(field_label("FIXED (AUTO-TUNE OFF)"), 0, 1)
        g.addWidget(field_label("TOTAL FOR ALL DOWNLOADS"), 0, 2)
        self.maxc = self._spin(1, 64, s["max_connections"])
        self.conns = self._spin(1, 64, s["connections"])
        self.budget = self._spin(8, 512, s["max_total_connections"], 8)
        g.addWidget(self.maxc, 1, 0)
        g.addWidget(self.conns, 1, 1)
        g.addWidget(self.budget, 1, 2)
        lay.addLayout(g)
        self.auto.toggled.connect(lambda on: self.conns.setEnabled(not on))
        self.conns.setEnabled(not s["auto_connections"])
        self.slow = self._toggle(lay, "Replace slow connections automatically",
                                 s["replace_slow_connections"])
        lay.addWidget(hint("A connection running far below the others is re-dialled — it often "
                           "lands on a faster server node. Free connections also take over work "
                           "from slow ones near the end of a download."))
        lay.addSpacing(6)
        self.multi = self._toggle(lay, "Use all my internet connections at once (Wi-Fi + "
                                       "Ethernet + phone hotspot)", s["multi_line"])
        self.lines_state = QLabel("")
        self.lines_state.setWordWrap(True)
        lay.addWidget(self.lines_state)
        lay.addWidget(hint("Connect a second line (an Ethernet cable plus Wi-Fi, or your phone's "
                           "hotspot by USB) and big downloads use both. Turns itself off while a "
                           "VPN or proxy is on, so nothing ever bypasses them."))
        self.multi.toggled.connect(self._lines_status)
        QTimer.singleShot(50, self._lines_status)
        lay.addWidget(field_label("GLOBAL SPEED LIMIT (KB/s, 0 = unlimited)"))
        self.limit = self._spin(0, 10_000_000, s["speed_limit_kbps"], 256)
        lay.addWidget(self.limit, 0, Qt.AlignLeft)
        learned = s.get("host_limits") or {}
        if learned:
            lay.addWidget(field_label("LEARNED SERVER LIMITS"))
            lay.addWidget(hint(", ".join(f"{h}: {n}" for h, n in list(learned.items())[:8])))
            self.reset_limits = button("Forget learned limits", "Ghost", "refresh", C["muted"])
            self.reset_limits.setCheckable(True)
            lay.addWidget(self.reset_limits, 0, Qt.AlignLeft)
        else:
            self.reset_limits = None
        lay.addStretch()

        # Bandwidth
        p, lay = self._page("Bandwidth", "Share your connection fairly — automatically.")
        lay.addWidget(field_label("SPEED RULES BY TIME"))
        lay.addWidget(hint("e.g. 500 KB/s on weekdays 09:00–17:00 while you work. The lowest "
                           "active limit wins."))
        self.rules_box = QVBoxLayout()
        self.rules_box.setSpacing(6)
        lay.addLayout(self.rules_box)
        self.rule_rows = []
        for r in s.get("speed_rules", []):
            self._add_rule(r)
        addr = button("Add rule", "Ghost", "plus", C["muted"])
        addr.clicked.connect(lambda: self._add_rule({"days": [0, 1, 2, 3, 4], "start": "09:00",
                                                     "end": "17:00", "kbps": 1024}))
        lay.addWidget(addr, 0, Qt.AlignLeft)
        self.yield_ = self._toggle(lay, "Slow down when other apps need the internet",
                                   s["yield_to_apps"])
        lay.addWidget(hint("PyDM watches your total network traffic and gives way when "
                           "something else (a video call, streaming, a game) starts using it."))
        self.quiet = self._toggle(lay, "Quiet mode while a game, full-screen app or "
                                       "presentation is running", s["quiet_when_fullscreen"])
        lay.addWidget(field_label("QUIET MODE SPEED (KB/s)"))
        self.quiet_kbps = self._spin(16, 1_000_000, s["quiet_kbps"], 128)
        lay.addWidget(self.quiet_kbps, 0, Qt.AlignLeft)
        if not sys.platform.startswith("win"):
            lay.addWidget(hint("Full-screen detection works on Windows."))
        lay.addStretch()

        # Network
        p, lay = self._page("Network", "Proxy and connection behaviour.")
        g = QGridLayout()
        g.setHorizontalSpacing(16)
        g.setVerticalSpacing(8)
        g.addWidget(field_label("TIMEOUT (seconds)"), 0, 0)
        g.addWidget(field_label("RETRIES PER CONNECTION"), 0, 1)
        self.timeout = self._spin(5, 300, s["timeout"])
        self.retries = self._spin(0, 50, s["max_retries"])
        g.addWidget(self.timeout, 1, 0)
        g.addWidget(self.retries, 1, 1)
        lay.addLayout(g)
        lay.addWidget(field_label("PROXY"))
        self.proxy = QLineEdit(s["proxy"])
        self.proxy.setPlaceholderText("Empty = system proxy · e.g. http://user:pass@127.0.0.1:8080")
        lay.addWidget(self.proxy)
        lay.addWidget(field_label("USER AGENT"))
        self.ua = QLineEdit(s["user_agent"])
        lay.addWidget(self.ua)
        lay.addStretch()

        # Automation
        p, lay = self._page("Automation", "Recover from problems and act on finished files.")
        self.retry = self._toggle(lay, "Automatically retry failed downloads",
                                  s["auto_retry"])
        lay.addWidget(hint("Network drops, timeouts and server errors are retried with growing "
                           "waits (10 s → 5 min). Your progress is always kept."))
        lay.addWidget(field_label("MAXIMUM AUTOMATIC RETRIES"))
        self.retry_limit = self._spin(1, 100, s["auto_retry_limit"])
        lay.addWidget(self.retry_limit, 0, Qt.AlignLeft)
        self.nosleep = self._toggle(lay, "Keep the computer awake while downloading",
                                    s["prevent_sleep"])
        self.extract_def = self._toggle(lay, "Extract archives when finished (zip, tar; 7z/rar "
                                             "with 7-Zip)", s["extract_archives"])
        self.del_archive = self._toggle(lay, "Delete the archive after extracting",
                                        s["delete_archive_after_extract"])
        lay.addWidget(hint("Extraction refuses unsafe archives: paths that escape the folder, "
                           "symlinks and zip bombs. Files flagged as threats are never "
                           "extracted."))
        lay.addWidget(field_label("RUN A COMMAND AFTER EACH DOWNLOAD (optional)"))
        self.post = QLineEdit(s["post_command"])
        self.post.setPlaceholderText('e.g.  "C:\\Tools\\import.exe" "{path}"')
        lay.addWidget(self.post)
        lay.addWidget(hint("Placeholders: {path} {folder} {name} {url}. Runs directly, never "
                           "through a shell, and never for files flagged as threats."))
        lay.addStretch()

        # Security
        p, lay = self._page("Security", "Protections applied before and after every download.")
        lay.addWidget(Banner("safe", "TLS certificate and hostname verification is always on "
                                     "(TLS 1.2+). Connections with invalid certificates are "
                                     "refused."))
        self.downgrade = self._toggle(lay, "Block redirects from HTTPS to insecure HTTP",
                                      s["block_downgrade_redirects"])
        self.insecure = self._toggle(lay, "Block programs (.exe, .msi, …) served over insecure "
                                          "HTTP", s["block_insecure_executables"])
        self.motw = self._toggle(lay, "Mark downloads as coming from the Internet "
                                      "(Windows SmartScreen protection)", s["mark_of_the_web"])
        if not sys.platform.startswith("win"):
            self.motw.setEnabled(False)
            lay.addWidget(hint("Mark-of-the-Web is a Windows feature."))
        self.av = self._toggle(lay, "Scan finished downloads with antivirus", s["antivirus_scan"])
        lay.addWidget(hint(self._av_name()))
        self.risky = self._toggle(lay, "Warn before opening programs or flagged files",
                                  s["confirm_risky_open"])
        self.autosum = self._toggle(lay, "Find and verify checksums the website publishes "
                                         "(SHA256SUMS, .sha256 …)", s["auto_checksum"])
        lay.addWidget(field_label("VIRUSTOTAL API KEY (optional)"))
        row = QHBoxLayout()
        self.vt = QLineEdit(s["virustotal_api_key"])
        self.vt.setEchoMode(QLineEdit.Password)
        self.vt.setPlaceholderText("Free key from virustotal.com")
        show = button("Show", "Ghost")
        show.setCheckable(True)
        show.toggled.connect(lambda on: self.vt.setEchoMode(
            QLineEdit.Normal if on else QLineEdit.Password))
        row.addWidget(self.vt, 1)
        row.addWidget(show)
        lay.addLayout(row)
        lay.addWidget(hint("Only the file's SHA-256 fingerprint is sent to VirusTotal — never "
                           "the file itself. The key is stored in your PyDM settings file, "
                           "readable only by your user account."))
        lay.addStretch()

        # Video
        p, lay = self._page("Video", "Tools PyDM uses for video sites and streams.")
        try:
            import yt_dlp
            ytv = yt_dlp.version.__version__
            lay.addWidget(Banner("safe", f"yt-dlp {ytv} — YouTube and 1,800+ video sites "
                                         "supported."))
        except ImportError:
            lay.addWidget(Banner("caution", "yt-dlp isn't installed — video sites won't work. "
                                            "Install it with:  pip install -U yt-dlp"))
        ff = media.ffmpeg_path(s)
        lay.addWidget(Banner("safe" if ff else "caution",
                             f"ffmpeg found: {ff}" if ff else
                             "ffmpeg not found — HD videos (separate video + audio), MP3 and "
                             "encrypted streams need it. Get it from ffmpeg.org."))
        lay.addWidget(field_label("FFMPEG LOCATION (optional)"))
        row = QHBoxLayout()
        self.ffmpeg = QLineEdit(s["ffmpeg_path"])
        self.ffmpeg.setPlaceholderText("Auto-detect")
        fb = button("Browse", None, "folder")
        fb.clicked.connect(lambda: self._pick_file(self.ffmpeg))
        row.addWidget(self.ffmpeg, 1)
        row.addWidget(fb)
        lay.addLayout(row)
        lay.addWidget(hint("DRM-protected streams (Netflix, Disney+, etc.) are never "
                           "downloaded."))
        lay.addStretch()

        # Torrents
        p, lay = self._page("Torrents", "Magnet links and .torrent files.")
        from ..core import assoc, torrent
        if not torrent.available():
            lay.addWidget(Banner("caution", "The torrent engine (libtorrent) isn't installed in "
                                            "this copy of PyDM."))
        self.t_vpn = self._toggle(lay, "Only through my VPN — pause torrents whenever it's off",
                                  s["torrent_vpn_only"])
        self.t_vpn_state = QLabel("")
        self.t_vpn_state.setWordWrap(True)
        lay.addWidget(self.t_vpn_state)
        lay.addWidget(hint("Everyone sharing a torrent can see your IP address. With this on, "
                           "torrents are tied to your VPN connection, so they can't fall back to "
                           "your normal internet if the VPN drops."))
        self.t_vpn.toggled.connect(self._torrent_vpn_status)
        QTimer.singleShot(60, self._torrent_vpn_status)
        lay.addWidget(field_label("SHARING (SEEDING) — STOP AT WHICHEVER COMES FIRST"))
        row = QHBoxLayout()
        self.t_ratio = QDoubleSpinBox()
        self.t_ratio.setRange(0, 100)
        self.t_ratio.setSingleStep(0.5)
        self.t_ratio.setDecimals(1)
        self.t_ratio.setValue(float(s["torrent_seed_ratio"]))
        self.t_ratio.setSuffix("  × the size")
        self.t_mins = self._spin(0, 100_000, s["torrent_seed_minutes"], 15)
        self.t_mins.setSuffix("  minutes")
        row.addWidget(QLabel("Upload"))
        row.addWidget(self.t_ratio)
        row.addWidget(QLabel("or"))
        row.addWidget(self.t_mins)
        row.addStretch()
        lay.addLayout(row)
        lay.addWidget(hint("Set both to 0 to stop sharing as soon as a torrent finishes."))
        lay.addWidget(field_label("UPLOAD SPEED LIMIT (KB/s, 0 = unlimited)"))
        self.t_up = self._spin(0, 10_000_000, s["torrent_upload_kbps"], 64)
        lay.addWidget(self.t_up)
        self.t_upnp = self._toggle(lay, "Open a port on my router automatically (UPnP) — "
                                        "faster, but less private", s["torrent_upnp"])
        self.t_assoc = None
        if assoc.supported():
            self.t_assoc = self._toggle(lay, "Open magnet links and .torrent files with PyDM",
                                        assoc.is_registered())
            lay.addWidget(hint("Turning this off gives them back to the app you used before."))
        lay.addStretch()

        # Scheduler
        p, lay = self._page("Scheduler", "Download at night or off-peak hours automatically.")
        self.sched = self._toggle(lay, "Enable scheduler", s["scheduler_enabled"])
        g = QGridLayout()
        g.setHorizontalSpacing(16)
        g.addWidget(field_label("START QUEUE AT"), 0, 0)
        g.addWidget(field_label("PAUSE QUEUE AT"), 0, 1)
        self.t_start = QTimeEdit(QTime.fromString(s["scheduler_start"], "HH:mm"))
        self.t_stop = QTimeEdit(QTime.fromString(s["scheduler_stop"], "HH:mm"))
        for t in (self.t_start, self.t_stop):
            t.setDisplayFormat("HH:mm")
        g.addWidget(self.t_start, 1, 0)
        g.addWidget(self.t_stop, 1, 1)
        lay.addLayout(g)
        self.window_only = self._toggle(lay, "Only download inside this time window",
                                        s["scheduler_window_only"])
        lay.addWidget(hint("When on, new queued downloads wait until the start time."))
        lay.addSpacing(6)
        self.wake = self._toggle(lay, "Wake my PC from sleep to start (put it to sleep, not "
                                      "off)", s["scheduler_wake"])
        self.sleep_after = self._toggle(lay, "Put it back to sleep when the downloads finish",
                                        s["scheduler_sleep_after"])
        self.wake_state = QLabel("")
        self.wake_state.setWordWrap(True)
        self.wake_fix = button("Allow wake timers", None, "power")
        self.wake_fix.clicked.connect(self._allow_wake)
        wrow = QHBoxLayout()
        wrow.addWidget(self.wake_state, 1)
        wrow.addWidget(self.wake_fix)
        lay.addLayout(wrow)
        lay.addWidget(hint("Only if nobody uses the PC after it wakes: touching the mouse or "
                           "keyboard keeps it awake. Laptops: keep it plugged in and the lid "
                           "open — many laptops won't wake with the lid closed or on battery."))
        self.wake.toggled.connect(self._wake_status)
        self._wake_status()
        lay.addWidget(field_label("WHEN THE QUEUE FINISHES"))
        self.queue_done = QComboBox()
        self.queue_done.addItems(["Do nothing", "Quit PyDM"])
        self.queue_done.setCurrentIndex(1 if s["on_queue_done"] == "quit" else 0)
        lay.addWidget(self.queue_done)
        lay.addStretch()

        # Browser
        p, lay = self._page("Browser", "Catch downloads from Chrome, Edge and Brave.")
        status = (f"Listening on 127.0.0.1:{s['browser_port']} — only approved extensions can "
                  "add downloads." if bridge and not bridge_error else
                  f"Browser integration is off: {bridge_error or 'not started'}")
        lay.addWidget(Banner("safe" if bridge and not bridge_error else "caution", status))
        lay.addWidget(field_label("PORT (restart PyDM after changing)"))
        self.port = self._spin(1024, 65535, s["browser_port"])
        lay.addWidget(self.port)
        self.ask = self._toggle(lay, "Ask before starting downloads sent from the browser",
                                s["confirm_browser_downloads"])
        lay.addWidget(field_label("APPROVED EXTENSIONS"))
        self.trusted = QListWidget()
        self.trusted.setObjectName("Trusted")
        self.trusted.setFixedHeight(100)
        for o in s["trusted_origins"]:
            self.trusted.addItem(o)
        lay.addWidget(self.trusted)
        rm = button("Revoke selected", "Danger", "x", "#fda4af")
        rm.clicked.connect(lambda: [self.trusted.takeItem(self.trusted.row(i))
                                    for i in self.trusted.selectedItems()])
        lay.addWidget(rm, 0, Qt.AlignLeft)
        lay.addWidget(hint("Install: open chrome://extensions → enable Developer mode → Load "
                           "unpacked → choose the 'extension' folder that came with PyDM. The "
                           "first time it sends a download, PyDM asks you to approve it."))
        lay.addStretch()

        # Remote & phone
        p, lay = self._page("Remote & phone", "Control PyDM from your phone and get notified.")
        self.remote_on = self._toggle(lay, "Enable remote control web app", s["remote_enabled"])
        self.remote_lan = self._toggle(lay, "Allow phones on my Wi-Fi (otherwise this PC only)",
                                       s["remote_lan"])
        g = QGridLayout()
        g.addWidget(field_label("PORT"), 0, 0)
        self.remote_port = self._spin(1024, 65535, s["remote_port"])
        g.addWidget(self.remote_port, 1, 0)
        lay.addLayout(g)
        self.token = s["remote_token"] or remote.new_token()
        self.remote_status = QLabel()
        self.remote_status.setWordWrap(True)
        lay.addWidget(self.remote_status)
        self.remote_box = QWidget()
        qrow = QHBoxLayout(self.remote_box)
        qrow.setContentsMargins(0, 0, 0, 0)
        self.qr = QLabel()
        self.qr.setFixedSize(180, 180)
        qrow.addWidget(self.qr)
        qcol = QVBoxLayout()
        self.remote_url = QLineEdit()
        self.remote_url.setReadOnly(True)
        qcol.addWidget(hint("Scan with your phone's camera (same Wi-Fi), or open the link:"))
        qcol.addWidget(self.remote_url)
        brow = QHBoxLayout()
        cp = button("Copy link", None, "copy")
        cp.clicked.connect(lambda: QApplication.clipboard().setText(self.remote_url.text()))
        regen = button("New secret link", "Ghost", "refresh", C["muted"])
        regen.clicked.connect(self._regen)
        brow.addWidget(cp)
        brow.addWidget(regen)
        brow.addStretch()
        qcol.addLayout(brow)
        if remote.firewall_needed():
            fw = QPushButton("Allow through Windows Firewall")
            fw.setToolTip("Adds one firewall rule: this port, devices on your local network only")
            fw.clicked.connect(lambda: remote.request_firewall_rule(self.remote_port.value()))
            qcol.addWidget(fw)
        qcol.addWidget(hint("The link contains a secret key. Anyone who has it can control "
                            "PyDM — make a new one if it leaks. Use only on Wi-Fi you trust."))
        qcol.addStretch()
        qrow.addLayout(qcol, 1)
        lay.addWidget(self.remote_box)
        for w in (self.remote_on, self.remote_lan, self.remote_port):
            (w.toggled if hasattr(w, "toggled") else w.valueChanged).connect(self._refresh_qr)
        self._refresh_qr()
        lay.addSpacing(8)
        self.ntfy_on = self._toggle(lay, "Send phone notifications (ntfy app — free)",
                                    s["ntfy_enabled"])
        g = QGridLayout()
        g.setHorizontalSpacing(12)
        g.addWidget(field_label("NTFY SERVER"), 0, 0)
        g.addWidget(field_label("PRIVATE TOPIC"), 0, 1)
        self.ntfy_server = QLineEdit(s["ntfy_server"])
        self.ntfy_topic = QLineEdit(s["ntfy_topic"] or notify.new_topic())
        g.addWidget(self.ntfy_server, 1, 0)
        g.addWidget(self.ntfy_topic, 1, 1)
        lay.addLayout(g)
        trow = QHBoxLayout()
        test = button("Send test notification", None, "zap")
        test.clicked.connect(self._test_ntfy)
        self.ntfy_state = QLabel("")
        self.ntfy_state.setObjectName("Faint")
        trow.addWidget(test)
        trow.addWidget(self.ntfy_state, 1)
        lay.addLayout(trow)
        lay.addWidget(hint("Install “ntfy” on your phone and subscribe to the topic above. The "
                           "topic name is your secret — keep it private."))
        lay.addSpacing(10)
        self.share_on = self._toggle(lay, "Send links from my phone to PyDM — works anywhere, "
                                          "not just on Wi-Fi", s["share_enabled"])
        self.share_topic = s["share_topic"] or inbox.new_topic()
        srow = QHBoxLayout()
        self.share_qr = QLabel()
        self.share_qr.setFixedSize(150, 150)
        srow.addWidget(self.share_qr)
        scol = QVBoxLayout()
        scol.addWidget(field_label("YOUR PRIVATE INBOX TOPIC"))
        self.share_edit = QLineEdit(self.share_topic)
        self.share_edit.setReadOnly(True)
        scol.addWidget(self.share_edit)
        sb = QHBoxLayout()
        scp = button("Copy", None, "copy")
        scp.clicked.connect(lambda: QApplication.clipboard().setText(self.share_edit.text()))
        snew = button("New topic", "Ghost", "refresh", C["muted"])
        snew.clicked.connect(self._new_share_topic)
        sb.addWidget(scp)
        sb.addWidget(snew)
        sb.addStretch()
        scol.addLayout(sb)
        scol.addWidget(hint("1. In the ntfy app tap + and subscribe to this topic (or scan the "
                            "code).  2. In YouTube, Chrome or any app: Share → ntfy → this "
                            "topic. PyDM starts the download and tells you. Video pages get "
                            "the best quality up to 1080p."))
        scol.addStretch()
        srow.addLayout(scol, 1)
        self.share_box = QWidget()
        self.share_box.setLayout(srow)
        lay.addWidget(self.share_box)
        self.share_on.toggled.connect(self._refresh_share)
        self.ntfy_server.textChanged.connect(self._refresh_share)
        self._refresh_share()
        lay.addStretch()

        # Updates
        p, lay = self._page("Updates", "Signed, verified updates.")
        from .. import release
        self.upd_on = self._toggle(lay, "Check for updates when PyDM starts", s["check_updates"])
        lay.addWidget(field_label("UPDATE MANIFEST URL"))
        self.upd_url = QLineEdit(s["update_url"] or release.UPDATE_URL)
        self.upd_url.setPlaceholderText("https://…/manifest.json")
        lay.addWidget(self.upd_url)
        lay.addWidget(field_label("RELEASE PUBLIC KEY (Ed25519)"))
        self.upd_key = QLineEdit(s["update_public_key"] or release.PUBLIC_KEY)
        lay.addWidget(self.upd_key)
        urow = QHBoxLayout()
        chk = button("Check now", None, "refresh")
        chk.clicked.connect(self._check_update)
        self.upd_state = QLabel("")
        self.upd_state.setObjectName("Faint")
        self.upd_state.setWordWrap(True)
        self.upd_now = button("Update now", None, "download")
        self.upd_now.hide()
        self.upd_now.clicked.connect(self._update_now)
        urow.addWidget(chk)
        urow.addWidget(self.upd_now)
        urow.addWidget(self.upd_state, 1)
        lay.addLayout(urow)
        lay.addWidget(hint("Updates are only offered when the manifest's signature matches the "
                           "release key, and the installer must match the signed SHA-256. "
                           "Use tools/sign_release.py to publish your own builds."))
        lay.addSpacing(16)
        lay.addWidget(field_label("DIAGNOSTICS"))
        drow = QHBoxLayout()
        dcopy = button("Copy diagnostics", "Ghost", "copy", C["muted"])
        dcopy.clicked.connect(self._copy_diag)
        dopen = button("Open log folder", "Ghost", "folder", C["muted"])
        dopen.clicked.connect(lambda: open_path(log_dir()))
        self.diag_state = QLabel("")
        self.diag_state.setObjectName("Faint")
        drow.addWidget(dcopy)
        drow.addWidget(dopen)
        drow.addWidget(self.diag_state, 1)
        lay.addLayout(drow)
        lay.addWidget(hint("Something not working? Click Copy diagnostics and paste it into "
                           "your message. It has the log of what servers answered — never "
                           "your passwords, tokens or cookies."))
        lay.addStretch()
        self.nav.setCurrentRow(0)

    @staticmethod
    def _av_name():
        if sys.platform.startswith("win"):
            return ("Uses Microsoft Defender." if security._find_defender()
                    else "Microsoft Defender was not found on this PC.")
        if shutil.which("clamdscan") or shutil.which("clamscan"):
            return "Uses ClamAV."
        return "No scanner found — install ClamAV to enable scanning on this system."

    def _page(self, title, subtitle):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setObjectName("SettingsPage")
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 8, 0)
        lay.setSpacing(12)
        t = QLabel(title)
        t.setObjectName("Title")
        lay.addWidget(t)
        st = QLabel(subtitle)
        st.setObjectName("Muted")
        lay.addWidget(st)
        lay.addSpacing(6)
        scroll.setWidget(page)
        self.stack.addWidget(scroll)
        return page, lay

    @staticmethod
    def _toggle(lay, text, value):
        t = Toggle(text)
        t.setChecked(bool(value))
        lay.addWidget(t)
        return t

    @staticmethod
    def _spin(lo, hi, value, step=1):
        sp = QSpinBox()
        sp.setRange(lo, hi)
        sp.setSingleStep(step)
        sp.setValue(int(value))
        return sp

    def _add_rule(self, r):
        row = QWidget()
        row.setObjectName("Clear")
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        days = QComboBox()
        for label, _ds in DAY_PRESETS:
            days.addItem(label)
        idx = next((i for i, (_l, ds) in enumerate(DAY_PRESETS)
                    if ds == sorted(r.get("days", []))), 0)
        days.setCurrentIndex(idx)
        start = QTimeEdit(QTime.fromString(r.get("start", "09:00"), "HH:mm"))
        end = QTimeEdit(QTime.fromString(r.get("end", "17:00"), "HH:mm"))
        for t in (start, end):
            t.setDisplayFormat("HH:mm")
        kbps = self._spin(16, 10_000_000, r.get("kbps", 1024), 128)
        kbps.setSuffix(" KB/s")
        rm = QPushButton()
        rm.setObjectName("Icon")
        rm.setIcon(icon("x", C["muted"], 14))
        for w in (days, QLabel("from"), start, QLabel("to"), end, kbps):
            h.addWidget(w)
        h.addWidget(rm)
        rec = (row, days, start, end, kbps)
        rm.clicked.connect(lambda: (self.rule_rows.remove(rec), row.deleteLater()))
        self.rule_rows.append(rec)
        self.rules_box.addWidget(row)

    def _rules(self):
        return [{"days": DAY_PRESETS[d.currentIndex()][1], "start": a.time().toString("HH:mm"),
                 "end": b.time().toString("HH:mm"), "kbps": k.value(), "enabled": True}
                for _r, d, a, b, k in self.rule_rows]

    def _remote_status_text(self):
        s = self.m.settings
        state, why = getattr(self.parent(), "remote_state", ("off", ""))
        changed = (self.remote_on.isChecked(), self.remote_lan.isChecked(),
                   self.remote_port.value()) != (s["remote_enabled"], s["remote_lan"],
                                                 s["remote_port"])
        if not self.remote_on.isChecked():
            return C["muted"], "Off. Turn it on, then click Save changes."
        if changed:
            return C["warn"], "Click Save changes to start it with these settings."
        if state == "running":
            fw = ("" if not self.remote_lan.isChecked() or
                  remote.firewall_rule_ok(self.remote_port.value())
                  else " Phones are blocked by Windows Firewall: click “Allow through "
                       "Windows Firewall”.")
            return (C["warn"] if fw else C["success"]), "● Running." + fw
        if state == "error":
            return C["danger"], f"Couldn't start: {why}. Try another port."
        return C["muted"], "Not running."

    def _refresh_qr(self, *_):
        color, text = self._remote_status_text()
        self.remote_status.setText(text)
        self.remote_status.setStyleSheet(f"color: {color};")
        self.remote_box.setVisible(self.remote_on.isChecked())
        host = remote.lan_ip() if self.remote_lan.isChecked() else "127.0.0.1"
        url = f"http://{host}:{self.remote_port.value()}/#t={self.token}"
        self.remote_url.setText(url)
        pm = qr_pixmap(url)
        if pm:
            self.qr.setPixmap(pm)
        else:
            self.qr.setText("Install 'qrcode'\nfor a QR code")

    def _regen(self):
        self.token = remote.new_token()
        self._refresh_qr()

    def _new_share_topic(self):
        self.share_topic = inbox.new_topic()
        self._refresh_share()

    def _refresh_share(self, *_):
        self.share_edit.setText(self.share_topic)
        self.share_box.setVisible(self.share_on.isChecked())
        server = (self.ntfy_server.text().strip() or "https://ntfy.sh").rstrip("/")
        pm = qr_pixmap(f"{server}/{self.share_topic}")
        if pm:
            self.share_qr.setPixmap(pm.scaled(150, 150))

    def _test_ntfy(self):
        ok = notify.send(self.ntfy_server.text().strip(), self.ntfy_topic.text().strip(),
                         "PyDM test", "Notifications are working ✓")
        self.ntfy_state.setText("Sent — check your phone." if ok else
                                "Couldn't send (check the server/topic and your connection).")

    def _check_update(self):
        try:
            man = updater.check(self.upd_url.text().strip(), self.upd_key.text().strip(),
                                self.m.opener)
            self._man = man
            self.upd_state.setText(f"Version {man['version']} is available." if man
                                   else "You're up to date.")
            self.upd_now.setVisible(bool(man) and hasattr(self.parent(), "start_update"))
        except updater.UpdateError as e:
            self.upd_state.setText(str(e))
        except Exception as e:  # noqa: BLE001
            self.upd_state.setText(f"Couldn't check: {describe_error(e)}")

    def _torrent_vpn_status(self, *_):
        from ..core import netlines
        if not self.t_vpn.isChecked():
            self.t_vpn_state.setText("")
            return
        _, vpn = netlines.detect(max_age=5)
        if vpn:
            self.t_vpn_state.setText(f"✓ VPN connected ({vpn}) — torrents will run through it.")
            self.t_vpn_state.setStyleSheet(f"color: {C['success']};")
        else:
            self.t_vpn_state.setText("No VPN connected right now — torrents will wait for it.")
            self.t_vpn_state.setStyleSheet(f"color: {C['warn']};")

    def _lines_status(self, *_):
        from ..core import netlines
        if not self.multi.isChecked():
            self.lines_state.setText("")
            return
        lines, vpn = netlines.detect(max_age=5)
        if netlines.psutil is None:
            txt, col = "Needs the psutil package.", C["muted"]
        elif vpn:
            txt, col = (f"Off while your VPN is connected ({vpn}) — downloads stay inside it.",
                        C["warn"])
        elif self.m.settings.get("proxy"):
            txt, col = "Off while a proxy is set.", C["warn"]
        else:
            ok = [ln for ln in lines if ln.ok]
            names = ", ".join(f"{ln.name}{' (main)' if ln.default else ''}" for ln in ok)
            if len(ok) >= 2:
                txt, col = f"✓ {len(ok)} lines ready: {names}", C["success"]
            else:
                bad = [f"{ln.name}: {ln.reason}" for ln in lines if not ln.ok]
                txt = ("Only one working internet line right now" +
                       (f" ({names})" if names else "") + ". Connect a second one (cable, "
                       "USB tethering or another Wi-Fi adapter)." +
                       (" " + "; ".join(bad) if bad else ""))
                col = C["muted"]
        self.lines_state.setText(txt)
        self.lines_state.setStyleSheet(f"color: {col};")

    def _wake_status(self, *_):
        from ..core import power
        self.sleep_after.setEnabled(self.wake.isChecked())
        if not power.is_windows():
            self.wake_state.setText("Waking from sleep works on Windows.")
            self.wake_state.setStyleSheet(f"color: {C['muted']};")
            self.wake_fix.hide()
            return
        st = power.wake_timers_state()
        ac, dc = st.get("ac"), st.get("dc")
        if ac == 1:
            txt = ("✓ Windows allows wake timers" +
                   ("" if dc == 1 else " when plugged in (not on battery)") + ".")
            col, fix = C["success"], False
        elif ac is None:
            txt, col, fix = "Couldn't read the power plan's wake-timer setting.", C["muted"], False
        else:
            txt = ("Windows blocks wake timers in your power plan, so the PC won't wake up "
                   "by itself.")
            col, fix = C["warn"], True
        self.wake_state.setText(txt)
        self.wake_state.setStyleSheet(f"color: {col};")
        self.wake_fix.setVisible(fix and self.wake.isChecked())

    def _allow_wake(self):
        from ..core import power
        power.allow_wake_timers()
        QTimer.singleShot(4000, self._wake_status)

    def _update_now(self):
        self.parent().start_update(self._man)
        self.upd_now.hide()
        self.upd_state.setText("Downloading… PyDM will ask to install it when it's ready.")

    def _copy_diag(self):
        QApplication.clipboard().setText(diagnostics(self.m.settings))
        self.diag_state.setText("Copied — paste it into your message.")

    def _pick_file(self, edit):
        f, _ = QFileDialog.getOpenFileName(self, "Choose ffmpeg", edit.text())
        if f:
            edit.setText(f)

    def _pick(self, edit):
        d = QFileDialog.getExistingDirectory(self, "Choose folder", edit.text())
        if d:
            edit.setText(d)

    def _save(self):
        trusted = [self.trusted.item(i).text() for i in range(self.trusted.count())]
        removed = set(self.m.settings["trusted_origins"]) - set(trusted)
        self.m.update_settings({
            "download_dir": self.dir.text().strip() or DEFAULT_SETTINGS["download_dir"],
            "use_categories": self.cats.isChecked(), "max_active": self.active.value(),
            "connections": self.conns.value(), "close_to_tray": self.tray.isChecked(),
            "auto_connections": self.auto.isChecked(), "max_connections": self.maxc.value(),
            "max_total_connections": self.budget.value(),
            "replace_slow_connections": self.slow.isChecked(),
            "auto_retry": self.retry.isChecked(), "auto_retry_limit": self.retry_limit.value(),
            "prevent_sleep": self.nosleep.isChecked(),
            "scheduler_wake": self.wake.isChecked(),
            "multi_line": self.multi.isChecked(),
            "torrent_vpn_only": self.t_vpn.isChecked(),
            "torrent_seed_ratio": round(self.t_ratio.value(), 1),
            "torrent_seed_minutes": self.t_mins.value(),
            "torrent_upload_kbps": self.t_up.value(),
            "torrent_upnp": self.t_upnp.isChecked(),
            "scheduler_sleep_after": self.sleep_after.isChecked(),
            "extract_archives": self.extract_def.isChecked(),
            "delete_archive_after_extract": self.del_archive.isChecked(),
            "post_command": self.post.text().strip(),
            "history_enabled": self.hist.isChecked(), "auto_checksum": self.autosum.isChecked(),
            "speed_rules": self._rules(), "yield_to_apps": self.yield_.isChecked(),
            "quiet_when_fullscreen": self.quiet.isChecked(),
            "quiet_kbps": self.quiet_kbps.value(), "ffmpeg_path": self.ffmpeg.text().strip(),
            "remote_enabled": self.remote_on.isChecked(), "remote_lan": self.remote_lan.isChecked(),
            "remote_port": self.remote_port.value(), "remote_token": self.token,
            "ntfy_enabled": self.ntfy_on.isChecked(),
            "ntfy_server": self.ntfy_server.text().strip() or "https://ntfy.sh",
            "ntfy_topic": self.ntfy_topic.text().strip(),
            "share_enabled": self.share_on.isChecked(), "share_topic": self.share_topic,
            "check_updates": self.upd_on.isChecked(), "update_url": self.upd_url.text().strip(),
            "update_public_key": self.upd_key.text().strip(),
            "notifications": self.notify.isChecked(), "monitor_clipboard": self.clip.isChecked(),
            "speed_limit_kbps": self.limit.value(), "timeout": self.timeout.value(),
            "max_retries": self.retries.value(), "proxy": self.proxy.text().strip(),
            "user_agent": self.ua.text().strip() or DEFAULT_SETTINGS["user_agent"],
            "block_downgrade_redirects": self.downgrade.isChecked(),
            "block_insecure_executables": self.insecure.isChecked(),
            "mark_of_the_web": self.motw.isChecked(), "antivirus_scan": self.av.isChecked(),
            "confirm_risky_open": self.risky.isChecked(),
            "virustotal_api_key": self.vt.text().strip(),
            "scheduler_enabled": self.sched.isChecked(),
            "scheduler_start": self.t_start.time().toString("HH:mm"),
            "scheduler_stop": self.t_stop.time().toString("HH:mm"),
            "scheduler_window_only": self.window_only.isChecked(),
            "on_queue_done": "quit" if self.queue_done.currentIndex() == 1 else "nothing",
            "browser_port": self.port.value(),
            "confirm_browser_downloads": self.ask.isChecked(), "trusted_origins": trusted,
        })
        if self.reset_limits is not None and self.reset_limits.isChecked():
            self.m.update_settings({"host_limits": {}})
        if self.bridge and removed:
            with self.bridge._lock:
                self.bridge._denied.update(removed)
        if self.t_assoc is not None:
            from ..core import assoc
            try:
                if self.t_assoc.isChecked() and not assoc.is_registered():
                    assoc.register()
                elif not self.t_assoc.isChecked() and assoc.is_registered():
                    assoc.unregister()
            except OSError as e:
                QMessageBox.warning(self, "Settings", f"Couldn't change the link handler: {e}")
        if self.m._torrents:
            self.m._torrents.apply_settings(self.m._torrents._bound_to)
        self.accept()
