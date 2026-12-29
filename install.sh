#!/usr/bin/env bash
set -euo pipefail

# Orbit Installer — Copyright (c) 2026 PersianVibeCoder
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_HOME="$HOME/.local/share/orbit"
APP_DIR="$APP_HOME/app"
VENV_DIR="$APP_HOME/venv"
BIN_PATH="$HOME/.local/bin/orbit"
NEMO_ACTION="$HOME/.local/share/nemo/actions/orbit.nemo_action"
DESKTOP_APP="$HOME/.local/share/applications/orbit.desktop"
AUTOSTART_APP="$HOME/.config/autostart/orbit.desktop"
HICOLOR="$HOME/.local/share/icons/hicolor"

echo "Installing Orbit..."

# Check core system dependencies
missing=()
for cmd in python3 ffmpeg ffprobe; do
  command -v "$cmd" >/dev/null 2>&1 || missing+=("$cmd")
done
if [ ${#missing[@]} -gt 0 ]; then
  echo "Missing required tools: ${missing[*]}"
  echo "Install them first: sudo apt install python3 python3-venv ffmpeg"
  exit 1
fi

optional_missing=()
command -v libreoffice >/dev/null 2>&1 || command -v soffice >/dev/null 2>&1 || optional_missing+=("libreoffice")
command -v gs >/dev/null 2>&1 || optional_missing+=("ghostscript")
if [ ${#optional_missing[@]} -gt 0 ]; then
  echo "Note: optional document tools not found (${optional_missing[*]})."
  echo "For full document & PDF compression support, run: sudo apt install ${optional_missing[*]}"
fi

# Stop any running Orbit daemon before upgrading
if [ -x "$BIN_PATH" ]; then
  "$BIN_PATH" quit >/dev/null 2>&1 || true
fi

# Copy application source & assets
mkdir -p "$APP_DIR" "$HOME/.local/bin" "$HOME/.local/share/nemo/actions" \
         "$HOME/.local/share/applications" "$HOME/.config/autostart"
rm -rf "$APP_DIR/orbit" "$APP_DIR/assets"
cp -r "$SCRIPT_DIR/orbit" "$APP_DIR/orbit"
cp -r "$SCRIPT_DIR/assets" "$APP_DIR/assets"
cp "$SCRIPT_DIR/uninstall.sh" "$APP_HOME/uninstall.sh"
chmod +x "$APP_HOME/uninstall.sh"

# Create/update Python virtual environment
if [ ! -x "$VENV_DIR/bin/python" ]; then
  echo "Creating Python virtual environment..."
  python3 -m venv "$VENV_DIR"
fi
echo "Installing Python dependencies..."
"$VENV_DIR/bin/pip" install --quiet --upgrade pip
"$VENV_DIR/bin/pip" install --quiet -r "$SCRIPT_DIR/requirements.txt"

# Install launcher CLI
cat > "$BIN_PATH" <<EOF
#!/bin/sh
export ORBIT_LAUNCHER="\$0"
export PYTHONPATH="$APP_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
exec "$VENV_DIR/bin/python" -m orbit "\$@"
EOF
chmod +x "$BIN_PATH"

# Install icons
mkdir -p "$HICOLOR/scalable/apps"
cp "$APP_DIR/assets/orbit.svg" "$HICOLOR/scalable/apps/orbit.svg"
for sz in 16 22 24 32 48 64 128 256 512; do
  if [ -f "$APP_DIR/assets/orbit-${sz}.png" ]; then
    mkdir -p "$HICOLOR/${sz}x${sz}/apps"
    cp "$APP_DIR/assets/orbit-${sz}.png" "$HICOLOR/${sz}x${sz}/apps/orbit.png"
  fi
done
gtk-update-icon-cache -f -t -q "$HICOLOR" 2>/dev/null || true

# Install Nemo context menu action (all 40+ formats)
cat > "$NEMO_ACTION" <<EOF
[Nemo Action]
Active=true
Name=Quick Convert…
Comment=Convert, compress, or upscale with Orbit
Exec=$BIN_PATH open %F
Icon-Name=orbit
Selection=notnone
Extensions=jpg;jpeg;jfif;png;webp;avif;heic;heif;gif;bmp;tif;tiff;ico;svg;mp4;mov;mkv;webm;avi;m4v;wmv;flv;mpg;mpeg;ts;mts;m2ts;3gp;ogv;mp3;wav;flac;m4a;ogg;oga;opus;aac;wma;aiff;aif;ac3;alac;mp2;amr;pdf;docx;doc;odt;rtf;txt;md;markdown;html;htm;epub;tex;latex;
Quote=double
EOF

# Install application menu launcher
cat > "$DESKTOP_APP" <<EOF
[Desktop Entry]
Type=Application
Name=Orbit
GenericName=Quick Media & Document Converter
Comment=Shift+Right-click radial converter, compressor & AI upscaler
Exec=$BIN_PATH ui
Icon=orbit
Terminal=false
Categories=Utility;
Keywords=orbit;convert;compress;upscale;image;video;audio;pdf;document;
StartupWMClass=orbit
EOF
chmod +x "$DESKTOP_APP"
update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true

# Install autostart entry (on by default)
cat > "$AUTOSTART_APP" <<EOF
[Desktop Entry]
Type=Application
Name=Orbit
Comment=Shift+Right-click quick convert for Nemo
Exec=$BIN_PATH daemon
Icon=orbit
Terminal=false
X-GNOME-Autostart-enabled=true
X-GNOME-Autostart-Delay=2
EOF

# Launch daemon in background
nohup "$BIN_PATH" daemon >/dev/null 2>&1 &
sleep 1

echo ""
"$BIN_PATH" doctor || true
echo ""
echo "Orbit installed! Press Shift + Right-Click on any file in Nemo, or open Orbit from your app menu."
