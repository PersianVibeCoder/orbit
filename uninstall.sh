#!/usr/bin/env bash
set -euo pipefail

"$HOME/.local/bin/orbit" quit >/dev/null 2>&1 || true
pkill -f "python.*-m orbit daemon" >/dev/null 2>&1 || true
rm -f "$HOME/.local/bin/orbit" \
      "$HOME/.local/share/nemo/actions/orbit.nemo_action" \
      "$HOME/.config/autostart/orbit.desktop" \
      "$HOME/.local/share/applications/orbit.desktop"
find "$HOME/.local/share/icons/hicolor" -name 'orbit.png' -path '*/apps/*' -delete 2>/dev/null || true
rm -f "$HOME/.local/share/icons/hicolor/scalable/apps/orbit.svg"
gtk-update-icon-cache -f -t -q "$HOME/.local/share/icons/hicolor" 2>/dev/null || true
update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true
rm -rf "$HOME/.local/share/orbit" "$HOME/.cache/orbit"
echo "Orbit removed (settings kept in ~/.config/orbit)."
