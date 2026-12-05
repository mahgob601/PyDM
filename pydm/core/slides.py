"""Lecture → PDF: turn a lecture or talk video into a PDF of its slides.

Samples the video at 1 frame/second in small grayscale, splits each frame into a 16×9 grid and
keeps a frame as a new slide when
  * it has held still for STABLE_SECONDS (animations and builds settle first), and
  * at least CHANGED_SHARE of the grid differs from the last slide kept.
Movement confined to a few cells (a presenter's webcam in a corner, a mouse pointer) never
crosses that share, so it doesn't create pages. Near-duplicates of any earlier slide (the
speaker flipping back) are skipped. Each kept moment is then grabbed at full resolution and
written to a PDF with its timestamp.

ffmpeg runs with an argument list (never a shell) and reads only the given file.
"""
import os
import re
import subprocess
import tempfile

W, H = 160, 90            # analysis size
COLS, ROWS = 16, 9        # 10×10-pixel cells
CELL_DIFF = 14            # mean gray difference for a cell to count as changed
CHANGED_SHARE = 0.12      # share of cells that must change for a new slide
STABLE_SECONDS = 2        # a slide must hold this long
STILL_SHARE = 0.06        # under this much change counts as "still" (a webcam corner moves)
DUP_SHARE = 0.04          # this similar to an earlier slide = the same slide
MAX_SLIDES = 400
FRAME = W * H


class SlidesError(Exception):
    pass


def _cells(buf):
    """Mean brightness of each grid cell."""
    out = []
    cw, ch = W // COLS, H // ROWS
    for r in range(ROWS):
        for c in range(COLS):
            total = 0
            for y in range(r * ch, (r + 1) * ch):
                row = buf[y * W + c * cw: y * W + (c + 1) * cw]
                total += sum(row)
            out.append(total / (cw * ch))
    return out


def _changed(a, b):
    return sum(1 for x, y in zip(a, b) if abs(x - y) > CELL_DIFF) / len(a)


def _no_window():
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def find_slides(video, ffmpeg, cancel=None, progress=None, duration=None):
    """Seconds at which a new slide appears."""
    cmd = [ffmpeg, "-v", "error", "-nostdin", "-i", video, "-an", "-sn",
           "-vf", f"fps=1,scale={W}:{H}:flags=area,format=gray", "-f", "rawvideo", "pipe:1"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         creationflags=_no_window())
    kept, kept_cells = [], []
    prev = None
    still_since = None            # time the picture stopped changing
    candidate_added = False
    t = 0
    try:
        while True:
            if cancel is not None and cancel.is_set():
                raise SlidesError("Cancelled")
            buf = p.stdout.read(FRAME)
            if len(buf) < FRAME:
                break
            cells = _cells(buf)
            if prev is None or _changed(prev, cells) > STILL_SHARE:
                still_since, candidate_added = t, False      # moving: wait for it to settle
            elif not candidate_added and t - still_since >= STABLE_SECONDS:
                candidate_added = True
                new = not kept_cells or _changed(kept_cells[-1], cells) >= CHANGED_SHARE
                dup = any(_changed(k, cells) < DUP_SHARE for k in kept_cells)
                if new and not dup:
                    kept.append(max(0, still_since))
                    kept_cells.append(cells)
                    if len(kept) >= MAX_SLIDES:
                        break
            prev = cells
            t += 1
            if progress and duration:
                progress(min(0.9, t / duration * 0.9))
    finally:
        p.stdout.close()
        p.kill() if p.poll() is None else None
        err = p.stderr.read().decode("utf-8", "replace")
        p.wait()
    if t == 0:
        raise SlidesError("Couldn't read the video" + (f": {err.strip()[-200:]}" if err else ""))
    return kept


def duration_of(video, ffmpeg):
    r = subprocess.run([ffmpeg, "-nostdin", "-i", video], capture_output=True, text=True,
                       errors="replace", creationflags=_no_window())
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr)
    return int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else None


def _clock(s):
    s = int(s)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def make_pdf(video, ffmpeg, out_path=None, cancel=None, progress=None):
    """Write '<video name> - slides.pdf' next to the video. Returns (pdf_path, slide_count)."""
    from PIL import Image, ImageDraw, ImageFont
    from .util import unique_path
    if not os.path.isfile(video):
        raise SlidesError("The video file isn't there any more")
    dur = duration_of(video, ffmpeg)
    times = find_slides(video, ffmpeg, cancel, progress, dur)
    if not times:
        raise SlidesError("No slides found — this video doesn't look like a slide lecture")
    base = os.path.splitext(video)[0]
    out = out_path or unique_path(base + " - slides.pdf")
    pages = []
    with tempfile.TemporaryDirectory(prefix="pydm-slides-") as tmp:
        for i, t in enumerate(times):
            if cancel is not None and cancel.is_set():
                raise SlidesError("Cancelled")
            jpg = os.path.join(tmp, f"{i:04d}.jpg")
            subprocess.run([ffmpeg, "-v", "error", "-nostdin", "-ss", f"{t + 0.5:.2f}", "-i",
                            video, "-frames:v", "1", "-q:v", "2", "-y", jpg],
                           capture_output=True, creationflags=_no_window())
            if not os.path.exists(jpg):
                continue
            im = Image.open(jpg).convert("RGB")
            im.load()
            d = ImageDraw.Draw(im)
            label = f" {i + 1}  ·  {_clock(t)} "
            size = max(14, im.height // 40)
            try:
                font = ImageFont.load_default(size=size)
            except TypeError:
                font = ImageFont.load_default()
            box = d.textbbox((0, 0), label, font=font)
            bw, bh = box[2] - box[0] + 8, box[3] - box[1] + 8
            x, y = im.width - bw - 10, im.height - bh - 10
            d.rounded_rectangle((x, y, x + bw, y + bh), radius=6, fill=(17, 20, 28))
            d.text((x + 4, y + 4 - box[1]), label, fill=(230, 232, 240), font=font)
            pages.append(im)
            if progress:
                progress(0.9 + 0.1 * (i + 1) / len(times))
        if not pages:
            raise SlidesError("Couldn't capture the slides")
        pages[0].save(out, "PDF", save_all=True, append_images=pages[1:], resolution=150,
                      title=os.path.basename(base), creator="PyDM")
    return out, len(pages)
