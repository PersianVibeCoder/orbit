"""The Orbit ring: a frameless, click-catching overlay drawn with QPainter."""
import math
import os
import subprocess
import threading
import time
from urllib.parse import quote

from PyQt6.QtCore import Qt, QTimer, QPointF, QRectF, QRect, QObject, pyqtSignal, QByteArray
from PyQt6.QtGui import (QPainter, QColor, QPen, QFont, QFontMetricsF, QPainterPath, QRadialGradient,
                         QImage, QPixmap, QGuiApplication, QRegion, QFontDatabase)
from PyQt6.QtWidgets import QWidget, QApplication

from . import ops

ICONS = {
    "photo": "M4 5h16v14H4z M4 16l4.5-4.5 4 4 3-3L20 17 M14.5 9a1.5 1.5 0 1 0 3 0a1.5 1.5 0 1 0 -3 0",
    "video": "M3 6h12v12H3z M15 10.5l6-3.5v10l-6-3.5",
    "compress": "M4 4l6 6 M10 5v5H5 M20 20l-6-6 M14 19v-5h5",
    "doc": "M6 3h9l4 4v14H6z M14 3v5h5 M9 13h6 M9 17h4",
    "resize": "M14 4h6v6 M20 4l-7 7 M10 20H4v-6 M4 20l7-7",
    "copy": "M9 9h11v11H9z M5 15H4V4h11v1",
    "film": "M4 4h16v16H4z M8 4v16 M16 4v16 M4 8h4 M4 12h4 M4 16h4 M16 8h4 M16 12h4 M16 16h4",
    "note": "M9 18V6l10-2v12 M9 18a3 3 0 1 1 -6 0a3 3 0 1 1 6 0 M19 16a3 3 0 1 1 -6 0a3 3 0 1 1 6 0",
    "wave": "M4 10v4 M8 7v10 M12 4v16 M16 8v8 M20 11v2",
    "upscale": "M10 10L4 4 M4 9V4h5 M14 14l6 6 M20 15v5h-5 M14 10l6-6 M15 4h5v5 M10 14l-6 6 M9 20H4v-5",
    "grid": "M4 4h6v6H4z M14 4h6v6h-6z M4 14h6v6H4z M14 14h6v6h-6z",
    "vector": "M4 19L19 4 M14 4h5v5 M4 14v5h5 M9 9l6 6",
}

# Geometry (logical px, multiplied by config scale)
R_DISC, R_HUB, R_SLOT, R_COLLAPSED, R_ARC = 170, 78, 120, 66, 214
CHIP_W, CHIP_H, CHIP_STEP = 88, 38, 26.0      # level chips: size and angular spacing
TRAY_COLS = 2
PILL_W, PILL_H, PILL_GAP, TRAY_PAD, TRAY_GAP = 86, 38, 6, 8, 14


def angdiff(a, b):
    return abs(((a - b) + 180) % 360 - 180)


def chip_radius(ang):
    """Distance of a level chip from the centre so its inner edge always clears the disc."""
    a = math.radians(ang)
    ext = abs(math.sin(a)) * CHIP_W / 2 + abs(math.cos(a)) * CHIP_H / 2
    return max(R_ARC, R_DISC + 14 + ext)


_fonts_loaded = False
SANS, MONO = "Geist", "Geist Mono"


def load_fonts():
    global _fonts_loaded, SANS, MONO
    if _fonts_loaded:
        return
    d = os.path.join(os.path.dirname(__file__), "fonts")
    fams = set()
    if os.path.isdir(d):
        for f in os.listdir(d):
            if f.endswith(".ttf"):
                i = QFontDatabase.addApplicationFont(os.path.join(d, f))
                fams.update(QFontDatabase.applicationFontFamilies(i))
    if "Geist" not in fams:
        SANS = QApplication.font().family()
    if "Geist Mono" not in fams:
        MONO = "Monospace"
    _fonts_loaded = True


def font(family, px, weight=QFont.Weight.Normal, spacing=0.0):
    f = QFont(family)
    f.setPixelSize(max(1, int(round(px))))
    f.setWeight(weight)
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    if spacing:
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
    return f


_icon_cache = {}


def icon_image(name, color, px):
    key = (name, color, px)
    img = _icon_cache.get(key)
    if img is None:
        from PyQt6.QtSvg import QSvgRenderer
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="{px}" height="{px}" fill="none" '
            f'stroke="{color}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">'
            f'<path d="{ICONS.get(name, ICONS["doc"])}"/></svg>'
        )
        r = QSvgRenderer(QByteArray(svg.encode()))
        img = QImage(px, px, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(0)
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r.render(p)
        p.end()
        _icon_cache[key] = img
    return img


def clamp(x, a=0.0, b=1.0):
    return a if x < a else b if x > b else x


def ease_out_back(t, s=1.5):
    t = clamp(t) - 1
    return 1 + (s + 1) * t ** 3 + s * t ** 2


def ease_out_cubic(t):
    t = clamp(t)
    return 1 - (1 - t) ** 3


class Spring:
    def __init__(self, v=0.0, k=280.0, c=24.0):
        self.v = self.t = float(v)
        self.vel = 0.0
        self.k, self.c = k, c

    def step(self, dt):
        n = max(1, int(dt / 0.004) + 1)
        h = dt / n
        for _ in range(n):
            a = self.k * (self.t - self.v) - self.c * self.vel
            self.vel += a * h
            self.v += self.vel * h

    def settled(self):
        return abs(self.t - self.v) < 5e-4 and abs(self.vel) < 5e-3

    def snap(self, v):
        self.v = self.t = v
        self.vel = 0.0


class Bridge(QObject):
    estimate = pyqtSignal(str, int)
    probed = pyqtSignal()
    progress = pyqtSignal(float, int)
    finished = pyqtSignal(object)


def blur_pixmap(pm, radius_steps=2):
    """Cheap, good-looking frosted blur: repeated down/up sampling."""
    if pm.isNull():
        return pm
    w, h = pm.width(), pm.height()
    img = pm.toImage()
    for f in (8, 5)[:radius_steps]:
        small = img.scaled(max(1, w // f), max(1, h // f), Qt.AspectRatioMode.IgnoreAspectRatio,
                           Qt.TransformationMode.SmoothTransformation)
        img = small.scaled(w, h, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
    return QPixmap.fromImage(img)


def show_in_folder(path):
    try:
        from PyQt6.QtDBus import QDBusConnection, QDBusInterface
        iface = QDBusInterface("org.freedesktop.FileManager1", "/org/freedesktop/FileManager1",
                               "org.freedesktop.FileManager1", QDBusConnection.sessionBus())
        if iface.isValid():
            iface.call("ShowItems", ["file://" + quote(path)], "")
            return
    except Exception:
        pass
    subprocess.Popen(["xdg-open", os.path.dirname(path)], start_new_session=True)


class Orbit(QWidget):
    closed = pyqtSignal(object)

    def __init__(self, files, origin, config):
        super().__init__(None)
        load_fonts()
        self.cfg = config
        self.S = float(config.get("scale", 1.0))
        self.accent = QColor(config.get("accent", "#9fe6f5"))
        infos = [ops.FileInfo(f) for f in files if ops.kind_of(f)]
        self.kind = infos[0].kind
        self.targets = [i for i in infos if i.kind == self.kind]
        self.skipped = len(files) - len(self.targets)
        self.primary = self.targets[0]
        self.total = sum(i.size for i in self.targets)
        self.ring = ops.ring_for(self.kind)
        self.est = {}
        self.state = "menu"
        self.hover = -1
        self.sub_idx = -1                       # hovered pill index inside an `items` tray
        self.levels = {a.id: a.default for a in self.ring if a.levels}
        self.N = len(self.ring)
        ci = next((i for i, a in enumerate(self.ring) if a.id == "compress"), 0)
        self.angles = [(180.0 + (i - ci) * 360.0 / self.N) % 360 for i in range(self.N)]
        self.stage = ""
        self.flash = {}
        self.sub_flash = {}
        self.result = None
        self.progress_v = 0.0
        self.cur_index = 0
        self.cancel = threading.Event()
        self.job_started = 0.0

        flags = (
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool
            | Qt.WindowType.X11BypassWindowManagerHint
        )
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, False)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setMouseTracking(True)
        self.setWindowTitle("Orbit")

        # Where it goes: the monitor under the click, pulled inward so the whole ring + chips + tray fit.
        scr = QGuiApplication.screenAt(origin) or QGuiApplication.primaryScreen()
        self.scr = scr
        g = scr.geometry()
        a = scr.availableGeometry()
        self.setGeometry(g)
        m = 12 * self.S
        need = {"l": R_DISC, "r": R_DISC, "t": R_DISC, "b": R_DISC}
        for i, act in enumerate(self.ring):
            if act.levels:
                for ang in self._chip_angles(i):
                    rr = chip_radius(ang)
                    x, y = rr * math.sin(math.radians(ang)), -rr * math.cos(math.radians(ang))
                    need["l"] = max(need["l"], -x + CHIP_W / 2 + 6)
                    need["r"] = max(need["r"], x + CHIP_W / 2 + 6)
                    need["t"] = max(need["t"], -y + CHIP_H / 2 + 6)
                    need["b"] = max(need["b"], y + CHIP_H / 2 + 6)
            if act.items:
                tr = self._tray_local_rect(i)
                need["l"] = max(need["l"], -tr.left() + 8)
                need["r"] = max(need["r"], tr.right() + 8)
                need["t"] = max(need["t"], -tr.top() + 8)
                need["b"] = max(need["b"], tr.bottom() + 8)
        cx = min(max(origin.x(), a.left() + need["l"] * self.S + m), a.right() - need["r"] * self.S - m)
        cy = min(max(origin.y(), a.top() + need["t"] * self.S + m), a.bottom() - need["b"] * self.S - m)
        self.origin = QPointF(origin.x() - g.left(), origin.y() - g.top())
        self.c = QPointF(cx - g.left(), cy - g.top())
        self.tethered = math.hypot(self.c.x() - self.origin.x(), self.c.y() - self.origin.y()) > 6

        # Frosted backdrop: snapshot what's under the disc before we appear.
        rr = int((R_DISC + 24) * self.S)
        self.bg_rect = QRect(int(self.c.x()) - rr, int(self.c.y()) - rr, 2 * rr, 2 * rr)
        try:
            pm = scr.grabWindow(0, self.bg_rect.x(), self.bg_rect.y(), self.bg_rect.width(), self.bg_rect.height())
            self.bg = blur_pixmap(pm)
        except Exception:
            self.bg = QPixmap()

        # Animation state
        self.t0 = time.monotonic()
        self.last = self.t0
        self.wedge_ang = Spring(0.0, 320, 26)
        self.wedge_a = Spring(0.0, 400, 34)
        self.slot_scale = [Spring(1.0, 420, 22) for _ in range(self.N)]
        self.arc = Spring(0.0, 300, 22)
        self.lvl = Spring(180.0, 380, 30)
        self.tray = Spring(0.0, 320, 24)
        self.pill_x = Spring(0.0, 420, 32)
        self.pill_y = Spring(0.0, 420, 32)
        self.pill_a = Spring(0.0, 420, 34)
        self.collapse = Spring(0.0, 240, 24)
        self.prog = Spring(0.0, 160, 26)
        self.fade = Spring(0.0, 500, 45)
        self.springs = [
            self.wedge_ang, self.wedge_a, self.arc, self.lvl,
            self.tray, self.pill_x, self.pill_y, self.pill_a,
            self.collapse, self.prog, self.fade,
        ] + self.slot_scale
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._tick)
        self.timer.start(7)

        self.bridge = Bridge()
        self.bridge.estimate.connect(self._on_estimate)
        self.bridge.probed.connect(self.update)
        self.bridge.progress.connect(self._on_progress)
        self.bridge.finished.connect(self._on_finished)
        threading.Thread(target=self._bg_probe, daemon=True).start()

    # ------------------------------------------------------------------ background work
    def _bg_probe(self):
        p = self.primary
        p.probe()
        self.bridge.probed.emit()
        if p.kind == "image":
            ops.image_estimates(p, self.cancel, lambda k, v: self.bridge.estimate.emit(k, v))
        elif p.kind == "video":
            for k, v in ops.video_estimates(p).items():
                self.bridge.estimate.emit(k, v)
        elif p.kind == "audio":
            for k, v in ops.audio_estimates(p).items():
                self.bridge.estimate.emit(k, v)
        elif p.kind == "doc":
            for k, v in ops.doc_estimates(p).items():
                self.bridge.estimate.emit(k, v)
        for i in self.targets[1:]:
            i.probe()

    def _on_estimate(self, k, v):
        self.est[k] = v
        self.update()

    # ------------------------------------------------------------------ tray geometry
    def _tray_local_rect(self, i):
        """Unscaled QRectF of the floating 2-column pill tray relative to disc centre (0, 0)."""
        act = self.ring[i]
        n = len(act.items)
        cols = min(TRAY_COLS, max(1, n))
        rows = math.ceil(n / cols)
        tw = cols * PILL_W + (cols - 1) * PILL_GAP + 2 * TRAY_PAD
        th = rows * PILL_H + (rows - 1) * PILL_GAP + 2 * TRAY_PAD
        ang = self.angles[i]
        # Place cleanly to the right when slot is on the right hemisphere, left if on left hemisphere
        right_side = 0.0 <= ang <= 180.0
        x0 = (R_DISC + TRAY_GAP) if right_side else -(R_DISC + TRAY_GAP + tw)
        # Align vertically toward slot direction, kept well within disc vertical bounds
        anchor_y = -R_DISC * math.cos(math.radians(ang)) * 0.45
        y0 = clamp(anchor_y - th / 2, -R_DISC + 10, R_DISC - th - 10)
        return QRectF(x0, y0, tw, th)

    def _tray_rect(self, i, slide=1.0):
        """Screen-space QRectF of the tray with spring slide offset."""
        S = self.S
        lr = self._tray_local_rect(i)
        ang = self.angles[i]
        dx = ((1.0 - slide) * (-18.0 if 0.0 <= ang <= 180.0 else 18.0)) * S
        return QRectF(self.c.x() + lr.x() * S + dx, self.c.y() + lr.y() * S, lr.width() * S, lr.height() * S)

    def _tray_pill_rects(self, i, tray_rect):
        S = self.S
        act = self.ring[i]
        n = len(act.items)
        cols = min(TRAY_COLS, max(1, n))
        pw, ph, gap, pad = PILL_W * S, PILL_H * S, PILL_GAP * S, TRAY_PAD * S
        rects = []
        for idx in range(n):
            r, col = divmod(idx, cols)
            # If last item is alone in its row, center it cleanly
            if idx == n - 1 and col == 0 and cols == 2:
                x = tray_rect.x() + (tray_rect.width() - pw) / 2
            else:
                x = tray_rect.x() + pad + col * (pw + gap)
            y = tray_rect.y() + pad + r * (ph + gap)
            rects.append(QRectF(x, y, pw, ph))
        return rects

    # ------------------------------------------------------------------ lifecycle
    def open(self):
        self.show()
        self.raise_()
        self.activateWindow()
        QTimer.singleShot(0, self._grab)

    def _grab(self):
        if self.state in ("menu",):
            self.grabKeyboard()

    def close_orbit(self):
        if self.state == "closing":
            return
        self.cancel.set()
        self.state = "closing"
        self.fade.t = 1.0
        self.releaseKeyboard()
        self.clearMask()
        QTimer.singleShot(190, self._finish_close)
        self._kick()

    def _finish_close(self):
        self.timer.stop()
        self.hide()
        self.closed.emit(self)
        self.close()

    # ------------------------------------------------------------------ animation
    def _kick(self):
        if not self.timer.isActive():
            self.last = time.monotonic()
            self.timer.start(7)

    def _tick(self):
        now = time.monotonic()
        dt = min(0.05, now - self.last)
        self.last = now
        for s in self.springs:
            s.step(dt)
        self.update()
        opening = now - self.t0 < 0.7
        flashing = any(now - t < 0.4 for t in self.flash.values()) or any(now - t < 0.4 for t in self.sub_flash.values())
        running = self.state == "run"
        if not opening and not flashing and not running and all(s.settled() for s in self.springs):
            self.timer.stop()

    # ------------------------------------------------------------------ input
    def _chip_angles(self, i):
        a = self.ring[i]
        n = len(a.levels)
        return [self.angles[i] + ((n - 1) / 2 - k) * CHIP_STEP for k in range(n)]

    def _resolve(self, pos):
        """(slot index or -1, level id or None, sub_idx or -1) under the pointer."""
        S = self.S
        h = self.hover

        # 1) If currently hovering an `items` slot (e.g. MORE), keep it open while in the tray or bridge corridor
        if h >= 0 and self.ring[h].items and not self._disabled(h):
            tr = self._tray_rect(h, 1.0)
            m = 16 * S
            # Expanded hit area covering the tray + seamless corridor back to the disc edge
            ang = self.angles[h]
            right_side = 0.0 <= ang <= 180.0
            bridge = QRectF(
                (self.c.x() + (R_DISC - 18) * S) if right_side else (tr.left() - m),
                tr.top() - m,
                (tr.right() + m - (self.c.x() + (R_DISC - 18) * S)) if right_side else (self.c.x() - (R_DISC - 18) * S - (tr.left() - m)),
                tr.height() + 2 * m,
            )
            if tr.adjusted(-m, -m, m, m).contains(pos) or bridge.contains(pos):
                rects = self._tray_pill_rects(h, tr)
                for idx, r in enumerate(rects):
                    if r.adjusted(-3 * S, -3 * S, 3 * S, 3 * S).contains(pos):
                        return h, None, idx
                if tr.contains(pos):
                    # Snap to closest pill inside the tray
                    idx = min(range(len(rects)), key=lambda j: math.hypot(pos.x() - rects[j].center().x(), pos.y() - rects[j].center().y()))
                    return h, None, idx
                # Inside bridge corridor between disc edge and tray
                v = pos - self.c
                d = math.hypot(v.x(), v.y()) / S
                if d > R_DISC - 14:
                    return h, None, self.sub_idx

        v = pos - self.c
        d = math.hypot(v.x(), v.y()) / S
        if d < 52 or d > 330:
            return -1, None, -1
        ang = math.degrees(math.atan2(v.x(), -v.y())) % 360
        if h >= 0 and self.ring[h].levels and d > R_DISC - 12 and angdiff(ang, self.angles[h]) <= 180.0 / self.N + 15:
            s = h
        else:
            s = min(range(self.N), key=lambda i: angdiff(ang, self.angles[i]))
        lv = None
        if self.ring[s].levels and d > R_DISC - 12:
            chips = self._chip_angles(s)
            k = min(range(len(chips)), key=lambda j: angdiff(ang, chips[j]))
            lv = self.ring[s].levels[k][0]
        return s, lv, -1

    def mouseMoveEvent(self, e):
        if self.state != "menu":
            return
        s, lv, sub = self._resolve(e.position())
        self._set_hover(s)
        if lv:
            self._set_level(s, lv)
        if s >= 0 and self.ring[s].items:
            self._set_sub(s, sub)

    def _set_level(self, i, lv):
        a = self.ring[i]
        if self.levels.get(a.id) != lv:
            self.levels[a.id] = lv
            self._kick()
        k = [x[0] for x in a.levels].index(lv)
        self.lvl.t = self._chip_angles(i)[k]

    def _set_sub(self, i, idx):
        if idx == self.sub_idx:
            return
        self.sub_idx = idx
        if idx >= 0 and i >= 0 and self.ring[i].items:
            tr = self._tray_rect(i, 1.0)
            rects = self._tray_pill_rects(i, tr)
            if idx < len(rects):
                rc = rects[idx].center()
                if self.pill_a.v < 0.05:
                    self.pill_x.snap(rc.x())
                    self.pill_y.snap(rc.y())
                else:
                    self.pill_x.t = rc.x()
                    self.pill_y.t = rc.y()
                self.pill_a.t = 1.0
        else:
            self.pill_a.t = 0.0
        self._kick()

    def _set_hover(self, i):
        if i == self.hover:
            return
        self.hover = i
        self.sub_idx = -1
        self.pill_a.t = 0.0
        if i >= 0:
            a = self.ring[i]
            if a.levels:
                self.levels[a.id] = a.default
                k = [x[0] for x in a.levels].index(a.default)
                self.lvl.snap(self._chip_angles(i)[k])
            target = self.angles[i]
            cur = self.wedge_ang.t
            d = ((target - cur) % 360 + 540) % 360 - 180
            if self.wedge_a.v < 0.05:
                self.wedge_ang.snap(target)
            else:
                self.wedge_ang.t = cur + d
            self.wedge_a.t = 1.0
        else:
            self.wedge_a.t = 0.0
        for k, sp in enumerate(self.slot_scale):
            sp.t = 1.16 if k == i else 1.0
        self.arc.snap(0.0)
        self.arc.t = 1.0 if i >= 0 and self.ring[i].levels and not self._disabled(i) else 0.0
        self.tray.snap(0.0)
        self.tray.t = 1.0 if i >= 0 and self.ring[i].items and not self._disabled(i) else 0.0
        self._kick()

    def leaveEvent(self, e):
        if self.state == "menu":
            self._set_hover(-1)

    def mousePressEvent(self, e):
        b = e.button()
        if self.state == "menu":
            if b == Qt.MouseButton.LeftButton:
                s, lv, sub = self._resolve(e.position())
                if s >= 0:
                    self._set_hover(s)
                    if lv:
                        self._set_level(s, lv)
                    if self.ring[s].items:
                        if sub >= 0:
                            self._set_sub(s, sub)
                            self.trigger_sub(s, sub)
                        else:
                            # Clicked MORE wedge directly: focus first enabled pill for convenience
                            first = next((j for j, it in enumerate(self.ring[s].items) if not ops.disabled_reason(it, self.primary)), 0)
                            self._set_sub(s, first)
                    else:
                        self.trigger(s)
                else:
                    self.close_orbit()
            else:
                self.close_orbit()
        elif self.state == "run":
            if b == Qt.MouseButton.RightButton:
                self.cancel.set()
        elif self.state in ("done", "error"):
            if b == Qt.MouseButton.LeftButton and self.result and self.result.get("path"):
                show_in_folder(self.result["path"])
            self.close_orbit()

    def keyPressEvent(self, e):
        k = e.key()
        if k == Qt.Key.Key_Escape:
            if self.state == "run":
                self.cancel.set()
            else:
                self.close_orbit()
            return
        if self.state != "menu":
            return
        if Qt.Key.Key_1 <= k <= Qt.Key.Key_9 and k - Qt.Key.Key_1 < self.N:
            i = k - Qt.Key.Key_1
            self._set_hover(i)
            if self.ring[i].items:
                first = next((j for j, it in enumerate(self.ring[i].items) if not ops.disabled_reason(it, self.primary)), 0)
                self._set_sub(i, first)
            else:
                self.trigger(i)
        elif self.hover >= 0 and self.ring[self.hover].items and k in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Left, Qt.Key.Key_Right):
            n = len(self.ring[self.hover].items)
            cur = self.sub_idx
            if cur < 0:
                if k == Qt.Key.Key_Right:
                    self._set_sub(self.hover, 0)
                elif k == Qt.Key.Key_Left:
                    self._set_hover((self.hover - 1) % self.N)
                else:
                    self._set_sub(self.hover, 0)
            else:
                if k == Qt.Key.Key_Down:
                    self._set_sub(self.hover, min(n - 1, cur + TRAY_COLS))
                elif k == Qt.Key.Key_Up:
                    self._set_sub(self.hover, max(0, cur - TRAY_COLS))
                elif k == Qt.Key.Key_Right:
                    self._set_sub(self.hover, min(n - 1, cur + 1))
                elif k == Qt.Key.Key_Left:
                    if cur % TRAY_COLS == 0:
                        self._set_sub(self.hover, -1)
                    else:
                        self._set_sub(self.hover, cur - 1)
        elif k in (Qt.Key.Key_Right, Qt.Key.Key_Tab):
            self._set_hover((self.hover + 1) % self.N if self.hover >= 0 else 0)
        elif k in (Qt.Key.Key_Left, Qt.Key.Key_Backtab):
            self._set_hover((self.hover - 1) % self.N if self.hover >= 0 else self.N - 1)
        elif k in (Qt.Key.Key_Up, Qt.Key.Key_Down) and self.hover >= 0 and self.ring[self.hover].levels:
            a = self.ring[self.hover]
            order = [x[0] for x in a.levels]
            j = order.index(self.levels[a.id]) + (1 if k == Qt.Key.Key_Down else -1)
            self._set_level(self.hover, order[max(0, min(len(order) - 1, j))])
        elif k in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space) and self.hover >= 0:
            if self.ring[self.hover].items:
                if self.sub_idx >= 0:
                    self.trigger_sub(self.hover, self.sub_idx)
                else:
                    self._set_sub(self.hover, 0)
            else:
                self.trigger(self.hover)

    # ------------------------------------------------------------------ actions
    def _disabled(self, i):
        return ops.disabled_reason(self.ring[i], self.primary)

    def _level_disabled(self, i, lv):
        return ops.level_disabled(self.ring[i], lv, self.primary)

    def _launch(self, a, lv, todo):
        self.action, self.todo, self.run_level = a, todo, lv
        self.state = "run"
        self.stage = ""
        self.job_started = time.monotonic()
        self.collapse.t = 1.0
        self.wedge_a.t = 0.0
        self.arc.t = 0.0
        self.tray.t = 0.0
        self.pill_a.t = 0.0
        self.releaseKeyboard()
        QTimer.singleShot(420, self._mask_to_hub)
        self._kick()
        threading.Thread(target=self._work, args=(a, lv, todo), daemon=True).start()

    def trigger(self, i):
        a = self.ring[i]
        lv = self.levels.get(a.id) if a.levels else None
        if self._disabled(i) or (lv and self._level_disabled(i, lv)):
            self.flash[i] = time.monotonic()
            self._kick()
            return
        todo = [f for f in self.targets if not ops.disabled_reason(a, f) and not (lv and ops.level_disabled(a, lv, f))]
        if not todo:
            self.flash[i] = time.monotonic()
            self._kick()
            return
        self._launch(a, lv, todo)

    def trigger_sub(self, i, sub):
        a = self.ring[i].items[sub]
        if ops.disabled_reason(a, self.primary):
            self.sub_flash[sub] = time.monotonic()
            self._kick()
            return
        todo = [f for f in self.targets if not ops.disabled_reason(a, f)]
        if not todo:
            self.sub_flash[sub] = time.monotonic()
            self._kick()
            return
        self._launch(a, None, todo)

    def _mask_to_hub(self):
        if self.state in ("run", "done", "error"):
            r = int((R_COLLAPSED + 8) * self.S)
            self.setMask(QRegion(int(self.c.x()) - r, int(self.c.y()) - r, 2 * r, 2 * r, QRegion.RegionType.Ellipse))

    def _work(self, a, lv, todo):
        n = len(todo)
        results = []
        for idx, info in enumerate(todo):
            if self.cancel.is_set():
                break
            self.bridge.progress.emit(idx / n, idx)
            try:
                def prog(p, label=None, idx=idx):
                    if label is not None:
                        self.stage = label
                    self.bridge.progress.emit((idx + p) / n, idx)
                out, size, msg = ops.convert(info, a, lv, prog, self.cancel)
                results.append({"src": info, "path": out, "size": size, "msg": msg})
            except ops.Cancelled:
                break
            except Exception as ex:
                results.append({"src": info, "path": None, "size": 0, "msg": "", "error": str(ex)})
        self.bridge.finished.emit(results)

    def _on_progress(self, v, idx):
        self.prog.t = v
        self.cur_index = idx
        self._kick()

    def _on_finished(self, results):
        if self.state == "closing":
            return
        if self.cancel.is_set():
            self.state = "error"
            self.result = {"title": "Cancelled", "sub": "Nothing was saved", "line": ""}
            self.prog.t = 0
            QTimer.singleShot(1300, self.close_orbit)
            self._kick()
            return
        ok = [r for r in results if r.get("path")]
        errs = [r for r in results if r.get("error")]
        noop = [r for r in results if not r.get("path") and not r.get("error")]
        self.prog.t = 1.0
        elapsed = time.monotonic() - self.job_started
        if errs and not ok:
            self.state = "error"
            self.result = {"title": "Failed", "sub": errs[0]["error"][:80], "line": ""}
            hold = 3.2
        elif len(results) == 1 and noop:
            self.state = "done"
            self.result = {"title": "Already small", "sub": "Nothing saved", "line": "original kept"}
            hold = 1.8
        elif len(ok) == 1 and len(results) == 1:
            r = ok[0]
            src = r["src"]
            self.state = "done"
            if self.action.id == "upscale":
                d = ops.upscale_dims(src.w, src.h, self.run_level, src.kind)
                line = f"{d[0]}×{d[1]} · {ops.human(r['size'])}" if d else ops.human(r["size"])
            elif self.kind == "video" and self.action.id in ("mp3", "wav"):
                line = ops.human(r["size"])
            else:
                line = f"{ops.human(r['size'])} · {ops.delta(r['size'], src.size)}"
            self.result = {"title": "Saved", "sub": os.path.basename(r["path"]), "line": line, "path": r["path"]}
            hold = 2.0
        else:
            before = sum(r["src"].size for r in ok)
            after = sum(r["size"] for r in ok)
            self.state = "done" if ok else "error"
            extra = f" · {len(errs)} failed" if errs else ""
            self.result = {
                "title": f"Saved {len(ok)} files" if ok else "Nothing saved",
                "sub": f"{ops.human(before)} → {ops.human(after)}{extra}",
                "line": ops.delta(after, before),
                "path": ok[0]["path"] if ok else None,
            }
            hold = 2.4
        if elapsed > float(self.cfg.get("notify_after_seconds", 6)):
            self._notify()
        QTimer.singleShot(int(hold * 1000), self._auto_close)
        self._kick()

    def _auto_close(self):
        if self.state in ("done", "error"):
            self.close_orbit()

    def _notify(self):
        r = self.result or {}
        try:
            subprocess.Popen(
                ["notify-send", "-a", "Orbit", "-i", "orbit", f"Orbit · {r.get('title', '')}",
                 f"{r.get('sub', '')}  {r.get('line', '')}"],
                start_new_session=True,
            )
        except Exception:
            pass

    # ------------------------------------------------------------------ text for the hub
    def _est_line(self, key):
        v = self.est.get(key)
        if v is None:
            return "estimating…"
        scale = self.total / self.primary.size if self.primary.size else 1
        v = int(v * scale)
        return f"{ops.human(self.total)} → ≈ {ops.human(v)} · {ops.delta(v, self.total)}"

    def _up_dims(self, lv):
        p = self.primary
        return ops.upscale_dims(p.w, p.h, lv, self.kind) if p.w else None

    def _hub_text(self):
        p = self.primary
        keys = f"hover · click · 1–{self.N}"
        if self.hover < 0:
            if len(self.targets) > 1:
                sub = f"{len(self.targets)} files · {ops.human(self.total)}"
                if self.skipped:
                    sub += f" · {self.skipped} skipped"
                return f"{p.name} +{len(self.targets) - 1}", sub, keys
            return p.name, p.meta(), keys
        a = self.ring[self.hover]
        why = self._disabled(self.hover)
        if a.items:
            if self.sub_idx >= 0 and self.sub_idx < len(a.items):
                it = a.items[self.sub_idx]
                iwhy = ops.disabled_reason(it, p)
                note = it.note
                if it.id == "gif" and p.kind == "video" and p.duration > 60:
                    note = "480 px · 15 fps · first 60 s"
                if iwhy:
                    return it.title, iwhy, ""
                return it.title, note, self._est_line(it.id)
            return a.title, a.note, "slide right → pick"
        if a.levels:
            lv = self.levels[a.id]
            title = f"{a.title} · {a.level_label(lv)}"
            if why:
                return a.title, why, ""
            lwhy = self._level_disabled(self.hover, lv)
            if a.id == "upscale":
                d = self._up_dims(lv)
                line = f"{p.w}×{p.h} → {d[0]}×{d[1]}" if d else ""
                return title, lwhy or a.note, "" if lwhy else line
            return title, lwhy or ops.LEVEL_NOTES[self.kind][lv], "" if lwhy else self._est_line(f"compress:{lv}")
        note = a.note
        if a.id == "gif" and p.duration > 60:
            note = "480 px · 15 fps · first 60 s"
        if why:
            return a.title, why, ""
        return a.title, note, self._est_line(a.id)

    # ------------------------------------------------------------------ painting
    def paintEvent(self, _):
        S = self.S
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        now = time.monotonic()
        t = now - self.t0
        alpha = clamp(t / 0.12) * (1.0 - clamp(self.fade.v))
        if alpha <= 0.001:
            return
        p.setOpacity(alpha)
        opn = ease_out_back(t / 0.34, 1.3)
        col = clamp(self.collapse.v, 0, 1.08)
        c = self.c
        r_disc = ((R_DISC + (R_COLLAPSED - R_DISC) * col) * (0.55 + 0.45 * opn)) * S
        if self.state == "closing":
            r_disc *= 1.0 - 0.12 * clamp(self.fade.v)

        # tether back to where the click happened
        if self.tethered:
            p.save()
            o = self.origin
            v = c - o
            d = math.hypot(v.x(), v.y())
            if d > r_disc:
                edge = o + v * ((d - r_disc) / d)
                pen = QPen(QColor(255, 255, 255, 70), 1.2 * S)
                pen.setDashPattern([2, 3])
                p.setPen(pen)
                p.drawLine(o, edge)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(self.accent.red(), self.accent.green(), self.accent.blue(), 60))
            p.drawEllipse(o, 7 * S, 7 * S)
            p.setBrush(self.accent)
            p.drawEllipse(o, 3.2 * S, 3.2 * S)
            p.restore()

        # soft shadow
        spread = (40 - 34 * clamp(col)) * S
        drop = (16 - 14 * clamp(col)) * S
        sh = QRadialGradient(QPointF(c.x(), c.y() + drop), r_disc + spread)
        sh.setColorAt(0.0, QColor(0, 0, 0, 150))
        sh.setColorAt(r_disc / (r_disc + spread), QColor(0, 0, 0, 90))
        sh.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(sh)
        p.drawEllipse(QPointF(c.x(), c.y() + drop), r_disc + spread, r_disc + spread)

        # the glass disc
        disc = QPainterPath()
        disc.addEllipse(c, r_disc, r_disc)
        p.save()
        p.setClipPath(disc)
        if not self.bg.isNull():
            p.drawPixmap(self.bg_rect, self.bg)
        g = QRadialGradient(c, r_disc)
        g.setColorAt(0.0, QColor(16, 17, 19, 236))
        g.setColorAt(0.55, QColor(14, 15, 17, 222))
        g.setColorAt(1.0, QColor(10, 11, 12, 210))
        p.fillPath(disc, g)
        p.restore()
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 20), 1.0))
        p.drawEllipse(c, r_disc - 0.5, r_disc - 0.5)
        hl = QPen(QColor(255, 255, 255, 26), 1.0)
        p.setPen(hl)
        p.drawArc(QRectF(c.x() - r_disc + 1, c.y() - r_disc + 1, 2 * r_disc - 2, 2 * r_disc - 2), 40 * 16, 100 * 16)

        menu_a = clamp(1.0 - col * 1.6)
        if menu_a > 0.001:
            self._paint_menu(p, c, r_disc, opn, t, menu_a, alpha, now)
        if col > 0.02 or self.state in ("run", "done", "error"):
            self._paint_status(p, c, r_disc, clamp(col * 1.4), alpha)
        p.end()

    def _paint_menu(self, p, c, r_disc, opn, t, menu_a, alpha, now):
        S = self.S
        # hover wedge
        wa = clamp(self.wedge_a.v) * menu_a
        if wa > 0.002:
            ang = self.wedge_ang.v
            r_in = R_HUB * S * (0.55 + 0.45 * opn)
            path = QPainterPath()
            span = 360.0 / self.N
            a0 = 90 - (ang + span / 2)
            rect_o = QRectF(c.x() - r_disc, c.y() - r_disc, 2 * r_disc, 2 * r_disc)
            rect_i = QRectF(c.x() - r_in, c.y() - r_in, 2 * r_in, 2 * r_in)
            path.arcMoveTo(rect_o, a0)
            path.arcTo(rect_o, a0, span)
            path.arcTo(rect_i, a0 + span, -span)
            path.closeSubpath()
            acc = self.hover >= 0 and bool(self.ring[self.hover].levels)
            base = self.accent if acc else QColor(255, 255, 255)
            gr = QRadialGradient(c, r_disc)
            gr.setColorAt(r_in / r_disc, QColor(base.red(), base.green(), base.blue(), int((34 if acc else 18) * wa)))
            gr.setColorAt(1.0, QColor(base.red(), base.green(), base.blue(), int((70 if acc else 44) * wa)))
            p.fillPath(path, gr)
            p.save()
            p.setPen(QPen(QColor(base.red(), base.green(), base.blue(), int(120 * wa)), 1.4 * S))
            p.drawArc(
                QRectF(c.x() - r_disc + 1.2 * S, c.y() - r_disc + 1.2 * S, 2 * r_disc - 2.4 * S, 2 * r_disc - 2.4 * S),
                int((a0 + span * 0.13) * 16), int(span * 0.74 * 16),
            )
            p.restore()

        # hub separator
        p.setPen(QPen(QColor(255, 255, 255, int(12 * menu_a)), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(c, R_HUB * S * (0.55 + 0.45 * opn), R_HUB * S * (0.55 + 0.45 * opn))

        # slots
        dpr = self.devicePixelRatioF()
        ipx = int(round(21 * S * 1.2 * dpr * 1.5))
        f_lab = font(MONO, (9.0 if self.N >= 8 else 9.5) * S, QFont.Weight.DemiBold, 0.8 * S)
        for i, a in enumerate(self.ring):
            si = ease_out_back((t - 0.04 - i * 0.020) / 0.34, 1.6)
            if si <= 0:
                continue
            ang = math.radians(self.angles[i])
            wobble = 0.0
            ft = self.flash.get(i)
            if ft and now - ft < 0.4:
                k = (now - ft) / 0.4
                wobble = math.sin(k * math.pi * 5) * (1 - k) * 5 * S
            r = R_SLOT * S * si
            x = c.x() + r * math.sin(ang) + wobble * math.cos(ang)
            y = c.y() - r * math.cos(ang) + wobble * math.sin(ang)
            dis = self._disabled(i)
            hov = i == self.hover
            if a.levels and not dis:
                colr = QColor(self.accent)
                colr = colr.lighter(118) if hov else colr
            else:
                colr = QColor(255, 255, 255)
            op = 0.26 if dis else (1.0 if hov else 0.66)
            if a.levels and not dis and not hov:
                op = 0.9
            sc = self.slot_scale[i].v * (0.6 + 0.4 * clamp(si))
            p.save()
            p.setOpacity(alpha * menu_a * clamp(si * 1.5) * op)
            img = icon_image(a.icon, colr.name(), ipx)
            sz = (20 if self.N >= 8 else 22) * S * sc
            p.drawImage(QRectF(x - sz / 2, y - sz / 2 - 7 * S * sc, sz, sz), img)
            p.setFont(f_lab)
            p.setPen(colr)
            fm = QFontMetricsF(f_lab)
            tw = fm.horizontalAdvance(a.label)
            p.translate(x, y + 12.5 * S * sc)
            p.scale(sc, sc)
            p.drawText(QPointF(-tw / 2, fm.ascent() / 2), a.label)
            p.restore()

        # Level chips arc (Compress / Upscale)
        av = clamp(self.arc.v, 0, 1.2) * menu_a
        if av > 0.01 and self.hover >= 0 and self.ring[self.hover].levels:
            self._paint_levels(p, c, av, alpha)

        # Floating frosted-glass tray (More formats)
        tv = clamp(self.tray.v, 0, 1.2) * menu_a
        if tv > 0.01 and self.hover >= 0 and self.ring[self.hover].items:
            self._paint_tray(p, tv, alpha, now)

        # hub text
        title, sub, line = self._hub_text()
        self._hub(p, c, title, sub, line, alpha * menu_a * clamp((t - 0.08) / 0.2), accent_line=True)

    def _paint_tray(self, p, tv, alpha, now):
        S = self.S
        i = self.hover
        act = self.ring[i]
        slide = ease_out_back(tv, 1.15)
        tr = self._tray_rect(i, slide)
        op = alpha * clamp(tv)

        # Soft outer drop shadow
        p.save()
        p.setOpacity(op * 0.55)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 140))
        p.drawRoundedRect(tr.adjusted(-4 * S, 4 * S, 4 * S, 10 * S), 20 * S, 20 * S)
        p.restore()

        # Frosted dark glass container
        p.save()
        p.setOpacity(op)
        p.setBrush(QColor(14, 15, 17, 238))
        p.setPen(QPen(QColor(255, 255, 255, 26), 1.0))
        p.drawRoundedRect(tr, 17 * S, 17 * S)
        p.restore()

        rects = self._tray_pill_rects(i, tr)

        # Subtle cell backgrounds
        for idx, r in enumerate(rects):
            dis = bool(ops.disabled_reason(act.items[idx], self.primary))
            p.save()
            p.setOpacity(op * (0.35 if dis else 1.0))
            p.setPen(QPen(QColor(255, 255, 255, 14), 1.0))
            p.setBrush(QColor(255, 255, 255, 9))
            p.drawRoundedRect(r, 11 * S, 11 * S)
            p.restore()

        # Sliding cyan accent highlight behind hovered pill
        pa = clamp(self.pill_a.v) * op
        if pa > 0.01 and self.sub_idx >= 0 and self.sub_idx < len(act.items):
            cur_dis = bool(ops.disabled_reason(act.items[self.sub_idx], self.primary))
            pw, ph = PILL_W * S, PILL_H * S
            dx = tr.x() - self._tray_rect(i, 1.0).x()
            hx, hy = self.pill_x.v + dx, self.pill_y.v
            p.save()
            p.setOpacity(pa * (0.35 if cur_dis else 1.0))
            p.setPen(Qt.PenStyle.NoPen)
            g = QRadialGradient(QPointF(hx - pw * 0.2, hy - ph * 0.6), pw)
            g.setColorAt(0, self.accent.lighter(125))
            g.setColorAt(1, self.accent.darker(125))
            p.setBrush(g)
            p.drawRoundedRect(QRectF(hx - pw / 2, hy - ph / 2, pw, ph), 11 * S, 11 * S)
            p.restore()

        # Pill labels + live size estimates
        f_n = font(SANS, 11 * S, QFont.Weight.DemiBold)
        f_s = font(MONO, 8.5 * S, QFont.Weight.Medium)
        scale = self.total / self.primary.size if self.primary.size else 1
        for idx, (it, r) in enumerate(zip(act.items, rects)):
            dis = bool(ops.disabled_reason(it, self.primary))
            on = (idx == self.sub_idx) and self.pill_a.v > 0.35 and not dis
            wobble = 0.0
            ft = self.sub_flash.get(idx)
            if ft and now - ft < 0.4:
                k = (now - ft) / 0.4
                wobble = math.sin(k * math.pi * 5) * (1 - k) * 4 * S
            x, y = r.center().x() + wobble, r.center().y()
            v = self.est.get(it.id)
            sub = "—" if dis else (("≈ " + ops.human(v * scale)) if v else "…")
            p.save()
            p.setOpacity(op * (0.38 if dis else 1.0))
            ink = QColor(6, 30, 38) if on else QColor(255, 255, 255)
            p.setFont(f_n)
            p.setPen(ink)
            fm = QFontMetricsF(f_n)
            p.drawText(QPointF(x - fm.horizontalAdvance(it.label) / 2, y - 1.5 * S), it.label)
            p.setFont(f_s)
            p.setPen(QColor(10, 60, 72) if on else QColor(255, 255, 255, 140))
            fm2 = QFontMetricsF(f_s)
            p.drawText(QPointF(x - fm2.horizontalAdvance(sub) / 2, y + 11.5 * S), sub)
            p.restore()

    def _paint_levels(self, p, c, av, alpha):
        S = self.S
        i = self.hover
        act = self.ring[i]
        f_n = font(SANS, 11.5 * S, QFont.Weight.DemiBold)
        f_s = font(MONO, 9 * S, QFont.Weight.Medium)
        grow = ease_out_back(av, 1.4)

        def rad(ang):
            return (R_DISC - 26 + (chip_radius(ang) - R_DISC + 26) * grow) * S
        w, h = CHIP_W * S, CHIP_H * S
        angs = self._chip_angles(i)
        for ang in angs:
            a = math.radians(ang)
            r = rad(ang)
            x, y = c.x() + r * math.sin(a), c.y() - r * math.cos(a)
            p.save()
            p.setOpacity(alpha * clamp(av))
            p.setPen(QPen(QColor(255, 255, 255, 26), 1.0))
            p.setBrush(QColor(14, 15, 17, 235))
            p.drawRoundedRect(QRectF(x - w / 2, y - h / 2, w, h), 13 * S, 13 * S)
            p.restore()
        cur = self.levels.get(act.id)
        cur_dis = bool(cur and self._level_disabled(i, cur))
        la = math.radians(self.lvl.v)
        r = rad(self.lvl.v)
        hx, hy = c.x() + r * math.sin(la), c.y() - r * math.cos(la)
        p.save()
        p.setOpacity(alpha * clamp(av) * (0.35 if cur_dis else 1.0))
        p.setPen(Qt.PenStyle.NoPen)
        g = QRadialGradient(QPointF(hx - w * 0.2, hy - h * 0.6), w)
        g.setColorAt(0, self.accent.lighter(125))
        g.setColorAt(1, self.accent.darker(125))
        p.setBrush(g)
        p.drawRoundedRect(QRectF(hx - w / 2, hy - h / 2, w, h), 13 * S, 13 * S)
        p.restore()
        scale = self.total / self.primary.size if self.primary.size else 1
        for (lv, label), ang in zip(act.levels, angs):
            a = math.radians(ang)
            r = rad(ang)
            x, y = c.x() + r * math.sin(a), c.y() - r * math.cos(a)
            on = angdiff(self.lvl.v, ang) < CHIP_STEP / 2
            dis = self._level_disabled(i, lv)
            if act.id == "upscale":
                d = self._up_dims(lv)
                sub = "—" if dis else (f"{d[0]}×{d[1]}" if d else "…")
            else:
                v = self.est.get(f"compress:{lv}")
                sub = ("≈ " + ops.human(v * scale)) if v else "…"
            p.save()
            p.setOpacity(alpha * clamp(av) * (0.4 if dis else 1.0))
            ink = QColor(6, 30, 38) if on and not dis else QColor(255, 255, 255)
            p.setFont(f_n)
            p.setPen(ink)
            fm = QFontMetricsF(f_n)
            p.drawText(QPointF(x - fm.horizontalAdvance(label) / 2, y - 1.5 * S), label)
            p.setFont(f_s)
            p.setPen(QColor(10, 60, 72) if on and not dis else QColor(255, 255, 255, 140))
            fm2 = QFontMetricsF(f_s)
            p.drawText(QPointF(x - fm2.horizontalAdvance(sub) / 2, y + 11.5 * S), sub)
            p.restore()

    def _hub(self, p, c, title, sub, line, op, accent_line=True, big=False, width=150, small_line=False):
        if op <= 0.002:
            return
        S = self.S
        f_t = font(SANS, (19 if big else 14) * S, QFont.Weight.DemiBold)
        f_s = font(SANS, 11 * S)
        f_l = font(MONO, (8.5 if small_line else 10.5) * S, QFont.Weight.Medium)
        wmax = width * S
        lines = []
        fm_t, fm_s, fm_l = QFontMetricsF(f_t), QFontMetricsF(f_s), QFontMetricsF(f_l)
        lines.append((
            f_t,
            fm_t.elidedText(title, Qt.TextElideMode.ElideRight if not self.hover < 0 or self.state != 'menu' else Qt.TextElideMode.ElideMiddle, wmax),
            QColor(255, 255, 255), fm_t,
        ))
        if sub:
            lines.append((f_s, fm_s.elidedText(sub, Qt.TextElideMode.ElideMiddle, wmax), QColor(255, 255, 255, 150), fm_s))
        if line:
            lines.append((
                f_l, fm_l.elidedText(line, Qt.TextElideMode.ElideRight, wmax + 10 * S),
                QColor(self.accent) if accent_line else QColor(255, 255, 255, 110), fm_l,
            ))
        gaps = [0, 4 * S, 7 * S]
        total = sum(fm.height() for _, _, _, fm in lines) + sum(gaps[1:len(lines)])
        y = c.y() - total / 2
        p.save()
        p.setOpacity(op)
        for k, (f, text, colr, fm) in enumerate(lines):
            if k:
                y += gaps[k]
            p.setFont(f)
            p.setPen(colr)
            p.drawText(QPointF(c.x() - fm.horizontalAdvance(text) / 2, y + fm.ascent()), text)
            y += fm.height()
        p.restore()

    def _paint_status(self, p, c, r_disc, op, alpha):
        S = self.S
        ring_r = r_disc - 7 * S
        p.save()
        p.setOpacity(alpha * op)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 26), 3 * S))
        p.drawEllipse(c, ring_r, ring_r)
        v = clamp(self.prog.v)
        colr = QColor(242, 160, 160) if self.state == "error" and self.result and self.result.get("title") == "Failed" else self.accent
        if self.state == "run" and v < 0.01:
            spin = (time.monotonic() * 360) % 360
            pen = QPen(colr, 3 * S)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.drawArc(QRectF(c.x() - ring_r, c.y() - ring_r, 2 * ring_r, 2 * ring_r), int((90 - spin) * 16), int(-70 * 16))
        elif v > 0:
            pen = QPen(colr, 3 * S)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.drawArc(QRectF(c.x() - ring_r, c.y() - ring_r, 2 * ring_r, 2 * ring_r), 90 * 16, int(-v * 360 * 16))
        p.restore()
        if self.state == "run":
            n = len(getattr(self, "todo", [])) or 1
            pct = f"{int(round(clamp(self.prog.v) * 100))}%"
            lv = getattr(self, "run_level", None)
            what = self.action.level_label(lv) if lv else self.action.label
            if self.action.id == "upscale":
                sub = self.stage or "Starting"
                if n > 1:
                    sub = f"{self.cur_index + 1} / {n} · {sub}"
            elif n > 1:
                sub = f"{self.cur_index + 1} / {n} · {what}"
            else:
                sub = "Compressing" if self.action.id == "compress" else f"→ {what}"
            self._hub(p, c, pct, sub, "right-click · cancel", alpha * op, accent_line=False, big=True, width=104, small_line=True)
        elif self.result:
            r = self.result
            line = r.get("line", "")
            self._hub(p, c, r["title"], r.get("sub", ""), line, alpha * op, big=False, width=106)
