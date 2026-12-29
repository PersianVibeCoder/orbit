"""Customizable global shortcut hook for Nemo on X11.

Supports both modifier+mouse triggers (default: Shift+Right-Click) and keyboard triggers
(e.g. Shift+R, Alt+O, Ctrl+Shift+C). Only intercepts events aimed at Nemo (or the desktop);
every other window receives the click or keystroke replayed untouched.
"""
import logging
import select
import threading

from PyQt6.QtCore import QObject, pyqtSignal

log = logging.getLogger("orbit.listener")

NEMO_CLASSES = {"nemo", "nemo-desktop"}
MOUSE_BUTTONS = {"LeftClick": 1, "MiddleClick": 2, "RightClick": 3}


class ListenerSignals(QObject):
    triggered = pyqtSignal(int, int, str, int, str)   # x, y, wm class, top-level frame id, mode ("mouse"|"key")
    failed = pyqtSignal(str)


class Listener(threading.Thread):
    def __init__(self, shortcut=None):
        super().__init__(daemon=True, name="orbit-listener")
        self.signals = ListenerSignals()
        self.enabled = True
        self.ok = False
        self._lock = threading.Lock()
        self._shortcut = dict(shortcut or {"modifiers": ["Shift"], "trigger": "RightClick"})
        self._dirty = True
        self._active_grab = None   # ("mouse", btn, mask) or ("key", kc, mask)

    def set_shortcut(self, shortcut):
        with self._lock:
            self._shortcut = dict(shortcut or {"modifiers": ["Shift"], "trigger": "RightClick"})
            self._dirty = True

    # -- helpers (run on the listener's own display connection) -------------
    @staticmethod
    def _wm_class(d, win, depth=0):
        """WM_CLASS instance of the client window inside a (possibly WM-framed) top-level."""
        from Xlib import X, Xatom
        try:
            prop = win.get_full_property(d.intern_atom("WM_CLASS"), Xatom.STRING)
            if prop and prop.value:
                raw = prop.value
                if isinstance(raw, str):
                    raw = raw.encode()
                return raw.split(b"\0")[0].decode(errors="ignore").lower()
            if depth >= 3:
                return None
            for ch in reversed(win.query_tree().children):
                attrs = ch.get_attributes()
                if attrs.map_state != X.IsViewable:
                    continue
                c = Listener._wm_class(d, ch, depth + 1)
                if c:
                    return c
        except Exception:
            return None
        return None

    @staticmethod
    def _focus_frame_and_class(d):
        try:
            w = d.get_input_focus().focus
            root = d.screen().root
            if not hasattr(w, "query_tree"):
                return None, None
            cur = w
            while True:
                t = cur.query_tree()
                if t.parent == 0 or t.parent is None or t.parent.id == root.id:
                    return cur.id, Listener._wm_class(d, cur)
                cur = t.parent
        except Exception:
            return None, None

    @staticmethod
    def _mod_mask(X, mods):
        mask = 0
        mset = set(mods or [])
        if "Shift" in mset:
            mask |= X.ShiftMask
        if "Ctrl" in mset:
            mask |= X.ControlMask
        if "Alt" in mset:
            mask |= X.Mod1Mask
        if "Super" in mset:
            mask |= X.Mod4Mask
        return mask

    @staticmethod
    def _keysym_for(XK, trigger):
        # Try exact name, then lowercase single char, then common aliases
        aliases = {
            "Space": "space", "Return": "Return", "Enter": "Return",
            "Tab": "Tab", "Backspace": "BackSpace", "Delete": "Delete",
            "Up": "Up", "Down": "Down", "Left": "Left", "Right": "Right",
            "Home": "Home", "End": "End", "PageUp": "Prior", "PageDown": "Next",
        }
        name = aliases.get(trigger, trigger)
        if len(name) == 1:
            ks = XK.string_to_keysym(name.lower())
            if ks:
                return ks
        return XK.string_to_keysym(name)

    def _ungrab(self, d, root, X):
        if not self._active_grab:
            return
        kind, code, mask = self._active_grab
        for m in (0, X.LockMask, X.Mod2Mask, X.LockMask | X.Mod2Mask):
            try:
                if kind == "mouse":
                    root.ungrab_button(code, mask | m)
                else:
                    root.ungrab_key(code, mask | m)
            except Exception:
                pass
        d.sync()
        self._active_grab = None

    def _apply_grab(self, d, root, X, XK, error):
        with self._lock:
            sc = dict(self._shortcut)
            self._dirty = False
        self._ungrab(d, root, X)
        mods = sc.get("modifiers") or []
        trig = sc.get("trigger") or "RightClick"
        mask = self._mod_mask(X, mods)
        catcher = error.CatchError(error.BadAccess)

        if trig in MOUSE_BUTTONS:
            btn = MOUSE_BUTTONS[trig]
            for m in (0, X.LockMask, X.Mod2Mask, X.LockMask | X.Mod2Mask):
                root.grab_button(
                    btn, mask | m, True, X.ButtonPressMask | X.ButtonReleaseMask,
                    X.GrabModeSync, X.GrabModeAsync, X.NONE, X.NONE, onerror=catcher,
                )
            d.sync()
            if catcher.get_error():
                self.signals.failed.emit(f"Shortcut {sc} is already grabbed by another program")
                return
            self._active_grab = ("mouse", btn, mask)
            self.ok = True
            log.info("listening for mouse shortcut %s", sc)
        else:
            ks = self._keysym_for(XK, trig)
            kc = d.keysym_to_keycode(ks) if ks else 0
            if not kc:
                self.signals.failed.emit(f"Unknown shortcut key: {trig}")
                return
            for m in (0, X.LockMask, X.Mod2Mask, X.LockMask | X.Mod2Mask):
                root.grab_key(kc, mask | m, True, X.GrabModeSync, X.GrabModeSync, onerror=catcher)
            d.sync()
            if catcher.get_error():
                self.signals.failed.emit(f"Shortcut {sc} is already grabbed by another program")
                return
            self._active_grab = ("key", kc, mask)
            self.ok = True
            log.info("listening for key shortcut %s (keycode=%d)", sc, kc)

    def run(self):
        try:
            from Xlib import X, XK, display, error
        except Exception as e:
            self.signals.failed.emit(f"python-xlib missing: {e}")
            return
        try:
            d = display.Display()
        except Exception as e:
            self.signals.failed.emit(f"no X display: {e}")
            return
        root = d.screen().root
        self._apply_grab(d, root, X, XK, error)
        pending = None
        fd = d.fileno()

        while True:
            if self._dirty:
                pending = None
                self._apply_grab(d, root, X, XK, error)
            if not d.pending_events():
                r, _, _ = select.select([fd], [], [], 0.15)
                if not r:
                    continue
            while d.pending_events():
                ev = d.next_event()
                try:
                    grab = self._active_grab
                    if not grab:
                        continue
                    if grab[0] == "mouse":
                        btn = grab[1]
                        if ev.type == X.ButtonPress and ev.detail == btn:
                            child = ev.child
                            cls = None
                            if self.enabled and child and child != X.NONE:
                                cls = self._wm_class(d, child)
                            if cls in NEMO_CLASSES:
                                d.allow_events(X.AsyncPointer, X.CurrentTime)
                                pending = (ev.root_x, ev.root_y, cls, child.id)
                            else:
                                d.allow_events(X.ReplayPointer, X.CurrentTime)
                                pending = None
                            d.flush()
                        elif ev.type == X.ButtonRelease and ev.detail == btn:
                            if pending:
                                x, y, cls, fid = pending
                                pending = None
                                self.signals.triggered.emit(x, y, cls, fid, "mouse")
                    elif grab[0] == "key":
                        kc = grab[1]
                        if ev.type == X.KeyPress and ev.detail == kc:
                            fid, cls = self._focus_frame_and_class(d) if self.enabled else (None, None)
                            if cls in NEMO_CLASSES:
                                d.allow_events(X.AsyncKeyboard, X.CurrentTime)
                                d.flush()
                                ptr = root.query_pointer()
                                self.signals.triggered.emit(ptr.root_x, ptr.root_y, cls, fid, "key")
                            else:
                                d.allow_events(X.ReplayKeyboard, X.CurrentTime)
                                d.flush()
                except Exception as e:
                    log.exception("listener error: %s", e)
                    try:
                        d.allow_events(X.AsyncBoth, X.CurrentTime)
                        d.flush()
                    except Exception:
                        pass
