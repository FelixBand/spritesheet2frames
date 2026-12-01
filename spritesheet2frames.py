#!/usr/bin/env python3
"""
Reverse_Engineer_Spritesheets.py - split Sparrow/Starling XML spritesheets
(TextureAtlas + SubTexture, the format used by Friday Night Funkin' and Flixel)
back into frames, grouped into animations.  One file: GUI + command line.

    python Reverse_Engineer_Spritesheets.py                    # no arguments -> GUI
    python Reverse_Engineer_Spritesheets.py sheet.xml -o out   # command line
    python Reverse_Engineer_Spritesheets.py folder --list      # show what was found

Input : a .xml (the .png is found next to it / via imagePath), a .png (its .xml is
        found next to it), or a folder (every TextureAtlas xml below it is processed).
Output: <out>/<Animation>/<Animation>0000.png ...   (e.g. BF idle dance/BF idle dance0000.png)

Frames are rebuilt the way the game draws them: the trimmed sprite is placed at
(-frameX, -frameY) inside its frameWidth x frameHeight frame. Because frames of one
animation often have different frame sizes, they can be put on one shared canvas
(aligned by the frame origin) so the animation does not jitter.

Requires: pip install pillow      (GUI also needs: pip install PyQt6)
"""
import argparse
import json
import math
import re
import sys
import xml.etree.ElementTree as ET
from collections import namedtuple
from pathlib import Path

from PIL import Image

Frame = namedtuple("Frame", "name x y w h fx fy fw fh rotated")
Anim = namedtuple("Anim", "name frames")

_TRAIL = re.compile(r"^(.*?)(\d+)$", re.S)
_BAD = re.compile(r'[<>:"|?*\x00-\x1f\\]+')


def safe_path(name, fallback="anim"):
    """Keep folder parts and case; only strip characters that are illegal in filenames."""
    parts = []
    for p in str(name).replace("\\", "/").split("/"):
        p = _BAD.sub("_", p).strip(" .")
        if p and p != "..":
            parts.append(p)
    return "/".join(parts) or fallback


def _int(v, default=0):
    try:
        return int(round(float(v)))
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------
def is_atlas_xml(path):
    try:
        for _, el in ET.iterparse(path, events=("start",)):
            return el.tag.lower() == "textureatlas"
    except (ET.ParseError, OSError):
        pass
    return False


def find_sheets(root):
    """[(xml_path, png_path)] for a .xml, a .png, or every atlas below a folder."""
    root = Path(root)
    if root.is_file():
        xmls = [root] if root.suffix.lower() == ".xml" else [root.with_suffix(".xml")]
    else:
        xmls = sorted(p for p in root.rglob("*.xml") if is_atlas_xml(p))
    out = []
    for x in xmls:
        if not x.exists():
            continue
        png = find_png(x, root if root.is_file() and root.suffix.lower() == ".png" else None)
        if png:
            out.append((x, png))
    return out


def find_png(xml_path, hint=None):
    if hint is not None and hint.exists():
        return hint
    try:
        ref = ET.parse(xml_path).getroot().attrib.get("imagePath")
    except (ET.ParseError, OSError):
        ref = None
    for cand in ([xml_path.parent / ref] if ref else []) + [xml_path.with_suffix(".png")]:
        if cand.exists():
            return cand
    for p in xml_path.parent.glob("*.png"):          # case-insensitive stem match
        if p.stem.casefold() == xml_path.stem.casefold():
            return p
    return None


class Sheet:
    def __init__(self, xml_path, png_path, rot_cw=False):
        self.xml_path, self.png_path, self.rot_cw = Path(xml_path), Path(png_path), rot_cw
        self.name = self.xml_path.stem
        self.image = Image.open(png_path).convert("RGBA")   # opened once, not per sprite
        self.frames = []
        for st in ET.parse(xml_path).getroot().iter("SubTexture"):
            a = st.attrib
            w, h = _int(a.get("width")), _int(a.get("height"))
            rotated = a.get("rotated", "false").lower() == "true"
            sw, sh = (h, w) if rotated else (w, h)       # size of the un-rotated sprite
            self.frames.append(Frame(
                a.get("name", ""), _int(a.get("x")), _int(a.get("y")), w, h,
                _int(a.get("frameX")), _int(a.get("frameY")),
                _int(a.get("frameWidth"), sw) or sw, _int(a.get("frameHeight"), sh) or sh,
                rotated))
        if not self.frames:
            raise ValueError(f"{xml_path.name}: no <SubTexture> entries found")

    def sprite(self, fr):
        spr = self.image.crop((fr.x, fr.y, fr.x + fr.w, fr.y + fr.h))
        if fr.rotated:
            # Sheets store rotated sprites turned 90 deg clockwise; undo that.
            spr = spr.transpose(Image.ROTATE_270 if self.rot_cw else Image.ROTATE_90)
        return spr

    @staticmethod
    def sprite_size(fr):
        return (fr.h, fr.w) if fr.rotated else (fr.w, fr.h)


def split_name(name, digits=0):
    """'eyeball_10003' -> ('eyeball_1', 3).  Returns (base, frame_number or None).

    Animate pads frame numbers to 4 digits, so when the trailing digit run is longer
    than that, the extra leading digits belong to the name (eyeball_1 + 0003), not to
    the frame number. digits > 0 forces exactly that many frame digits; 0 = auto.
    """
    m = _TRAIL.match(name)
    if not m:
        return name, None
    prefix, run = m.group(1), m.group(2)
    n = digits if digits > 0 else (4 if len(run) > 4 else len(run))
    n = min(n, len(run))
    prefix, run = prefix + run[:len(run) - n], run[len(run) - n:]
    return prefix, int(run)


def group_animations(frames, digits=0):
    """'AIdle0000', 'AIdle0001' ... -> Anim('AIdle', [frames in numeric order])."""
    groups, order = {}, []
    for fr in frames:
        base, num = split_name(fr.name, digits)
        base = base.rstrip(" _-") or "frames"
        num = 0 if num is None else num
        if base not in groups:
            groups[base] = []
            order.append(base)
        groups[base].append((num, fr))
    return [Anim(b, [f for _, f in sorted(groups[b], key=lambda t: (t[0], t[1].name))])
            for b in sorted(order, key=str.casefold)]


# ---------------------------------------------------------------------------
# Geometry / rendering
# ---------------------------------------------------------------------------
def frame_box(fr, tight):
    """Bounds of a frame in origin-aligned coordinates (x0, y0, x1, y1)."""
    sw, sh = Sheet.sprite_size(fr)
    x0, y0 = -fr.fx, -fr.fy
    box = (x0, y0, x0 + sw, y0 + sh)
    if not tight:
        box = (min(box[0], 0), min(box[1], 0), max(box[2], fr.fw), max(box[3], fr.fh))
    return box


def union_boxes(boxes):
    boxes = list(boxes)
    if not boxes:
        return None
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))


def anim_box(anim, tight):
    return union_boxes(frame_box(f, tight) for f in anim.frames)


def canvas_for(box, scale, pad):
    """(W, H, ox, oy) of the output canvas for a bounding box."""
    ox = math.floor(box[0] * scale) - pad
    oy = math.floor(box[1] * scale) - pad
    return (max(1, math.ceil(box[2] * scale) + pad - ox),
            max(1, math.ceil(box[3] * scale) + pad - oy), ox, oy)


def render_frame(sheet, fr, canvas, scale):
    W, H, ox, oy = canvas
    spr = sheet.sprite(fr)
    if scale != 1:
        spr = spr.resize((max(1, round(spr.width * scale)), max(1, round(spr.height * scale))),
                         Image.LANCZOS)
    out = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    out.paste(spr, (round(-fr.fx * scale) - ox, round(-fr.fy * scale) - oy))
    return out


def export_anims(sheet, anims, outdir, *, scale=1.0, pad=0, tight=False, unify="anim",
                 renumber=True, digits=4, keep_folders=True, apng=False, contact=False,
                 fps=24, progress=None, cancelled=None, log=print):
    """Write the given animations; returns the number of frames written.

    unify: 'anim' one canvas per animation, 'all' one canvas for everything exported,
           'frame' every frame on its own canvas (its original frame size).
    """
    outdir = Path(outdir)
    total = sum(len(a.frames) for a in anims)
    done = 0
    gbox = union_boxes(anim_box(a, tight) for a in anims) if unify == "all" else None
    used = set()
    outdir.mkdir(parents=True, exist_ok=True)

    for a in anims:
        if cancelled and cancelled():
            log("Cancelled.")
            break
        parts = safe_path(a.name).split("/")
        base, parents = parts[-1], (parts[:-1] if keep_folders else [])
        cand, k = base, 2
        while "/".join((*parents, cand)).casefold() in used:
            cand, k = f"{base}_{k}", k + 1
        used.add("/".join((*parents, cand)).casefold())
        fd = outdir.joinpath(*parents, cand)
        fd.mkdir(parents=True, exist_ok=True)

        box = gbox or (anim_box(a, tight) if unify == "anim" else None)
        canvas = canvas_for(box, scale, pad) if box else None
        keep, stopped, sizes = [], False, set()
        for i, fr in enumerate(a.frames):
            if cancelled and cancelled():
                stopped = True
                break
            cv = canvas or canvas_for(frame_box(fr, tight), scale, pad)
            img = render_frame(sheet, fr, cv, scale)
            fname = f"{cand}{i:0{digits}d}" if renumber else safe_path(fr.name).split("/")[-1]
            img.save(fd / f"{fname}.png")
            sizes.add(img.size)
            if apng or contact:
                keep.append(img)
            done += 1
            if progress:
                progress(done, total)
        if stopped:
            log("Cancelled.")
            break

        if apng and keep and len(sizes) == 1:
            keep[0].save(fd / f"{cand}.apng", save_all=True, append_images=keep[1:],
                         duration=round(1000 / fps), loop=0, disposal=1)
        if contact and keep and len(sizes) == 1:
            W, H = keep[0].size
            cols = math.ceil(math.sqrt(len(keep)))
            sheet_img = Image.new("RGBA", (cols * W, math.ceil(len(keep) / cols) * H), (0, 0, 0, 0))
            meta = {"name": cand, "fps": fps, "cell": [W, H], "frames": []}
            for i, fr_img in enumerate(keep):
                x, y = (i % cols) * W, (i // cols) * H
                sheet_img.alpha_composite(fr_img, (x, y))
                meta["frames"].append({"index": i, "x": x, "y": y, "w": W, "h": H})
            sheet_img.save(fd / f"{cand}_sheet.png")
            (fd / f"{cand}_sheet.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        note = "" if len(sizes) == 1 else "  (frame sizes differ: use a shared canvas for apng/sheet)"
        sz = f" ({next(iter(sizes))[0]}x{next(iter(sizes))[1]})" if len(sizes) == 1 else ""
        log(f"  + {'/'.join((*parents, cand))}: {len(a.frames)} frames{sz}{note}")
    return done


def filter_anims(anims, terms):
    if not terms:
        return anims
    return [a for a in anims if any(t.casefold() in a.name.casefold() for t in terms)]


def _build_gui(initial=None):
    import traceback

    from PyQt6.QtCore import QObject, QSettings, Qt, QThread, QTimer, QUrl, pyqtSignal
    from PyQt6.QtGui import QBrush, QColor, QDesktopServices, QImage, QPainter, QPixmap
    from PyQt6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox,
                                 QDoubleSpinBox, QFileDialog, QFormLayout, QGroupBox,
                                 QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox,
                                 QPlainTextEdit, QProgressBar, QPushButton, QSlider,
                                 QScrollArea, QSpinBox, QSplitter, QStyleFactory, QToolButton, QTreeWidget,
                                 QTreeWidgetItem, QVBoxLayout, QWidget)

    IDX = Qt.ItemDataRole.UserRole
    BACKGROUNDS = ["Checkerboard", "Dark", "Light", "Green screen", "Magenta"]
    UNIFY = ["anim", "all", "frame"]


    class Preview(QWidget):
        """Shows one frame over a selectable background, scaled to fit."""

        def __init__(self):
            super().__init__()
            self.setMinimumSize(160, 160)
            self.pix = None
            self.bg = "Checkerboard"
            tile = QPixmap(16, 16)
            tile.fill(QColor(200, 200, 200))
            p = QPainter(tile)
            p.fillRect(0, 0, 8, 8, QColor(150, 150, 150))
            p.fillRect(8, 8, 8, 8, QColor(150, 150, 150))
            p.end()
            self.tile = tile

        def set_image(self, pil_img):
            if pil_img is None:
                self.pix = None
            else:
                data = pil_img.tobytes("raw", "RGBA")
                qi = QImage(data, pil_img.width, pil_img.height, 4 * pil_img.width,
                            QImage.Format.Format_RGBA8888).copy()
                self.pix = QPixmap.fromImage(qi)
            self.update()

        def set_background(self, name):
            self.bg = name
            self.update()

        def paintEvent(self, _):
            p = QPainter(self)
            colors = {"Dark": "#202020", "Light": "#f0f0f0",
                      "Green screen": "#00b140", "Magenta": "#ff00ff"}
            if self.bg in colors:
                p.fillRect(self.rect(), QColor(colors[self.bg]))
            else:
                p.fillRect(self.rect(), QBrush(self.tile))
            if self.pix:
                p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                area = self.rect().adjusted(6, 6, -6, -6)
                k = min(area.width() / self.pix.width(), area.height() / self.pix.height(), 4.0)
                w, h = int(self.pix.width() * k), int(self.pix.height() * k)
                p.drawPixmap(area.center().x() - w // 2, area.center().y() - h // 2, w, h, self.pix)
            p.end()


    class ExportWorker(QObject):
        log = pyqtSignal(str)
        progress = pyqtSignal(int, int)
        finished = pyqtSignal(int, str)  # frames written, error text ('' if ok)

        def __init__(self, sheet, anims, outdir, opts):
            super().__init__()
            self.sheet, self.anims, self.outdir, self.opts = sheet, anims, outdir, opts
            self._cancel = False

        def cancel(self):
            self._cancel = True

        def run(self):
            try:
                n = export_anims(
                    self.sheet, self.anims, self.outdir,
                    progress=lambda d, t: self.progress.emit(d, t),
                    cancelled=lambda: self._cancel, log=self.log.emit, **self.opts)
                self.finished.emit(n, "")
            except Exception:
                self.finished.emit(0, traceback.format_exc())


    class MainWindow(QMainWindow):
        def __init__(self, initial=None):
            super().__init__()
            self.initial = initial
            self.setWindowTitle("Reverse Engineer Spritesheets")
            avail = QApplication.primaryScreen().availableGeometry()
            self.resize(min(1100, int(avail.width() * 0.9)), min(740, int(avail.height() * 0.85)))
            self.setMinimumSize(640, 440)
            self.setAcceptDrops(True)
            self.settings = QSettings("reverse_engineer_spritesheets", "gui")

            self.sheet = None
            self.pairs = []                       # [(xml, png)] found at the chosen path
            self.anims = []
            self.cache = {}                       # rendered preview frames
            self.canvas = None
            self.cur = None                       # anim index being previewed
            self.thread = self.worker = None
            self.timer = QTimer(self, timeout=self.next_frame)

            self.build_ui()
            self.load_settings()
            self.statusBar().showMessage("Open a spritesheet (.xml / .png) or drop one onto the window.")

        # ---- UI ---------------------------------------------------------------
        def build_ui(self):
            self.path_edit = QLineEdit()
            self.path_edit.setPlaceholderText("Spritesheet .xml / .png, or a folder of them")
            self.path_edit.editingFinished.connect(self.path_edited)
            open_btn = QPushButton("Open…")
            open_btn.clicked.connect(self.browse_file)
            folder_btn = QPushButton("Folder…")
            folder_btn.clicked.connect(self.browse_folder)
            self.sheet_combo = QComboBox()
            self.sheet_combo.setVisible(False)
            self.sheet_combo.currentIndexChanged.connect(lambda _: self.load_sheet(keep=False))

            top = QHBoxLayout()
            top.addWidget(QLabel("Sheet:"))
            top.addWidget(self.path_edit, 1)
            top.addWidget(open_btn)
            top.addWidget(folder_btn)

            self.filter = QLineEdit()
            self.filter.setPlaceholderText("Filter animations…")
            self.filter.setClearButtonEnabled(True)
            self.filter.textChanged.connect(self.apply_filter)
            self.tree = QTreeWidget()
            self._tree_style = QStyleFactory.create("Fusion")   # native style may hide item checkboxes on macOS
            if self._tree_style is not None:
                self.tree.setStyle(self._tree_style)
            self.tree.setHeaderLabels(["Animation", "Frames"])
            self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
            self.tree.header().setStretchLastSection(False)
            self.tree.header().setSectionResizeMode(0, self.tree.header().ResizeMode.Stretch)
            self.tree.currentItemChanged.connect(self.current_changed)
            self.tree.itemChanged.connect(self.items_changed)
            row = QHBoxLayout()
            for text, fn in (("All", lambda: self.set_all(True)), ("None", lambda: self.set_all(False)),
                             ("Invert", self.invert)):
                b = QPushButton(text)
                b.clicked.connect(fn)
                row.addWidget(b)
            row.addStretch(1)
            self.count_label = QLabel("")
            row.addWidget(self.count_label)

            left = QWidget()
            lv = QVBoxLayout(left)
            lv.setContentsMargins(0, 0, 0, 0)
            lv.addWidget(self.sheet_combo)
            lv.addWidget(self.filter)
            lv.addWidget(self.tree, 1)
            lv.addLayout(row)

            self.preview = Preview()
            self.play_btn = QToolButton()
            self.play_btn.setText("Pause")
            self.play_btn.clicked.connect(self.toggle_play)
            self.slider = QSlider(Qt.Orientation.Horizontal)
            self.slider.setMinimumWidth(80)
            self.slider.valueChanged.connect(self.show_frame)
            self.frame_label = QLabel("–")
            self.fps_spin = QSpinBox()
            self.fps_spin.setRange(1, 240)
            self.fps_spin.setValue(24)
            self.fps_spin.setSuffix(" fps")
            self.fps_spin.valueChanged.connect(self.fps_changed)
            self.bg_combo = QComboBox()
            self.bg_combo.addItems(BACKGROUNDS)
            self.bg_combo.currentTextChanged.connect(self.preview.set_background)
            ctl = QHBoxLayout()
            ctl.addWidget(self.play_btn)
            ctl.addWidget(self.slider, 1)
            ctl.addWidget(self.frame_label)
            ctl.addWidget(self.fps_spin)
            ctl.addWidget(self.bg_combo)

            self.scale_spin = QDoubleSpinBox()
            self.scale_spin.setRange(0.05, 16)
            self.scale_spin.setSingleStep(0.25)
            self.scale_spin.setValue(1.0)
            self.scale_spin.valueChanged.connect(self.options_changed)
            self.fdig_spin = QSpinBox()
            self.fdig_spin.setRange(0, 9)
            self.fdig_spin.setSpecialValueText("Auto")
            self.fdig_spin.setToolTip("How many trailing digits of a frame name are the frame number.\n"
                                      "Auto uses 4 when the digit run is longer (eyeball_10003 -> eyeball_1 + 0003).")
            self.fdig_spin.valueChanged.connect(lambda _: self.load_sheet(keep=False))
            self.pad_spin = QSpinBox()
            self.pad_spin.setRange(0, 512)
            self.pad_spin.valueChanged.connect(self.options_changed)
            self.unify_combo = QComboBox()
            self.unify_combo.addItems(["One canvas per animation (no jitter)",
                                       "One canvas for everything selected",
                                       "Each frame on its own canvas"])
            self.unify_combo.currentIndexChanged.connect(self.options_changed)
            self.tight_cb = QCheckBox("Crop to sprites (ignore frameWidth/frameHeight)")
            self.tight_cb.toggled.connect(self.options_changed)
            self.renum_cb = QCheckBox("Renumber frames from 0000 (AIdle0000…)")
            self.renum_cb.setChecked(True)
            self.folders_cb = QCheckBox("Mirror folders in animation names (a/b0000 → a/b/)")
            self.folders_cb.setChecked(True)
            self.rot_cb = QCheckBox("Flip rotated-sprite direction")
            self.rot_cb.toggled.connect(lambda _: self.load_sheet(keep=True))
            self.apng_cb = QCheckBox("Also save animated PNG (.apng)")
            self.sheet_cb = QCheckBox("Also save re-packed sheet + JSON")
            self.open_cb = QCheckBox("Open folder when done")
            self.open_cb.setChecked(True)

            opts = QGroupBox("Options")
            form = QFormLayout(opts)
            form.addRow("Scale:", self.scale_spin)
            form.addRow("Padding:", self.pad_spin)
            form.addRow("Frame digits:", self.fdig_spin)
            form.addRow("Canvas:", self.unify_combo)
            for w in (self.tight_cb, self.renum_cb, self.folders_cb, self.rot_cb, self.apng_cb,
                      self.sheet_cb, self.open_cb):
                form.addRow(w)

            self.out_edit = QLineEdit()
            out_btn = QPushButton("Browse…")
            out_btn.clicked.connect(self.browse_out)
            out_row = QHBoxLayout()
            out_row.addWidget(QLabel("Output:"))
            out_row.addWidget(self.out_edit, 1)
            out_row.addWidget(out_btn)

            self.export_btn = QPushButton("Export selected")
            self.export_btn.setDefault(True)
            self.export_btn.setEnabled(False)
            self.export_btn.clicked.connect(self.start_export)
            self.cancel_btn = QPushButton("Cancel")
            self.cancel_btn.setEnabled(False)
            self.cancel_btn.clicked.connect(self.cancel_export)
            self.bar = QProgressBar()
            run_row = QHBoxLayout()
            run_row.addWidget(self.bar, 1)
            run_row.addWidget(self.cancel_btn)
            run_row.addWidget(self.export_btn)

            self.log = QPlainTextEdit()
            self.log.setReadOnly(True)
            self.log.setMaximumHeight(70)
            self.log.setPlaceholderText("Log")

            right = QWidget()
            rv = QVBoxLayout(right)
            rv.setContentsMargins(0, 0, 0, 0)
            rv.addWidget(self.preview, 1)
            rv.addLayout(ctl)
            scroll = QScrollArea()
            scroll.setWidget(opts)
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QScrollArea.Shape.NoFrame)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            scroll.setMinimumHeight(110)
            rv.addWidget(scroll)

            split = QSplitter()
            split.addWidget(left)
            split.addWidget(right)
            split.setStretchFactor(0, 2)
            split.setStretchFactor(1, 3)

            central = QWidget()
            v = QVBoxLayout(central)
            v.addLayout(top)
            v.addWidget(split, 1)
            v.addLayout(out_row)
            v.addLayout(run_row)
            v.addWidget(self.log)
            self.setCentralWidget(central)

        # ---- settings -----------------------------------------------------------
        def load_settings(self):
            s = self.settings
            self.out_edit.setText(s.value("out", "", str))
            self.scale_spin.setValue(float(s.value("scale", 1.0)))
            self.pad_spin.setValue(int(s.value("pad", 0)))
            self.unify_combo.setCurrentIndex(int(s.value("unify", 0)))
            for key, cb, default in (("tight", self.tight_cb, False), ("renum", self.renum_cb, True),
                                     ("folders", self.folders_cb, True), ("apng", self.apng_cb, False),
                                     ("sheet", self.sheet_cb, False), ("open", self.open_cb, True)):
                cb.setChecked(s.value(key, default, bool))
            self.bg_combo.setCurrentText(s.value("bg", BACKGROUNDS[0], str))
            last = s.value("path", "", str)
            if last and not self.initial and Path(last).exists():
                self.path_edit.setText(last)
                QTimer.singleShot(0, lambda: self.open_path(last))

        def closeEvent(self, e):
            self.cancel_export()
            if self.thread:
                self.thread.wait(5000)
            s = self.settings
            s.setValue("out", self.out_edit.text())
            s.setValue("scale", self.scale_spin.value())
            s.setValue("pad", self.pad_spin.value())
            s.setValue("unify", self.unify_combo.currentIndex())
            for key, cb in (("tight", self.tight_cb), ("renum", self.renum_cb), ("folders", self.folders_cb),
                            ("apng", self.apng_cb), ("sheet", self.sheet_cb), ("open", self.open_cb)):
                s.setValue(key, cb.isChecked())
            s.setValue("bg", self.bg_combo.currentText())
            s.setValue("path", self.path_edit.text())
            super().closeEvent(e)

        def dragEnterEvent(self, e):
            if e.mimeData().hasUrls():
                e.acceptProposedAction()

        def dropEvent(self, e):
            urls = e.mimeData().urls()
            if urls:
                self.open_path(urls[0].toLocalFile())

        # ---- loading --------------------------------------------------------------
        def browse_file(self):
            f, _ = QFileDialog.getOpenFileName(self, "Open spritesheet", self.path_edit.text(),
                                               "Spritesheets (*.xml *.png)")
            if f:
                self.open_path(f)

        def browse_folder(self):
            d = QFileDialog.getExistingDirectory(self, "Choose a folder of spritesheets", self.path_edit.text())
            if d:
                self.open_path(d)

        def path_edited(self):
            text = self.path_edit.text().strip().strip('"')
            if text and text != getattr(self, "_opened", None):
                self.open_path(text)

        def open_path(self, text):
            text = text.strip().strip('"')
            if not text:
                return
            p = Path(text)
            if not p.exists():
                self.statusBar().showMessage(f"Not found: {p}")
                return
            pairs = find_sheets(p)
            if not pairs:
                QMessageBox.warning(self, "No spritesheet found",
                                    f"No Sparrow/Starling XML with a matching PNG found for\n{p}")
                return
            self.path_edit.setText(str(p))
            self._opened = str(p)
            self.pairs = pairs
            self.sheet_combo.blockSignals(True)
            self.sheet_combo.clear()
            for x, _png in pairs:
                self.sheet_combo.addItem(x.name)
            self.sheet_combo.blockSignals(False)
            self.sheet_combo.setVisible(len(pairs) > 1)
            if not self.out_edit.text():
                self.out_edit.setText(str((p if p.is_dir() else p.parent) / "export"))
            self.load_sheet()

        def load_sheet(self, keep=False):
            if not self.pairs:
                return
            xml_path, png_path = self.pairs[max(0, self.sheet_combo.currentIndex())]
            ticked = {a.name for a in (self.anims[i] for i in self.checked_indices())} if keep else None
            self.stop_preview()
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                self.sheet = Sheet(xml_path, png_path, rot_cw=self.rot_cb.isChecked())
                self.anims = group_animations(self.sheet.frames, self.fdig_spin.value())
            except Exception as ex:
                self.sheet, self.anims = None, []
                QMessageBox.critical(self, "Could not load spritesheet", str(ex))
            finally:
                QApplication.restoreOverrideCursor()
            self.cache.clear()
            self.fill_tree(ticked)
            if self.sheet:
                self.statusBar().showMessage(f"{len(self.anims)} animation(s), {len(self.sheet.frames)} "
                                             f"frames in {xml_path.name}")

        def fill_tree(self, ticked=None):
            self.tree.blockSignals(True)
            self.tree.clear()
            folders = {}
            for i, a in enumerate(self.anims):
                parts = safe_path(a.name).split("/")
                parent = self.tree.invisibleRootItem()
                for k in range(len(parts) - 1):
                    key = tuple(parts[:k + 1])
                    if key not in folders:
                        it = QTreeWidgetItem(parent, [parts[k], ""])
                        it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable
                                    | Qt.ItemFlag.ItemIsAutoTristate)
                        it.setCheckState(0, Qt.CheckState.Unchecked)
                        it.setExpanded(True)
                        folders[key] = it
                    parent = folders[key]
                leaf = QTreeWidgetItem(parent, [parts[-1], str(len(a.frames))])
                leaf.setFlags(leaf.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                on = True if ticked is None else a.name in ticked
                leaf.setCheckState(0, Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
                leaf.setData(0, IDX, i)
                leaf.setTextAlignment(1, Qt.AlignmentFlag.AlignRight)
            self.tree.blockSignals(False)
            self.apply_filter()
            self.update_count()
            first = next(iter(self.leaves()), None)
            if first:
                self.tree.setCurrentItem(first)
            else:
                self.current_changed(None)

        # ---- tree helpers ---------------------------------------------------------
        def leaves(self, root=None):
            root = root or self.tree.invisibleRootItem()
            for i in range(root.childCount()):
                c = root.child(i)
                if c.childCount():
                    yield from self.leaves(c)
                else:
                    yield c

        def checked_indices(self):
            return [l.data(0, IDX) for l in self.leaves() if l.checkState(0) == Qt.CheckState.Checked]

        def _bulk(self, fn):
            self.tree.blockSignals(True)
            for l in self.leaves():
                if not l.isHidden():
                    l.setCheckState(0, fn(l))
            self.tree.blockSignals(False)
            self.tree.viewport().update()
            self.items_changed()

        def set_all(self, state):
            self._bulk(lambda l: Qt.CheckState.Checked if state else Qt.CheckState.Unchecked)

        def invert(self):
            self._bulk(lambda l: Qt.CheckState.Unchecked if l.checkState(0) == Qt.CheckState.Checked
                       else Qt.CheckState.Checked)

        def apply_filter(self):
            term = self.filter.text().strip().casefold()

            def visit(item):
                if not item.childCount():
                    vis = not term or term in self.full_name(item).casefold()
                    item.setHidden(not vis)
                    return vis
                vis = any([visit(item.child(i)) for i in range(item.childCount())])
                item.setHidden(not vis)
                return vis

            root = self.tree.invisibleRootItem()
            for i in range(root.childCount()):
                visit(root.child(i))

        @staticmethod
        def full_name(item):
            parts = []
            while item is not None:
                parts.append(item.text(0))
                item = item.parent()
            return "/".join(reversed(parts))

        def items_changed(self, *_):
            self.update_count()
            self.refresh_canvas()
            self.show_frame()

        def update_count(self):
            idx = self.checked_indices()
            frames = sum(len(self.anims[i].frames) for i in idx)
            self.count_label.setText(f"{len(idx)} of {len(self.anims)} selected · {frames} frames")
            self.export_btn.setEnabled(bool(idx) and self.thread is None)

        # ---- preview --------------------------------------------------------------
        def current_changed(self, item, _=None):
            self.cur = item.data(0, IDX) if item is not None else None
            self.cache.clear()
            if self.cur is None:
                self.stop_preview()
                self.preview.set_image(None)
                self.slider.setRange(0, 0)
                self.frame_label.setText("–")
                return
            self.slider.blockSignals(True)
            self.slider.setRange(0, max(0, len(self.anims[self.cur].frames) - 1))
            self.slider.setValue(0)
            self.slider.blockSignals(False)
            self.refresh_canvas()
            self.show_frame()
            self.start_preview()

        def refresh_canvas(self):
            """Shared canvas for the preview, or None when every frame gets its own."""
            self.cache.clear()
            self.canvas = None
            if self.cur is None or self.sheet is None:
                return
            mode, tight = UNIFY[self.unify_combo.currentIndex()], self.tight_cb.isChecked()
            if mode == "anim":
                box = anim_box(self.anims[self.cur], tight)
            elif mode == "all":
                idx = set(self.checked_indices()) | {self.cur}
                box = union_boxes(anim_box(self.anims[i], tight) for i in idx)
            else:
                return
            self.canvas = canvas_for(box, self.scale_spin.value(), self.pad_spin.value())

        def show_frame(self, *_):
            if self.cur is None or self.sheet is None:
                self.preview.set_image(None)
                return
            i = self.slider.value()
            fr = self.anims[self.cur].frames[i]
            if i not in self.cache:
                cv = self.canvas or canvas_for(frame_box(fr, self.tight_cb.isChecked()),
                                               self.scale_spin.value(), self.pad_spin.value())
                self.cache[i] = render_frame(self.sheet, fr, cv, self.scale_spin.value())
            img = self.cache[i]
            self.preview.set_image(img)
            self.frame_label.setText(f"{i + 1}/{self.slider.maximum() + 1}  ·  {img.width}×{img.height}")

        def options_changed(self, *_):
            self.refresh_canvas()
            self.show_frame()

        def next_frame(self):
            if self.slider.maximum() > 0:
                self.slider.setValue((self.slider.value() + 1) % (self.slider.maximum() + 1))

        def start_preview(self):
            self.timer.start(max(1, round(1000 / self.fps_spin.value())))
            self.play_btn.setText("Pause")

        def stop_preview(self):
            self.timer.stop()
            self.play_btn.setText("Play")

        def toggle_play(self):
            self.stop_preview() if self.timer.isActive() else self.start_preview()

        def fps_changed(self, v):
            if self.timer.isActive():
                self.timer.start(max(1, round(1000 / v)))

        # ---- export ---------------------------------------------------------------
        def browse_out(self):
            d = QFileDialog.getExistingDirectory(self, "Output folder", self.out_edit.text())
            if d:
                self.out_edit.setText(d)

        def start_export(self):
            idx = self.checked_indices()
            out = self.out_edit.text().strip()
            if not idx or self.sheet is None:
                return
            if not out:
                QMessageBox.information(self, "Output folder", "Choose an output folder first.")
                return
            anims = [self.anims[i] for i in idx]
            opts = dict(scale=self.scale_spin.value(), pad=self.pad_spin.value(),
                        tight=self.tight_cb.isChecked(), unify=UNIFY[self.unify_combo.currentIndex()],
                        renumber=self.renum_cb.isChecked(), keep_folders=self.folders_cb.isChecked(),
                        apng=self.apng_cb.isChecked(), contact=self.sheet_cb.isChecked(),
                        fps=self.fps_spin.value())
            self.log.clear()
            self.log.appendPlainText(f"Exporting {len(anims)} animation(s) to {out}")
            self.bar.setValue(0)
            self.set_busy(True)
            self.worker = ExportWorker(self.sheet, anims, Path(out), opts)
            self.thread = QThread()
            self.worker.moveToThread(self.thread)
            self.thread.started.connect(self.worker.run)
            self.worker.log.connect(self.log.appendPlainText)
            self.worker.progress.connect(self.on_progress)
            self.worker.finished.connect(self.on_finished)
            self.thread.start()

        def on_progress(self, done, total):
            self.bar.setMaximum(total)
            self.bar.setValue(done)

        def on_finished(self, n, err):
            self.thread.quit()
            self.thread.wait()
            cancelled = self.worker._cancel
            self.thread = self.worker = None
            self.set_busy(False)
            if err:
                self.log.appendPlainText(err)
                QMessageBox.critical(self, "Export failed", err.strip().splitlines()[-1])
                return
            self.log.appendPlainText(f"{'Stopped after' if cancelled else 'Done:'} {n} frames written.")
            self.statusBar().showMessage(f"{n} frames written to {self.out_edit.text()}")
            if not cancelled and self.open_cb.isChecked():
                QDesktopServices.openUrl(QUrl.fromLocalFile(self.out_edit.text()))

        def cancel_export(self):
            if self.worker:
                self.worker.cancel()

        def set_busy(self, busy):
            self.export_btn.setEnabled(not busy and bool(self.checked_indices()))
            self.cancel_btn.setEnabled(busy)
            self.tree.setEnabled(not busy)


    app = QApplication.instance() or QApplication(sys.argv[:1])
    win = MainWindow(initial)
    win.show()
    if initial:
        win.open_path(initial)
    return win, app


def run_cli(args):
    found = find_sheets(args.input)
    if not found:
        raise SystemExit("No Sparrow/Starling XML + PNG pair found at that path.")
    out = Path(args.out)
    root = Path(args.input)
    for xml_path, png_path in found:
        print(f"\n== {xml_path}")
        try:
            sheet = Sheet(xml_path, png_path, rot_cw=args.rot_cw)
        except Exception as ex:
            print(f"  ! skipped: {ex}", file=sys.stderr)
            continue
        anims = filter_anims(group_animations(sheet.frames, args.frame_digits), args.only)
        if args.list:
            for a in anims:
                sizes = {Sheet.sprite_size(f) for f in a.frames}
                print(f"  {a.name:40s} {len(a.frames):4d} frames  sprite {min(sizes)[0]}x{min(sizes)[1]}"
                      + (f" .. {max(sizes)[0]}x{max(sizes)[1]}" if len(sizes) > 1 else ""))
            continue
        sub = out / safe_path(sheet.name) if len(found) > 1 else out
        export_anims(sheet, anims, sub, scale=args.scale, pad=args.pad, tight=args.tight,
                     unify=args.unify, renumber=not args.keep_names, digits=args.digits,
                     keep_folders=not args.flat, apng=args.apng, contact=args.sheet, fps=args.fps)


def run_gui(initial=None):
    try:
        import PyQt6  # noqa: F401
    except ImportError:
        raise SystemExit("The GUI needs PyQt6:  pip install PyQt6")
    win, app = _build_gui(initial)
    sys.exit(app.exec())


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    ap = argparse.ArgumentParser(
        description="Split Sparrow/Starling XML spritesheets into frames grouped by animation. "
                    "Run with no arguments to open the GUI.")
    ap.add_argument("input", nargs="?", help="a .xml, a .png, or a folder to search")
    ap.add_argument("-o", "--out", default="out", help="output folder (default: out)")
    ap.add_argument("--gui", action="store_true", help="open the GUI (optionally on `input`)")
    ap.add_argument("--list", action="store_true", help="list animations and exit")
    ap.add_argument("--only", nargs="+", help="only animations whose name contains one of these")
    ap.add_argument("--scale", type=float, default=1.0, help="output scale (default 1.0)")
    ap.add_argument("--pad", type=int, default=0, help="padding around frames in px (default 0)")
    ap.add_argument("--tight", action="store_true",
                    help="crop to the sprites instead of keeping the full frameWidth x frameHeight area")
    ap.add_argument("--unify", choices=["anim", "all", "frame"], default="anim",
                    help="canvas: one per animation (default), one for everything, or one per frame")
    ap.add_argument("--keep-names", action="store_true",
                    help="keep the sheet's own frame names instead of renumbering from 0000")
    ap.add_argument("--digits", type=int, default=4, help="digits in renumbered frames (default 4)")
    ap.add_argument("--frame-digits", type=int, default=0,
                    help="how many trailing digits of a frame name are the frame number "
                         "(default 0 = auto: 4 when the digit run is longer, e.g. eyeball_10003)")
    ap.add_argument("--flat", action="store_true", help="don't mirror folders in animation names")
    ap.add_argument("--apng", action="store_true", help="also write an animated PNG per animation")
    ap.add_argument("--sheet", action="store_true", help="also write a re-packed sheet + JSON per animation")
    ap.add_argument("--fps", type=int, default=24, help="fps for --apng / --sheet (default 24)")
    ap.add_argument("--rot-cw", action="store_true",
                    help="flip the un-rotation direction if rotated sprites come out sideways")
    args = ap.parse_args(argv)

    if args.gui or not argv:
        return run_gui(args.input)
    if not args.input:
        ap.error("an input is required for command-line use (or run with no arguments for the GUI)")
    run_cli(args)


if __name__ == "__main__":
    main()
