"""Work out which files a Shift+Right-click in Nemo was aimed at.

Nemo has no API for "the item under the pointer", so we do what a person would:
select it with a click and copy it. The clipboard is snapshotted first and put
back afterwards, so nothing you had copied is lost.

Sequence (all synthetic input via XTest):
  1. If that Nemo window already has focus, Ctrl+C to read the current selection.
  2. Release Shift, left-click the item under the pointer, Ctrl+C again.
  3. If the clicked file was part of the earlier multi-selection, use the whole
     selection; otherwise just the clicked file.
  4. Nothing copyable (empty space / no media) -> replay a normal right-click so
     Nemo's own menu shows up as if Orbit wasn't there.
"""
import logging
import subprocess
import time
import uuid
from urllib.parse import urlparse, unquote

from PyQt6.QtCore import QObject, QTimer, QMimeData, pyqtSignal
from PyQt6.QtWidgets import QApplication

from . import ops

log = logging.getLogger("orbit.capture")


def click_policy():
    try:
        out = subprocess.run(["gsettings", "get", "org.nemo.preferences", "click-policy"],
                             capture_output=True, text=True, timeout=3).stdout.strip().strip("'")
        return out or "double"
    except Exception:
        return "double"


class Capture(QObject):
    got_files = pyqtSignal(list, int, int)

    def __init__(self):
        super().__init__()
        from Xlib import display
        self.d = display.Display()
        self.busy = False
        self.last_click = 0.0
        self.policy = click_policy()

    # -------------------------------------------------------------- X helpers
    def _kc(self, name):
        from Xlib import XK
        return self.d.keysym_to_keycode(XK.string_to_keysym(name))

    def _key(self, name, down):
        from Xlib import X
        from Xlib.ext import xtest
        xtest.fake_input(self.d, X.KeyPress if down else X.KeyRelease, self._kc(name))

    def _release_modifiers(self):
        keymap = self.d.query_keymap()
        for name in ("Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R", "Super_L", "Super_R"):
            kc = self._kc(name)
            if kc and keymap[kc // 8] & (1 << (kc % 8)):
                self._key(name, False)
        self.d.sync()

    def _ctrl_c(self):
        self._key("Control_L", True)
        self._key("c", True)
        self._key("c", False)
        self._key("Control_L", False)
        self.d.sync()

    def _click(self, x, y, button):
        from Xlib import X
        from Xlib.ext import xtest
        xtest.fake_input(self.d, X.MotionNotify, x=x, y=y)
        xtest.fake_input(self.d, X.ButtonPress, button)
        xtest.fake_input(self.d, X.ButtonRelease, button)
        self.d.sync()

    def _frame_of_focus(self):
        """The child-of-root that currently holds keyboard focus (i.e. its WM frame)."""
        try:
            w = self.d.get_input_focus().focus
            root = self.d.screen().root
            if not hasattr(w, "query_tree"):
                return None
            while True:
                t = w.query_tree()
                if t.parent == 0 or t.parent is None or t.parent.id == root.id:
                    return w.id
                w = t.parent
        except Exception:
            return None

    # -------------------------------------------------------------- clipboard helpers
    def _snapshot(self):
        cb = QApplication.clipboard()
        md = cb.mimeData()
        snap = {}
        if md is not None:
            for f in md.formats():
                if f.startswith("application/x-qt") or f in ("TARGETS", "MULTIPLE", "TIMESTAMP", "SAVE_TARGETS"):
                    continue
                try:
                    snap[f] = bytes(md.data(f))
                except Exception:
                    pass
        return snap

    def _restore(self, snap):
        cb = QApplication.clipboard()
        if not snap:
            cb.clear()
            return
        md = QMimeData()
        for f, b in snap.items():
            md.setData(f, b)
        cb.setMimeData(md)

    def _set_sentinel(self):
        self.sentinel = "orbit-" + uuid.uuid4().hex
        QApplication.clipboard().setText(self.sentinel)

    def _read_files(self):
        md = QApplication.clipboard().mimeData()
        if md is None:
            return None
        if md.hasText() and md.text() == self.sentinel and not md.hasUrls():
            return None                 # clipboard untouched: nothing was copied
        files = []
        if md.hasUrls():
            for u in md.urls():
                if u.isLocalFile():
                    files.append(u.toLocalFile())
        elif md.hasFormat("x-special/gnome-copied-files"):
            for line in bytes(md.data("x-special/gnome-copied-files")).decode(errors="ignore").splitlines()[1:]:
                if line.startswith("file://"):
                    files.append(unquote(urlparse(line).path))
        return files

    def _wait_copy(self, then, timeout=0.45):
        """Poll until the clipboard stops showing our sentinel, then call then(files or [])."""
        t0 = time.monotonic()

        def poll():
            files = self._read_files()
            if files is not None:
                then(files)
            elif time.monotonic() - t0 > timeout:
                then([])
            else:
                QTimer.singleShot(15, poll)
        QTimer.singleShot(25, poll)

    # -------------------------------------------------------------- the sequence
    def start(self, x, y, cls, frame_id, mode="mouse"):
        now = time.monotonic()
        if self.busy or now - self.last_click < 0.6:     # also avoids a synthetic double-click
            return
        self.busy = True
        self.x, self.y, self.cls, self.frame, self.mode = x, y, cls, frame_id, mode
        self.snap = self._snapshot()
        self.before = []
        self._release_modifiers()
        if mode == "key":
            self._set_sentinel()
            self._ctrl_c()
            self._wait_copy(self._step_key_check)
        elif self._frame_of_focus() == frame_id:
            self._set_sentinel()
            self._ctrl_c()
            self._wait_copy(self._step_click)
        else:
            self._step_click([])

    def _step_key_check(self, selected):
        media = [f for f in selected if ops.kind_of(f)]
        if media:
            self._restore(self.snap)
            self.busy = False
            log.info("key capture -> %d file(s)", len(media))
            self.got_files.emit(media, self.x, self.y)
        else:
            self._step_click(selected)

    def _step_click(self, before):
        self.before = before
        self.last_click = time.monotonic()
        if self.policy == "single":
            # single-click-to-open would launch the file: select via the context menu instead
            self._click(self.x, self.y, 3)
            QTimer.singleShot(140, self._esc_then_copy)
        else:
            self._click(self.x, self.y, 1)
            QTimer.singleShot(90, self._step_copy)

    def _esc_then_copy(self):
        self._key("Escape", True)
        self._key("Escape", False)
        self.d.sync()
        QTimer.singleShot(60, self._step_copy)

    def _step_copy(self):
        if self._frame_of_focus() != self.frame:
            log.info("focus did not land on the Nemo window; not sending Ctrl+C")
            self._finish([])
            return
        self._set_sentinel()
        self._ctrl_c()
        self._wait_copy(self._finish)

    def _finish(self, clicked):
        self._restore(self.snap)
        files = []
        if clicked:
            if len(self.before) > 1 and clicked[0] in self.before:
                files = self.before
            else:
                files = clicked
        media = [f for f in files if ops.kind_of(f)]
        self.busy = False
        if media:
            log.info("capture -> %d file(s)", len(media))
            self.got_files.emit(media, self.x, self.y)
        elif self.mode == "mouse":
            log.info("capture found no media under the pointer; showing Nemo's menu")
            self._click(self.x, self.y, 3)
