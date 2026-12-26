#!/usr/bin/env bash
set -euo pipefail

app_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
user_data_home="${XDG_DATA_HOME:-$HOME/.local/share}"
user_changelog="$user_data_home/tumbleweed-updater/CHANGELOG.txt"

if [[ ! -r /etc/os-release ]] || ! grep -Eqi 'tumbleweed|leap' /etc/os-release; then
    echo "Warning: This installer supports openSUSE Leap and openSUSE Tumbleweed."
fi

# Qt 6 for Python, and Kirigami with Kirigami Addons for the window
needed=()
for package in python3-qt6 kf6-kirigami-imports kf6-qqc2-desktop-style kirigami-addons6 qt6-declarative-imports; do
    rpm -q --whatprovides "$package" >/dev/null 2>&1 || needed+=("$package")
done
if [ ${#needed[@]} -gt 0 ]; then
    echo "Installing what the window needs: ${needed[*]}..."
    sudo zypper --non-interactive install "${needed[@]}"
fi

# Close a running copy (in the system tray, or its window) first, so the new version is the one that runs
# afterwards. It refuses while it is installing updates; then this installer stops without changing anything.
running_pids() { pgrep -u "$(id -u)" -f '/usr/libexec/tumbleweed-updater/tumbleweed_updater.py' || true; }
was_running=false
if [[ -n "$(running_pids)" ]]; then
    was_running=true
    echo "Closing the running Chameleon Updater..."
    quit_status=0
    QT_QPA_PLATFORM=offscreen python3 "$app_dir/tumbleweed_updater.py" --quit || quit_status=$?
    if [[ $quit_status -eq 2 ]]; then
        echo "Chameleon Updater is installing updates. Let it finish, then run this installer again."
        exit 1
    fi
    # Versions before Beta .05 don't answer: close them, unless they are running zypper or flatpak
    for pid in $(running_pids); do
        if pgrep -P "$pid" >/dev/null 2>&1; then
            echo "Chameleon Updater is running a command (process $pid). Let it finish, then run this installer again."
            exit 1
        fi
        kill "$pid" 2>/dev/null || true
    done
    for _ in $(seq 50); do
        [[ -z "$(running_pids)" ]] && break
        sleep 0.1
    done
    if [[ -n "$(running_pids)" ]]; then
        echo "Chameleon Updater didn't close. Quit it from its tray icon, then run this installer again."
        exit 1
    fi
fi

echo "Installing Chameleon Updater..."
sudo install -Dm755 "$app_dir/tumbleweed_updater.py" /usr/libexec/tumbleweed-updater/tumbleweed_updater.py
sudo install -Dm644 "$app_dir/qml/Main.qml" /usr/libexec/tumbleweed-updater/qml/Main.qml
sudo install -Dm644 "$app_dir/qml/TvNotice.qml" /usr/libexec/tumbleweed-updater/qml/TvNotice.qml
sudo install -Dm644 "$app_dir/qml/TvNoticeLayer.qml" /usr/libexec/tumbleweed-updater/qml/TvNoticeLayer.qml
sudo install -Dm644 "$app_dir/qml/TvUpdate.qml" /usr/libexec/tumbleweed-updater/qml/TvUpdate.qml
sudo install -Dm644 "$app_dir/chameleon-updater-tv.desktop" /usr/share/applications/chameleon-updater-tv.desktop
sudo install -Dm644 "$app_dir/chameleon-updater-tv-notice.desktop" /etc/xdg/autostart/chameleon-updater-tv-notice.desktop
sudo install -Dm755 "$app_dir/chameleon-updater-helper" /usr/libexec/tumbleweed-updater/chameleon-updater-helper
sudo install -Dm755 "$app_dir/chameleon-updater-install" /usr/libexec/tumbleweed-updater/chameleon-updater-install
sudo install -Dm644 "$app_dir/tech.gumshoe.chameleon-updater.policy" /usr/share/polkit-1/actions/tech.gumshoe.chameleon-updater.policy
sudo install -Dm644 "$app_dir/tumbleweed-updater.svg" /usr/libexec/tumbleweed-updater/tumbleweed-updater.svg
sudo install -Dm644 "$app_dir/tumbleweed-updater.svg" /usr/share/icons/hicolor/scalable/apps/tumbleweed-updater.svg
sudo install -Dm644 "$app_dir/tumbleweed-updater.desktop" /usr/share/applications/tumbleweed-updater.desktop
# Cockpit shows its Software Updates page only while PackageKit is on
[ -e /etc/cockpit/packagekit.override.json ] || sudo install -Dm644 "$app_dir/cockpit-packagekit.override.json" /etc/cockpit/packagekit.override.json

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
    echo "Added Chameleon Updater to the Plasma taskbar."
}

if [[ -t 0 ]]; then
    while true; do
        read -r -p "Would you like to add Chameleon Updater to the taskbar? (Yes/No): " taskbar_answer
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

# Start the new version: in the system tray when that preference is on (even if it wasn't running just now),
# or its window again if it was open. --tray --restart starts nothing when the tray preference is off.
user_settings="${XDG_CONFIG_HOME:-$HOME/.config}/Gumshoe.Tech/openSUSE Updater.conf"
tray_on=false
if [[ -f "$user_settings" ]] && awk '/^\[/{in_tray=($0=="[tray]")} in_tray && $0=="enabled=true"{found=1} END{exit !found}' "$user_settings"; then
    tray_on=true
fi
if [[ -n "${WAYLAND_DISPLAY:-}${DISPLAY:-}" ]]; then
    if [[ "$tray_on" == true ]]; then
        setsid -f /usr/bin/tumbleweed-updater --tray --restart >/dev/null 2>&1 < /dev/null
        echo "Started Chameleon Updater in the system tray."
    elif [[ "$was_running" == true ]]; then
        setsid -f /usr/bin/tumbleweed-updater --restart >/dev/null 2>&1 < /dev/null
        echo "Started the new version of Chameleon Updater again."
    fi
fi

echo "Installed. Open your application menu and search for Chameleon Updater."
