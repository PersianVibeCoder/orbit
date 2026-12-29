"""Orbit conversion engine: file probing, size estimates and conversions for images, videos, and documents.

Qt-free on purpose (except optional QtSvg rasterization fallback); the overlay drives it from worker threads
and gets progress via callbacks.
"""
import io
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
import zipfile

IMAGE_EXT = {
    "jpg", "jpeg", "jfif", "png", "webp", "avif", "heic", "heif",
    "gif", "bmp", "tif", "tiff", "ico", "svg",
}
VIDEO_EXT = {
    "mp4", "mov", "mkv", "webm", "avi", "m4v", "wmv", "flv",
    "mpg", "mpeg", "ts", "mts", "m2ts", "3gp", "ogv",
}
DOC_EXT = {
    "pdf", "docx", "doc", "odt", "rtf", "txt", "md", "markdown",
    "html", "htm", "epub", "tex", "latex",
}
AUDIO_EXT = {
    "mp3", "wav", "flac", "m4a", "ogg", "oga", "opus", "aac", "wma",
    "aiff", "aif", "ac3", "alac", "mp2", "amr",
}
LEVELS = ("light", "balanced", "max")

_pil_ready = False


def _pil():
    global _pil_ready
    from PIL import Image
    if not _pil_ready:
        try:
            import pillow_heif
            pillow_heif.register_heif_opener()
        except Exception:
            pass
        Image.MAX_IMAGE_PIXELS = 400_000_000
        _pil_ready = True
    return Image


def ext_of(path):
    return os.path.splitext(path)[1].lower().lstrip(".")


def norm_ext(e):
    return {
        "jpeg": "jpg",
        "jfif": "jpg",
        "heif": "heic",
        "tif": "tiff",
        "mpeg": "mpg",
        "mts": "ts",
        "m2ts": "ts",
        "markdown": "md",
        "htm": "html",
        "latex": "tex",
        "oga": "ogg",
        "aif": "aiff",
    }.get(e, e)


def kind_of(path):
    e = ext_of(path)
    if e in IMAGE_EXT:
        return "image"
    if e in VIDEO_EXT:
        return "video"
    if e in AUDIO_EXT:
        return "audio"
    if e in DOC_EXT:
        return "doc"
    return None


def human(n):
    if n is None:
        return "—"
    if n < 1000:
        return f"{int(n)} B"
    if n < 1000 * 1000:
        return f"{n / 1000:.0f} KB"
    mb = n / 1e6
    if mb < 10:
        return f"{mb:.1f} MB"
    if mb < 1000:
        return f"{mb:.0f} MB"
    return f"{mb / 1000:.2f} GB"


def delta(new, old):
    if not new or not old:
        return ""
    p = round((new / old - 1) * 100)
    if p == 0:
        return "±0%"
    return f"−{abs(p)}%" if p < 0 else f"+{p}%"


def duration_str(s):
    s = int(round(s or 0))
    h, r = divmod(s, 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


# --------------------------------------------------------------------------- SVG helpers

def _parse_svg_len(val):
    if not val:
        return None
    m = re.match(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*(px|pt|in|cm|mm|em|rem|%)?\s*$", str(val))
    if not m:
        return None
    v = float(m.group(1))
    unit = m.group(2) or "px"
    if unit == "%":
        return None
    scale = {"px": 1.0, "pt": 96.0 / 72.0, "in": 96.0, "cm": 96.0 / 2.54, "mm": 96.0 / 25.4, "em": 16.0, "rem": 16.0}
    return max(1, int(round(v * scale.get(unit, 1.0))))


def _svg_dimensions(path):
    """Fast pure-Python SVG size probe."""
    try:
        root = ET.parse(path).getroot()
        w = _parse_svg_len(root.attrib.get("width"))
        h = _parse_svg_len(root.attrib.get("height"))
        if w and h:
            return w, h
        vb = root.attrib.get("viewBox") or root.attrib.get("viewbox")
        if vb:
            parts = [float(x) for x in re.split(r"[\s,]+", vb.strip()) if x]
            if len(parts) == 4 and parts[2] > 0 and parts[3] > 0:
                return max(1, int(round(parts[2]))), max(1, int(round(parts[3])))
    except Exception:
        pass
    return 1024, 1024


def _rasterize_svg(path, target_size=None):
    """Render an SVG to a Pillow RGBA Image using PyQt6.QtSvg (available in Orbit's venv)."""
    Image = _pil()
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QImage, QPainter
    from PyQt6.QtSvg import QSvgRenderer

    renderer = QSvgRenderer(path)
    if not renderer.isValid():
        raise RuntimeError("Could not parse SVG file")
    if target_size:
        w, h = target_size
    else:
        ds = renderer.defaultSize()
        w, h = (ds.width(), ds.height()) if (ds.width() > 0 and ds.height() > 0) else _svg_dimensions(path)
        if max(w, h) < 512:
            s = 512.0 / max(1, max(w, h))
            w, h = max(1, int(round(w * s))), max(1, int(round(h * s)))
    w, h = max(1, min(w, MAX_UP_EDGE)), max(1, min(h, MAX_UP_EDGE))
    qimg = QImage(w, h, QImage.Format.Format_RGBA8888)
    qimg.fill(Qt.GlobalColor.transparent)
    painter = QPainter(qimg)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    renderer.render(painter)
    painter.end()
    bpl = qimg.bytesPerLine()
    ptr = qimg.constBits()
    ptr.setsize(bpl * h)
    raw = bytes(ptr)
    return Image.frombuffer("RGBA", (w, h), raw, "raw", "RGBA", bpl, 1).copy()


def _trace_to_svg(im, dst_path):
    """Trace any raster Pillow Image into a clean full-color vector SVG via VTracer."""
    import vtracer
    Image = _pil()
    work = im.convert("RGBA")
    if max(work.size) > 1600:
        work = work.copy()
        work.thumbnail((1600, 1600), Image.LANCZOS)
    w, h = work.size
    cfg = vtracer.Config(
        mode="spline",
        filter_speckle=4,
        color_precision=6,
        layer_difference=16,
        corner_threshold=60,
        path_precision=2,
    )
    svg_str = cfg.convert_pixels(work.tobytes(), w, h)
    with open(dst_path, "w", encoding="utf-8") as f:
        f.write(svg_str)


def _compress_svg(src_path, dst_path, level):
    """Pure-Python SVG minifier: strips comments/metadata/editor attrs and trims float precision."""
    with open(src_path, "r", encoding="utf-8", errors="replace") as f:
        text = f.read()
    # Strip XML comments
    text = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
    # Strip editor metadata blocks
    if level in ("balanced", "max"):
        text = re.sub(r"<metadata\b[^>]*>.*?</metadata>", "", text, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub(r"<sodipodi:namedview\b[^>]*/>", "", text, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub(r"<sodipodi:namedview\b[^>]*>.*?</sodipodi:namedview>", "", text, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub(r'\s+(?:inkscape|sodipodi|sketch|xmlns:inkscape|xmlns:sodipodi|xmlns:dc|xmlns:cc|xmlns:rdf):?[a-zA-Z0-9_-]*="[^"]*"', "", text)
    if level == "max":
        text = re.sub(r"<(?:title|desc)\b[^>]*>.*?</(?:title|desc)>", "", text, flags=re.DOTALL | re.IGNORECASE)
    # Round floating-point coordinates
    prec = {"light": 3, "balanced": 2, "max": 1}[level]

    def _round_num(m):
        val = float(m.group(0))
        s = f"{val:.{prec}f}".rstrip("0").rstrip(".")
        return "0" if s in ("", "-0") else s

    text = re.sub(r"-?\d+\.\d{" + str(prec + 1) + r",}", _round_num, text)
    # Collapse excess whitespace between tags
    text = re.sub(r">\s+<", "><", text)
    text = re.sub(r"[ \t]{2,}", " ", text).strip()
    # Validate XML well-formedness before writing
    ET.fromstring(text)
    with open(dst_path, "w", encoding="utf-8") as f:
        f.write(text)


# --------------------------------------------------------------------------- file info

class FileInfo:
    def __init__(self, path):
        self.path = path
        self.name = os.path.basename(path)
        self.dir = os.path.dirname(path)
        self.stem, dot_ext = os.path.splitext(self.name)
        self.ext = dot_ext.lower().lstrip(".")
        self.fmt = norm_ext(self.ext)
        self.kind = kind_of(path)
        try:
            self.size = os.path.getsize(path)
        except OSError:
            self.size = 0
        self.w = self.h = None
        self.animated = False
        self.has_alpha = False
        self.duration = 0.0
        self.fps = 30.0
        self.vcodec = self.acodec = None
        self.has_audio = False
        self.sr = 48000
        self.channels = 2
        self.pages = None
        self.words = None
        self.probed = False

    def probe(self):
        if self.probed:
            return self
        try:
            if self.kind == "image":
                if self.fmt == "svg":
                    self.w, self.h = _svg_dimensions(self.path)
                    self.has_alpha = True
                    self.animated = False
                else:
                    Image = _pil()
                    with Image.open(self.path) as im:
                        self.w, self.h = im.size
                        self.animated = getattr(im, "is_animated", False) and getattr(im, "n_frames", 1) > 1
                        self.has_alpha = (
                            im.mode in ("RGBA", "LA", "PA")
                            or (im.mode == "P" and "transparency" in im.info)
                        )
            elif self.kind in ("video", "audio"):
                out = subprocess.run(
                    ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", self.path],
                    capture_output=True, text=True, timeout=20,
                ).stdout
                j = json.loads(out or "{}")
                self.duration = float(j.get("format", {}).get("duration") or 0)
                for s in j.get("streams", []):
                    if self.kind == "video" and s.get("codec_type") == "video" and self.vcodec is None and s.get("disposition", {}).get("attached_pic") != 1:
                        self.vcodec = s.get("codec_name")
                        self.w, self.h = s.get("width"), s.get("height")
                        rfr = s.get("avg_frame_rate") or s.get("r_frame_rate") or "30/1"
                        try:
                            num, den = rfr.split("/")
                            if float(den) > 0:
                                f = float(num) / float(den)
                                if 1.0 <= f <= 240.0:
                                    self.fps = f
                        except Exception:
                            pass
                    elif s.get("codec_type") == "audio" and self.acodec is None:
                        self.acodec = s.get("codec_name")
                        self.has_audio = True
                        self.sr = int(s.get("sample_rate") or 48000)
                        self.channels = int(s.get("channels") or 2)
            elif self.kind == "doc":
                if self.fmt == "pdf":
                    try:
                        import pypdf
                        reader = pypdf.PdfReader(self.path)
                        self.pages = len(reader.pages)
                    except Exception:
                        pass
                elif self.fmt in ("txt", "md", "html", "tex"):
                    try:
                        if self.size <= 5_000_000:
                            with open(self.path, "r", encoding="utf-8", errors="ignore") as f:
                                self.words = len(f.read().split())
                    except Exception:
                        pass
        except Exception:
            pass
        self.probed = True
        return self

    def meta(self):
        parts = []
        if self.w and self.h:
            parts.append(f"{self.w} × {self.h}")
        if self.kind in ("video", "audio") and self.duration:
            parts.append(duration_str(self.duration))
        if self.kind == "audio" and self.sr:
            parts.append(f"{self.sr / 1000:g} kHz")
        if self.kind == "doc":
            if self.pages is not None:
                parts.append(f"{self.pages} page" + ("" if self.pages == 1 else "s"))
            elif self.words is not None:
                parts.append(f"{self.words:,} words")
            else:
                parts.append(self.fmt.upper())
        parts.append(human(self.size))
        return " · ".join(parts)


# --------------------------------------------------------------------------- actions

class Action:
    """One slot on the ring.

    - `levels`: [(level_id, chip_label)] -> outer arc of level chips (Compress, Upscale)
    - `items`: [Action, ...] -> outer arc (<=3 items) or sleek frosted 2-column tray (>3 items)
    """

    def __init__(self, id, label, icon, title, note, target=None, levels=None, default=None, items=None):
        self.id, self.label, self.icon, self.title, self.note = id, label, icon, title, note
        self.target = target
        self.levels = levels or []
        self.items = items or []
        self.default = default or (self.levels[len(self.levels) // 2][0] if self.levels else None)

    @property
    def expandable(self):
        return bool(self.levels or self.items)

    def level_label(self, lv):
        return dict(self.levels).get(lv, lv or "")


COMPRESS_LEVELS = [("light", "Light"), ("balanced", "Balanced"), ("max", "Max")]
IMAGE_UPSCALE_LEVELS = [("x2", "2×"), ("x4", "4×"), ("4k", "4K")]
VIDEO_UPSCALE_LEVELS = [("x2", "2×"), ("1080p", "1080p"), ("4k", "4K")]

# Top 10 Image formats: JPG, PNG, WEBP, GIF on main ring + MORE(HEIC, AVIF, TIFF, BMP, ICO, SVG, PDF)
IMAGE_MORE = [
    Action("heic", "HEIC", "photo", "Convert to HEIC", "Apple · high efficiency", "heic"),
    Action("avif", "AVIF", "photo", "Convert to AVIF", "Smallest · modern web", "avif"),
    Action("tiff", "TIFF", "photo", "Convert to TIFF", "Lossless · print & studio", "tiff"),
    Action("bmp", "BMP", "photo", "Convert to BMP", "Uncompressed bitmap", "bmp"),
    Action("ico", "ICO", "photo", "Convert to ICO", "Multi-size icon · up to 256 px", "ico"),
    Action("svg", "SVG", "vector", "Trace to SVG", "Vector · scalable paths", "svg"),
    Action("pdf", "PDF", "doc", "Save as PDF", "One page per image", "pdf"),
]

# 7-slot ring (clockwise): PNG(11:00), WEBP(1:00), MORE(2:30), GIF(4:15), COMPRESS(6:00), UPSCALE(7:45), JPG(9:30)
IMAGE_RING = [
    Action("png", "PNG", "photo", "Convert to PNG", "Lossless · pixel-perfect", "png"),
    Action("webp", "WEBP", "photo", "Convert to WebP", "Quality 85 · web-ready", "webp"),
    Action("more", "MORE", "grid", "More formats", "HEIC · AVIF · TIFF · BMP · ICO · SVG · PDF", items=IMAGE_MORE),
    Action("gif", "GIF", "film", "Convert to GIF", "256-color · animation", "gif"),
    Action("compress", "COMPRESS", "compress", "Compress", "Keep format", levels=COMPRESS_LEVELS, default="balanced"),
    Action("upscale", "UPSCALE", "upscale", "Upscale", "SeedVR2 AI · on your GPU", levels=IMAGE_UPSCALE_LEVELS, default="x2"),
    Action("jpg", "JPG", "photo", "Convert to JPG", "Quality 90 · universal", "jpg"),
]

# Top 10 Video formats: MP4, MOV, MKV, WEBM + MORE(AVI, M4V, WMV, FLV, MPG, TS, GIF, WAV) + direct MP3
VIDEO_MORE = [
    Action("avi", "AVI", "video", "Convert to AVI", "H.264 + MP3 · classic", "avi"),
    Action("m4v", "M4V", "video", "Convert to M4V", "H.264 + AAC · Apple", "m4v"),
    Action("wmv", "WMV", "video", "Convert to WMV", "WMV2 + WMA · Windows", "wmv"),
    Action("flv", "FLV", "video", "Convert to FLV", "H.264 + AAC · Flash", "flv"),
    Action("mpg", "MPG", "video", "Convert to MPG", "MPEG-2 + MP2 · broadcast", "mpg"),
    Action("ts", "TS", "video", "Convert to TS", "H.264 + AAC · stream", "ts"),
    Action("gif", "GIF", "film", "Make a GIF", "480 px · 15 fps · loops", "gif"),
    Action("wav", "WAV", "wave", "Extract WAV", "Audio only · lossless", "wav"),
]

VIDEO_RING = [
    Action("mov", "MOV", "video", "Convert to MOV", "H.264 · Apple friendly", "mov"),
    Action("webm", "WEBM", "video", "Convert to WebM", "VP9 + Opus · web-ready", "webm"),
    Action("more", "MORE", "grid", "More formats", "AVI · M4V · WMV · FLV · MPG · TS · GIF · WAV", items=VIDEO_MORE),
    Action("mp3", "MP3", "note", "Convert to MP3", "Audio only · ~190 kbps", "mp3"),
    Action("compress", "COMPRESS", "compress", "Compress", "Keep format", levels=COMPRESS_LEVELS, default="balanced"),
    Action("upscale", "UPSCALE", "upscale", "Upscale Video", "SeedVR2 AI · keeps audio", levels=VIDEO_UPSCALE_LEVELS, default="x2"),
    Action("mkv", "MKV", "video", "Convert to MKV", "Matroska · versatile", "mkv"),
    Action("mp4", "MP4", "video", "Convert to MP4", "H.264 · plays anywhere", "mp4"),
]

# Top 10 Audio formats: MP3, WAV, FLAC, M4A + MORE(OGG, OPUS, AAC, WMA, AIFF, AC3) + COMPRESS
AUDIO_MORE = [
    Action("ogg", "OGG", "note", "Convert to OGG", "Vorbis · open-source", "ogg"),
    Action("opus", "OPUS", "note", "Convert to Opus", "Smallest · modern web", "opus"),
    Action("aac", "AAC", "note", "Convert to AAC", "Raw AAC · high efficiency", "aac"),
    Action("wma", "WMA", "note", "Convert to WMA", "Windows Media Audio", "wma"),
    Action("aiff", "AIFF", "wave", "Convert to AIFF", "Lossless · Apple studio", "aiff"),
    Action("ac3", "AC3", "note", "Convert to AC3", "Dolby Digital · surround", "ac3"),
]

# 6-slot hexagonal ring: WAV(12:00), MORE(2:00), M4A(4:00), COMPRESS(6:00), FLAC(8:00), MP3(10:00)
AUDIO_RING = [
    Action("wav", "WAV", "wave", "Convert to WAV", "Lossless · uncompressed", "wav"),
    Action("more", "MORE", "grid", "More formats", "OGG · OPUS · AAC · WMA · AIFF · AC3", items=AUDIO_MORE),
    Action("m4a", "M4A", "note", "Convert to M4A", "AAC · Apple & modern", "m4a"),
    Action("compress", "COMPRESS", "compress", "Compress", "Keep format", levels=COMPRESS_LEVELS, default="balanced"),
    Action("flac", "FLAC", "wave", "Convert to FLAC", "Lossless · compact", "flac"),
    Action("mp3", "MP3", "note", "Convert to MP3", "~190 kbps · universal", "mp3"),
]

# Top 10 Document formats: PDF, DOCX, MD, TXT + MORE(DOC, ODT, RTF, HTML, EPUB, TEX) + COMPRESS
DOC_MORE = [
    Action("doc", "DOC", "doc", "Convert to DOC", "Word 97–2003 · legacy", "doc"),
    Action("odt", "ODT", "doc", "Convert to ODT", "OpenDocument · LibreOffice", "odt"),
    Action("rtf", "RTF", "doc", "Convert to RTF", "Rich Text · universal", "rtf"),
    Action("html", "HTML", "doc", "Convert to HTML", "Styled web page", "html"),
    Action("epub", "EPUB", "doc", "Convert to EPUB", "Reflowable e-book", "epub"),
    Action("tex", "TEX", "doc", "Convert to LaTeX", "TeX markup source", "tex"),
]

# 6-slot hexagonal ring: DOCX(12:00), MORE(2:00), MD(4:00), COMPRESS(6:00), TXT(8:00), PDF(10:00)
DOC_RING = [
    Action("docx", "DOCX", "doc", "Convert to DOCX", "Microsoft Word", "docx"),
    Action("more", "MORE", "grid", "More formats", "DOC · ODT · RTF · HTML · EPUB · TEX", items=DOC_MORE),
    Action("md", "MD", "doc", "Convert to Markdown", "Clean portable markup", "md"),
    Action("compress", "COMPRESS", "compress", "Compress", "Shrink PDF & embedded media", levels=COMPRESS_LEVELS, default="balanced"),
    Action("txt", "TXT", "doc", "Convert to TXT", "Plain text", "txt"),
    Action("pdf", "PDF", "doc", "Convert to PDF", "Universal fixed layout", "pdf"),
]

LEVEL_NOTES = {
    "image": {"light": "Barely touched", "balanced": "Best trade-off", "max": "Smallest · max 2560 px"},
    "video": {"light": "Same resolution", "balanced": "Up to 1080p", "max": "720p · lighter audio"},
    "audio": {"light": "High fidelity · ~160k", "balanced": "Balanced · ~112k", "max": "Smallest · ~64k"},
    "doc": {"light": "Print quality · lossless", "balanced": "E-book · 150 dpi", "max": "Smallest · 72 dpi"},
}


def ring_for(kind):
    if kind == "image":
        return IMAGE_RING
    if kind == "video":
        return VIDEO_RING
    if kind == "audio":
        return AUDIO_RING
    return DOC_RING


# --------------------------------------------------------------------------- upscaler (SeedVR2)

UPSCALER_DIR = os.path.expanduser("~/.local/share/orbit/seedvr2")
UPSCALER_DIT = "seedvr2_ema_3b-Q8_0.gguf"      # 3B GGUF Q8: the upstream pick for 8 GB GPUs
UPSCALER_VAE = "ema_vae_fp16.safetensors"
MAX_UP_EDGE = 8192
MAX_VID_UP_EDGE = 3840
_up_lock = threading.Lock()


def upscaler_paths():
    d = UPSCALER_DIR
    return (os.path.join(d, "venv", "bin", "python"), os.path.join(d, "repo"), os.path.join(d, "models"))


def upscaler_ready():
    py, repo, models = upscaler_paths()
    return (
        os.path.isfile(py)
        and os.path.isfile(os.path.join(repo, "inference_cli.py"))
        and os.path.isfile(os.path.join(models, UPSCALER_DIT))
        and os.path.isfile(os.path.join(models, UPSCALER_VAE))
    )


def upscale_dims(w, h, level, kind="image"):
    if not w or not h:
        return None
    cap = MAX_VID_UP_EDGE if kind == "video" else MAX_UP_EDGE
    if level == "x2":
        k = 2.0
    elif level == "x4":
        k = 4.0
    elif level == "1080p":
        k = 1080.0 / max(1, min(w, h))
    else:  # 4k
        k = 3840.0 / max(1, max(w, h))
    W, H = w * k, h * k
    if max(W, H) > cap:
        s = cap / max(W, H)
        W, H = W * s, H * s
    W_i, H_i = max(2, int(round(W))), max(2, int(round(H)))
    if kind == "video":
        W_i = max(2, W_i - (W_i % 2))
        H_i = max(2, H_i - (H_i % 2))
    return W_i, H_i


def level_disabled(action, level, info):
    """Why one chip of a levelled slot can't run, or None."""
    if action.id == "upscale" and info.w and info.h:
        if info.kind == "video":
            if level == "1080p" and min(info.w, info.h) >= 1080:
                return "Already 1080p or larger"
            if level == "4k" and max(info.w, info.h) >= 3840:
                return "Already 4K or larger"
            if level == "x2" and max(info.w, info.h) >= MAX_VID_UP_EDGE:
                return "Already 4K or larger"
        else:
            if level == "4k" and max(info.w, info.h) >= 3840:
                return "Already 4K or larger"
            if level == "x4" and max(info.w, info.h) * 2 >= MAX_UP_EDGE:
                return "Would pass 8K · try 2×"
    return None


def disabled_reason(action, info):
    """Why a slot or sub-item can't run on this file (shown dimmed), or None."""
    if action.items:
        # Container slot is disabled only if every item inside is disabled
        reasons = [disabled_reason(it, info) for it in action.items]
        return reasons[0] if all(reasons) else None
    if info.kind == "image":
        if action.target and action.target == info.fmt and not info.animated:
            return f"Already {info.fmt.upper()}"
        if action.id == "upscale":
            if info.fmt != "svg" and not upscaler_ready():
                return "Upscaler not installed · rerun the installer"
            if info.w and max(info.w, info.h) >= MAX_UP_EDGE:
                return "Already 8K or larger"
    elif info.kind == "video":
        if action.target and action.target not in ("gif", "mp3", "wav") and action.target == info.fmt:
            return f"Already {info.fmt.upper()}"
        if action.id in ("mp3", "wav") and info.probed and not info.has_audio:
            return "No audio track"
        if action.id == "upscale":
            if not upscaler_ready():
                return "Upscaler not installed · rerun the installer"
            if info.w and max(info.w, info.h) >= MAX_VID_UP_EDGE:
                return "Already 4K or larger"
    elif info.kind == "audio":
        if action.target and action.target == info.fmt:
            return f"Already {info.fmt.upper()}"
    elif info.kind == "doc":
        if action.target and action.target == info.fmt:
            return f"Already {info.fmt.upper()}"
        if action.id == "compress":
            if info.fmt not in ("pdf", "docx", "odt", "epub"):
                return f"{info.fmt.upper()} is already plain · convert to PDF first"
            if info.fmt == "pdf" and not shutil.which("gs"):
                return "Ghostscript (gs) not installed"
    return None


# --------------------------------------------------------------------------- estimates

IMG_SAVE_Q = {"jpg": 90, "webp": 85, "avif": 63, "heic": 75}
SHRINK_Q = {
    "jpg": (82, 70, 55),
    "webp": (80, 65, 45),
    "avif": (58, 45, 32),
    "heic": (68, 55, 40),
}


def _prep_ico(im, max_side=256):
    Image = _pil()
    work = im.convert("RGBA")
    w, h = work.size
    side = min(max_side, max(w, h))
    if side < 16:
        side = 32
    if w != h or max(w, h) > side:
        tmp = work.copy()
        tmp.thumbnail((side, side), Image.LANCZOS)
        canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        canvas.paste(tmp, ((side - tmp.width) // 2, (side - tmp.height) // 2), tmp)
        work = canvas
    sizes = [s for s in (16, 32, 48, 64, 128, 256) if s <= side]
    if not sizes:
        sizes = [(32, 32)]
    else:
        sizes = [(s, s) for s in sizes]
    return work, sizes


def _save_image(im, dst_or_buf, fmt, q=None, exif=None, icc=None, fast=False, animated=False, png_level=None, tiff_comp=None):
    kw = {}
    if icc:
        kw["icc_profile"] = icc
    if fmt == "jpg":
        kw.update(quality=q or 90, optimize=not fast, progressive=not fast)
        if exif:
            kw["exif"] = exif
        im.save(dst_or_buf, "JPEG", **kw)
    elif fmt == "png":
        if png_level == "optimize":
            kw.update(optimize=True)
        else:
            kw.update(compress_level=1 if fast else 6)
        if animated:
            kw["save_all"] = True
        im.save(dst_or_buf, "PNG", **kw)
    elif fmt == "webp":
        kw.update(quality=q or 85, method=0 if fast else 4)
        if exif:
            kw["exif"] = exif
        if animated:
            kw["save_all"] = True
        im.save(dst_or_buf, "WEBP", **kw)
    elif fmt == "avif":
        kw.update(quality=q or 63, speed=9 if fast else 6)
        if exif:
            kw["exif"] = exif
        if animated:
            kw["save_all"] = True
        im.save(dst_or_buf, "AVIF", **kw)
    elif fmt == "heic":
        kw.update(quality=q or 75)
        if exif:
            kw["exif"] = exif
        im.save(dst_or_buf, "HEIF", **kw)
    elif fmt == "pdf":
        im.save(dst_or_buf, "PDF", resolution=300, quality=q or 92)
    elif fmt == "gif":
        if animated:
            kw["save_all"] = True
        kw.pop("icc_profile", None)
        im.save(dst_or_buf, "GIF", optimize=True, **kw)
    elif fmt == "tiff":
        comp = tiff_comp or "tiff_deflate"
        if comp == "tiff_jpeg":
            kw["quality"] = q or 80
        im.save(dst_or_buf, "TIFF", compression=comp, **kw)
    elif fmt == "bmp":
        im.save(dst_or_buf, "BMP")
    elif fmt == "ico":
        work, sizes = _prep_ico(im)
        work.save(dst_or_buf, "ICO", sizes=sizes)
    else:
        raise ValueError(f"Can't write {fmt}")


def _prep(im, fmt):
    """Mode fix-ups so every target format accepts the pixels."""
    Image = _pil()
    alpha = im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info)
    if fmt in ("jpg", "pdf", "bmp"):
        if fmt == "bmp" and im.mode == "P":
            return im
        if alpha:
            im = im.convert("RGBA")
            bg = Image.new("RGB", im.size, (255, 255, 255))
            bg.paste(im, mask=im.getchannel("A"))
            return bg
        if im.mode not in ("RGB", "L"):
            return im.convert("RGB")
        return im
    if fmt == "gif":
        return im
    if fmt == "ico":
        return im.convert("RGBA")
    if im.mode not in ("RGB", "RGBA", "L", "LA") and not (fmt in ("png", "tiff") and im.mode.startswith("I;16")):
        return im.convert("RGBA" if alpha else "RGB")
    return im


def _open_upright(path):
    Image = _pil()
    from PIL import ImageOps
    if norm_ext(ext_of(path)) == "svg":
        return _rasterize_svg(path), False, None, None
    im = Image.open(path)
    animated = getattr(im, "is_animated", False) and getattr(im, "n_frames", 1) > 1
    exif = im.info.get("exif")
    icc = im.info.get("icc_profile")
    if not animated:
        im.load()
        up = ImageOps.exif_transpose(im)
        if up is not None and up is not im:
            exif = up.info.get("exif", exif)
            im = up
    return im, animated, exif, icc


def image_estimates(info, cancel=None, on_value=None):
    """Encode a downscaled sample in every relevant format and scale the byte counts up."""
    Image = _pil()
    res = {}

    def put(k, v):
        res[k] = max(64, int(v))
        if on_value:
            on_value(k, res[k])

    if info.fmt == "svg":
        # Fast estimates for SVG inputs
        try:
            im = _rasterize_svg(info.path)
            animated = False
        except Exception:
            return res
    else:
        try:
            im, animated, _exif, _icc = _open_upright(info.path)
        except Exception:
            return res

    if animated:
        base = info.size
        for k, f in {
            "jpg": 0.05, "png": 0.15, "webp": 0.45, "avif": 0.35, "heic": 0.12,
            "gif": 1.0, "tiff": 0.4, "bmp": 0.5, "ico": 0.04, "svg": 0.15, "pdf": 0.06,
            "compress:light": 0.88, "compress:balanced": 0.72, "compress:max": 0.52,
        }.items():
            put(k, base * f)
        return res

    full_px = max(1, im.size[0] * im.size[1])
    sample = im.copy()
    sample.thumbnail((1400, 1400), Image.BILINEAR)
    sp = max(1, sample.size[0] * sample.size[1])
    ratio = full_px / sp
    lossy_k, lossless_k = ratio ** 0.65, ratio ** 0.75
    src = info.fmt

    def enc(fmt, q=None, k=None, png_level=None):
        if cancel is not None and cancel.is_set():
            raise RuntimeError("cancelled")
        buf = io.BytesIO()
        proxy = fmt
        if fmt == "heic":
            proxy, q = "avif", max(10, (q or 75) - 12)
        _save_image(_prep(sample, proxy), buf, proxy, q=q, fast=True, png_level=png_level)
        n = buf.tell() * (3.3 if fmt == "heic" else 1.0)
        return n * (k if k is not None else (lossless_k if fmt in ("png", "tiff", "bmp") else lossy_k))

    try:
        put("jpg", enc("jpg", 90))
        put("pdf", res["jpg"] * 1.01 + 1500)
        put("webp", enc("webp", 85))
        put("bmp", full_px * 3 + 54)
        put("ico", min(180_000, max(4_000, res["jpg"] * 0.28)))
        put("svg", min(2_500_000, max(8_000, res["jpg"] * 0.9)))
        if src in SHRINK_Q:
            for i, lv in enumerate(LEVELS):
                v = enc(src, SHRINK_Q[src][i])
                if lv == "max" and max(im.size) > 2560:
                    k = 2560 / max(im.size)
                    v *= k * k
                put(f"compress:{lv}", min(v, info.size * 0.98))
        put("avif", enc("avif", 63))
        put("heic", res["avif"] * 1.35)
        put("png", enc("png"))
        put("tiff", res["png"] * 1.15)
        put("gif", min(res["png"] * 0.75, full_px * 0.65))
        if src == "png":
            put("compress:light", min(res["png"] * 0.9, info.size * 0.98))
            put("compress:balanced", min(res["png"] * 0.4, info.size * 0.98))
            put("compress:max", min(res["png"] * 0.25, info.size * 0.98))
        elif src == "bmp":
            put("compress:light", info.size * 0.34)
            put("compress:balanced", info.size * 0.26)
            put("compress:max", info.size * 0.16)
        elif src == "tiff":
            put("compress:light", min(res["tiff"] * 0.85, info.size * 0.92))
            put("compress:balanced", min(res["jpg"] * 0.85, info.size * 0.45))
            put("compress:max", min(res["jpg"] * 0.55, info.size * 0.28))
        elif src == "svg":
            put("compress:light", info.size * 0.86)
            put("compress:balanced", info.size * 0.72)
            put("compress:max", info.size * 0.58)
        elif src == "ico":
            put("compress:light", info.size * 0.65)
            put("compress:balanced", info.size * 0.42)
            put("compress:max", info.size * 0.25)
        elif src not in SHRINK_Q:
            for lv, f in zip(LEVELS, (0.88, 0.70, 0.50)):
                put(f"compress:{lv}", info.size * f)
    except Exception:
        pass
    return res


def _h264_bytes(w, h, dur, crf_factor=1.0):
    px = max(1, (w or 1920) * (h or 1080))
    bps = 5.0e6 * (px / 2_073_600) ** 0.75 * crf_factor
    return bps * dur / 8


def _fit(w, h, cap):
    if not w or not h:
        return w, h
    short = min(w, h)
    if short <= cap:
        return w, h
    k = cap / short
    return int(w * k), int(h * k)


def video_estimates(info):
    info.probe()
    d = info.duration or 0
    w, h = info.w or 1920, info.h or 1080
    audio = (d * 160_000 / 8) if info.has_audio else 0
    res = {}
    base_h264 = _h264_bytes(w, h, d) + audio
    for t in ("mp4", "mov", "mkv", "m4v", "ts", "flv"):
        if can_copy_video(info, t):
            res[t] = int(info.size * 1.0)
        else:
            res[t] = int(min(info.size * 1.15, base_h264)) if info.size else int(base_h264)
    res["avi"] = int(base_h264 * 1.05)
    res["wmv"] = int(base_h264 * 1.12)
    res["mpg"] = int(base_h264 * 1.45)
    if info.vcodec in ("vp9", "av1", "vp8") and info.acodec in (None, "opus", "vorbis"):
        res["webm"] = info.size
    else:
        res["webm"] = int(_h264_bytes(w, h, d, 0.7) + audio * 0.8)
    gd = min(d, 60)
    gw = min(480, w)
    gh = int(h * gw / max(1, w))
    res["gif"] = int(gd * 15 * gw * gh * 0.22)
    res["mp3"] = int(d * 190_000 / 8)
    res["wav"] = int(d * info.sr * info.channels * 2) + 44
    lw, lh = w, h
    bw, bh = _fit(w, h, 1080)
    mw, mh = _fit(w, h, 720)
    res["compress:light"] = int(min(info.size * 0.9, _h264_bytes(lw, lh, d, 0.62) + audio))
    res["compress:balanced"] = int(min(info.size * 0.8, _h264_bytes(bw, bh, d, 0.50) + audio * 0.8))
    res["compress:max"] = int(min(info.size * 0.7, _h264_bytes(mw, mh, d, 0.42) + audio * 0.6))
    return res


def audio_estimates(info):
    info.probe()
    d = info.duration or 0
    sr = info.sr or 48000
    ch = info.channels or 2
    pcm = int(d * sr * ch * 2) + 44
    res = {
        "mp3": int(d * 190_000 / 8),
        "wav": pcm,
        "aiff": pcm + 128,
        "flac": int(pcm * 0.55),
        "m4a": int(d * 192_000 / 8),
        "aac": int(d * 192_000 / 8),
        "ogg": int(d * 160_000 / 8),
        "opus": int(d * 128_000 / 8),
        "wma": int(d * 192_000 / 8),
        "ac3": int(d * 256_000 / 8),
    }
    if info.fmt in ("wav", "aiff"):
        res["compress:light"] = int(min(info.size * 0.92, d * 44100 * ch * 2))
        res["compress:balanced"] = int(min(info.size * 0.52, d * 22050 * ch * 2))
        res["compress:max"] = int(min(info.size * 0.22, d * 16000 * 1 * 2))
    elif info.fmt == "flac":
        res["compress:light"] = int(info.size * 0.92)
        res["compress:balanced"] = int(info.size * 0.72)
        res["compress:max"] = int(info.size * 0.42)
    else:
        rates = (128_000, 80_000, 48_000) if info.fmt == "opus" else (160_000, 112_000, 64_000)
        for lv, br in zip(LEVELS, rates):
            res[f"compress:{lv}"] = int(min(info.size * 0.92, d * br / 8)) if d else int(info.size * 0.7)
    return res


def doc_estimates(info):
    """Heuristic size estimates for document conversions & compression."""
    info.probe()
    s = max(1024, info.size)
    src = info.fmt
    # Relative size density by format
    weight = {
        "txt": 0.25, "md": 0.28, "tex": 0.34, "html": 0.42,
        "epub": 0.65, "odt": 0.75, "docx": 0.80, "rtf": 1.15,
        "doc": 1.25, "pdf": 1.35,
    }
    w0 = weight.get(src, 1.0)
    res = {}
    for fmt, wf in weight.items():
        est = s * (wf / w0)
        if fmt == "pdf":
            est = max(est, 14_000)
        elif fmt in ("docx", "odt", "epub"):
            est = max(est, 6_000)
        res[fmt] = int(est)
    if src == "pdf":
        res["compress:light"] = int(s * 0.82)
        res["compress:balanced"] = int(s * 0.52)
        res["compress:max"] = int(s * 0.28)
    else:
        res["compress:light"] = int(s * 0.86)
        res["compress:balanced"] = int(s * 0.65)
        res["compress:max"] = int(s * 0.45)
    return res


# --------------------------------------------------------------------------- output paths

def unique_path(directory, stem, ext):
    if not os.access(directory, os.W_OK):
        directory = os.path.expanduser("~/Downloads")
        os.makedirs(directory, exist_ok=True)
    p = os.path.join(directory, f"{stem}.{ext}")
    i = 1
    while os.path.exists(p):
        p = os.path.join(directory, f"{stem} ({i}).{ext}")
        i += 1
    return p


def tmp_for(final):
    d, n = os.path.split(final)
    stem, ext = os.path.splitext(n)
    return os.path.join(d, f".{stem}.orbit-part{ext}")


# --------------------------------------------------------------------------- video helpers

_enc_cache = {}
_enc_lock = threading.Lock()


def have_encoder(name):
    with _enc_lock:
        if name in _enc_cache:
            return _enc_cache[name]
        ok = False
        try:
            r = subprocess.run(
                ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                 "color=c=black:s=256x256:d=0.2", "-c:v", name, "-f", "null", "-"],
                capture_output=True, timeout=15,
            )
            ok = r.returncode == 0
        except Exception:
            ok = False
        _enc_cache[name] = ok
        return ok


def warm_encoders():
    threading.Thread(target=lambda: have_encoder("h264_nvenc"), daemon=True).start()


def can_copy_video(info, target):
    if target in ("mp4", "mov", "m4v"):
        return info.vcodec in ("h264", "hevc", "av1", "mpeg4")
    if target == "mkv":
        return info.vcodec in ("h264", "hevc", "vp8", "vp9", "av1", "mpeg4", "mpeg2video")
    if target == "ts":
        return info.vcodec in ("h264", "hevc", "mpeg2video")
    if target == "flv":
        return info.vcodec in ("h264",)
    return False


def h264_args(quality):
    """quality: 'convert' | 'upscale' | 'light' | 'balanced' | 'max'."""
    crf = {"upscale": 17, "convert": 20, "light": 24, "balanced": 26, "max": 29}[quality]
    if have_encoder("h264_nvenc"):
        return ["-c:v", "h264_nvenc", "-preset", "p5", "-tune", "hq", "-rc", "vbr", "-cq", str(crf + 3),
                "-b:v", "0", "-pix_fmt", "yuv420p"]
    return ["-c:v", "libx264", "-preset", "medium", "-crf", str(crf), "-pix_fmt", "yuv420p"]


def scale_cap(cap):
    return (
        f"scale='if(gte(iw,ih),-2,min({cap},iw))':'if(gte(iw,ih),min({cap},ih),-2)'"
        ":flags=lanczos"
    )


def _even_vf(vf=None):
    base = "scale=trunc(iw/2)*2:trunc(ih/2)*2"
    return f"{vf},{base}" if vf else base


def _video_encode_args(fmt, quality="convert", ab="192k"):
    """Return (codec_and_mux_args) suitable for any of our 10+ video container formats."""
    if fmt == "webm":
        crf = {"upscale": "28", "convert": "33", "light": "34", "balanced": "37", "max": "41"}[quality]
        return [
            "-c:v", "libvpx-vp9", "-crf", crf, "-b:v", "0",
            "-row-mt", "1", "-tile-columns", "2", "-deadline", "good", "-cpu-used", "5", "-pix_fmt", "yuv420p",
            "-c:a", "libopus", "-b:a", ab, "-f", "webm",
        ]
    if fmt == "avi":
        return h264_args(quality) + ["-c:a", "libmp3lame", "-b:a", ab, "-f", "avi"]
    if fmt == "wmv":
        q = {"upscale": "2", "convert": "3", "light": "5", "balanced": "8", "max": "12"}[quality]
        return ["-c:v", "wmv2", "-q:v", q, "-pix_fmt", "yuv420p", "-c:a", "wmav2", "-b:a", ab, "-f", "asf"]
    if fmt == "flv":
        return h264_args(quality) + ["-c:a", "aac", "-ar", "44100", "-b:a", ab, "-f", "flv"]
    if fmt == "mpg":
        q = {"upscale": "2", "convert": "3", "light": "5", "balanced": "8", "max": "12"}[quality]
        return ["-c:v", "mpeg2video", "-q:v", q, "-pix_fmt", "yuv420p", "-c:a", "mp2", "-ar", "48000", "-b:a", ab, "-f", "mpeg"]
    if fmt == "ts":
        return h264_args(quality) + ["-c:a", "aac", "-b:a", ab, "-f", "mpegts"]
    if fmt == "ogv":
        q = {"upscale": "8", "convert": "7", "light": "6", "balanced": "5", "max": "3"}[quality]
        aq = {"192k": "5", "160k": "4", "128k": "3", "96k": "2"}.get(ab, "4")
        return ["-c:v", "libtheora", "-q:v", q, "-pix_fmt", "yuv420p", "-c:a", "libvorbis", "-q:a", aq, "-f", "ogg"]
    if fmt == "3gp":
        return h264_args(quality) + ["-c:a", "aac", "-ar", "44100", "-b:a", ab, "-f", "3gp"]
    if fmt == "m4v":
        return h264_args(quality) + ["-c:a", "aac", "-b:a", ab, "-movflags", "+faststart", "-f", "mp4"]
    if fmt == "mkv":
        return h264_args(quality) + ["-c:a", "aac", "-b:a", ab, "-f", "matroska"]
    if fmt == "mov":
        return h264_args(quality) + ["-c:a", "aac", "-b:a", ab, "-movflags", "+faststart", "-f", "mov"]
    # mp4 default
    return h264_args(quality) + ["-c:a", "aac", "-b:a", ab, "-movflags", "+faststart", "-f", "mp4"]


class Cancelled(Exception):
    pass


def run_ffmpeg(args, duration, progress, cancel):
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-progress", "pipe:1", "-nostats"] + args
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
    err_chunks = []

    def drain():
        for line in p.stderr:
            err_chunks.append(line)
    t = threading.Thread(target=drain, daemon=True)
    t.start()
    try:
        for line in p.stdout:
            if cancel.is_set():
                p.terminate()
                break
            if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                try:
                    us = int(line.split("=", 1)[1])
                    if duration:
                        progress(min(0.999, us / 1e6 / duration))
                except ValueError:
                    pass
        p.wait()
    finally:
        if p.poll() is None:
            p.kill()
    if cancel.is_set():
        raise Cancelled()
    if p.returncode != 0:
        msg = "".join(err_chunks).strip().splitlines()
        raise RuntimeError(msg[-1] if msg else f"ffmpeg exited {p.returncode}")


# --------------------------------------------------------------------------- the conversions

UPSCALE_SUFFIX = {"x2": "@2x", "x4": "@4x", "1080p": "-1080p", "4k": "-4k"}


def output_for(info, action, level):
    """(stem, ext) of the file we will write."""
    if action.id == "compress":
        return info.stem + "-min", info.ext
    if action.id == "upscale":
        if info.kind == "image":
            if info.fmt in ("ico", "svg") or (info.fmt == "gif" and not info.animated):
                ext = "png"
            else:
                ext = info.ext
        else:
            ext = info.ext
        return info.stem + UPSCALE_SUFFIX.get(level, "@2x"), ext
    return info.stem, action.target


def convert(info, action, level, progress, cancel):
    """Run one action on one file. Returns (output_path or None, bytes, message)."""
    info.probe()
    stem, ext = output_for(info, action, level)
    final = unique_path(info.dir, stem, ext)
    tmp = tmp_for(final)
    try:
        if info.kind == "image" and action.id == "upscale":
            _upscale_image(info, level, tmp, ext, progress, cancel)
        elif info.kind == "image":
            _convert_image(info, action, level, tmp, ext)
            progress(1.0)
        elif info.kind == "video" and action.id == "upscale":
            _upscale_video(info, level, tmp, ext, progress, cancel)
        elif info.kind == "video":
            _convert_video(info, action, level, tmp, progress, cancel)
        elif info.kind == "audio":
            _convert_audio(info, action, level, tmp, progress, cancel)
        elif info.kind == "doc":
            _convert_doc(info, action, level, tmp, ext, progress, cancel)
        else:
            raise RuntimeError(f"Unsupported kind {info.kind}")

        if cancel.is_set():
            raise Cancelled()
        size = os.path.getsize(tmp)
        if action.id == "compress" and size >= info.size:
            os.remove(tmp)
            return None, info.size, "Already small · nothing saved"
        os.replace(tmp, final)
        try:
            st = os.stat(info.path)
            os.chmod(final, st.st_mode & 0o777)
        except OSError:
            pass
        return final, size, ""
    except BaseException:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise


# --------------------------------------------------------------------------- SeedVR2 upscaling (images + videos)

UPSCALE_Q = {"jpg": 95, "webp": 92, "avif": 80, "heic": 85}
_PHASES = {"1": (0.15, "Encoding"), "2": (0.30, "Upscaling"), "3": (0.72, "Decoding"), "4": (0.92, "Finishing")}


def _match_colors(out, src):
    """Colour fix done on the CPU (keeps SeedVR2 detail, matches low-frequency colour from original)."""
    from PIL import ImageChops, ImageFilter
    Image = _pil()
    alpha = out.getchannel("A") if out.mode == "RGBA" else None
    o = out.convert("RGB")
    s_up = src.convert("RGB").resize(o.size, Image.BICUBIC)
    r = max(6, round(max(o.size) / 220))
    lo_src = s_up.filter(ImageFilter.GaussianBlur(r))
    lo_out = o.filter(ImageFilter.GaussianBlur(r))
    diff = ImageChops.subtract(lo_src, lo_out, 1.0, 128)
    fixed = ImageChops.add(o, diff, 1.0, -128)
    if alpha is not None:
        fixed.putalpha(alpha)
    return fixed


def _up_log(lines):
    try:
        d = os.path.expanduser("~/.cache/orbit")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, "upscale.log")
        if os.path.exists(path) and os.path.getsize(path) > 5_000_000:
            os.replace(path, path + ".old")
        with open(path, "a") as f:
            f.write("\n".join(lines) + "\n")
    except OSError:
        pass


def _is_oom(text):
    t = text.lower()
    return "out of memory" in t or "outofmemory" in t or "cudnn_status_alloc" in t or "cublas_status_alloc" in t


TILE_BUDGETS = (2560, 2048, 1536)
MIN_TILE_IN = 96


def _grid(L, t, ov):
    if L <= t:
        return [0]
    step = max(1, t - ov)
    n = max(2, math.ceil((L - ov) / step))
    return [round(i * (L - t) / (n - 1)) for i in range(n)]


def _feather(size, left, top):
    from PIL import ImageChops, ImageDraw
    Image = _pil()
    w, h = size
    m = Image.new("L", size, 255)
    if left > 0:
        d = ImageDraw.Draw(m)
        for i in range(min(left, w)):
            d.line([(i, 0), (i, h)], fill=int(255 * (i + 1) / (left + 1)))
    if top > 0:
        mt = Image.new("L", size, 255)
        d = ImageDraw.Draw(mt)
        for j in range(min(top, h)):
            d.line([(0, j), (w, j)], fill=int(255 * (j + 1) / (top + 1)))
        m = ImageChops.multiply(m, mt)
    return m


def _acquire_gpu_lock(progress, cancel):
    if not _up_lock.acquire(blocking=False):
        progress(0.0, "Waiting for GPU")
        while not _up_lock.acquire(timeout=0.5):
            if cancel.is_set():
                raise Cancelled()


def _upscale_animated_image(info, level, tmp, ext, progress, cancel):
    """Upscale animated GIF/WebP/AVIF frame-by-frame via SeedVR2 in one cached model run."""
    Image = _pil()
    from PIL import ImageSequence
    py, repo, models = upscaler_paths()
    if not upscaler_ready():
        raise RuntimeError("Upscaler not installed · rerun the installer")
    im = Image.open(info.path)
    frames = []
    durations = []
    for fr in ImageSequence.Iterator(im):
        frames.append(fr.convert("RGBA"))
        durations.append(fr.info.get("duration", im.info.get("duration", 100)))
    loop = im.info.get("loop", 0)
    w, h = frames[0].size
    W, H = upscale_dims(w, h, level, "image")
    # Cap animated frame upscale to 2048px so VRAM & file size stay sane
    if max(W, H) > 2048:
        s = 2048.0 / max(W, H)
        W, H = int(round(W * s)), int(round(H * s))
    cache = os.path.expanduser("~/.cache/orbit")
    os.makedirs(cache, exist_ok=True)
    env = dict(os.environ, PYTHONUNBUFFERED="1", PYTORCH_CUDA_ALLOC_CONF="expandable_segments:True")
    _acquire_gpu_lock(progress, cancel)
    work = tempfile.mkdtemp(prefix="orbit-up-anim-", dir=cache)
    try:
        tin = os.path.join(work, "in")
        tout = os.path.join(work, "out")
        os.makedirs(tin)
        os.makedirs(tout)
        for idx, fr in enumerate(frames):
            fr.save(os.path.join(tin, f"f{idx:05d}.png"), "PNG", compress_level=1)
        n = len(frames)
        tr, tr_max = min(W, H), max(W, H)
        cmd = [
            py, "-u", "inference_cli.py", tin, "--output", tout, "--output_format", "png",
            "--model_dir", models, "--dit_model", UPSCALER_DIT,
            "--resolution", str(tr), "--max_resolution", str(tr_max), "--batch_size", "1",
            "--blocks_to_swap", "32", "--swap_io_components",
            "--dit_offload_device", "cpu", "--vae_offload_device", "cpu", "--cache_dit", "--cache_vae",
            "--vae_encode_tiled", "--vae_encode_tile_size", "1024", "--vae_encode_tile_overlap", "128",
            "--vae_decode_tiled", "--vae_decode_tile_size", "1024", "--vae_decode_tile_overlap", "128",
            "--color_correction", "wavelet", "--cuda_device", "0",
        ]
        progress(0.03, "Loading model")
        cur = 1
        p = subprocess.Popen(cmd, cwd=repo, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, bufsize=1, start_new_session=True)
        log = []
        try:
            for line in p.stdout:
                if cancel.is_set():
                    p.terminate()
                    break
                line = line.rstrip()
                if line:
                    log.append(line)
                mf = re.search(r"Processing file (\d+)/(\d+)", line)
                if mf:
                    cur = int(mf.group(1))
                m = re.search(r"Phase (\d)\s*:", line)
                if m and m.group(1) in _PHASES:
                    frac, lab = _PHASES[m.group(1)]
                    progress(0.05 + 0.85 * ((cur - 1) + frac) / max(1, n), f"{lab} · frame {cur}/{n}")
            p.wait()
        finally:
            if p.poll() is None:
                p.kill()
        _up_log(log)
        if cancel.is_set():
            raise Cancelled()
        if p.returncode != 0:
            raise RuntimeError("Animated image upscaling failed")
        progress(0.94, "Assembling frames")
        out_frames = []
        for idx in range(n):
            fp = os.path.join(tout, f"f{idx:05d}.png")
            fr = Image.open(fp).convert("RGBA")
            if fr.size != (W, H):
                fr = fr.resize((W, H), Image.LANCZOS)
            out_frames.append(fr)
        fmt = norm_ext(ext)
        if fmt == "gif":
            pal = [f.convert("P", palette=Image.Palette.ADAPTIVE) for f in out_frames]
            pal[0].save(tmp, "GIF", save_all=True, append_images=pal[1:], duration=durations, loop=loop, optimize=True)
        elif fmt == "webp":
            out_frames[0].save(tmp, "WEBP", save_all=True, append_images=out_frames[1:], duration=durations, loop=loop, quality=90)
        elif fmt == "avif":
            out_frames[0].save(tmp, "AVIF", save_all=True, append_images=out_frames[1:], duration=durations, loop=loop, quality=78)
        else:
            out_frames[0].save(tmp, "PNG", save_all=True, append_images=out_frames[1:], duration=durations, loop=loop)
        progress(1.0, "Done")
    finally:
        _up_lock.release()
        shutil.rmtree(work, ignore_errors=True)


def _upscale_image(info, level, tmp, ext, progress, cancel):
    """AI upscale with SeedVR2 on an 8 GB GPU (or crisp direct vector render for SVGs)."""
    Image = _pil()
    # Vector SVG: render directly at exact target resolution for razor-sharp output!
    if info.fmt == "svg":
        progress(0.2, "Rendering vector")
        W, H = upscale_dims(info.w or 1024, info.h or 1024, level, "image")
        out = _rasterize_svg(info.path, (W, H))
        progress(0.85, "Saving")
        fmt = norm_ext(ext)
        _save_image(_prep(out, fmt), tmp, fmt, q=UPSCALE_Q.get(fmt, 95))
        progress(1.0, "Done")
        return

    if info.animated:
        _upscale_animated_image(info, level, tmp, ext, progress, cancel)
        return

    py, repo, models = upscaler_paths()
    if not upscaler_ready():
        raise RuntimeError("Upscaler not installed · rerun the installer")
    im, _anim, exif, icc = _open_upright(info.path)
    if im.mode not in ("RGB", "RGBA"):
        im = im.convert("RGBA" if "A" in im.getbands() or "transparency" in im.info else "RGB")
    w, h = im.size
    W, H = upscale_dims(w, h, level, "image")
    k = W / w
    cache = os.path.expanduser("~/.cache/orbit")
    os.makedirs(cache, exist_ok=True)
    env = dict(os.environ, PYTHONUNBUFFERED="1", PYTORCH_CUDA_ALLOC_CONF="expandable_segments:True")

    _acquire_gpu_lock(progress, cancel)
    work = tempfile.mkdtemp(prefix="orbit-up-", dir=cache)
    try:
        canvas = None
        last_err = "Not enough GPU memory for this size"
        for attempt, budget in enumerate(TILE_BUDGETS):
            k_ai = min(k, budget / MIN_TILE_IN)
            Wa, Ha = round(w * k_ai), round(h * k_ai)
            if Wa * Ha <= budget * budget * 1.01 and max(Wa, Ha) <= budget * 1.05:
                tw, th, xs, ys = w, h, [0], [0]
            else:
                t_in = max(MIN_TILE_IN, int(budget / k_ai))
                tw, th = min(t_in, w), min(t_in, h)
                ov = min(max(16, int(t_in * 0.15)), t_in // 3)
                xs, ys = _grid(w, tw, ov), _grid(h, th, ov)
            tin, tout = os.path.join(work, f"in{attempt}"), os.path.join(work, f"out{attempt}")
            os.makedirs(tin)
            os.makedirs(tout)
            tiles = []
            for r, y in enumerate(ys):
                for c, x in enumerate(xs):
                    name = f"t{r:03d}_{c:03d}"
                    im.crop((x, y, x + tw, y + th)).save(os.path.join(tin, name + ".png"), "PNG", compress_level=1)
                    tiles.append((r, c, x, y, name))
            n = len(tiles)
            tr, tr_max = round(min(tw, th) * k_ai), round(max(tw, th) * k_ai)
            cmd = [
                py, "-u", "inference_cli.py", tin, "--output", tout, "--output_format", "png",
                "--model_dir", models, "--dit_model", UPSCALER_DIT,
                "--resolution", str(tr), "--max_resolution", str(tr_max), "--batch_size", "1",
                "--blocks_to_swap", "32", "--swap_io_components",
                "--dit_offload_device", "cpu", "--vae_offload_device", "cpu", "--cache_dit", "--cache_vae",
                "--vae_encode_tiled", "--vae_encode_tile_size", "1024", "--vae_encode_tile_overlap", "128",
                "--vae_decode_tiled", "--vae_decode_tile_size", "1024", "--vae_decode_tile_overlap", "128",
                "--color_correction", "none", "--cuda_device", "0",
            ]
            progress(0.03, "Loading model" if attempt == 0 else "Retrying with smaller tiles")
            log = [
                f"==== {time.strftime('%Y-%m-%d %H:%M:%S')} {info.path} {w}x{h} -> {W}x{H} "
                f"(attempt {attempt + 1}: budget {budget}, {n} tile(s) of {tw}x{th} -> ~{tr}px, ai size {Wa}x{Ha})",
                " ".join(cmd),
            ]
            cur = 1
            p = subprocess.Popen(cmd, cwd=repo, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 text=True, bufsize=1, start_new_session=True)
            try:
                for line in p.stdout:
                    if cancel.is_set():
                        p.terminate()
                        break
                    line = line.rstrip()
                    if line:
                        log.append(line)
                    mf = re.search(r"Processing file (\d+)/(\d+)", line)
                    if mf:
                        cur = int(mf.group(1))
                    m = re.search(r"Phase (\d)\s*:", line)
                    if m and m.group(1) in _PHASES:
                        frac, lab = _PHASES[m.group(1)]
                        lab = f"{lab} · tile {cur}/{n}" if n > 1 else lab
                        progress(0.05 + 0.85 * ((cur - 1) + frac) / n, lab)
                    elif "Downloading" in line:
                        progress(0.03, "Downloading model")
                p.wait()
            finally:
                if p.poll() is None:
                    p.kill()
            log.append(f"==== exit {p.returncode}")
            _up_log(log)
            if cancel.is_set():
                raise Cancelled()
            missing = [t for t in tiles if not os.path.exists(os.path.join(tout, t[4] + ".png"))]
            if p.returncode == 0 and not missing:
                progress(0.91, "Stitching tiles" if n > 1 else "Finishing")
                mode = "RGBA" if im.mode == "RGBA" else "RGB"
                canvas = Image.new(mode, (Wa, Ha))
                sx, sy = Wa / w, Ha / h
                boxes = {}
                for r, c, x, y, name in tiles:
                    boxes[(r, c)] = (round(x * sx), round(y * sy), round((x + tw) * sx), round((y + th) * sy))
                for r, c, x, y, name in tiles:
                    x0, y0, x1, y1 = boxes[(r, c)]
                    t = Image.open(os.path.join(tout, name + ".png")).convert(mode)
                    if t.size != (x1 - x0, y1 - y0):
                        t = t.resize((x1 - x0, y1 - y0), Image.LANCZOS)
                    left = boxes[(r, c - 1)][2] - x0 if c > 0 else 0
                    top = boxes[(r - 1, c)][3] - y0 if r > 0 else 0
                    canvas.paste(t, (x0, y0), _feather(t.size, left, top) if (left > 0 or top > 0) else None)
                break
            text = "\n".join(log[-120:])
            if _is_oom(text):
                last_err = "Not enough GPU memory · close GPU-heavy apps and retry"
                continue
            if "CUDA" in text and ("not available" in text or "no cuda" in text.lower()):
                raise RuntimeError("CUDA not available · check the NVIDIA driver")
            err = [l for l in log if "error" in l.lower()] or log[-2:-1] or ["upscaler failed"]
            raise RuntimeError(err[-1].strip()[-120:])
        if canvas is None:
            raise RuntimeError(last_err)

        progress(0.94, "Colour matching")
        out = canvas
        if out.size != (W, H):
            out = out.resize((W, H), Image.LANCZOS)
        out = _match_colors(out, im)
        progress(0.97, "Saving")
        fmt = norm_ext(ext)
        _save_image(_prep(out, fmt), tmp, fmt, q=UPSCALE_Q.get(fmt, 95), exif=exif, icc=icc)
        progress(1.0, "Done")
    finally:
        _up_lock.release()
        shutil.rmtree(work, ignore_errors=True)


def _upscale_video(info, level, tmp, ext, progress, cancel):
    """AI video upscale with SeedVR2 streaming mode, preserving original audio and source format."""
    py, repo, models = upscaler_paths()
    if not upscaler_ready():
        raise RuntimeError("Upscaler not installed · rerun the installer")
    w, h = info.w or 1280, info.h or 720
    W, H = upscale_dims(w, h, level, "video")
    cache = os.path.expanduser("~/.cache/orbit")
    os.makedirs(cache, exist_ok=True)
    env = dict(os.environ, PYTHONUNBUFFERED="1", PYTORCH_CUDA_ALLOC_CONF="expandable_segments:True")

    _acquire_gpu_lock(progress, cancel)
    work = tempfile.mkdtemp(prefix="orbit-up-vid-", dir=cache)
    try:
        src_for_ai = info.path
        # Normalize non-MP4/exotic containers so OpenCV/SeedVR2 reads frames cleanly
        if info.fmt not in ("mp4", "mov", "mkv", "avi", "m4v"):
            progress(0.02, "Preparing video")
            src_for_ai = os.path.join(work, "input.mp4")
            run_ffmpeg(
                ["-i", info.path, "-map", "0:v:0", "-an", "-c:v", "libx264", "-preset", "fast", "-crf", "16",
                 "-pix_fmt", "yuv420p", src_for_ai],
                info.duration, lambda p: progress(0.02 + 0.06 * p, "Preparing video"), cancel,
            )

        # Streaming attempts for 8 GB VRAM: batch 5 -> batch 1
        attempts = [(5, 25, 2), (1, 15, 0)]
        ai_out = None
        last_err = "Not enough GPU memory for this video resolution"
        tr, tr_max = min(W, H), max(W, H)
        for attempt, (bs, chunk_sz, overlap) in enumerate(attempts):
            out_mp4 = os.path.join(work, f"up_{attempt}.mp4")
            cmd = [
                py, "-u", "inference_cli.py", src_for_ai, "--output", out_mp4,
                "--output_format", "mp4", "--video_backend", "ffmpeg",
                "--model_dir", models, "--dit_model", UPSCALER_DIT,
                "--resolution", str(tr), "--max_resolution", str(tr_max),
                "--batch_size", str(bs), "--chunk_size", str(chunk_sz), "--temporal_overlap", str(overlap),
                "--blocks_to_swap", "32", "--swap_io_components",
                "--dit_offload_device", "cpu", "--vae_offload_device", "cpu", "--cache_dit", "--cache_vae",
                "--vae_encode_tiled", "--vae_encode_tile_size", "1024", "--vae_encode_tile_overlap", "128",
                "--vae_decode_tiled", "--vae_decode_tile_size", "1024", "--vae_decode_tile_overlap", "128",
                "--color_correction", "wavelet", "--cuda_device", "0",
            ]
            progress(0.08, "Loading model" if attempt == 0 else "Retrying with lower VRAM")
            log = [
                f"==== {time.strftime('%Y-%m-%d %H:%M:%S')} VIDEO {info.path} {w}x{h} -> {W}x{H} "
                f"(attempt {attempt + 1}: bs={bs}, chunk={chunk_sz})",
                " ".join(cmd),
            ]
            cur_chunk, tot_chunks = 1, 1
            p = subprocess.Popen(cmd, cwd=repo, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 text=True, bufsize=1, start_new_session=True)
            try:
                for line in p.stdout:
                    if cancel.is_set():
                        p.terminate()
                        break
                    line = line.rstrip()
                    if line:
                        log.append(line)
                    mc = re.search(r"[Cc]hunk\s+(\d+)\s*/\s*(\d+)", line)
                    if mc:
                        cur_chunk, tot_chunks = int(mc.group(1)), max(1, int(mc.group(2)))
                    m = re.search(r"Phase (\d)\s*:", line)
                    if m and m.group(1) in _PHASES:
                        frac, lab = _PHASES[m.group(1)]
                        lbl = f"{lab} · {cur_chunk}/{tot_chunks}" if tot_chunks > 1 else lab
                        progress(0.10 + 0.78 * ((cur_chunk - 1) + frac) / tot_chunks, lbl)
                p.wait()
            finally:
                if p.poll() is None:
                    p.kill()
            log.append(f"==== exit {p.returncode}")
            _up_log(log)
            if cancel.is_set():
                raise Cancelled()
            if p.returncode == 0 and os.path.exists(out_mp4) and os.path.getsize(out_mp4) > 0:
                ai_out = out_mp4
                break
            text = "\n".join(log[-120:])
            if _is_oom(text):
                last_err = "Not enough GPU memory · try 1080p or close GPU apps"
                continue
            if "CUDA" in text and ("not available" in text or "no cuda" in text.lower()):
                raise RuntimeError("CUDA not available · check the NVIDIA driver")
            err = [l for l in log if "error" in l.lower()] or log[-2:-1] or ["video upscaler failed"]
            raise RuntimeError(err[-1].strip()[-120:])
        if ai_out is None:
            raise RuntimeError(last_err)

        # Remux original audio and encode to exact source container & exact (W, H)
        progress(0.90, "Muxing & saving")
        out_fmt = norm_ext(ext)
        # Check if SeedVR2 output already matches (W, H) and source is MP4/MOV/MKV/M4V/TS/FLV
        vf = f"scale={W}:{H}:flags=lanczos"
        args = ["-i", ai_out, "-i", info.path, "-map", "0:v:0", "-map", "1:a:0?", "-vf", vf]
        args += _video_encode_args(out_fmt, quality="upscale", ab="192k")
        args += ["-shortest", "-sn", "-dn", tmp]
        run_ffmpeg(args, info.duration, lambda fr: progress(0.90 + 0.09 * fr, "Muxing & saving"), cancel)
        progress(1.0, "Done")
    finally:
        _up_lock.release()
        shutil.rmtree(work, ignore_errors=True)


# --------------------------------------------------------------------------- image convert & compress

def _pngquant(src_png, dst, quality):
    exe = shutil.which("pngquant")
    if not exe:
        return False
    r = subprocess.run(
        [exe, "--force", "--skip-if-larger", "--strip", "--quality", quality, "--output", dst, src_png],
        capture_output=True,
    )
    return r.returncode == 0 and os.path.exists(dst)


def _convert_image(info, action, level, tmp, ext):
    fmt = norm_ext(ext)
    if action.id == "compress":
        if info.fmt == "svg":
            _compress_svg(info.path, tmp, level)
            return
        im, animated, exif, icc = _open_upright(info.path)
        _compress_image(info, im, animated, exif, icc, level, tmp, fmt)
        return

    # Raster -> SVG vector trace
    if fmt == "svg":
        im, animated, _exif, _icc = _open_upright(info.path)
        if animated:
            im.seek(0)
        _trace_to_svg(im, tmp)
        return

    # Plain converts (handles SVG -> any raster seamlessly via _open_upright)
    im, animated, exif, icc = _open_upright(info.path)
    if animated and fmt in ("jpg", "pdf", "heic", "bmp", "tiff", "ico"):
        im.seek(0)
        im = im.convert("RGBA")
        animated = False
    if animated and fmt == "png":
        im.seek(0)
    _save_image(_prep(im, fmt), tmp, fmt, q=IMG_SAVE_Q.get(fmt), exif=exif, icc=icc, animated=animated)


def _compress_image(info, im, animated, exif, icc, level, tmp, fmt):
    Image = _pil()
    i = LEVELS.index(level)
    if level == "max" and not animated and max(im.size) > 2560 and fmt not in ("ico", "gif"):
        im = im.copy()
        im.thumbnail((2560, 2560), Image.LANCZOS)

    if fmt in SHRINK_Q:
        drop_exif = level == "max"
        _save_image(
            _prep(im, fmt), tmp, fmt, q=SHRINK_Q[fmt][i],
            exif=None if drop_exif else exif, icc=icc,
            animated=animated and fmt in ("webp", "avif"),
        )
        return

    if fmt == "png":
        if level == "light":
            _save_image(_prep(im, "png"), tmp, "png", icc=icc, png_level="optimize", animated=animated)
            return
        base = tmp + ".src.png"
        _save_image(_prep(im, "png"), base, "png", icc=icc)
        try:
            if _pngquant(base, tmp, "65-90" if level == "balanced" else "35-70"):
                return
            src = Image.open(base)
            colors = 256 if level == "balanced" else 96
            if src.mode in ("RGBA", "LA", "PA", "P"):
                q = src.convert("RGBA").quantize(colors=colors, method=Image.Quantize.FASTOCTREE, dither=Image.Dither.FLOYDSTEINBERG)
            else:
                q = src.convert("RGB").quantize(colors=colors, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.FLOYDSTEINBERG)
            q.save(tmp, "PNG", optimize=True)
        finally:
            if os.path.exists(base):
                os.remove(base)
        return

    if fmt == "gif":
        exe = shutil.which("gifsicle")
        if exe:
            lossy = {"light": "20", "balanced": "60", "max": "120"}[level]
            args = [exe, "-O3", f"--lossy={lossy}", "-o", tmp, info.path]
            if level == "max":
                args[1:1] = ["--colors", "128"]
            r = subprocess.run(args, capture_output=True)
            if r.returncode == 0 and os.path.exists(tmp):
                return
        # Pillow GIF compression fallback (works for both static & animated GIF)
        from PIL import ImageSequence
        colors = {"light": 256, "balanced": 128, "max": 64}[level]
        cap = {"light": 4096, "balanced": 1280, "max": 640}[level]
        if animated:
            frames, durs = [], []
            for idx, fr in enumerate(ImageSequence.Iterator(im)):
                if level == "max" and idx % 2 == 1 and getattr(im, "n_frames", 1) > 12:
                    if durs:
                        durs[-1] += fr.info.get("duration", 100)
                    continue
                f = fr.convert("RGBA")
                if max(f.size) > cap:
                    f.thumbnail((cap, cap), Image.LANCZOS)
                frames.append(f.quantize(colors=colors, method=Image.Quantize.FASTOCTREE))
                durs.append(fr.info.get("duration", im.info.get("duration", 100)))
            frames[0].save(tmp, "GIF", save_all=True, append_images=frames[1:], duration=durs,
                           loop=im.info.get("loop", 0), optimize=True)
        else:
            f = im.convert("RGBA")
            if max(f.size) > cap:
                f.thumbnail((cap, cap), Image.LANCZOS)
            f.quantize(colors=colors, method=Image.Quantize.FASTOCTREE).save(tmp, "GIF", optimize=True)
        return

    if fmt == "tiff":
        has_a = im.mode in ("RGBA", "LA", "PA")
        if level == "light" or has_a:
            _save_image(_prep(im, "tiff"), tmp, "tiff", icc=icc, tiff_comp="tiff_deflate")
        elif level == "balanced":
            _save_image(_prep(im, "jpg"), tmp, "tiff", q=80, icc=icc, tiff_comp="tiff_jpeg")
        else:
            _save_image(_prep(im, "jpg"), tmp, "tiff", q=60, icc=icc, tiff_comp="tiff_jpeg")
        return

    if fmt == "bmp":
        # 24-bit BMP -> 8-bit palette BMP shrinks size by ~66%+ while staying genuine BMP!
        work = _prep(im, "jpg")
        cap = {"light": 8192, "balanced": 2560, "max": 1600}[level]
        colors = {"light": 256, "balanced": 128, "max": 64}[level]
        if max(work.size) > cap:
            work = work.copy()
            work.thumbnail((cap, cap), Image.LANCZOS)
        q = work.quantize(colors=colors, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.FLOYDSTEINBERG)
        q.save(tmp, "BMP")
        return

    if fmt == "ico":
        max_side = {"light": 128, "balanced": 64, "max": 48}[level]
        work, sizes = _prep_ico(im, max_side=max_side)
        if level == "max":
            sizes = [(s, s) for s in (16, 32, 48) if s <= max_side]
        work.save(tmp, "ICO", sizes=sizes)
        return

    raise RuntimeError(f"Can't compress {fmt.upper()}")


# --------------------------------------------------------------------------- video convert & compress

def _convert_video(info, action, level, tmp, progress, cancel):
    src = info.path
    d = info.duration or 0
    a = action.id
    common_in = ["-i", src]

    if a == "gif":
        seg = min(d, 60) if d else 60
        d = seg
        vf = (
            "fps=15,scale='min(480,iw)':-2:flags=lanczos,split[a][b];"
            "[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle"
        )
        args = ["-t", f"{seg:.3f}", "-i", src, "-filter_complex", vf, "-loop", "0", "-f", "gif", tmp]
        run_ffmpeg(args, d, progress, cancel)
        return

    if a == "mp3":
        args = common_in + ["-map", "0:a:0", "-vn", "-c:a", "libmp3lame", "-q:a", "2", tmp]
        run_ffmpeg(args, d, progress, cancel)
        return

    if a == "wav":
        args = common_in + ["-map", "0:a:0", "-vn", "-c:a", "pcm_s16le", tmp]
        run_ffmpeg(args, d, progress, cancel)
        return

    if a == "compress":
        out_fmt = info.fmt
        vf = {"light": None, "balanced": scale_cap(1080), "max": scale_cap(720)}[level]
        ab = {"light": "160k", "balanced": "128k", "max": "96k"}[level]
        args = common_in + ["-map", "0:v:0", "-map", "0:a:0?", "-vf", _even_vf(vf)]
        args += _video_encode_args(out_fmt, quality=level, ab=ab)
        args += ["-sn", "-dn", tmp]
        run_ffmpeg(args, d, progress, cancel)
        return

    # Container-to-container conversions for all 10 video formats
    tgt = norm_ext(action.target or a)
    if tgt in ("mp4", "mov", "m4v"):
        vcopy = can_copy_video(info, tgt)
        acopy = info.acodec in (None, "aac", "mp3", "alac")
        args = common_in + ["-map", "0:v:0", "-map", "0:a:0?"]
        if vcopy:
            args += ["-c:v", "copy"]
            if info.vcodec == "hevc":
                args += ["-tag:v", "hvc1"]
        else:
            args += ["-vf", _even_vf()] + h264_args("convert")
        args += ["-c:a", "copy"] if acopy else ["-c:a", "aac", "-b:a", "192k"]
        mux = "mov" if tgt == "mov" else "mp4"
        args += ["-sn", "-dn", "-movflags", "+faststart", "-f", mux, tmp]
    elif tgt == "mkv":
        vcopy = can_copy_video(info, "mkv")
        acopy = info.acodec in (None, "aac", "mp3", "opus", "vorbis", "flac", "pcm_s16le", "ac3", "alac")
        args = common_in + ["-map", "0:v:0", "-map", "0:a:0?"]
        args += ["-c:v", "copy"] if vcopy else (["-vf", _even_vf()] + h264_args("convert"))
        args += ["-c:a", "copy"] if acopy else ["-c:a", "aac", "-b:a", "192k"]
        args += ["-sn", "-dn", "-f", "matroska", tmp]
    elif tgt == "webm":
        if info.vcodec in ("vp9", "av1", "vp8") and info.acodec in (None, "opus", "vorbis"):
            args = common_in + ["-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", "-sn", "-f", "webm", tmp]
        else:
            args = common_in + ["-map", "0:v:0", "-map", "0:a:0?", "-vf", _even_vf()] + _video_encode_args("webm", "convert", "128k") + ["-sn", "-dn", tmp]
    elif tgt == "ts":
        vcopy = can_copy_video(info, "ts")
        acopy = info.acodec in (None, "aac", "mp3", "mp2", "ac3")
        args = common_in + ["-map", "0:v:0", "-map", "0:a:0?"]
        args += ["-c:v", "copy"] if vcopy else (["-vf", _even_vf()] + h264_args("convert"))
        args += ["-c:a", "copy"] if acopy else ["-c:a", "aac", "-b:a", "192k"]
        args += ["-sn", "-dn", "-f", "mpegts", tmp]
    elif tgt in ("avi", "wmv", "flv", "mpg"):
        args = common_in + ["-map", "0:v:0", "-map", "0:a:0?", "-vf", _even_vf()] + _video_encode_args(tgt, "convert", "192k") + ["-sn", "-dn", tmp]
    else:
        raise RuntimeError(f"Unknown video target {tgt}")
    run_ffmpeg(args, d, progress, cancel)


# --------------------------------------------------------------------------- audio convert & compress

def _audio_encode_args(fmt, quality="convert"):
    """Return FFmpeg audio codec & muxer arguments for all 10+ audio formats."""
    if fmt == "mp3":
        if quality == "convert":
            return ["-c:a", "libmp3lame", "-q:a", "2", "-f", "mp3"]
        br = {"light": "160k", "balanced": "112k", "max": "64k"}[quality]
        return ["-c:a", "libmp3lame", "-b:a", br, "-f", "mp3"]
    if fmt == "wav":
        if quality == "convert":
            return ["-c:a", "pcm_s16le", "-f", "wav"]
        if quality == "light":
            return ["-c:a", "pcm_s16le", "-ar", "44100", "-f", "wav"]
        if quality == "balanced":
            return ["-c:a", "pcm_s16le", "-ar", "22050", "-f", "wav"]
        return ["-c:a", "pcm_s16le", "-ac", "1", "-ar", "16000", "-f", "wav"]
    if fmt == "aiff":
        if quality == "convert":
            return ["-c:a", "pcm_s16be", "-f", "aiff"]
        if quality == "light":
            return ["-c:a", "pcm_s16be", "-ar", "44100", "-f", "aiff"]
        if quality == "balanced":
            return ["-c:a", "pcm_s16be", "-ar", "22050", "-f", "aiff"]
        return ["-c:a", "pcm_s16be", "-ac", "1", "-ar", "16000", "-f", "aiff"]
    if fmt == "flac":
        if quality == "convert":
            return ["-c:a", "flac", "-compression_level", "8", "-f", "flac"]
        if quality == "light":
            return ["-c:a", "flac", "-compression_level", "12", "-f", "flac"]
        if quality == "balanced":
            return ["-c:a", "flac", "-compression_level", "12", "-sample_fmt", "s16", "-ar", "44100", "-f", "flac"]
        return ["-c:a", "flac", "-compression_level", "12", "-sample_fmt", "s16", "-ac", "1", "-ar", "32000", "-f", "flac"]
    if fmt == "m4a":
        br = {"convert": "192k", "light": "160k", "balanced": "112k", "max": "64k"}[quality]
        return ["-c:a", "aac", "-b:a", br, "-movflags", "+faststart", "-f", "ipod"]
    if fmt == "aac":
        br = {"convert": "192k", "light": "160k", "balanced": "112k", "max": "64k"}[quality]
        return ["-c:a", "aac", "-b:a", br, "-f", "adts"]
    if fmt == "ogg":
        q = {"convert": "5", "light": "4", "balanced": "2", "max": "0"}[quality]
        return ["-c:a", "libvorbis", "-q:a", q, "-f", "ogg"]
    if fmt == "opus":
        br = {"convert": "128k", "light": "96k", "balanced": "64k", "max": "40k"}[quality]
        return ["-c:a", "libopus", "-b:a", br, "-f", "opus"]
    if fmt == "wma":
        br = {"convert": "192k", "light": "160k", "balanced": "112k", "max": "64k"}[quality]
        return ["-c:a", "wmav2", "-b:a", br, "-f", "asf"]
    if fmt == "ac3":
        br = {"convert": "256k", "light": "192k", "balanced": "128k", "max": "96k"}[quality]
        return ["-c:a", "ac3", "-b:a", br, "-f", "ac3"]
    if fmt == "mp2":
        br = {"convert": "192k", "light": "160k", "balanced": "128k", "max": "96k"}[quality]
        return ["-c:a", "mp2", "-b:a", br, "-f", "mp2"]
    if fmt == "alac":
        return ["-c:a", "alac", "-f", "ipod"]
    if fmt == "amr":
        return ["-c:a", "libopencore_amrnb", "-ar", "8000", "-ac", "1", "-b:a", "12.2k", "-f", "amr"]
    raise RuntimeError(f"Unknown audio format {fmt}")


def _convert_audio(info, action, level, tmp, progress, cancel):
    src = info.path
    d = info.duration or 0
    if action.id == "compress":
        fmt = info.fmt
        args = ["-i", src, "-map", "0:a:0", "-vn"] + _audio_encode_args(fmt, quality=level) + [tmp]
    else:
        tgt = norm_ext(action.target or action.id)
        args = ["-i", src, "-map", "0:a:0", "-vn"] + _audio_encode_args(tgt, quality="convert") + [tmp]
    run_ffmpeg(args, d, progress, cancel)


# --------------------------------------------------------------------------- document convert & compress

_HTML_CSS = """<style>
body{max-width:780px;margin:2.5rem auto;padding:0 1.5rem;font-family:system-ui,-apple-system,sans-serif;line-height:1.65;color:#1d2129;background:#fff}
h1,h2,h3{line-height:1.25;margin-top:1.6em}
pre,code{font-family:ui-monospace,monospace;background:#f4f6f8;border-radius:4px}
code{padding:0.12em 0.35em}
pre{padding:0.9rem 1rem;overflow-x:auto}
table{border-collapse:collapse;width:100%;margin:1rem 0}
th,td{border:1px solid #d8dee4;padding:0.45rem 0.7rem;text-align:left}
blockquote{margin:1rem 0;padding:0.2rem 1rem;border-left:3px solid #cbd5e1;color:#475569}
img{max-width:100%;height:auto}
</style>"""

_PANDOC_IN = {
    "docx": "docx", "odt": "odt", "rtf": "rtf", "md": "markdown",
    "html": "html", "epub": "epub", "tex": "latex", "txt": "markdown",
}
_PANDOC_OUT = {
    "docx": "docx", "odt": "odt", "rtf": "rtf", "md": "gfm",
    "html": "html5", "epub": "epub", "tex": "latex", "txt": "plain",
}


def _libreoffice_convert(src, target_ext, work_dir, cancel):
    lo = shutil.which("libreoffice") or shutil.which("soffice")
    if not lo:
        raise RuntimeError("LibreOffice not installed (sudo apt install libreoffice)")
    prof = os.path.join(work_dir, f"lo_prof_{time.monotonic_ns()}")
    out_dir = os.path.join(work_dir, f"lo_out_{time.monotonic_ns()}")
    os.makedirs(out_dir, exist_ok=True)
    # Use explicit filter names for reliability
    filt = {
        "pdf": "pdf",
        "docx": "docx",
        "doc": "doc",
        "odt": "odt",
        "rtf": "rtf",
        "html": "html",
        "txt": "txt:Text (encoded):UTF8",
    }.get(target_ext, target_ext)
    cmd = [
        lo, "--headless", "--nologo", "--nodefault", "--nofirststartwizard",
        f"-env:UserInstallation=file://{prof}",
        "--convert-to", filt, "--outdir", out_dir, src,
    ]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        while p.poll() is None:
            if cancel.is_set():
                p.terminate()
                raise Cancelled()
            time.sleep(0.08)
        out, err = p.communicate()
    finally:
        if p.poll() is None:
            p.kill()
        shutil.rmtree(prof, ignore_errors=True)
    if p.returncode != 0:
        raise RuntimeError((err or out or f"LibreOffice exited {p.returncode}").strip().splitlines()[-1][:120])
    # Find produced file
    expected = os.path.join(out_dir, os.path.splitext(os.path.basename(src))[0] + "." + target_ext)
    if os.path.exists(expected):
        return expected
    files = [os.path.join(out_dir, f) for f in os.listdir(out_dir) if f.lower().endswith("." + target_ext)]
    if files:
        return files[0]
    files = [os.path.join(out_dir, f) for f in os.listdir(out_dir) if os.path.isfile(os.path.join(out_dir, f))]
    if files:
        return files[0]
    raise RuntimeError(f"LibreOffice did not produce .{target_ext}")


def _pandoc_convert(src, src_fmt, dst, dst_fmt, title="Document"):
    import pypandoc
    p_in = _PANDOC_IN[src_fmt]
    p_out = _PANDOC_OUT[dst_fmt]
    extra = []
    if dst_fmt in ("html", "tex", "rtf", "epub"):
        extra.append("--standalone")
    if dst_fmt in ("html", "epub"):
        extra += ["--metadata", f"title={title}"]
    if dst_fmt == "txt":
        extra += ["--wrap=none"]
    pypandoc.convert_file(src, p_out, format=p_in, outputfile=dst, extra_args=extra)
    if dst_fmt == "html" and os.path.exists(dst):
        try:
            with open(dst, "r", encoding="utf-8", errors="replace") as f:
                html = f.read()
            if "</head>" in html and "<style>" not in html:
                html = html.replace("</head>", _HTML_CSS + "\n</head>", 1)
                with open(dst, "w", encoding="utf-8") as f:
                    f.write(html)
        except Exception:
            pass


def _pdf_to_docx(src, dst):
    try:
        from pdf2docx import Converter
        cv = Converter(src)
        try:
            cv.convert(dst)
        finally:
            cv.close()
        if os.path.exists(dst) and os.path.getsize(dst) > 0:
            return
    except Exception:
        pass
    # Fallback via pymupdf4llm -> pandoc
    import pymupdf4llm
    md = pymupdf4llm.to_markdown(src)
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as f:
        f.write(md)
        md_path = f.name
    try:
        _pandoc_convert(md_path, "md", dst, "docx")
    finally:
        if os.path.exists(md_path):
            os.remove(md_path)


def _compress_pdf(src, dst, level, cancel):
    gs = shutil.which("gs")
    if not gs:
        raise RuntimeError("Ghostscript (gs) not installed")
    preset = {"light": "/prepress", "balanced": "/ebook", "max": "/screen"}[level]
    cmd = [
        gs, "-sDEVICE=pdfwrite", "-dCompatibilityLevel=1.4",
        f"-dPDFSETTINGS={preset}", "-dNOPAUSE", "-dQUIET", "-dBATCH",
        f"-sOutputFile={dst}", src,
    ]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        while p.poll() is None:
            if cancel.is_set():
                p.terminate()
                raise Cancelled()
            time.sleep(0.08)
        _, err = p.communicate()
    finally:
        if p.poll() is None:
            p.kill()
    if p.returncode != 0 or not os.path.exists(dst):
        raise RuntimeError((err or "Ghostscript failed").strip().splitlines()[-1][:120])


def _compress_zip_doc(src, dst, level):
    """Compress embedded images inside DOCX / ODT / EPUB archives and repack with max deflate."""
    Image = _pil()
    q = {"light": 82, "balanced": 68, "max": 50}[level]
    cap = {"light": 3200, "balanced": 1920, "max": 1280}[level]
    with zipfile.ZipFile(src, "r") as zin, zipfile.ZipFile(dst, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            low = item.filename.lower()
            # Preserve EPUB mimetype uncompressed per spec
            if item.filename == "mimetype":
                zout.writestr(item, data, compress_type=zipfile.ZIP_STORED)
                continue
            if low.endswith((".jpg", ".jpeg", ".png", ".webp")) and len(data) > 12_000:
                try:
                    im = Image.open(io.BytesIO(data))
                    if max(im.size) > cap:
                        im.thumbnail((cap, cap), Image.LANCZOS)
                    buf = io.BytesIO()
                    if low.endswith((".jpg", ".jpeg")):
                        _prep(im, "jpg").save(buf, "JPEG", quality=q, optimize=True, progressive=True)
                    elif low.endswith(".png"):
                        if level == "light":
                            im.save(buf, "PNG", optimize=True)
                        else:
                            cols = 256 if level == "balanced" else 96
                            im.convert("RGBA").quantize(colors=cols, method=Image.Quantize.FASTOCTREE).save(buf, "PNG", optimize=True)
                    else:
                        im.save(buf, "WEBP", quality=q, method=4)
                    if buf.tell() < len(data):
                        data = buf.getvalue()
                except Exception:
                    pass
            zout.writestr(item, data)


def _convert_doc(info, action, level, tmp, ext, progress, cancel):
    src = info.path
    src_fmt = info.fmt
    dst_fmt = norm_ext(ext)

    if action.id == "compress":
        progress(0.15, "Compressing")
        if src_fmt == "pdf":
            _compress_pdf(src, tmp, level, cancel)
        elif src_fmt in ("docx", "odt", "epub"):
            _compress_zip_doc(src, tmp, level)
        else:
            raise RuntimeError(f"Can't compress {src_fmt.upper()}")
        progress(1.0)
        return

    work = tempfile.mkdtemp(prefix="orbit-doc-")
    try:
        progress(0.15, "Converting")

        # 1) PDF -> Any
        if src_fmt == "pdf":
            if dst_fmt == "txt":
                import pymupdf
                doc = pymupdf.open(src)
                text = "\n\n".join(page.get_text("text").strip() for page in doc)
                doc.close()
                with open(tmp, "w", encoding="utf-8") as f:
                    f.write(text)
            elif dst_fmt == "md":
                import pymupdf4llm
                md = pymupdf4llm.to_markdown(src)
                with open(tmp, "w", encoding="utf-8") as f:
                    f.write(md)
            elif dst_fmt == "html":
                import pymupdf4llm
                md = pymupdf4llm.to_markdown(src)
                md_p = os.path.join(work, "src.md")
                with open(md_p, "w", encoding="utf-8") as f:
                    f.write(md)
                _pandoc_convert(md_p, "md", tmp, "html", title=info.stem)
            elif dst_fmt == "docx":
                _pdf_to_docx(src, tmp)
            elif dst_fmt in ("doc", "odt", "rtf"):
                mid = os.path.join(work, "mid.docx")
                _pdf_to_docx(src, mid)
                progress(0.65, "Saving")
                produced = _libreoffice_convert(mid, dst_fmt, work, cancel)
                shutil.copy2(produced, tmp)
            elif dst_fmt in ("epub", "tex"):
                mid = os.path.join(work, "mid.docx")
                _pdf_to_docx(src, mid)
                progress(0.65, "Saving")
                _pandoc_convert(mid, "docx", tmp, dst_fmt, title=info.stem)
            else:
                raise RuntimeError(f"Unsupported document target {dst_fmt}")
            progress(1.0)
            return

        # 2) Any -> PDF
        if dst_fmt == "pdf":
            if src_fmt in ("docx", "doc", "odt", "rtf", "txt", "html"):
                produced = _libreoffice_convert(src, "pdf", work, cancel)
                shutil.copy2(produced, tmp)
            elif src_fmt == "md":
                mid_html = os.path.join(work, "mid.html")
                _pandoc_convert(src, "md", mid_html, "html", title=info.stem)
                progress(0.55, "Rendering PDF")
                produced = _libreoffice_convert(mid_html, "pdf", work, cancel)
                shutil.copy2(produced, tmp)
            elif src_fmt in ("epub", "tex"):
                mid_docx = os.path.join(work, "mid.docx")
                _pandoc_convert(src, src_fmt, mid_docx, "docx", title=info.stem)
                progress(0.55, "Rendering PDF")
                produced = _libreoffice_convert(mid_docx, "pdf", work, cancel)
                shutil.copy2(produced, tmp)
            else:
                raise RuntimeError(f"Can't convert {src_fmt} to PDF")
            progress(1.0)
            return

        # 3) Legacy DOC -> Any
        if src_fmt == "doc":
            if dst_fmt in ("docx", "odt", "rtf", "html", "txt"):
                produced = _libreoffice_convert(src, dst_fmt, work, cancel)
                shutil.copy2(produced, tmp)
            else:
                mid = _libreoffice_convert(src, "docx", work, cancel)
                progress(0.55, "Saving")
                _pandoc_convert(mid, "docx", tmp, dst_fmt, title=info.stem)
            progress(1.0)
            return

        # 4) Any -> Legacy DOC
        if dst_fmt == "doc":
            if src_fmt in ("docx", "odt", "rtf", "html", "txt"):
                produced = _libreoffice_convert(src, "doc", work, cancel)
                shutil.copy2(produced, tmp)
            else:
                mid = os.path.join(work, "mid.docx")
                _pandoc_convert(src, src_fmt, mid, "docx", title=info.stem)
                progress(0.55, "Saving")
                produced = _libreoffice_convert(mid, "doc", work, cancel)
                shutil.copy2(produced, tmp)
            progress(1.0)
            return

        # 5) RTF input/output (LibreOffice gives highest fidelity with office formats)
        if src_fmt == "rtf":
            if dst_fmt in ("docx", "odt", "html", "txt"):
                produced = _libreoffice_convert(src, dst_fmt, work, cancel)
                shutil.copy2(produced, tmp)
            else:
                mid = _libreoffice_convert(src, "docx", work, cancel)
                progress(0.55, "Saving")
                _pandoc_convert(mid, "docx", tmp, dst_fmt, title=info.stem)
            progress(1.0)
            return

        if dst_fmt == "rtf":
            if src_fmt in ("docx", "odt", "html", "txt"):
                produced = _libreoffice_convert(src, "rtf", work, cancel)
                shutil.copy2(produced, tmp)
            else:
                mid = os.path.join(work, "mid.docx")
                _pandoc_convert(src, src_fmt, mid, "docx", title=info.stem)
                progress(0.55, "Saving")
                produced = _libreoffice_convert(mid, "rtf", work, cancel)
                shutil.copy2(produced, tmp)
            progress(1.0)
            return

        # 6) Office <-> Office (DOCX <-> ODT via LibreOffice preserves formatting best)
        if {src_fmt, dst_fmt} == {"docx", "odt"}:
            produced = _libreoffice_convert(src, dst_fmt, work, cancel)
            shutil.copy2(produced, tmp)
            progress(1.0)
            return

        # 7) All remaining pairs (docx, odt, txt, md, html, epub, tex) via Pandoc
        _pandoc_convert(src, src_fmt, tmp, dst_fmt, title=info.stem)
        progress(1.0)
    finally:
        shutil.rmtree(work, ignore_errors=True)
