#!/usr/bin/env bash
set -euo pipefail

echo "Removing Tumbleweed Updater..."
sudo rm -f /usr/bin/tumbleweed-updater
sudo rm -f /usr/share/applications/tumbleweed-updater.desktop
sudo rm -f /usr/share/icons/hicolor/scalable/apps/tumbleweed-updater.svg
sudo rm -rf /usr/libexec/tumbleweed-updater
command -v update-desktop-database >/dev/null 2>&1 && sudo update-desktop-database /usr/share/applications || true
echo "Tumbleweed Updater was removed."
