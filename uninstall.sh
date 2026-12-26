#!/usr/bin/env bash
set -euo pipefail

echo "Removing Chameleon Updater..."

# A copy running in the system tray, and its start at login (only the entry the app wrote itself)
pkill -u "$(id -u)" -f '/usr/libexec/tumbleweed-updater/tumbleweed_updater.py' 2>/dev/null || true
autostart="${XDG_CONFIG_HOME:-$HOME/.config}/autostart/tumbleweed-updater.desktop"
if [[ -f "$autostart" ]] && grep -q 'X-openSUSE-Updater-Override=true' "$autostart"; then
    rm -f -- "$autostart"
fi

# The repository refresh timer
if systemctl list-unit-files tumbleweed-updater-refresh.timer >/dev/null 2>&1; then
    sudo systemctl disable --now tumbleweed-updater-refresh.timer 2>/dev/null || true
fi
sudo rm -f /etc/systemd/system/tumbleweed-updater-refresh.timer /etc/systemd/system/tumbleweed-updater-refresh.service
sudo systemctl daemon-reload

sudo rm -f /usr/bin/tumbleweed-updater
sudo rm -f /usr/share/applications/tumbleweed-updater.desktop
sudo rm -f /usr/share/applications/chameleon-updater-tv.desktop
sudo rm -f /etc/xdg/autostart/chameleon-updater-tv-notice.desktop
sudo rm -f /etc/polkit-1/rules.d/49-chameleon-updater.rules /var/lib/chameleon-updater/password-free-users
sudo rm -f /usr/share/icons/hicolor/scalable/apps/tumbleweed-updater.svg
sudo rm -f /usr/share/polkit-1/actions/tech.gumshoe.chameleon-updater.policy
if cmp -s "$(dirname "$0")/cockpit-packagekit.override.json" /etc/cockpit/packagekit.override.json; then
    sudo rm -f /etc/cockpit/packagekit.override.json
fi
sudo rm -rf /usr/libexec/tumbleweed-updater
command -v update-desktop-database >/dev/null 2>&1 && sudo update-desktop-database /usr/share/applications || true
echo "Chameleon Updater was removed."
