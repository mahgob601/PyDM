"""Search inside your videos: type a word, see every moment it was said, click to jump there."""
import html
import os

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QComboBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QProgressBar, QVBoxLayout, QWidget)

from ..core import media, transcript
from ..core.transcript import HL_END, HL_START
from .dialogs import Dialog, button, hint
from .theme import C, pixmap
from .widgets import Banner, Toggle


def clock(ms):
    s = int(ms // 1000)
    return f"{s // 3600}:{s // 60 % 60:02}:{s % 60:02}" if s >= 3600 else f"{s // 60}:{s % 60:02}"


def snippet_html(text):
    """Transcript text is untrusted: escape everything, then turn the match markers into bold."""
    safe = html.escape(text.replace("\n", " "))
    return safe.replace(HL_START, f"<b style='color:{C['accent2']}'>").replace(HL_END, "</b>")


class ResultRow(QWidget):
    def __init__(self, name, start, snippet, exists):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 7, 10, 7)
        lay.setSpacing(2)
        top = QHBoxLayout()
        t = QLabel(clock(start))
        t.setStyleSheet(f"color:{C['accent']}; font-weight:600;")
        top.addWidget(t)
        n = QLabel(html.escape(name) + ("" if exists else "  · file moved or deleted"))
        n.setTextFormat(Qt.RichText)
        n.setObjectName("Muted")
        top.addWidget(n, 1)
        lay.addLayout(top)
        s = QLabel(snippet_html(snippet))
        s.setTextFormat(Qt.RichText)            # escaped above; only our <b> tags remain
        s.setWordWrap(True)
        lay.addWidget(s)


class VideoSearchDialog(Dialog):
    def __init__(self, win):
        super().__init__(win, "Search inside your videos",
                         "Type what was said. Click a result to play from that second.",
                         "mic", C["accent2"])
        self.setModal(False)
        self.win = win
        self.tr = win.transcriber
        self.setMinimumSize(760, 620)

        self.engine_banner = None
        if not transcript.whisper_path(win.m.settings) or not media.ffmpeg_path(win.m.settings):
            self.engine_banner = Banner("caution", "The speech engine isn't installed here. "
                                                   "It comes with the Windows installer.")
            self.root.addWidget(self.engine_banner)

        self.q = QLineEdit()
        self.q.setObjectName("Search")
        self.q.setPlaceholderText('Search what was said — e.g.  gradient descent   or  "exact phrase"')
        self.q.setClearButtonEnabled(True)
        self.q.textChanged.connect(lambda: self.debounce.start())
        sicon = QLabel(self.q)
        sicon.setPixmap(pixmap("search", C["faint"], 16))
        sicon.move(12, 10)
        sicon.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.root.addWidget(self.q)
        self.debounce = QTimer(self, singleShot=True, interval=180)
        self.debounce.timeout.connect(self.run_search)

        self.count = hint("")
        self.root.addWidget(self.count)
        self.results = QListWidget()
        self.results.setObjectName("Downloads")
        self.results.itemActivated.connect(self.play)
        self.results.itemClicked.connect(self.play)
        self.root.addWidget(self.results, 1)

        # jobs
        self.jobs_box = QVBoxLayout()
        self.jobs_box.setSpacing(4)
        self.root.addLayout(self.jobs_box)
        self.job_rows = {}
        self.seen_done = {id(j) for j in self.tr.jobs if j.state == "Done"}

        opts = QHBoxLayout()
        self.model = QComboBox()
        for k, (_, _, _, label) in transcript.MODELS.items():
            self.model.addItem(label, k)
        self.model.setCurrentIndex(max(0, self.model.findData(
            win.m.settings.get("transcribe_model", "base"))))
        self.model.currentIndexChanged.connect(self._save)
        self.lang = QComboBox()
        for k, label in transcript.LANGUAGES.items():
            self.lang.addItem(label, k)
        self.lang.setCurrentIndex(max(0, self.lang.findData(
            win.m.settings.get("transcribe_language", "auto"))))
        self.lang.currentIndexChanged.connect(self._save)
        opts.addWidget(QLabel("Accuracy"))
        opts.addWidget(self.model, 1)
        opts.addWidget(QLabel("Language"))
        opts.addWidget(self.lang)
        self.root.addLayout(opts)
        self.auto = Toggle("Make every finished video searchable automatically")
        self.auto.setChecked(bool(win.m.settings.get("transcribe_auto")))
        self.auto.toggled.connect(self._save)
        self.root.addWidget(self.auto)
        self.root.addWidget(hint("Speech is turned into text on this PC — nothing is uploaded. "
                                 "The speech model downloads once and is checked against its "
                                 "published fingerprint before use."))

        add = button("Add videos…", None, "plus")
        add.clicked.connect(self.add_files)
        allb = button("Make my finished downloads searchable", None, "film")
        allb.clicked.connect(self.add_downloads)
        close = button("Close", "Primary")
        close.clicked.connect(self.close)
        self.add_buttons(add, allb, close)

        self.timer = QTimer(self, interval=500)
        self.timer.timeout.connect(self.refresh_jobs)
        self.timer.start()
        self.refresh_jobs()
        self.run_search()

    # ------------------------------------------------------------------ settings
    def _save(self, *_):
        self.win.m.update_settings({"transcribe_model": self.model.currentData(),
                                    "transcribe_language": self.lang.currentData(),
                                    "transcribe_auto": self.auto.isChecked()})

    # ------------------------------------------------------------------ adding
    def add_files(self):
        exts = " ".join("*" + e for e in sorted(transcript.VIDEO_EXTS))
        files, _ = QFileDialog.getOpenFileNames(self, "Videos to make searchable", "",
                                                f"Video and audio ({exts})")
        n = sum(1 for f in files if self.tr.add(f, force=True))
        self._added(n)

    def add_downloads(self):
        n = 0
        for d in list(self.win.m.downloads):
            if d.status == "Completed" and d.path and transcript.can_transcribe(d.path) \
                    and os.path.exists(d.path) and self.tr.add(d.path):
                n += 1
        self._added(n, "All your finished videos are already searchable." if not n else None)

    def _added(self, n, none_text=None):
        if n:
            self.count.setText(f"Added {n} video{'s' if n != 1 else ''}. Each one takes about "
                               "a fifth of its length on a modern PC.")
        elif none_text:
            self.count.setText(none_text)
        self.refresh_jobs()

    # ------------------------------------------------------------------ jobs
    def refresh_jobs(self):
        live = [j for j in self.tr.jobs if not j.done or j.state == "Failed"][-6:]
        for j in list(self.job_rows):
            if j not in live:
                w = self.job_rows.pop(j)
                self.jobs_box.removeWidget(w)
                w.deleteLater()
        for j in live:
            if j not in self.job_rows:
                w = QWidget()
                row = QHBoxLayout(w)
                row.setContentsMargins(0, 0, 0, 0)
                w.lab = QLabel()
                w.lab.setObjectName("Muted")
                row.addWidget(w.lab, 1)
                w.bar = QProgressBar()
                w.bar.setFixedWidth(160)
                w.bar.setTextVisible(False)
                w.bar.setRange(0, 1000)
                row.addWidget(w.bar)
                w.x = button("", "Ghost", "x", C["muted"])
                w.x.setToolTip("Stop")
                w.x.clicked.connect(lambda _=False, j=j: self.tr.cancel(j))
                row.addWidget(w.x)
                self.job_rows[j] = w
                self.jobs_box.addWidget(w)
            w = self.job_rows[j]
            text = f"{j.name} — {j.state}"
            if j.state == "Failed":
                text += f": {j.error}"
            w.lab.setText(text)
            w.lab.setToolTip(text)
            w.bar.setValue(int(j.progress * 1000))
            w.bar.setVisible(not j.done)
            w.x.setVisible(not j.done)
        done = {id(j) for j in self.tr.jobs if j.state == "Done"}
        if done - self.seen_done:
            self.seen_done = done
            self.run_search()

    # ------------------------------------------------------------------ searching
    def run_search(self):
        text = self.q.text().strip()
        self.results.clear()
        idx = self.tr.index
        if not text:
            vids = idx.videos()
            self.count.setText(f"{len(vids)} video{'s' if len(vids) != 1 else ''} searchable."
                               if vids else "No videos are searchable yet — add some below.")
            return
        rows = idx.search(text)
        exists = {}
        for path, name, start, end, snip in rows:
            if path not in exists:
                exists[path] = os.path.exists(path)
            it = QListWidgetItem()
            it.setData(Qt.UserRole, (path, start))
            w = ResultRow(name, start, snip, exists[path])
            it.setSizeHint(w.sizeHint())
            self.results.addItem(it)
            self.results.setItemWidget(it, w)
        vids = len(exists)
        self.count.setText(f"{len(rows)} moment{'s' if len(rows) != 1 else ''} in {vids} "
                           f"video{'s' if vids != 1 else ''}." if rows else "Not found.")

    def play(self, item):
        path, start = item.data(Qt.UserRole)
        if not os.path.exists(path):
            self.win.toasts.show("That file is gone", "It was moved or deleted.", "caution")
            return
        self.win.play_at(path, max(0, start / 1000 - 1.5))

    def closeEvent(self, e):
        self.timer.stop()
        self.win.search_dlg = None
        super().closeEvent(e)
