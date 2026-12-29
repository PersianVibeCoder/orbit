"""Orbit desktop window: minimal shortcut recorder, appearance, drop zone, and PersianVibeCoder copyright."""
import os
import time

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFontDatabase, QIcon, QKeySequence, QPixmap
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QFileDialog, QFrame, QHBoxLayout, QLabel,
    QMainWindow, QPushButton, QSlider, QVBoxLayout, QWidget,
)

from . import app as orbit_app
from . import ops


ACCENT_PRESETS = [
    ("#9fe6f5", "Cyan"),
    ("#c4b5fd", "Lavender"),
    ("#a7f3d0", "Mint"),
    ("#fbcfe8", "Rose"),
    ("#fde68a", "Amber"),
    ("#e2e8f0", "Silver"),
]

_MOD_KEYS = {
    Qt.Key.Key_Shift, Qt.Key.Key_Control, Qt.Key.Key_Alt, Qt.Key.Key_Meta,
    Qt.Key.Key_Super_L, Qt.Key.Key_Super_R, Qt.Key.Key_AltGr, Qt.Key.Key_CapsLock,
}

_QT_KEY_NAMES = {
    Qt.Key.Key_Space: "Space",
    Qt.Key.Key_Return: "Return",
    Qt.Key.Key_Enter: "Return",
    Qt.Key.Key_Tab: "Tab",
    Qt.Key.Key_Backspace: "Backspace",
    Qt.Key.Key_Delete: "Delete",
    Qt.Key.Key_Up: "Up",
    Qt.Key.Key_Down: "Down",
    Qt.Key.Key_Left: "Left",
    Qt.Key.Key_Right: "Right",
    Qt.Key.Key_Home: "Home",
    Qt.Key.Key_End: "End",
    Qt.Key.Key_PageUp: "PageUp",
    Qt.Key.Key_PageDown: "PageDown",
}


def _load_fonts():
    d = os.path.join(os.path.dirname(__file__), "fonts")
    fams = set()
    if os.path.isdir(d):
        for f in os.listdir(d):
            if f.endswith(".ttf"):
                i = QFontDatabase.addApplicationFont(os.path.join(d, f))
                fams.update(QFontDatabase.applicationFontFamilies(i))
    sans = "Geist" if "Geist" in fams else QApplication.font().family()
    mono = "Geist Mono" if "Geist Mono" in fams else "Monospace"
    return sans, mono


def _icon_path():
    p = os.path.join(os.path.dirname(__file__), "..", "assets", "orbit-128.png")
    return os.path.abspath(p) if os.path.exists(p) else ""


def _mods_from_qt(qt_mods):
    mods = []
    if qt_mods & Qt.KeyboardModifier.ControlModifier:
        mods.append("Ctrl")
    if qt_mods & Qt.KeyboardModifier.AltModifier:
        mods.append("Alt")
    if qt_mods & Qt.KeyboardModifier.ShiftModifier:
        mods.append("Shift")
    if qt_mods & Qt.KeyboardModifier.MetaModifier:
        mods.append("Super")
    return mods


class ShortcutBox(QPushButton):
    """Click to record any modifier+click or keyboard shortcut (default: Shift + Right-Click)."""
    changed = pyqtSignal(dict)

    def __init__(self, shortcut, parent=None):
        super().__init__(parent)
        self._sc = orbit_app.normalize_shortcut(shortcut)
        self._recording = False
        self.setObjectName("shortcutBox")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._sync_text()

    def shortcut(self):
        return dict(self._sc)

    def set_shortcut(self, sc):
        self._sc = orbit_app.normalize_shortcut(sc)
        self._stop_recording()

    def _sync_text(self):
        if self._recording:
            self.setText("Press shortcut or modifier + click…   (Esc)")
        else:
            self.setText(orbit_app.format_shortcut(self._sc))
        self.setProperty("recording", "true" if self._recording else "false")
        self.style().unpolish(self)
        self.style().polish(self)

    def _start_recording(self):
        self._recording = True
        self._sync_text()
        self.setFocus()
        self.grabKeyboard()

    def _stop_recording(self):
        if self._recording:
            self._recording = False
            self.releaseKeyboard()
        self._sync_text()

    def _commit(self, mods, trigger):
        self._sc = orbit_app.normalize_shortcut({"modifiers": mods, "trigger": trigger})
        self._stop_recording()
        self.changed.emit(self.shortcut())

    def mousePressEvent(self, e):
        btn = e.button()
        mods = _mods_from_qt(e.modifiers())
        if not self._recording:
            if btn == Qt.MouseButton.LeftButton:
                self._start_recording()
            return
        # While recording: accept Right-Click / Middle-Click (with optional mods) or Left-Click with modifiers
        if btn == Qt.MouseButton.RightButton:
            self._commit(mods, "RightClick")
            return
        if btn == Qt.MouseButton.MiddleButton:
            self._commit(mods, "MiddleClick")
            return
        if btn == Qt.MouseButton.LeftButton and mods:
            self._commit(mods, "LeftClick")
            return
        # Plain left-click while recording cancels
        self._stop_recording()

    def keyPressEvent(self, e):
        if not self._recording:
            super().keyPressEvent(e)
            return
        k = e.key()
        if k == Qt.Key.Key_Escape:
            self._stop_recording()
            return
        if k in _MOD_KEYS:
            mods = _mods_from_qt(e.modifiers())
            if mods:
                self.setText(" + ".join(mods) + " + …")
            return
        mods = _mods_from_qt(e.modifiers())
        if k in _QT_KEY_NAMES:
            name = _QT_KEY_NAMES[k]
        elif Qt.Key.Key_F1 <= k <= Qt.Key.Key_F12:
            name = f"F{k - Qt.Key.Key_F1 + 1}"
        else:
            name = QKeySequence(k).toString().strip()
            if not name:
                return
        self._commit(mods, name)

    def focusOutEvent(self, e):
        self._stop_recording()
        super().focusOutEvent(e)


class DropZone(QFrame):
    def __init__(self, on_files, parent=None):
        super().__init__(parent)
        self.on_files = on_files
        self.setAcceptDrops(True)
        self.setObjectName("dropZone")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 13, 16, 13)
        lay.setSpacing(12)

        text_col = QVBoxLayout()
        text_col.setSpacing(2)
        t1 = QLabel("Drop any file here to convert")
        t1.setObjectName("dropTitle")
        t2 = QLabel("Images · Videos · Audio · Documents")
        t2.setObjectName("dropSub")
        text_col.addWidget(t1)
        text_col.addWidget(t2)
        lay.addLayout(text_col, 1)

        btn = QPushButton("Browse…")
        btn.setObjectName("accentBtn")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(self._browse)
        lay.addWidget(btn)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._browse()

    def _browse(self):
        exts = sorted(ops.IMAGE_EXT | ops.VIDEO_EXT | ops.AUDIO_EXT | ops.DOC_EXT)
        pat = " ".join(f"*.{e}" for e in exts)
        files, _ = QFileDialog.getOpenFileNames(
            self, "Open files with Orbit", os.path.expanduser("~"),
            f"Supported Media & Docs ({pat});;All Files (*)",
        )
        if files:
            self.on_files(files)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
            self.setProperty("drag", True)
            self.style().unpolish(self)
            self.style().polish(self)

    def dragLeaveEvent(self, e):
        self.setProperty("drag", False)
        self.style().unpolish(self)
        self.style().polish(self)

    def dropEvent(self, e):
        self.setProperty("drag", False)
        self.style().unpolish(self)
        self.style().polish(self)
        files = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile() and ops.kind_of(u.toLocalFile())]
        if files:
            self.on_files(files)


class OrbitWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.sans, self.mono = _load_fonts()
        self.cfg = orbit_app.load_config()
        self.setWindowTitle("Orbit")
        ip = _icon_path()
        if ip:
            self.setWindowIcon(QIcon(ip))
        else:
            self.setWindowIcon(QIcon.fromTheme("orbit"))
        self.setFixedWidth(470)

        if not orbit_app.send({"cmd": "ping"}, 300):
            orbit_app.spawn_daemon()

        self._build_ui()
        self._apply_style()
        self._refresh_status()

        self.status_timer = QTimer(self)
        self.status_timer.timeout.connect(self._refresh_status)
        self.status_timer.start(2000)

    def _build_ui(self):
        root = QWidget()
        self.setCentralWidget(root)
        main = QVBoxLayout(root)
        main.setContentsMargins(22, 20, 22, 16)
        main.setSpacing(14)

        # --- Header ---
        hdr = QHBoxLayout()
        hdr.setSpacing(12)
        icon_lbl = QLabel()
        ip = _icon_path()
        if ip:
            icon_lbl.setPixmap(QPixmap(ip).scaled(42, 42, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        hdr.addWidget(icon_lbl)

        title_col = QVBoxLayout()
        title_col.setSpacing(1)
        row_t = QHBoxLayout()
        row_t.setSpacing(8)
        name = QLabel("Orbit")
        name.setObjectName("appTitle")
        ver = QLabel(f"v{orbit_app.VERSION}")
        ver.setObjectName("verPill")
        row_t.addWidget(name)
        row_t.addWidget(ver)
        row_t.addStretch()
        sub = QLabel("Quick radial converter, compressor & AI upscaler")
        sub.setObjectName("appSub")
        title_col.addLayout(row_t)
        title_col.addWidget(sub)
        hdr.addLayout(title_col, 1)

        self.status_badge = QLabel("● Active")
        self.status_badge.setObjectName("statusBadge")
        hdr.addWidget(self.status_badge, 0, Qt.AlignmentFlag.AlignTop)
        main.addLayout(hdr)

        # --- Shortcut Setup Card (Minimal: single interactive recorder box) ---
        sc_card = QFrame()
        sc_card.setObjectName("card")
        sc_lay = QVBoxLayout(sc_card)
        sc_lay.setContentsMargins(16, 14, 16, 14)
        sc_lay.setSpacing(10)

        sc_hdr = QHBoxLayout()
        sc_title = QLabel("SHORTCUT")
        sc_title.setObjectName("sectionTitle")
        sc_hdr.addWidget(sc_title)
        sc_hdr.addStretch()

        self.hook_toggle = QCheckBox("Enabled")
        self.hook_toggle.setObjectName("toggle")
        self.hook_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hook_toggle.setChecked(bool(self.cfg.get("shift_right_click", True)))
        self.hook_toggle.toggled.connect(self._on_hook_toggle)
        sc_hdr.addWidget(self.hook_toggle)
        sc_lay.addLayout(sc_hdr)

        rec_row = QHBoxLayout()
        rec_row.setSpacing(8)
        self.shortcut_box = ShortcutBox(self.cfg.get("shortcut"))
        self.shortcut_box.changed.connect(self._on_shortcut_change)
        rec_row.addWidget(self.shortcut_box, 1)

        self.reset_btn = QPushButton("Reset")
        self.reset_btn.setObjectName("ghostBtn")
        self.reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reset_btn.setToolTip("Reset to default Shift + Right-Click")
        self.reset_btn.clicked.connect(self._reset_shortcut)
        rec_row.addWidget(self.reset_btn)
        sc_lay.addLayout(rec_row)

        sc_hint = QLabel("Click the box above and press any key combo or modifier + click")
        sc_hint.setObjectName("hintLbl")
        sc_lay.addWidget(sc_hint)
        self._update_reset_visibility()

        div = QFrame()
        div.setFrameShape(QFrame.Shape.HLine)
        div.setObjectName("divider")
        sc_lay.addWidget(div)

        auto_row = QHBoxLayout()
        auto_row.setSpacing(8)
        auto_lbl = QLabel("Launch when system starts")
        auto_lbl.setObjectName("rowLbl")
        self.autostart_toggle = QCheckBox()
        self.autostart_toggle.setObjectName("toggle")
        self.autostart_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        auto_on = bool(self.cfg.get("autostart", True))
        if auto_on and not orbit_app.is_autostart_enabled():
            orbit_app.set_autostart(True)
        self.autostart_toggle.setChecked(orbit_app.is_autostart_enabled())
        self.autostart_toggle.toggled.connect(self._on_autostart_toggle)
        auto_row.addWidget(auto_lbl)
        auto_row.addStretch()
        auto_row.addWidget(self.autostart_toggle)
        sc_lay.addLayout(auto_row)

        main.addWidget(sc_card)

        # --- Appearance Card ---
        ap_card = QFrame()
        ap_card.setObjectName("card")
        ap_lay = QVBoxLayout(ap_card)
        ap_lay.setContentsMargins(16, 13, 16, 13)
        ap_lay.setSpacing(10)

        ap_title = QLabel("APPEARANCE")
        ap_title.setObjectName("sectionTitle")
        ap_lay.addWidget(ap_title)

        acc_row = QHBoxLayout()
        acc_row.setSpacing(8)
        acc_lbl = QLabel("Accent")
        acc_lbl.setObjectName("rowLbl")
        acc_row.addWidget(acc_lbl)
        acc_row.addStretch()
        self.swatch_btns = []
        for hex_col, label in ACCENT_PRESETS:
            b = QPushButton()
            b.setFixedSize(22, 22)
            b.setToolTip(label)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setProperty("hex", hex_col)
            b.clicked.connect(lambda _=False, c=hex_col: self._set_accent(c))
            acc_row.addWidget(b)
            self.swatch_btns.append(b)
        ap_lay.addLayout(acc_row)

        sc_row = QHBoxLayout()
        sc_row.setSpacing(10)
        sz_lbl = QLabel("Ring Scale")
        sz_lbl.setObjectName("rowLbl")
        self.scale_val = QLabel(f"{float(self.cfg.get('scale', 1.0)):.2f}×")
        self.scale_val.setObjectName("monoVal")
        self.scale_slider = QSlider(Qt.Orientation.Horizontal)
        self.scale_slider.setRange(85, 125)
        self.scale_slider.setValue(int(round(float(self.cfg.get("scale", 1.0)) * 100)))
        self.scale_slider.valueChanged.connect(self._on_scale_change)
        sc_row.addWidget(sz_lbl)
        sc_row.addWidget(self.scale_slider, 1)
        sc_row.addWidget(self.scale_val)
        ap_lay.addLayout(sc_row)

        main.addWidget(ap_card)

        # --- Drop Zone ---
        self.drop_zone = DropZone(self._open_files)
        main.addWidget(self.drop_zone)

        # --- Footer ---
        ftr = QHBoxLayout()
        ftr.setContentsMargins(2, 4, 2, 0)
        year = time.strftime("%Y")
        copy_lbl = QLabel(f"© {year} PersianVibeCoder · All rights reserved")
        copy_lbl.setObjectName("copyright")
        ftr.addWidget(copy_lbl)
        ftr.addStretch()

        self.restart_btn = QPushButton("Restart Daemon")
        self.restart_btn.setObjectName("ghostBtn")
        self.restart_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.restart_btn.clicked.connect(self._restart_daemon)
        ftr.addWidget(self.restart_btn)
        main.addLayout(ftr)

    def _accent(self):
        return self.cfg.get("accent", "#9fe6f5")

    def _apply_style(self):
        acc = self._accent()
        c = QColor(acc)
        acc_soft = f"rgba({c.red()}, {c.green()}, {c.blue()}, 0.14)"
        acc_border = f"rgba({c.red()}, {c.green()}, {c.blue()}, 0.42)"
        self.setStyleSheet(f"""
            QMainWindow {{
                background: #0d0f13;
            }}
            QWidget {{
                font-family: "{self.sans}", system-ui, sans-serif;
                color: #f1f5f9;
            }}
            #appTitle {{
                font-size: 20px;
                font-weight: 600;
                color: #ffffff;
            }}
            #verPill {{
                font-family: "{self.mono}", monospace;
                font-size: 11px;
                font-weight: 600;
                color: {acc};
                background: {acc_soft};
                border: 1px solid {acc_border};
                border-radius: 6px;
                padding: 2px 7px;
            }}
            #appSub {{
                font-size: 12px;
                color: rgba(255, 255, 255, 0.56);
            }}
            #statusBadge {{
                font-family: "{self.mono}", monospace;
                font-size: 11px;
                font-weight: 600;
                color: #86efac;
                background: rgba(134, 239, 172, 0.11);
                border: 1px solid rgba(134, 239, 172, 0.28);
                border-radius: 10px;
                padding: 3px 10px;
            }}
            #statusBadge[alive="false"] {{
                color: #fca5a5;
                background: rgba(252, 165, 165, 0.11);
                border: 1px solid rgba(252, 165, 165, 0.28);
            }}
            #card {{
                background: #14171d;
                border: 1px solid rgba(255, 255, 255, 0.08);
                border-radius: 14px;
            }}
            #sectionTitle {{
                font-family: "{self.mono}", monospace;
                font-size: 10px;
                font-weight: 600;
                letter-spacing: 1.2px;
                color: rgba(255, 255, 255, 0.45);
            }}
            #toggle {{
                font-size: 12px;
                font-weight: 500;
                color: rgba(255, 255, 255, 0.78);
                spacing: 7px;
            }}
            #toggle::indicator {{
                width: 15px;
                height: 15px;
                border-radius: 5px;
                border: 1px solid rgba(255, 255, 255, 0.22);
                background: #0d0f13;
            }}
            #toggle::indicator:checked {{
                background: {acc};
                border-color: {acc};
            }}
            #shortcutBox {{
                font-family: "{self.mono}", monospace;
                font-size: 13px;
                font-weight: 600;
                color: {acc};
                background: #0d0f13;
                border: 1px solid rgba(255, 255, 255, 0.14);
                border-radius: 10px;
                padding: 10px 14px;
                text-align: center;
            }}
            #shortcutBox:hover {{
                border-color: {acc_border};
                background: rgba(255, 255, 255, 0.04);
            }}
            #shortcutBox[recording="true"] {{
                color: #ffffff;
                background: {acc_soft};
                border: 1.5px solid {acc};
            }}
            #hintLbl {{
                font-size: 11px;
                color: rgba(255, 255, 255, 0.44);
            }}
            #divider {{
                border: none;
                background: rgba(255, 255, 255, 0.07);
                max-height: 1px;
                margin: 2px 0;
            }}
            #rowLbl {{
                font-size: 12.5px;
                color: rgba(255, 255, 255, 0.78);
            }}
            #monoVal {{
                font-family: "{self.mono}", monospace;
                font-size: 12px;
                color: {acc};
                min-width: 38px;
            }}
            QSlider::groove:horizontal {{
                height: 4px;
                background: rgba(255, 255, 255, 0.12);
                border-radius: 2px;
            }}
            QSlider::sub-page:horizontal {{
                background: {acc};
                border-radius: 2px;
            }}
            QSlider::handle:horizontal {{
                width: 14px;
                height: 14px;
                margin: -5px 0;
                border-radius: 7px;
                background: #ffffff;
                border: 2px solid {acc};
            }}
            #dropZone {{
                background: rgba(255, 255, 255, 0.03);
                border: 1.5px dashed rgba(255, 255, 255, 0.16);
                border-radius: 14px;
            }}
            #dropZone:hover, #dropZone[drag="true"] {{
                background: {acc_soft};
                border-color: {acc};
            }}
            #dropTitle {{
                font-size: 13px;
                font-weight: 600;
                color: #ffffff;
            }}
            #dropSub {{
                font-size: 11.5px;
                color: rgba(255, 255, 255, 0.52);
            }}
            #accentBtn {{
                background: {acc};
                color: #071d24;
                font-size: 12px;
                font-weight: 600;
                border: none;
                border-radius: 9px;
                padding: 7px 14px;
            }}
            #accentBtn:hover {{
                background: {c.lighter(110).name()};
            }}
            #ghostBtn {{
                background: transparent;
                color: rgba(255, 255, 255, 0.55);
                font-size: 11px;
                border: 1px solid rgba(255, 255, 255, 0.12);
                border-radius: 8px;
                padding: 6px 11px;
            }}
            #ghostBtn:hover {{
                color: #ffffff;
                border-color: rgba(255, 255, 255, 0.28);
            }}
            #copyright {{
                font-size: 11.5px;
                font-weight: 500;
                color: rgba(255, 255, 255, 0.48);
            }}
        """)
        for b in self.swatch_btns:
            hx = b.property("hex")
            sel = hx.lower() == acc.lower()
            b.setStyleSheet(
                f"QPushButton {{ background: {hx}; border-radius: 11px; "
                f"border: {'2.5px solid #ffffff' if sel else '1px solid rgba(255,255,255,0.22)'}; }}"
            )

    def _save_and_reload(self):
        orbit_app.save_config(self.cfg)
        orbit_app.send({"cmd": "reload"}, 350)

    def _update_reset_visibility(self):
        cur = orbit_app.normalize_shortcut(self.cfg.get("shortcut"))
        default = orbit_app.DEFAULTS["shortcut"]
        self.reset_btn.setVisible(cur != default)

    def _on_shortcut_change(self, sc):
        self.cfg["shortcut"] = sc
        self._update_reset_visibility()
        self._save_and_reload()

    def _reset_shortcut(self):
        default = dict(orbit_app.DEFAULTS["shortcut"])
        self.shortcut_box.set_shortcut(default)
        self.cfg["shortcut"] = default
        self._update_reset_visibility()
        self._save_and_reload()

    def _on_hook_toggle(self, checked):
        self.cfg["shift_right_click"] = bool(checked)
        self._save_and_reload()

    def _on_autostart_toggle(self, checked):
        self.cfg["autostart"] = bool(checked)
        orbit_app.set_autostart(bool(checked))
        orbit_app.save_config(self.cfg)

    def _set_accent(self, hex_col):
        self.cfg["accent"] = hex_col
        self._apply_style()
        self._save_and_reload()

    def _on_scale_change(self, val):
        s = round(val / 100.0, 2)
        self.cfg["scale"] = s
        self.scale_val.setText(f"{s:.2f}×")
        self._save_and_reload()

    def _refresh_status(self):
        alive = orbit_app.send({"cmd": "ping"}, 250)
        self.status_badge.setText("● Active" if alive else "● Stopped")
        self.status_badge.setProperty("alive", "true" if alive else "false")
        self.status_badge.style().unpolish(self.status_badge)
        self.status_badge.style().polish(self.status_badge)

    def _restart_daemon(self):
        orbit_app.send({"cmd": "quit"}, 300)
        QTimer.singleShot(350, self._spawn_and_check)

    def _spawn_and_check(self):
        orbit_app.spawn_daemon()
        QTimer.singleShot(700, self._refresh_status)

    def _open_files(self, files):
        files = [os.path.abspath(f) for f in files if os.path.exists(f)]
        if not files:
            return
        if not orbit_app.send({"cmd": "open", "files": files}, 500):
            orbit_app.spawn_daemon()
            QTimer.singleShot(700, lambda: orbit_app.send({"cmd": "open", "files": files}, 600))


def run_window():
    import sys
    app = QApplication(sys.argv[:1])
    app.setApplicationName("Orbit")
    app.setDesktopFileName("orbit")
    w = OrbitWindow()
    w.show()
    return app.exec()
