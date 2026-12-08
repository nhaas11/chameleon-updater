#!/usr/bin/env bash
set -euo pipefail

app_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
user_data_home="${XDG_DATA_HOME:-$HOME/.local/share}"
user_changelog="$user_data_home/tumbleweed-updater/CHANGELOG.txt"

if [[ ! -r /etc/os-release ]] || ! grep -Eqi 'tumbleweed|leap' /etc/os-release; then
    echo "Warning: This installer supports openSUSE Leap and openSUSE Tumbleweed."
fi

if ! rpm -q --whatprovides python3-qt6 >/dev/null 2>&1; then
    echo "Installing the Qt 6 Python dependency..."
    sudo zypper --non-interactive install python3-qt6
fi

echo "Installing openSUSE Updater..."
sudo install -Dm755 "$app_dir/tumbleweed_updater.py" /usr/libexec/tumbleweed-updater/tumbleweed_updater.py
sudo install -Dm644 "$app_dir/tumbleweed-updater.svg" /usr/libexec/tumbleweed-updater/tumbleweed-updater.svg
sudo install -Dm644 "$app_dir/tumbleweed-updater.svg" /usr/share/icons/hicolor/scalable/apps/tumbleweed-updater.svg
sudo install -Dm644 "$app_dir/tumbleweed-updater.desktop" /usr/share/applications/tumbleweed-updater.desktop

# Keep the editable user changelog separate from application updates. Once it
# exists, future installer runs leave the user's copy untouched.
if [[ ! -e "$user_changelog" ]]; then
    install -Dm644 "$app_dir/CHANGELOG.txt" "$user_changelog"
    echo "Created editable change log: $user_changelog"
else
    echo "Keeping existing editable change log: $user_changelog"
fi

launcher_file="$(mktemp)"
trap 'rm -f "$launcher_file"' EXIT
printf '%s\n' '#!/usr/bin/env bash' 'exec /usr/bin/python3 /usr/libexec/tumbleweed-updater/tumbleweed_updater.py "$@"' > "$launcher_file"
sudo install -Dm755 "$launcher_file" /usr/bin/tumbleweed-updater

command -v update-desktop-database >/dev/null 2>&1 && sudo update-desktop-database /usr/share/applications || true

# Refresh the repositories every 6 hours, so the system tray's checks (run as the user, who can't refresh)
# see current updates. It only downloads repository metadata; it installs nothing.
sudo install -Dm644 "$app_dir/tumbleweed-updater-refresh.service" /etc/systemd/system/tumbleweed-updater-refresh.service
sudo install -Dm644 "$app_dir/tumbleweed-updater-refresh.timer" /etc/systemd/system/tumbleweed-updater-refresh.timer
sudo systemctl daemon-reload
sudo systemctl enable --now tumbleweed-updater-refresh.timer
echo "Enabled the repository refresh timer (every 6 hours)."

# A copy already running in the system tray keeps the old version until it is restarted
if pgrep -u "$(id -u)" -f '/usr/libexec/tumbleweed-updater/tumbleweed_updater.py' >/dev/null 2>&1; then
    echo "openSUSE Updater is running (in the system tray?): quit it from the tray icon and start it again to use this version."
fi

pin_to_plasma_taskbar() {
    local qdbus_command=""
    local plasma_script=""
    local result=""

    if command -v qdbus6 >/dev/null 2>&1; then
        qdbus_command="qdbus6"
    elif command -v qdbus >/dev/null 2>&1; then
        qdbus_command="qdbus"
    else
        echo "Taskbar pinning needs qdbus6 and a running KDE Plasma session."
        return 1
    fi

    read -r -d '' plasma_script <<'JAVASCRIPT' || true
var launcher = "applications:tumbleweed-updater.desktop";
var found = false;
var plasmaPanels = panels();
for (var p = 0; p < plasmaPanels.length && !found; p++) {
    var widgets = plasmaPanels[p].widgets();
    for (var w = 0; w < widgets.length; w++) {
        if (widgets[w].type === "org.kde.plasma.taskmanager" ||
            widgets[w].type === "org.kde.plasma.icontasks") {
            widgets[w].currentConfigGroup = ["General"];
            var configured = widgets[w].readConfig("launchers", "");
            var launchers = configured ? configured.split(",") : [];
            if (launchers.indexOf(launcher) === -1) {
                launchers.push(launcher);
                widgets[w].writeConfig("launchers", launchers.join(","));
            }
            found = true;
            break;
        }
    }
}
if (!found) { print("NO_TASK_MANAGER"); }
JAVASCRIPT

    if ! result="$($qdbus_command org.kde.plasmashell /PlasmaShell org.kde.PlasmaShell.evaluateScript "$plasma_script" 2>&1)"; then
        echo "Could not communicate with the Plasma desktop to pin the icon."
        [[ -n "$result" ]] && echo "$result"
        return 1
    fi
    if [[ "$result" == *"NO_TASK_MANAGER"* ]]; then
        echo "No Plasma Task Manager widget was found. Pin the app manually from the application menu."
        return 1
    fi
    echo "Added openSUSE Updater to the Plasma taskbar."
}

if [[ -t 0 ]]; then
    while true; do
        read -r -p "Would you like to add openSUSE Updater to the taskbar? (Yes/No): " taskbar_answer
        case "${taskbar_answer,,}" in
            yes|y)
                pin_to_plasma_taskbar || true
                break
                ;;
            no|n)
                echo "The updater was not added to the taskbar."
                break
                ;;
            *)
                echo "Please answer Yes or No."
                ;;
        esac
    done
else
    echo "No interactive terminal detected; skipping the optional taskbar shortcut."
fi

echo "Installed. Open your application menu and search for openSUSE Updater."
