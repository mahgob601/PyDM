"""Add a torrent: magnet link, .torrent file or .torrent link -> pick files -> download."""
import os
import shutil
import threading
import urllib.request

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (QFileDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QTreeWidget, QTreeWidgetItem)

from ..core import torrent
from ..core.util import human_size, is_http_url
from .dialogs import Dialog, button, field_label, hint
from .theme import C
from .widgets import Banner, Toggle


class _Sig(QObject):
    done = Signal(int, object)


def fetch_torrent_file(url, opener, headers):
    """Download a small .torrent file from a website (with the page's cookies)."""
    req = urllib.request.Request(url, headers=headers)
    with opener.open(req, timeout=30) as r:
        data = r.read(torrent.MAX_TORRENT_FILE + 1)
    return torrent.parse_torrent(data)


class TorrentDialog(Dialog):
    """source: a magnet link, an http(s) link to a .torrent, or a local .torrent path."""

    def __init__(self, win, manager, source="", referrer=None, cookies=None, origin="manual"):
        super().__init__(win, "Torrent", "Choose what to download.", "magnet", C["accent2"])
        self.win, self.m = win, manager
        self.source, self.referrer, self.cookies, self.origin = source, referrer, cookies, origin
        self.ti = None
        self.magnet = source if torrent.is_magnet(source) else None
        self.source_url = source if is_http_url(source) else None
        self._token = 0
        self._cancel = False
        self.setMinimumSize(700, 740)
        s = manager.settings

        if not s.get("torrent_warned") and not s.get("torrent_vpn_only"):
            self.root.addWidget(Banner(
                "caution", "Everyone sharing a torrent can see your IP address. To hide it, "
                           "connect a VPN and turn on “only through my VPN” below."))

        self.name = QLabel("—")
        self.name.setStyleSheet("font-weight: 650; font-size: 14px;")
        self.name.setWordWrap(True)
        self.root.addWidget(self.name)
        self.state = QLabel("")
        self.state.setObjectName("Muted")
        self.state.setWordWrap(True)
        self.root.addWidget(self.state)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Name", "Size"])
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.tree.setStyleSheet(f"QTreeWidget{{background:{C['panel']};border:1px solid "
                                f"{C['border2']};border-radius:10px;}} QHeaderView::section{{"
                                f"background:{C['card']};color:{C['muted']};border:none;"
                                f"padding:6px;}}")
        self.tree.itemChanged.connect(self._changed)
        self.tree.setMinimumHeight(230)
        self.root.addWidget(self.tree, 1)
        brow = QHBoxLayout()
        self.count = QLabel("")
        self.count.setObjectName("Muted")
        brow.addWidget(self.count, 1)
        alln = button("All", "Ghost")
        alln.clicked.connect(lambda: self._all(True))
        none = button("None", "Ghost")
        none.clicked.connect(lambda: self._all(False))
        brow.addWidget(alln)
        brow.addWidget(none)
        self.root.addLayout(brow)

        self.root.addWidget(field_label("SAVE TO"))
        frow = QHBoxLayout()
        self.folder = QLineEdit(manager.dir_for("Torrents") if s["use_categories"]
                                else s["download_dir"])
        frow.addWidget(self.folder, 1)
        browse = button("Browse", None, "folder")
        browse.clicked.connect(self._browse)
        frow.addWidget(browse)
        self.root.addLayout(frow)
        self.seq = Toggle("Download in order, so you can watch while it downloads")
        self.root.addWidget(self.seq)
        self.vpn = Toggle("Only through my VPN (pauses whenever the VPN is off)")
        self.vpn.setChecked(bool(s.get("torrent_vpn_only")))
        self.root.addWidget(self.vpn)
        self.root.addWidget(hint("Sharing stops at ratio "
                                 f"{float(s.get('torrent_seed_ratio') or 0):g} or after "
                                 f"{int(s.get('torrent_seed_minutes') or 0)} minutes — change "
                                 "this in Settings → Torrents."))

        cancel = button("Cancel", "Ghost")
        cancel.clicked.connect(self.reject)
        self.anyway = button("Add without the list", None)
        self.anyway.setToolTip("Start now; the file list arrives when someone shares it")
        self.anyway.clicked.connect(self._add_magnet_only)
        self.anyway.hide()
        self.ok = button("Download", "Primary", "download")
        self.ok.setEnabled(False)
        self.ok.clicked.connect(self.submit)
        self.add_buttons(cancel, self.anyway, self.ok)

        self.sig = _Sig()
        self.sig.done.connect(self._loaded)
        self._load()

    # ------------------------------------------------------------------ loading
    def _load(self):
        self._token += 1
        token = self._token
        src = self.source
        if self.magnet:
            dn = torrent.magnet_name(self.magnet)
            self.name.setText(dn or "Magnet link")
            self.state.setText("Getting the file list from other people…")
            self.anyway.show()
        elif self.source_url:
            self.name.setText(os.path.basename(src.split("?")[0]))
            self.state.setText("Downloading the .torrent file…")
        else:
            self.name.setText(os.path.basename(src))
            self.state.setText("Reading the .torrent file…")

        def work():
            try:
                if self.magnet:
                    res = self.m.torrent_session().fetch_metadata(
                        self.magnet, 90, cancel=lambda: self._cancel)
                elif self.source_url:
                    headers = {"User-Agent": self.m.settings["user_agent"]}
                    if self.cookies:
                        headers["Cookie"] = self.cookies
                    if self.referrer:
                        headers["Referer"] = self.referrer
                    res = fetch_torrent_file(src, self.m.opener, headers)
                else:
                    if os.path.getsize(src) > torrent.MAX_TORRENT_FILE:
                        raise torrent.TorrentError("That isn't a valid .torrent file")
                    with open(src, "rb") as f:
                        res = torrent.parse_torrent(f.read())
            except Exception as e:  # noqa: BLE001
                res = e
            self.sig.done.emit(token, res)
        threading.Thread(target=work, daemon=True).start()

    def _loaded(self, token, res):
        if token != self._token or self._cancel:
            return
        if isinstance(res, Exception):
            self.state.setText(str(res))
            self.state.setStyleSheet(f"color: {C['warn']};")
            return
        self.ti = res
        self.anyway.hide()
        self.name.setText(res.name())
        old = self.m.find_torrent(torrent._hash_of(res))
        n = len(torrent.file_list(res))
        self.state.setText("Already in your list." if old else
                           f"{n} file{'s' if n != 1 else ''} · {human_size(res.total_size())}")
        self._fill(res)
        self.ok.setEnabled(not old)

    def _fill(self, ti):
        self.tree.blockSignals(True)
        self.tree.clear()
        folders = {}
        for i, rel, size in torrent.file_list(ti):
            parts = rel.replace("\\", "/").split("/")
            if len(parts) > 1 and parts[0] == ti.name():
                parts = parts[1:]
            parent = None
            for k in range(len(parts) - 1):
                key = tuple(parts[:k + 1])
                if key not in folders:
                    it = QTreeWidgetItem([parts[k], ""])
                    it.setFlags(it.flags() | Qt.ItemIsAutoTristate | Qt.ItemIsUserCheckable)
                    it.setCheckState(0, Qt.Checked)
                    (parent.addChild(it) if parent else self.tree.addTopLevelItem(it))
                    folders[key] = it
                parent = folders[key]
            leaf = QTreeWidgetItem([parts[-1], human_size(size)])
            leaf.setFlags(leaf.flags() | Qt.ItemIsUserCheckable)
            leaf.setCheckState(0, Qt.Checked)
            leaf.setData(0, Qt.UserRole, (i, size))
            (parent.addChild(leaf) if parent else self.tree.addTopLevelItem(leaf))
        self.tree.expandToDepth(0)
        self.tree.blockSignals(False)
        self._changed()

    # ------------------------------------------------------------------ picking
    def _leaves(self):
        out = []

        def walk(it):
            for k in range(it.childCount()):
                c = it.child(k)
                if c.childCount():
                    walk(c)
                elif c.data(0, Qt.UserRole):
                    out.append(c)
        walk(self.tree.invisibleRootItem())
        return out

    def selected(self):
        return [c.data(0, Qt.UserRole) for c in self._leaves() if c.checkState(0) == Qt.Checked]

    def _all(self, on):
        root = self.tree.invisibleRootItem()
        for k in range(root.childCount()):
            root.child(k).setCheckState(0, Qt.Checked if on else Qt.Unchecked)
        self._changed()

    def _changed(self, *_):
        if self.ti is None:
            return
        sel = self.selected()
        size = sum(s for _, s in sel)
        free = None
        try:
            folder = self.folder.text().strip() or "."
            probe = folder
            while probe and not os.path.exists(probe):
                probe = os.path.dirname(probe)
            free = shutil.disk_usage(probe or ".").free
        except OSError:
            pass
        txt = f"{len(sel)} of {len(self._leaves())} files · {human_size(size)}"
        if free is not None:
            txt += f" · {human_size(free)} free"
        self.count.setText(txt)
        low = free is not None and size > free
        self.count.setStyleSheet(f"color: {C['danger']};" if low else "")
        self.ok.setEnabled(bool(sel) and not low and not self.m.find_torrent(
            torrent._hash_of(self.ti)))

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "Save torrent to", self.folder.text())
        if d:
            self.folder.setText(d)
            self._changed()

    # ------------------------------------------------------------------ adding
    def _common(self):
        self.m.update_settings({"torrent_vpn_only": self.vpn.isChecked(),
                                "torrent_warned": True})

    def submit(self):
        if self.ti is None:
            return
        self._common()
        files = [i for i, _ in self.selected()]
        all_files = len(files) == len(self._leaves())
        try:
            d = self.m.add_torrent(self.ti, save_dir=self.folder.text().strip(),
                                   files=None if all_files else files,
                                   sequential=self.seq.isChecked(), source_tag=self.origin,
                                   source_url=self.source_url, magnet=self.magnet)
        except torrent.TorrentError as e:
            self.state.setText(str(e))
            self.state.setStyleSheet(f"color: {C['danger']};")
            return
        self.win.toasts.show("Torrent added", d.filename, "info")
        self.accept()

    def _add_magnet_only(self):
        self._common()
        try:
            d = self.m.add_torrent(self.magnet, save_dir=self.folder.text().strip(),
                                   sequential=self.seq.isChecked(), source_tag=self.origin)
        except torrent.TorrentError as e:
            self.state.setText(str(e))
            return
        self.win.toasts.show("Torrent added", f"{d.filename} — the file list arrives when "
                                              "someone shares it.", "info")
        self.accept()

    def reject(self):
        self._cancel = True
        super().reject()

    def accept(self):
        self._cancel = True
        super().accept()
