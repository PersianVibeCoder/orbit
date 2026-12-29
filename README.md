<p align="center">
  <img src="demo/hero.png" alt="Orbit — Radial Converter, Compressor & AI Upscaler for Linux" width="100%" />
</p>

<p align="center">
  <strong>Shift + Right-Click any image, video, audio file, or document in Nemo — convert, compress, or GPU AI-upscale in one motion.</strong>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/version-1.2.0-9fe6f5?style=flat-square&labelColor=14171d" alt="Version 1.2.0" />
  <img src="https://img.shields.io/badge/license-MIT-9fe6f5?style=flat-square&labelColor=14171d" alt="MIT License" />
  <img src="https://img.shields.io/badge/platform-Linux%20(Cinnamon%20%2F%20Nemo)-9fe6f5?style=flat-square&labelColor=14171d" alt="Linux Cinnamon / Nemo" />
  <img src="https://img.shields.io/badge/100%25-Local%20%26%20Offline-86efac?style=flat-square&labelColor=14171d" alt="100% Local" />
</p>

---

## Live Demo

<p align="center">
  <img src="demo/orbit-demo.gif" alt="Orbit radial menu live demo" width="760" />
</p>

> Full 1080p/60fps walkthrough video: [`demo/orbit-demo.mp4`](demo/orbit-demo.mp4)

---

## Why Orbit?

Converting or shrinking files on Linux usually means opening a heavy GUI app, digging through terminal flags, or uploading private files to sketchy web converters.

**Orbit** puts a frosted-glass radial ring directly under your cursor whenever you press **`Shift + Right-Click`** (customizable to any key combo or modifier + click) on a file or multi-selection in Nemo:

- **Zero clutter:** The top 4 everyday formats sit right on the ring for 1-click access; slide right into **`MORE`** for a sleek 2-column frosted-glass pill tray holding the rest.
- **Live size estimates:** Before you click, Orbit probes the file and previews the estimated output size & savings (`2.4 MB → ≈ 260 KB · −89%`).
- **40+ formats across 4 categories:** Images, Videos, Audio, and Documents all convert cleanly to each other — completely offline.
- **Universal compression:** `Light / Balanced / Max` compression chips work across every image, video, audio, and supported document format.
- **GPU AI upscaling (Images & Videos):** Built-in [SeedVR2](https://github.com/numz/ComfyUI-SeedVR2_VideoUpscaler) tiled/streaming diffusion upscaling (`2× / 4× / 4K` for images, `2× / 1080p / 4K` for videos while preserving original audio) plus direct infinite-resolution vector rasterization for SVGs.
- **Batch-friendly & non-destructive:** Works on multi-file selections and always writes beside the original without overwriting.

---

## Supported Formats (40+ Cross-Convertible)

| Category | Direct Ring Slots | Inside `MORE` Tray | Extras |
| :--- | :--- | :--- | :--- |
| **Images** | `JPG`, `PNG`, `WEBP`, `GIF` | `HEIC`, `AVIF`, `TIFF`, `BMP`, `ICO`, `SVG`, `PDF` | **Compress** (all 10 incl. BMP/ICO/SVG) · **Upscale** (`2× / 4× / 4K`) |
| **Videos** | `MP4`, `MOV`, `MKV`, `WEBM`, **`MP3`** | `AVI`, `M4V`, `WMV`, `FLV`, `MPG`, `TS`, `GIF`, `WAV` | **Compress** (all 10+) · **AI Video Upscale** (`2× / 1080p / 4K`) |
| **Audio** | `MP3`, `WAV`, `M4A`, `FLAC` | `OGG`, `OPUS`, `AAC`, `WMA`, `AIFF`, `AC3` | **Compress** (`Light / Balanced / Max` across all 10) |
| **Documents** | `PDF`, `DOCX`, `TXT`, `MD` | `DOC`, `ODT`, `RTF`, `HTML`, `EPUB`, `TEX` | **Compress** (`PDF` via Ghostscript + embedded media in `DOCX / ODT / EPUB`) |

---

## Screenshots

<p align="center">
  <img src="demo/screenshots/video-ring.png" alt="Orbit Video Ring with 4K AI Upscale" width="49%" />
  <img src="demo/screenshots/image-ring.png" alt="Orbit Image Ring with MORE tray" width="49%" />
</p>
<p align="center">
  <img src="demo/screenshots/audio-doc-rings.png" alt="Orbit Audio and Document Rings" width="100%" />
</p>
<p align="center">
  <img src="demo/screenshots/settings-window.png" alt="Orbit Settings and Shortcut Recorder" width="68%" />
</p>

---

## Installation

### 1. System Prerequisites (Linux Mint / Ubuntu / Debian)

```bash
sudo apt install python3 python3-venv ffmpeg libreoffice ghostscript
```

*(Optional for extra PNG/GIF compression: `sudo apt install pngquant gifsicle`)*

### 2. Install Orbit

```bash
git clone https://github.com/PersianVibeCoder/orbit.git
cd orbit
bash install.sh
```

`install.sh` sets up an isolated virtual environment at `~/.local/share/orbit/venv`, installs the Nemo context-menu action, registers **Orbit** in your application menu, enables login autostart, and starts the background daemon.

### 3. Verify Dependencies

```bash
orbit doctor
```

---

## Usage & Shortcuts

- **`Shift + Right-Click`** on any file(s) in Nemo → opens the radial ring under your cursor.
- **Open `Orbit` from your app menu** (or run `orbit ui`) to:
  - Click the shortcut box and record **any custom shortcut** (modifier + mouse click or keyboard combo like `Shift + R`, `Alt + O`, etc.) — updates live with no restart.
  - Toggle **Launch when system starts** (on by default).
  - Pick an accent color & ring scale, or drag-and-drop files directly into the window.
- **CLI commands:**
  - `orbit ui` — Open settings & launcher window
  - `orbit open FILE...` — Open the radial ring for specific files
  - `orbit daemon` — Run the background service
  - `orbit doctor` — Check codecs, tools, and daemon status
  - `orbit quit` — Stop the background service

---

## Optional: Local GPU AI Upscaling (SeedVR2)

Orbit integrates with **SeedVR2** (`~/.local/share/orbit/seedvr2`) for local diffusion upscaling of both images and videos on NVIDIA GPUs (including 8 GB cards via automatic tiling & streaming chunk offload with OOM retry). Without SeedVR2 installed, all 40+ format conversions, compressions, and SVG vector upscaling continue to work normally.

---

## Uninstall

```bash
~/.local/share/orbit/uninstall.sh
```

---

## License

MIT License — **© 2026 PersianVibeCoder**. See [`LICENSE`](LICENSE) for details.
