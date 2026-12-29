"""Orbit entry point: background daemon, `orbit open FILES…` client, and small maintenance commands."""
import json
import logging
import os
import subprocess
import sys
import time

VERSION = "1.2.0"
CONFIG_DIR = os.path.expanduser("~/.config/orbit")
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
CACHE_DIR = os.path.expanduser("~/.cache/orbit")
DEFAULTS = {
    "shift_right_click": True,     # global Nemo shortcut hook enabled
    "autostart": True,             # launch daemon automatically on login
    "shortcut": {"modifiers": ["Shift"], "trigger": "RightClick"},
    "accent": "#9fe6f5",
    "scale": 1.0,                  # ring size multiplier
    "notify_after_seconds": 6,     # desktop notification when a job took longer than this
}
AUTOSTART_PATH = os.path.expanduser("~/.config/autostart/orbit.desktop")


def is_autostart_enabled():
    if os.path.isfile(AUTOSTART_PATH):
        try:
            with open(AUTOSTART_PATH, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    if line.strip().startswith("X-GNOME-Autostart-enabled="):
                        return line.strip().split("=", 1)[1].lower() == "true"
            return True
        except OSError:
            pass
    return False


def set_autostart(enabled):
    os.makedirs(os.path.dirname(AUTOSTART_PATH), exist_ok=True)
    launcher = os.environ.get("ORBIT_LAUNCHER") or os.path.expanduser("~/.local/bin/orbit")
    val = "true" if enabled else "false"
    content = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Orbit\n"
        "Comment=Shift+Right-click quick convert for Nemo\n"
        f"Exec={launcher} daemon\n"
        "Icon=orbit\n"
        "Terminal=false\n"
        f"X-GNOME-Autostart-enabled={val}\n"
        "X-GNOME-Autostart-Delay=2\n"
    )
    with open(AUTOSTART_PATH, "w", encoding="utf-8") as f:
        f.write(content)

MOD_ORDER = ("Ctrl", "Alt", "Shift", "Super")


def normalize_shortcut(sc):
    if not isinstance(sc, dict):
        return dict(DEFAULTS["shortcut"])
    mods = [m for m in MOD_ORDER if m in (sc.get("modifiers") or [])]
    trig = str(sc.get("trigger") or "RightClick")
    return {"modifiers": mods, "trigger": trig}


def format_shortcut(sc):
    sc = normalize_shortcut(sc)
    trig_map = {"RightClick": "Right-Click", "MiddleClick": "Middle-Click", "LeftClick": "Left-Click"}
    t = trig_map.get(sc["trigger"], sc["trigger"])
    return " + ".join(sc["modifiers"] + [t])


def server_name():
    return f"orbit-{os.getuid()}"


def load_config():
    cfg = dict(DEFAULTS)
    try:
        with open(CONFIG_PATH) as f:
            cfg.update(json.load(f))
    except FileNotFoundError:
        save_config(cfg)
    except Exception:
        pass
    return cfg


def save_config(cfg):
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(CONFIG_PATH, "w") as f:
        json.dump(cfg, f, indent=2)


def setup_logging():
    os.makedirs(CACHE_DIR, exist_ok=True)
    logging.basicConfig(filename=os.path.join(CACHE_DIR, "orbit.log"), level=logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")


# ---------------------------------------------------------------------------- client side

def send(msg, timeout_ms=600):
    from PyQt6.QtNetwork import QLocalSocket
    s = QLocalSocket()
    s.connectToServer(server_name())
    if not s.waitForConnected(timeout_ms):
        return False
    s.write((json.dumps(msg) + "\n").encode())
    s.flush()
    s.waitForBytesWritten(timeout_ms)
    s.disconnectFromServer()
    return True


def spawn_daemon():
    exe = os.environ.get("ORBIT_LAUNCHER") or sys.argv[0]
    cmd = [exe, "daemon"] if os.access(exe, os.X_OK) and not exe.endswith(".py") else [sys.executable, "-m", "orbit", "daemon"]
    subprocess.Popen(cmd, start_new_session=True, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def cmd_open(files):
    from PyQt6.QtCore import QCoreApplication
    app = QCoreApplication(sys.argv[:1])  # noqa: F841  (QLocalSocket needs an app object)
    files = [os.path.abspath(f) for f in files if os.path.exists(f)]
    if not files:
        print("orbit: no existing files given", file=sys.stderr)
        return 2
    msg = {"cmd": "open", "files": files}
    if send(msg):
        return 0
    spawn_daemon()
    for _ in range(40):
        time.sleep(0.1)
        if send(msg):
            return 0
    print("orbit: could not reach the daemon (see ~/.cache/orbit/orbit.log)", file=sys.stderr)
    return 1


# ---------------------------------------------------------------------------- daemon side

class Daemon:
    def __init__(self, app):
        from PyQt6.QtNetwork import QLocalServer
        self.app = app
        self.cfg = load_config()
        self.log = logging.getLogger("orbit")
        self.open_menus = []
        self.server = QLocalServer()
        QLocalServer.removeServer(server_name())
        if not self.server.listen(server_name()):
            raise SystemExit("orbit: could not open control socket")
        self.server.newConnection.connect(self._on_conn)
        self.listener = None
        self.capture = None
        from . import ops
        ops.warm_encoders()
        if self.cfg.get("shift_right_click", True):
            self.start_listener()

    def start_listener(self):
        if os.environ.get("XDG_SESSION_TYPE", "x11") == "wayland" or not os.environ.get("DISPLAY"):
            self.log.warning("not an X11 session: Shift+Right-click hook disabled (menu entry still works)")
            return
        try:
            from .listener import Listener
            from .capture import Capture
        except Exception as e:
            self.log.error("listener unavailable: %s", e)
            return
        self.capture = Capture()
        self.capture.got_files.connect(self._from_capture)
        self.listener = Listener(normalize_shortcut(self.cfg.get("shortcut")))
        self.listener.signals.triggered.connect(self.capture.start)
        self.listener.signals.failed.connect(lambda m: self.log.error("listener: %s", m))
        self.listener.start()

    def _on_conn(self):
        sock = self.server.nextPendingConnection()
        buf = bytearray()

        def ready():
            buf.extend(bytes(sock.readAll()))
            if b"\n" in buf:
                line = bytes(buf).split(b"\n", 1)[0]
                try:
                    self.handle(json.loads(line.decode()))
                except Exception as e:
                    self.log.exception("bad message: %s", e)
        sock.readyRead.connect(ready)
        sock.disconnected.connect(sock.deleteLater)

    def handle(self, msg):
        c = msg.get("cmd")
        if c == "open":
            from PyQt6.QtGui import QCursor
            pos = QCursor.pos()
            self.show(msg.get("files", []), pos.x(), pos.y())
        elif c == "quit":
            self.app.quit()
        elif c == "reload":
            self.cfg = load_config()
            enabled = self.cfg.get("shift_right_click", True)
            sc = normalize_shortcut(self.cfg.get("shortcut"))
            if self.listener:
                self.listener.enabled = enabled
                self.listener.set_shortcut(sc)
            elif enabled:
                self.start_listener()

    def _from_capture(self, files, x, y):
        self.show(files, x, y)

    def show(self, files, x, y):
        from PyQt6.QtCore import QPoint
        from .overlay import Orbit
        from . import ops
        files = [f for f in files if ops.kind_of(f) and os.path.isfile(f)]
        if not files:
            return
        for m in list(self.open_menus):          # one menu at a time; running jobs keep going
            if m.state == "menu":
                m.close_orbit()
        o = Orbit(files, QPoint(x, y), self.cfg)
        self.open_menus.append(o)
        o.closed.connect(lambda obj: self.open_menus.remove(obj) if obj in self.open_menus else None)
        o.open()
        self.log.info("opened for %d file(s) at %d,%d", len(files), x, y)


def cmd_daemon():
    setup_logging()
    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtGui import QIcon
    app = QApplication(sys.argv[:1])
    app.setApplicationName("Orbit")
    app.setDesktopFileName("orbit")
    app.setWindowIcon(QIcon.fromTheme("orbit"))
    app.setQuitOnLastWindowClosed(False)
    if send({"cmd": "ping"}, 300):
        print("orbit: daemon already running")
        return 0
    Daemon(app)
    logging.getLogger("orbit").info("daemon %s started", VERSION)
    return app.exec()


def ops_mod():
    from . import ops
    return ops


def cmd_doctor():
    import shutil
    ok = True

    def line(good, what, hint=""):
        nonlocal ok
        ok &= bool(good)
        print(("  ✓ " if good else "  ✗ ") + what + (f"   → {hint}" if hint and not good else ""))
    print(f"Orbit {VERSION}")
    line(shutil.which("ffmpeg"), "ffmpeg", "sudo apt install ffmpeg")
    line(shutil.which("ffprobe"), "ffprobe", "sudo apt install ffmpeg")
    st = os.environ.get("XDG_SESSION_TYPE", "x11")
    line(st != "wayland", f"session type: {st}", "Shift+Right-click needs X11; the menu entry works everywhere")
    try:
        import pillow_heif  # noqa
        line(True, "HEIC support")
    except Exception:
        line(False, "HEIC support", "pip install pillow-heif in the Orbit venv")
    from PIL import features
    line(features.check("avif"), "AVIF support", "upgrade Pillow in the Orbit venv")
    try:
        import vtracer  # noqa
        line(True, "SVG vector tracing (vtracer)")
    except Exception:
        line(False, "SVG vector tracing (vtracer)", "pip install vtracer in the Orbit venv")
    line(shutil.which("libreoffice") or shutil.which("soffice"), "LibreOffice (document conversion)", "sudo apt install libreoffice")
    try:
        import pypandoc
        line(True, f"Pandoc ({pypandoc.get_pandoc_version()})")
    except Exception:
        line(False, "Pandoc", "pip install pypandoc-binary in the Orbit venv")
    line(shutil.which("gs"), "Ghostscript (PDF compression)", "sudo apt install ghostscript")
    line(ops_mod().upscaler_ready(), "AI upscaler (SeedVR2 · images & videos)", "rerun the installer; it needs an NVIDIA driver 550+")
    print("  · pngquant " + ("found (better PNG compression)" if shutil.which("pngquant") else "not installed (optional: sudo apt install pngquant)"))
    print("  · gifsicle " + ("found (better GIF compression)" if shutil.which("gifsicle") else "not installed (optional: sudo apt install gifsicle)"))
    from PyQt6.QtCore import QCoreApplication
    QCoreApplication(sys.argv[:1])
    line(send({"cmd": "ping"}, 400), "daemon running", "run: orbit daemon &")
    from . import ops
    print("  · video encoder: " + ("NVENC (GPU)" if ops.have_encoder("h264_nvenc") else "libx264 (CPU)"))
    cfg = load_config()
    print(f"  · Global shortcut: {format_shortcut(cfg.get('shortcut'))} ({'on' if cfg.get('shift_right_click', True) else 'off'})   (config: {CONFIG_PATH})")
    return 0 if ok else 1


def cmd_hook(state):
    from PyQt6.QtCore import QCoreApplication
    QCoreApplication(sys.argv[:1])
    cfg = load_config()
    cfg["shift_right_click"] = state == "on"
    save_config(cfg)
    send({"cmd": "reload"})
    print(f"Shift+Right-click hook {state}")
    return 0


USAGE = """usage: orbit ui                  open the Orbit shortcut setup & launcher window
       orbit open FILE...        open the ring for these files (at the mouse)
       orbit daemon              run the background service (autostarts at login)
       orbit hook on|off         turn the Shift+Right-click hook on or off
       orbit doctor              check dependencies
       orbit quit                stop the background service
       orbit --version"""


def cmd_ui():
    from .window import run_window
    return run_window()


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(USAGE)
        return 0
    c, rest = argv[0], argv[1:]
    if c in ("--version", "-v", "version"):
        print(f"Orbit {VERSION}")
        return 0
    if c in ("ui", "settings"):
        return cmd_ui()
    if c == "open":
        return cmd_open(rest)
    if c == "daemon":
        return cmd_daemon()
    if c == "doctor":
        return cmd_doctor()
    if c == "hook" and rest and rest[0] in ("on", "off"):
        return cmd_hook(rest[0])
    if c == "quit":
        from PyQt6.QtCore import QCoreApplication
        QCoreApplication(sys.argv[:1])
        send({"cmd": "quit"})
        return 0
    if os.path.exists(c):              # `orbit FILE…` works too
        return cmd_open(argv)
    print(USAGE)
    return 2


if __name__ == "__main__":
    sys.exit(main())
