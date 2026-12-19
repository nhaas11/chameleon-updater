#!/usr/bin/env python3
"""A friendly graphical front end for openSUSE Leap and Tumbleweed updates."""

from __future__ import annotations

import html
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

try:
    from PyQt6.QtCore import QFileSystemWatcher, QProcess, QProcessEnvironment, QSettings, Qt, QTimer
    from PyQt6.QtNetwork import QLocalServer, QLocalSocket
    from PyQt6.QtGui import QAction, QColor, QFont, QIcon, QKeySequence, QTextCursor
    from PyQt6.QtWidgets import (
        QApplication,
        QCheckBox,
        QDialog,
        QDialogButtonBox,
        QFileDialog,
        QFormLayout,
        QFrame,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QMainWindow,
        QMessageBox,
        QPlainTextEdit,
        QProgressBar,
        QPushButton,
        QRadioButton,
        QButtonGroup,
        QComboBox,
        QAbstractItemView,
        QHeaderView,
        QInputDialog,
        QTableWidget,
        QTableWidgetItem,
        QTabWidget,
        QSpinBox,
        QSystemTrayIcon,
        QMenu,
        QVBoxLayout,
        QWidget,
    )
except ImportError:
    print(
        "PyQt6 is required. Install it with:\n"
        "  sudo zypper install python3-qt6\n",
        file=sys.stderr,
    )
    raise SystemExit(1)


GENERIC_APP_NAME = "Chameleon Updater"
VERSION = "Beta .91"
ANSI_ESCAPE = re.compile(r"\x1b(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")
TABLE_RULE = re.compile(r"^-+(\+-+)+\s*$")       # the ---+----+--- line under a zypper table's header


def count_table_rows(text: str) -> int:
    """Rows of the zypper table(s) in text: the lines with | after a ---+--- rule (the header above it isn't one)."""
    count, in_table = 0, False
    for line in text.splitlines():
        if TABLE_RULE.match(line.strip()):
            in_table = True
        elif in_table and "|" in line:
            count += 1
        else:
            in_table = False
    return count


# Discover installs system updates through PackageKit, whose daemon takes zypper's lock ("System management is
# locked"); its update pop-ups come from a notifier started at login.
PACKAGEKIT_UNIT = "packagekit.service"
NOTIFIER_AUTOSTART = "org.kde.discover.notifier.desktop"
OVERRIDE_MARK = "X-openSUSE-Updater-Override=true"


def systemctl_path() -> str:
    return shutil.which("systemctl") or "/usr/bin/systemctl"


def packagekit_state() -> str:
    """'masked' (turned off), 'absent' (no PackageKit) or 'on'."""
    try:
        result = subprocess.run([systemctl_path(), "is-enabled", PACKAGEKIT_UNIT],
                                capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return "absent"
    state = result.stdout.strip()
    if state.startswith("masked"):
        return "masked"
    if result.returncode != 0 and not state:
        return "absent"         # "Failed to get unit file state ... No such file"
    return "on"


def notifier_override() -> Path:
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return config / "autostart" / NOTIFIER_AUTOSTART


def notifier_hidden() -> bool:
    path = notifier_override()
    try:
        return path.is_file() and "Hidden=true" in path.read_text(encoding="utf-8")
    except OSError:
        return False


def set_notifier_hidden(hidden: bool) -> str:
    """Hide (or bring back) Discover's update notifier for this user; returns what was done."""
    path = notifier_override()
    if hidden:
        if notifier_hidden():
            return "Discover's update notifications were already hidden."
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("[Desktop Entry]\nHidden=true\n" + OVERRIDE_MARK + "\n", encoding="utf-8")
        subprocess.run(["pkill", "-u", str(os.getuid()), "-f", "/DiscoverNotifier"], capture_output=True)
        return "Discover's update notifications are hidden (" + str(path) + ")."
    try:
        ours = path.is_file() and OVERRIDE_MARK in path.read_text(encoding="utf-8")
    except OSError:
        ours = False
    if not ours:
        return "Discover's update notifications weren't hidden by this app; left as they are."
    path.unlink()
    for system_file in (Path("/etc/xdg/autostart") / NOTIFIER_AUTOSTART, Path("/usr/etc/xdg/autostart") / NOTIFIER_AUTOSTART):
        if system_file.is_file():
            for line in system_file.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("Exec="):
                    program, *arguments = line[5:].split()
                    QProcess.startDetached(program, arguments)
                    break
            break
    return "Discover's update notifications are back."


# Discover's default source for apps: the "Make default" button in its Settings writes this key
DISCOVER_RC = "discoverrc"
DISCOVER_DEFAULT = ("ResourcesModel", "currentApplicationBackend")
FLATPAK_BACKEND = "flatpak-backend"


def discover_flatpak_available() -> bool:
    """Discover with its Flatpak backend, Flatpak, and KDE's config tools are all installed."""
    if not (shutil.which("kwriteconfig6") and shutil.which("kreadconfig6") and flatpak_path()):
        return False
    return any(Path(d, "flatpak-backend.so").is_file()
               for d in ("/usr/lib64/qt6/plugins/discover", "/usr/lib/qt6/plugins/discover",
                         "/usr/lib/x86_64-linux-gnu/qt6/plugins/discover"))


def discover_prefers_flatpak() -> bool:
    if not shutil.which("kreadconfig6"):
        return False
    group, key = DISCOVER_DEFAULT
    try:
        result = subprocess.run(["kreadconfig6", "--file", DISCOVER_RC, "--group", group, "--key", key],
                                capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.stdout.strip() == FLATPAK_BACKEND


def set_discover_prefers_flatpak(prefer: bool) -> str:
    """Make Flathub Discover's default source for apps, or hand the choice back to Discover."""
    group, key = DISCOVER_DEFAULT
    args = ["kwriteconfig6", "--file", DISCOVER_RC, "--group", group, "--key", key]
    args += [FLATPAK_BACKEND] if prefer else ["--delete"]
    try:
        subprocess.run(args, capture_output=True, timeout=10, check=True)
    except (OSError, subprocess.SubprocessError) as error:
        return f"Couldn't change Discover's default source: {error}"
    restart = " Close and reopen Discover if it's open."
    return ("Discover now opens apps from Flathub first." if prefer
            else "Discover chooses the source for apps again.") + restart


REFRESH_TIMER = "tumbleweed-updater-refresh.timer"     # installed by install.sh: zypper refresh every 6 hours
AUTOSTART_FILE = "tumbleweed-updater.desktop"


def settings() -> QSettings:
    # The file keeps its earlier name, so settings carry over from before the rename to Chameleon Updater
    return QSettings("Gumshoe.Tech", "openSUSE Updater")


def setting_bool(key: str, default: bool) -> bool:
    value = settings().value(key, default)
    return value if isinstance(value, bool) else str(value).lower() in ("true", "1", "yes")


def setting_int(key: str, default: int, low: int, high: int) -> int:
    try:
        return max(low, min(high, int(settings().value(key, default))))
    except (TypeError, ValueError):
        return default


def refresh_timer_enabled() -> bool:
    try:
        result = subprocess.run([systemctl_path(), "is-enabled", REFRESH_TIMER], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.stdout.strip() == "enabled"


def autostart_path() -> Path:
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return config / "autostart" / AUTOSTART_FILE


def set_autostart(enabled: bool) -> None:
    """Start in the tray at login: a per-user autostart entry (only ever removes the one it wrote)."""
    path = autostart_path()
    if enabled:
        installed = shutil.which("tumbleweed-updater")
        command = installed if installed else '{} "{}"'.format(sys.executable, Path(__file__).resolve())
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "[Desktop Entry]\nType=Application\nName=Chameleon Updater\n"
            "Comment=Checks for openSUSE updates in the system tray\n"
            f"Exec={command} --tray\nIcon=tumbleweed-updater\nTerminal=false\n" + OVERRIDE_MARK + "\n",
            encoding="utf-8",
        )
    else:
        try:
            if path.is_file() and OVERRIDE_MARK in path.read_text(encoding="utf-8"):
                path.unlink()
        except OSError:
            pass


def needs_license(text: str) -> bool:
    """zypper --non-interactive aborted because a package needs its license accepted."""
    return "need for license confirmation" in text or "--auto-agree-with-licenses option" in text


# zypper's file conflict report:
#   File /usr/lib64/libnvidia-ml.so.1
#     from install of
#        libnvidia-ml-595.91.07-1.x86_64 (cuda)
#     conflicts with file from package
#        nvidia-compute-G06-580.196.07-49.1.x86_64 (@System)
FILE_CONFLICT = re.compile(
    r"^File (?P<path>\S.*)\n\s+from install of\n\s+(?P<new>\S+) \((?P<new_repo>[^)]*)\)\n"
    r"\s+conflicts with file from (?:package|install of)\n\s+(?P<old>\S+) \((?P<old_repo>[^)]*)\)", re.M)
# NVIDIA's CUDA repository packages driver libraries of its own driver generation under these names; with a driver
# from NVIDIA's openSUSE repository (nvidia-compute-G06, ...) zypper dup takes them as its replacement.
CUDA_DRIVER_LIBS = re.compile(r"^(libnvidia-ml|libnvidia-cfg-G\d+)$")


def package_name(nevra: str) -> str:
    """libnvidia-ml-595.91.07-1.x86_64 -> libnvidia-ml"""
    return nevra.rsplit(".", 1)[0].rsplit("-", 2)[0]


def file_conflicts(text: str) -> list[dict[str, str]]:
    return [match.groupdict() for match in FILE_CONFLICT.finditer(text)]


def cuda_driver_conflict(text: str) -> list[str]:
    """Names of CUDA's driver libraries that conflict with the installed NVIDIA driver (empty: not this problem)."""
    names = set()
    for conflict in file_conflicts(text):
        new, old = package_name(conflict["new"]), package_name(conflict["old"])
        if CUDA_DRIVER_LIBS.match(new) and old.startswith("nvidia-"):
            names.add(new)
    return sorted(names)


# zypper's dependency problem, as dup prints it before asking which solution to use:
#   Problem: 1: Detailed information:
#   - the installed chameleon-monitors-0.2-0.noarch does not belong to a distupgrade repository and must be replaced
#    Solution 1: install chameleon-monitors-0.3-1.1.noarch from vendor obs://build.opensuse.org/home:nhaas1234
#     replacing chameleon-monitors-0.2-0.noarch from vendor  (no vendor)
#    Solution 2: keep obsolete chameleon-monitors-0.2-0.noarch
#
#   Choose from above solutions by number or cancel [1/2/c/d/?] (c):
SOLVER_QUESTION = "Choose from above solutions by number"
SOLUTION_LINE = re.compile(r"^\s*Solution (\d+): (.*)$")
# any zypper question waiting for an answer: "... [y/n/v/...? shows all options] (y): "
MORE_PROMPT = re.compile(r"--More--(\(\d+%\))?")      # the pager zypper shows license texts with
PROMPT_LINE = re.compile(r"\[(?P<options>[^\]\n]*)\] \((?P<default>[^)\n]*)\):?\s*$")


def needs_solution(text: str) -> bool:
    """zypper stopped at a dependency problem it can't solve on its own (--non-interactive answers "cancel")."""
    return SOLVER_QUESTION in text


def solver_problem(text: str) -> dict | None:
    """The last dependency problem in zypper's output: {"problem": text, "solutions": [(number, text), ...]}."""
    end = text.rfind(SOLVER_QUESTION)
    start = text.rfind("Problem:", 0, end if end >= 0 else len(text))
    if start < 0:
        return None
    lines = text[start:end if end > start else len(text)].splitlines()
    problem: list[str] = []
    solutions: list[list] = []
    for line in lines:
        match = SOLUTION_LINE.match(line)
        if match:
            solutions.append([match.group(1), match.group(2).strip()])
        elif solutions and line.strip():
            solutions[-1][1] += "\n" + line.strip()      # "replacing ..." lines belong to the solution above
        elif not solutions:
            problem.append(line.strip())
    description = re.sub(r"^Problem:\s*(\d+:\s*)?(Detailed information:)?\s*", "", "\n".join(problem)).strip()
    if not solutions:
        return None
    return {"problem": description, "solutions": [(number, text) for number, text in solutions]}


def same_text(a: str, b: str) -> bool:
    return " ".join(a.split()) == " ".join(b.split())


def flatpak_path() -> str | None:
    return shutil.which("flatpak")


def flatpak_wanted() -> bool:
    return bool(flatpak_path()) and setting_bool("flatpak/enabled", True)


def flatpak_installed_refs(flatpak: str, installation: str) -> int:
    """How many apps and runtimes are installed in --system or --user."""
    try:
        result = subprocess.run([flatpak, "list", installation, "--columns=ref"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return 0
    return sum(1 for line in result.stdout.splitlines() if line.strip()) if result.returncode == 0 else 0


FLATPAK_REF = re.compile(r"^[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)+\t")


def count_flatpak_updates(text: str) -> int:
    """Lines of 'flatpak remote-ls --updates --columns=application,branch': one app or runtime per line."""
    return sum(1 for line in text.splitlines() if FLATPAK_REF.match(line))


def stale_repositories(text: str) -> list[str]:
    """Repositories zypper calls out of date ("Repository 'X' is out-of-date"); its notes wrap over lines."""
    return re.findall(r"Repository '([^']+)' is\s+out-of-date", text)


def read_os_release() -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                values[key] = value.strip().strip('"')
    except OSError:
        pass
    return values


def detect_platform(os_info: dict[str, str]) -> tuple[str, str, str, str]:
    """Return platform key, app title, display name, and system version."""
    searchable = " ".join(
        os_info.get(key, "") for key in ("ID", "ID_LIKE", "NAME", "PRETTY_NAME", "VARIANT")
    ).lower()
    version = os_info.get("VERSION_ID") or os_info.get("VERSION") or "Unknown"

    # Leap Micro and MicroOS have a read-only system: they update with transactional-update, not zypper.
    if "micro" in searchable:
        return "unsupported", GENERIC_APP_NAME, os_info.get("PRETTY_NAME") or os_info.get("NAME", "openSUSE"), version
    if "tumbleweed" in searchable:
        return "tumbleweed", GENERIC_APP_NAME, "openSUSE Tumbleweed", version
    if "leap" in searchable:
        return "leap", GENERIC_APP_NAME, "openSUSE Leap", version
    return "unsupported", GENERIC_APP_NAME, os_info.get("NAME", "Unknown Linux system"), version


# ---------------------------------------------------------------- disk space and snapshots

HELPER_NAME = "chameleon-updater-helper"
SPACE_MARKER = "CHAMELEON-SPACE "
NOT_ENOUGH_SPACE = 75           # the helper's exit code when an update doesn't fit
LOW_SPACE = 10 * 1000 ** 3      # below this much free space the main window warns
SNAPPER_CONFIG = Path("/etc/snapper/configs/root")

# name: (update snapshots, important snapshots, snapshot share of drive %, drive kept free %, hourly)
SNAPSHOT_PRESETS = {
    "openSUSE default": (10, 10, 50, 20, False),
    "Small drive (under 64 GB)": (4, 4, 30, 25, False),
    "Fewer snapshots": (6, 6, 40, 20, False),
}


def helper_path() -> str | None:
    """The administrator helper: installed with the package, or next to this file in a source checkout."""
    for candidate in (Path("/usr/libexec/tumbleweed-updater") / HELPER_NAME, Path(__file__).with_name(HELPER_NAME)):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def human_size(n: float) -> str:
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1000 or unit == "TB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1000
    return f"{n:.1f} TB"


def drive_space(path: str = "/") -> tuple[int, int]:
    """(free, total) bytes on the drive holding path."""
    st = os.statvfs(path)
    return st.f_bavail * st.f_frsize, st.f_blocks * st.f_frsize


def home_on_system_drive() -> bool:
    try:
        return os.statvfs(str(Path.home())).f_fsid == os.statvfs("/").f_fsid
    except OSError:
        return False


def read_snapper_config() -> dict[str, str]:
    """The root snapper settings (the file is readable without a password)."""
    config = {}
    try:
        for line in SNAPPER_CONFIG.read_text(encoding="utf-8").splitlines():
            m = re.match(r'^\s*([A-Z_]+)\s*=\s*"?(.*?)"?\s*$', line)
            if m:
                config[m.group(1)] = m.group(2)
    except OSError:
        pass
    return config


def limit_maximum(value: str, default: int) -> int:
    """snapper limits are "10" or a range "2-10": the most snapshots kept."""
    m = re.match(r"^\s*(\d+)(?:\s*-\s*(\d+))?\s*$", value or "")
    if not m:
        return default
    return int(m.group(2) or m.group(1))


def percent(value: str, default: int) -> int:
    try:
        return max(0, min(100, round(float(value) * 100)))
    except (TypeError, ValueError):
        return default


def space_marker(text: str) -> dict | None:
    """The helper's report when an update doesn't fit (the last one in the output)."""
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith(SPACE_MARKER):
            try:
                return json.loads(line[len(SPACE_MARKER):])
            except ValueError:
                return None
    return None


class PreferencesDialog(QDialog):
    def __init__(self, parent: QWidget, discover_off: bool, packagekit_present: bool,
                 flatpak_first: bool, flatpak_first_available: bool) -> None:
        super().__init__(parent)
        self.setWindowTitle("Preferences")
        self.setMinimumWidth(560)
        layout = QVBoxLayout(self)
        heading = QLabel("Discover")
        heading.setObjectName("SectionLabel")
        layout.addWidget(heading)
        self.discover_checkbox = QCheckBox("Turn off system updates in Discover (update with this app only)")
        self.discover_checkbox.setChecked(discover_off)
        layout.addWidget(self.discover_checkbox)
        if packagekit_present:
            text = (
                "Discover installs system updates through PackageKit, which often conflicts with zypper "
                "(\"System management is locked\", half-finished updates). This stops PackageKit and keeps it "
                "from starting, and hides Discover's update notifications. Discover can still install "
                "Flatpak apps (from Flathub) and firmware updates, but not apps from the openSUSE "
                "repositories: install those with zypper, or turn on Flathub first below.\n\n"
                "Other tools that use PackageKit stop working too, such as Cockpit's Software Updates page. "
                "Turn this off again to bring Discover's system updates back. Changing it asks for your "
                "administrator password."
            )
        else:
            text = "PackageKit isn't installed, so Discover can't install system updates anyway."
            self.discover_checkbox.setEnabled(False)
        explanation = QLabel(text)
        explanation.setWordWrap(True)
        explanation.setObjectName("Muted")
        layout.addWidget(explanation)
        self.flathub_checkbox = QCheckBox("Open apps from Flathub first in Discover")
        self.flathub_checkbox.setChecked(flatpak_first)
        layout.addSpacing(6)
        layout.addWidget(self.flathub_checkbox)
        if flatpak_first_available:
            flathub_text = ("When an app is available from both Flathub and openSUSE, Discover shows and installs "
                            "the Flathub version, which works even with PackageKit turned off. The other source "
                            "stays available on the app's page. This is Discover's own \"Make default\" setting; "
                            "it needs no password.")
        else:
            flathub_text = "Needs Discover with Flatpak support (discover6-backend-flatpak) and Flatpak."
            self.flathub_checkbox.setEnabled(False)
        flathub_explanation = QLabel(flathub_text)
        flathub_explanation.setWordWrap(True)
        flathub_explanation.setObjectName("Muted")
        layout.addWidget(flathub_explanation)

        flatpak_heading = QLabel("Flatpak")
        flatpak_heading.setObjectName("SectionLabel")
        layout.addSpacing(12)
        layout.addWidget(flatpak_heading)
        self.flatpak_checkbox = QCheckBox("Also check for and install Flatpak app updates")
        self.flatpak_checkbox.setChecked(setting_bool("flatpak/enabled", True))
        layout.addWidget(self.flatpak_checkbox)
        if flatpak_path():
            flatpak_text = ("Flatpak apps and runtimes are updated with flatpak update, separately from the system "
                            "updates. Apps installed for all users may ask for your administrator password.")
        else:
            flatpak_text = "Flatpak isn't installed."
            self.flatpak_checkbox.setEnabled(False)
        flatpak_explanation = QLabel(flatpak_text)
        flatpak_explanation.setWordWrap(True)
        flatpak_explanation.setObjectName("Muted")
        layout.addWidget(flatpak_explanation)

        space_heading = QLabel("Disk space and snapshots")
        space_heading.setObjectName("SectionLabel")
        layout.addSpacing(12)
        layout.addWidget(space_heading)
        space_row = QHBoxLayout()
        free, total = drive_space("/")
        space_text = QLabel(f"System drive: {human_size(free)} free of {human_size(total)}. Free-space check before "
                            "updates, snapshot limits and cleanup are in their own window.")
        space_text.setWordWrap(True)
        space_text.setObjectName("Muted")
        self.space_button = QPushButton("Disk Space && Snapshots…")
        space_row.addWidget(space_text, 1)
        space_row.addWidget(self.space_button)
        layout.addLayout(space_row)

        tray_heading = QLabel("System tray")
        tray_heading.setObjectName("SectionLabel")
        layout.addSpacing(12)
        layout.addWidget(tray_heading)
        self.tray_checkbox = QCheckBox("Keep running in the system tray and check for updates there")
        self.tray_checkbox.setChecked(setting_bool("tray/enabled", False))
        self.autostart_checkbox = QCheckBox("Start in the system tray when I log in")
        self.autostart_checkbox.setChecked(setting_bool("tray/autostart", False))
        self.notify_checkbox = QCheckBox("Show a notification when updates are available")
        self.notify_checkbox.setChecked(setting_bool("tray/notify", True))
        interval_row = QHBoxLayout()
        interval_row.addWidget(QLabel("Check for updates every"))
        self.interval_spin = QSpinBox()
        self.interval_spin.setRange(1, 24)
        self.interval_spin.setSuffix(" hours")
        self.interval_spin.setValue(setting_int("tray/interval_hours", 6, 1, 24))
        interval_row.addWidget(self.interval_spin)
        interval_row.addStretch()
        layout.addWidget(self.tray_checkbox)
        layout.addWidget(self.autostart_checkbox)
        layout.addWidget(self.notify_checkbox)
        layout.addLayout(interval_row)
        if not QSystemTrayIcon.isSystemTrayAvailable():
            tray_text = "This desktop has no system tray."
            for widget in (self.tray_checkbox, self.autostart_checkbox, self.notify_checkbox, self.interval_spin):
                widget.setEnabled(False)
        else:
            tray_text = "Closing the window keeps the app in the tray; quit it from the tray icon's menu."
            if refresh_timer_enabled():
                tray_text += " The repositories are refreshed every 6 hours by the timer installed with the app."
            else:
                tray_text += (" The repositories aren't refreshed automatically (the timer from install.sh isn't "
                              "enabled), so checks may miss new updates until you press Refresh Repositories.")
        tray_explanation = QLabel(tray_text)
        tray_explanation.setWordWrap(True)
        tray_explanation.setObjectName("Muted")
        layout.addWidget(tray_explanation)

        def follow_tray(on: bool) -> None:
            for widget in (self.autostart_checkbox, self.notify_checkbox, self.interval_spin):
                widget.setEnabled(on and QSystemTrayIcon.isSystemTrayAvailable())
        self.tray_checkbox.toggled.connect(follow_tray)
        follow_tray(self.tray_checkbox.isChecked())
        layout.addStretch()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class SolutionDialog(QDialog):
    """Lets the user pick one of zypper's solutions for a dependency problem."""

    def __init__(self, parent: QWidget, problem: dict, waiting: bool) -> None:
        super().__init__(parent)
        self.setWindowTitle("Choose a solution")
        self.setMinimumWidth(620)
        layout = QVBoxLayout(self)
        intro = QLabel(
            ("zypper is waiting for your answer. " if waiting else
             "The update stopped because zypper can't solve this dependency problem on its own. Nothing was changed. ")
            + "Choose how to solve it:")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        description = QLabel(problem["problem"] or "(zypper gave no details)")
        description.setWordWrap(True)
        description.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        description.setStyleSheet("font-family: monospace; padding: 6px;")
        layout.addWidget(description)
        self.group = QButtonGroup(self)
        for index, (number, text) in enumerate(problem["solutions"]):
            button = QRadioButton(f"Solution {number}")
            self.group.addButton(button, index)
            detail = QLabel(text)      # radio buttons don't wrap long package names: the text goes below
            detail.setWordWrap(True)
            detail.setStyleSheet("padding: 0 0 4px 26px;")
            detail.mousePressEvent = lambda _event, button=button: button.setChecked(True)
            pair = QVBoxLayout()
            pair.setSpacing(0)
            pair.addWidget(button)
            pair.addWidget(detail)
            layout.addLayout(pair)
        cancel = QRadioButton("Cancel the update (change nothing)")
        self.group.addButton(cancel, len(problem["solutions"]))
        layout.addWidget(cancel)
        cancel.setChecked(True)
        note = QLabel("Read each solution carefully: some remove packages or keep old versions.")
        note.setWordWrap(True)
        note.setObjectName("Muted")
        layout.addWidget(note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.problem = problem

    def choice(self) -> tuple[str, str] | None:
        """(number, text) of the chosen solution, or None to cancel."""
        index = self.group.checkedId()
        if self.result() != QDialog.DialogCode.Accepted or not 0 <= index < len(self.problem["solutions"]):
            return None
        return self.problem["solutions"][index]


class SpaceDialog(QDialog):
    """Disk space and snapshots: the free-space check before updates, snapper's limits, the snapshot
    list, and freeing up space. Changes that need the administrator password run in the main window,
    so their output shows in the log."""

    def __init__(self, window: "UpdaterWindow", parent: QWidget | None = None) -> None:
        super().__init__(parent or window)
        self.window = window
        self.loader: QProcess | None = None
        self.rows: list[dict] = []
        self.setWindowTitle("Disk Space & Snapshots")
        self.setMinimumSize(800, 640)
        outer = QVBoxLayout(self)
        layout = outer      # where section() and note() add; switched to each tab below

        def section(text: str) -> None:
            label = QLabel(text)
            label.setObjectName("SectionLabel")
            layout.addSpacing(8)
            layout.addWidget(label)

        def note(text: str) -> QLabel:
            label = QLabel(text)
            label.setWordWrap(True)
            label.setObjectName("Muted")
            layout.addWidget(label)
            return label

        def tab(title: str) -> QVBoxLayout:
            page = QWidget()
            box = QVBoxLayout(page)
            self.tabs.addTab(page, title)
            return box

        # the drive
        section("System drive")
        free, total = drive_space("/")
        self.drive_label = QLabel()
        layout.addWidget(self.drive_label)
        self.drive_bar = QProgressBar()
        self.drive_bar.setTextVisible(False)
        self.drive_bar.setMaximumHeight(10)
        layout.addWidget(self.drive_bar)
        self._show_drive(free, total)
        if home_on_system_drive():
            note("Your home folder is on this drive too, so large downloads, videos or virtual machines there "
                 "also use this space.")

        self.tabs = QTabWidget()
        outer.addWidget(self.tabs, 1)
        layout = tab("Settings")

        # before updating
        section("Before installing updates")
        self.check_box = QCheckBox("Check that there's enough free space for the update first")
        self.check_box.setChecked(setting_bool("space/check", True))
        layout.addWidget(self.check_box)
        auto_row = QHBoxLayout()
        auto_row.addWidget(QLabel("If there isn't enough:"))
        self.auto_combo = QComboBox()
        self.auto_combo.addItems(["Ask me what to do",
                                  "Remove old update snapshots and downloaded packages automatically"])
        self.auto_combo.setCurrentIndex(1 if setting_bool("space/auto", False) else 0)
        auto_row.addWidget(self.auto_combo, 1)
        layout.addLayout(auto_row)
        note("The check compares the update's size with the free space. On a drive with snapshots an update "
             "needs about three times its download size: the download, the new files, and the old files that "
             "the \"before\" snapshot keeps. Removing snapshots always keeps the newest pair, the running "
             "system and the default snapshot.")
        self.check_box.toggled.connect(self._save_choices)
        self.auto_combo.currentIndexChanged.connect(self._save_choices)
        self.check_box.toggled.connect(self.auto_combo.setEnabled)
        self.auto_combo.setEnabled(self.check_box.isChecked())

        # snapper limits
        section("Snapshot limits")
        config = read_snapper_config()
        self.has_snapper = bool(config) and shutil.which("snapper") is not None
        self.quota = bool(config.get("QGROUP"))
        preset_row = QHBoxLayout()
        preset_row.addWidget(QLabel("Preset:"))
        self.preset_combo = QComboBox()
        self.preset_combo.addItems(["Custom"] + list(SNAPSHOT_PRESETS))
        preset_row.addWidget(self.preset_combo, 1)
        layout.addLayout(preset_row)
        grid = QVBoxLayout()

        def spin_row(text: str, low: int, high: int, value: int, suffix: str = "") -> QSpinBox:
            row = QHBoxLayout()
            row.addWidget(QLabel(text), 1)
            spin = QSpinBox()
            spin.setRange(low, high)
            spin.setValue(value)
            if suffix:
                spin.setSuffix(suffix)
            row.addWidget(spin)
            grid.addLayout(row)
            return spin

        self.number_spin = spin_row("Keep at most this many snapshots from updates", 2, 50,
                                    limit_maximum(config.get("NUMBER_LIMIT", ""), 10))
        self.important_spin = spin_row("Keep at most this many important snapshots (kernel and big updates)", 2, 50,
                                       limit_maximum(config.get("NUMBER_LIMIT_IMPORTANT", ""), 10))
        self.space_spin = spin_row("Snapshots may use at most this share of the drive", 5, 90,
                                   percent(config.get("SPACE_LIMIT"), 50), " %")
        self.free_spin = spin_row("Keep at least this share of the drive free", 0, 50,
                                  percent(config.get("FREE_LIMIT"), 20), " %")
        layout.addLayout(grid)
        self.timeline_box = QCheckBox("Also take a snapshot every hour (timeline snapshots)")
        self.timeline_box.setChecked(config.get("TIMELINE_CREATE", "no") == "yes")
        layout.addWidget(self.timeline_box)
        if not self.has_snapper:
            note("Snapper isn't set up for the system drive (it isn't btrfs, or snapper isn't installed), so there "
                 "are no snapshots to manage.")
            for w in (self.preset_combo, self.number_spin, self.important_spin, self.space_spin, self.free_spin,
                      self.timeline_box):
                w.setEnabled(False)
        elif not self.quota:
            note("The two share limits need btrfs quotas, which are off on this system; only the snapshot counts "
                 "apply.")
            self.space_spin.setEnabled(False)
            self.free_spin.setEnabled(False)
        else:
            note("Snapper removes the oldest snapshots past these limits. With the share limits it may keep fewer "
                 "than the counts above when the drive gets full, but never fewer than 2.")
        self.preset_combo.currentTextChanged.connect(self._apply_preset)
        for spin in (self.number_spin, self.important_spin, self.space_spin, self.free_spin):
            spin.valueChanged.connect(lambda _v: self.preset_combo.setCurrentIndex(0))
        self.timeline_box.toggled.connect(lambda _v: self.preset_combo.setCurrentIndex(0))
        limits_row = QHBoxLayout()
        limits_row.addStretch()
        self.limits_button = QPushButton("Save Snapshot Limits…")
        self.limits_button.setEnabled(self.has_snapper)
        self.limits_button.clicked.connect(self._save_limits)
        limits_row.addWidget(self.limits_button)
        layout.addLayout(limits_row)
        layout.addStretch()

        # snapshot list
        layout = tab("Snapshots")
        list_row = QHBoxLayout()
        self.list_label = QLabel("Seeing the snapshots asks for your administrator password.")
        self.list_label.setObjectName("Muted")
        self.list_label.setWordWrap(True)
        self.list_button = QPushButton("Show Snapshots")
        self.list_button.setEnabled(self.has_snapper)
        self.list_button.clicked.connect(self._load)
        list_row.addWidget(self.list_label, 1)
        list_row.addWidget(self.list_button)
        layout.addLayout(list_row)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["#", "Date", "Kind", "Description", "Only in it", ""])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.setVisible(False)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        layout.addWidget(self.table, 1)
        self.list_spacer = QWidget()
        layout.addWidget(self.list_spacer, 1)       # keeps the label at the top until the list is shown
        delete_row = QHBoxLayout()
        self.delete_button = QPushButton("Delete Selected…")
        self.delete_button.setEnabled(False)
        self.delete_button.clicked.connect(self._delete)
        delete_row.addWidget(self.delete_button)
        delete_row.addStretch()
        layout.addLayout(delete_row)

        buttons = QHBoxLayout()
        self.free_button = QPushButton("Free Up Space…")
        self.free_button.clicked.connect(self._free_up)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        buttons.addWidget(self.free_button)
        buttons.addStretch()
        buttons.addWidget(close)
        outer.addLayout(buttons)

        if not helper_path():
            for w in (self.limits_button, self.list_button, self.free_button):
                w.setEnabled(False)
            self.list_label.setText("The administrator helper (chameleon-updater-helper) isn't installed.")

    # ---------------------------------------------------------------- pieces

    def _show_drive(self, free: int, total: int) -> None:
        used = total - free
        share = round(100 * used / total) if total else 0
        amount = f"<b>{human_size(free)} free</b>"
        if free < LOW_SPACE or (total and free < total * 0.1):
            amount = f"<span style='color:#ef4444'>{amount} (low)</span>"
        self.drive_label.setText(f"{amount} of {human_size(total)} ({share}% used)")
        self.drive_bar.setRange(0, 100)
        self.drive_bar.setValue(share)

    def _save_choices(self) -> None:
        store = settings()
        store.setValue("space/check", self.check_box.isChecked())
        store.setValue("space/auto", self.auto_combo.currentIndex() == 1)
        store.sync()

    def _apply_preset(self, name: str) -> None:
        if name not in SNAPSHOT_PRESETS:
            return
        number, important, space, keep_free, hourly = SNAPSHOT_PRESETS[name]
        for widget, value in ((self.number_spin, number), (self.important_spin, important),
                              (self.space_spin, space), (self.free_spin, keep_free)):
            widget.blockSignals(True)
            widget.setValue(value)
            widget.blockSignals(False)
        self.timeline_box.blockSignals(True)
        self.timeline_box.setChecked(hourly)
        self.timeline_box.blockSignals(False)

    def _busy(self) -> bool:
        if self.window.process and self.window.process.state() != QProcess.ProcessState.NotRunning:
            QMessageBox.information(self, "Disk Space & Snapshots", "Wait until the running operation has finished.")
            return True
        return False

    def _save_limits(self) -> None:
        if self._busy():
            return
        pairs = [f"NUMBER_LIMIT=2-{self.number_spin.value()}",
                 f"NUMBER_LIMIT_IMPORTANT=2-{self.important_spin.value()}",
                 f"TIMELINE_CREATE={'yes' if self.timeline_box.isChecked() else 'no'}"]
        if self.quota:
            pairs += [f"SPACE_LIMIT={self.space_spin.value() / 100:.2f}", f"FREE_LIMIT={self.free_spin.value() / 100:.2f}"]
        answer = QMessageBox.question(
            self, "Save snapshot limits?",
            "Save these snapshot limits? Snapshots beyond them are removed right away (the running system's "
            "snapshot is never removed).\n\n" + "\n".join(pairs),
            QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Save, QMessageBox.StandardButton.Save)
        if answer != QMessageBox.StandardButton.Save:
            return
        self.accept()
        self.window.run_helper(["set-config"] + pairs, "saving snapshot limits",
                               "sudo snapper -c root set-config " + " ".join(pairs) + " && sudo snapper cleanup number")

    def _load(self) -> None:
        helper = helper_path()
        if not helper or (self.loader and self.loader.state() != QProcess.ProcessState.NotRunning):
            return
        self.list_button.setEnabled(False)
        self.list_label.setText("Reading the snapshots…")
        self.loader = QProcess(self)
        self.loader.finished.connect(self._loaded)
        self.loader.start("/usr/bin/pkexec", [helper, "status"])

    def _loaded(self, code: int, _status) -> None:
        self.list_button.setEnabled(True)
        self.list_button.setText("Reload")
        raw = bytes(self.loader.readAllStandardOutput()).decode("utf-8", errors="replace") if self.loader else ""
        try:
            data = json.loads(raw.strip().splitlines()[-1]) if code == 0 and raw.strip() else None
        except ValueError:
            data = None
        if not data:
            self.list_label.setText("Couldn't read the snapshots (the password was cancelled, or snapper failed).")
            return
        self._show_drive(data["free"], data["total"])
        self.rows = sorted((r for r in data.get("snapshots", []) if r["number"] != 0),
                           key=lambda r: r["number"], reverse=True)
        sizes = [r["used"] for r in self.rows if r.get("used") is not None]
        held = f"; they hold about {human_size(sum(sizes))} that only they use" if sizes else ""
        extra = []
        if data.get("package_cache", 0) > 200 * 1000 ** 2:
            extra.append(f"downloaded packages {human_size(data['package_cache'])}")
        if data.get("journal", 0) > 300 * 1000 ** 2:
            extra.append(f"system log {human_size(data['journal'])}")
        self.list_label.setText(f"{len(self.rows)} snapshots{held}."
                                + (f" Also: {', '.join(extra)}." if extra else ""))
        kinds = {"pre": "Before update", "post": "After update", "single": "Single"}
        self.table.setRowCount(len(self.rows))
        for i, r in enumerate(self.rows):
            note = []
            if r["active"]:
                note.append("running now")
            if r["default"]:
                note.append("default")
            if r["important"]:
                note.append("important")
            cells = [str(r["number"]), r["date"][:16], kinds.get(r["type"], r["type"]), r["description"],
                     human_size(r["used"]) if r.get("used") is not None else "—", ", ".join(note)]
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if r["active"] or r["default"]:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsSelectable)
                    item.setForeground(QColor("#9ca3af"))
                    item.setToolTip("The running system's snapshot can't be deleted.")
                self.table.setItem(i, c, item)
        self.table.resizeColumnsToContents()
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.list_spacer.setVisible(False)
        self.table.setVisible(True)

    def _selected_numbers(self) -> list[int]:
        rows = sorted({index.row() for index in self.table.selectionModel().selectedRows()})
        return [self.rows[r]["number"] for r in rows if not (self.rows[r]["active"] or self.rows[r]["default"])]

    def _selection_changed(self) -> None:
        self.delete_button.setEnabled(bool(self._selected_numbers()))

    def _delete(self) -> None:
        numbers = self._selected_numbers()
        if not numbers or self._busy():
            return
        # a "before" snapshot without its "after" one (or the other way round) is of little use: offer both
        by_number = {r["number"]: r for r in self.rows}
        partners = set()
        for n in numbers:
            r = by_number[n]
            if r["type"] == "pre":
                partners |= {x["number"] for x in self.rows if x["type"] == "post" and x.get("pre") == n}
            elif r["type"] == "post" and r.get("pre") in by_number:
                partners.add(r["pre"])
        partners -= set(numbers)
        partners = {n for n in partners if not (by_number[n]["active"] or by_number[n]["default"])}
        listed = ", ".join(map(str, numbers))
        text = (f"Delete snapshot{'s' if len(numbers) > 1 else ''} {listed}? You can't roll the system back to "
                "a deleted snapshot.")
        if partners:
            text += (f"\n\nSnapshot{'s' if len(partners) > 1 else ''} {', '.join(map(str, sorted(partners)))} "
                     "belong to the same updates (before/after pairs) and will be deleted too.")
        answer = QMessageBox.warning(self, "Delete snapshots?", text,
                                     QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Yes,
                                     QMessageBox.StandardButton.Cancel)
        if answer != QMessageBox.StandardButton.Yes:
            return
        todo = sorted(set(numbers) | partners)
        self.accept()
        self.window.run_helper(["delete"] + [str(n) for n in todo], "deleting snapshots",
                               "sudo snapper -c root delete --sync " + " ".join(map(str, todo)))

    def _free_up(self) -> None:
        if self._busy():
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Free up space")
        box = QVBoxLayout(dialog)
        intro = QLabel("Choose what to clean up. Your own files aren't touched.")
        intro.setWordWrap(True)
        box.addWidget(intro)
        limits = QCheckBox("Remove snapshots beyond the snapshot limits")
        limits.setChecked(self.has_snapper)
        limits.setEnabled(self.has_snapper)
        cache = QCheckBox("Remove downloaded package files (zypper clean)")
        cache.setChecked(True)
        journal = QCheckBox("Shrink the system log to 200 MB (journalctl --vacuum-size)")
        journal.setChecked(True)
        unused = QCheckBox("Remove Flatpak runtimes no app uses any more")
        unused.setChecked(bool(flatpak_path()))
        unused.setEnabled(bool(flatpak_path()))
        balance = QCheckBox("Compact the drive afterwards (btrfs balance; can take several minutes)")
        balance.setChecked(False)
        for w in (limits, cache, journal, unused, balance):
            box.addWidget(w)
        hint = QLabel("To remove particular snapshots, select them in the list and press Delete Selected.")
        hint.setWordWrap(True)
        hint.setObjectName("Muted")
        box.addWidget(hint)
        ok = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        ok.accepted.connect(dialog.accept)
        ok.rejected.connect(dialog.reject)
        box.addWidget(ok)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        flags = [flag for flag, w in (("--limits", limits), ("--cache", cache), ("--journal", journal),
                                      ("--balance", balance)) if w.isChecked() and w.isEnabled()]
        want_flatpak = unused.isChecked() and unused.isEnabled()
        if not flags and not want_flatpak:
            return
        self.accept()
        if want_flatpak and flags:
            self.window.after_success = lambda: QTimer.singleShot(0, self.window.remove_unused_flatpaks)
        if flags:
            self.window.run_helper(["free-space"] + flags, "freeing space", "Free up space: " + " ".join(flags))
        else:
            self.window.remove_unused_flatpaks()


# ---------------------------------------------------------------- repositories and signing keys

OPENSUSE_HOSTS = ("download.opensuse.org", "cdn.opensuse.org", "codecs.opensuse.org", "download.opensuse.net")
MAX_KEY_SIZE = 1024 * 1024
# Fingerprints of the presets' signing keys, checked 2026-12-18: a downloaded key that differs is flagged.
KNOWN_KEYS = {
    "packman": "F8875B880D518B6B8C530D1345A1D0671ABD1AFB",
    "nvidia": "2FB03195DECD49492BD1C17AB1D0D788DB27FD5A",
    "chameleon": "611676EFF96C19592D495C386E6B682EF62E68A8",
    "vscode": "BC528686B50D79E339D3721CEB3E94ADBE1229CF",
    "chrome": "EB4C1BFD4F042F6DDDCCEC917721F63BD38B4796",
}


def repo_kind(url: str) -> str:
    """Who provides a repository, judged by its address."""
    lower = url.lower()
    if lower.startswith(("file:", "dir:", "cd:", "dvd:", "iso:", "hd:")):
        return "On this computer"
    host = re.sub(r"^[a-z0-9+.-]+://", "", lower).split("/", 1)[0].split("@")[-1].split(":")[0]
    if host in OPENSUSE_HOSTS or host.endswith(".opensuse.org"):
        return "Community (OBS)" if "/repositories/" in lower else "openSUSE"
    return "Third party"


def list_repositories() -> list[dict] | None:
    """The configured repositories (zypper reads them without a password), or None if that failed."""
    try:
        result = subprocess.run(["zypper", "--non-interactive", "--xmlout", "repos", "--details"],
                                capture_output=True, text=True, timeout=60,
                                env=dict(os.environ, LC_ALL="C.UTF-8"))
        root = ET.fromstring(result.stdout)
    except (OSError, subprocess.TimeoutExpired, ET.ParseError):
        return None
    repos = []
    for r in root.iter("repo"):
        url_element = r.find("url")
        try:
            priority = int(r.get("priority", "99"))
        except ValueError:
            priority = 99
        repos.append({
            "alias": r.get("alias", ""), "name": r.get("name") or r.get("alias", ""),
            "url": (url_element.text or "").strip() if url_element is not None else "",
            "priority": priority, "enabled": r.get("enabled") == "1", "autorefresh": r.get("autorefresh") == "1",
            "gpgcheck": r.get("gpgcheck", "1") == "1",
        })
    return repos


def list_keys() -> list[dict]:
    """The signing keys rpm trusts (gpg-pubkey entries: VERSION is the short key ID, RELEASE the creation
    time in hex)."""
    try:
        result = subprocess.run(["rpm", "-q", "gpg-pubkey", "--qf", "%{NAME}-%{VERSION}-%{RELEASE}\\t%{VERSION}\\t"
                                 "%{RELEASE}\\t%{PACKAGER}\\n"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return []
    keys = []
    for line in result.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) != 4 or not parts[0].startswith("gpg-pubkey-"):
            continue
        try:
            created = datetime.fromtimestamp(int(parts[2], 16)).strftime("%Y-%m-%d")
        except (ValueError, OverflowError, OSError):
            created = ""
        keys.append({"package": parts[0], "id": parts[1].lower(), "created": created, "owner": parts[3]})
    return keys


def key_is_openSUSE(owner: str) -> bool:
    """openSUSE's and SUSE's own keys (an OBS project's key, "home:... OBS Project", is a community one)."""
    lower = owner.lower()
    return ("opensuse" in lower or "suse" in lower) and "obs project" not in lower


def describe_key_file(path: str) -> list[dict] | None:
    """The keys in a key file: fingerprint, owner, created, expires. gpg reads the file without touching any
    keyring. None if it isn't a key file."""
    gpg = shutil.which("gpg") or shutil.which("gpg2")
    if not gpg:
        return None
    with tempfile.TemporaryDirectory() as home:
        try:
            result = subprocess.run([gpg, "--homedir", home, "--batch", "--show-keys", "--with-colons", path],
                                    capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            return None
    if result.returncode != 0:
        return None
    keys: list[dict] = []
    current: dict | None = None
    want_fingerprint = False

    def day(stamp: str) -> str:
        return datetime.fromtimestamp(int(stamp)).strftime("%Y-%m-%d") if stamp.isdigit() else ""

    for line in result.stdout.splitlines():
        fields = line.split(":")
        if fields[0] == "pub":
            current = {"fingerprint": "", "owner": "", "created": day(fields[5]), "expires": day(fields[6])}
            keys.append(current)
            want_fingerprint = True
        elif fields[0] == "fpr" and want_fingerprint and current is not None and len(fields) > 9:
            current["fingerprint"] = fields[9].upper()
            want_fingerprint = False
        elif fields[0] == "uid" and current is not None and not current["owner"] and len(fields) > 9:
            current["owner"] = re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), fields[9])
            want_fingerprint = False
        elif fields[0] == "sub":
            want_fingerprint = False
    return [k for k in keys if k["fingerprint"]] or None


def expand_repo_variables(url: str, os_info: dict[str, str]) -> str:
    """zypper's $releasever and $basearch, for downloading a key from the address."""
    version = os_info.get("VERSION_ID", "")
    machine = platform.machine()
    for name, value in (("releasever", version), ("basearch", machine), ("arch", machine)):
        url = url.replace("${" + name + "}", value).replace("$" + name, value)
    return url


def download_key(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "Chameleon-Updater"})
    with urllib.request.urlopen(request, timeout=20) as response:
        data = response.read(MAX_KEY_SIZE + 1)
    if len(data) > MAX_KEY_SIZE:
        raise ValueError("the file is too big to be a signing key")
    return data


def group_fingerprint(fingerprint: str) -> str:
    return " ".join(fingerprint[i:i + 4] for i in range(0, len(fingerprint), 4))


def repo_presets(os_info: dict[str, str], platform_key: str) -> list[dict]:
    """Well-known repositories, with addresses for this openSUSE version."""
    searchable = " ".join(os_info.get(k, "") for k in ("ID", "ID_LIKE", "NAME", "PRETTY_NAME")).lower()
    slowroll = "slowroll" in searchable
    leap = platform_key == "leap"
    folder = "openSUSE_Slowroll" if slowroll else "openSUSE_Leap_$releasever" if leap else "openSUSE_Tumbleweed"
    presets = [
        {"id": "packman", "title": "Packman (multimedia codecs)", "alias": "packman", "name": "Packman",
         "url": f"https://ftp.fau.de/packman/suse/{folder}/", "priority": 90, "match": "/packman/suse/",
         "switch": True,
         "about": "Video and audio codecs and players that openSUSE can't ship (full FFmpeg, GStreamer plugins, "
                  "VLC with all codecs). Its priority is set to 90 so its versions win over openSUSE's. After "
                  "adding it, switch your installed packages to Packman so the codec versions are used."},
        {"id": "nvidia", "title": "NVIDIA graphics drivers", "alias": "nvidia", "name": "NVIDIA",
         "url": "https://download.nvidia.com/opensuse/" + ("leap/$releasever" if leap else "tumbleweed"),
         "priority": 99, "match": "download.nvidia.com/opensuse",
         "about": "NVIDIA's own driver packages for GeForce and RTX cards. After adding it, install the driver "
                  "package that fits your card (openSUSE's NVIDIA wiki page explains which). NVIDIA's packages "
                  "come with NVIDIA's license, which updates ask you to accept."},
        {"id": "chameleon", "title": "Chameleon Tweaks (this app's family)", "alias": "home_nhaas1234_ChameleonTweaks",
         "name": "Chameleon Tweaks", "priority": 99, "match": "/home:/nhaas1234:/ChameleonTweaks/",
         "url": f"https://download.opensuse.org/repositories/home:/nhaas1234:/ChameleonTweaks/{folder}/",
         "about": "Chameleon Updater and the other Chameleon apps, built on the openSUSE Build Service."},
        {"id": "vscode", "title": "Visual Studio Code (Microsoft)", "alias": "vscode", "name": "Visual Studio Code",
         "url": "https://packages.microsoft.com/yumrepos/vscode", "priority": 99,
         "key_url": "https://packages.microsoft.com/keys/microsoft.asc", "match": "packages.microsoft.com/yumrepos/vscode",
         "about": "Microsoft's code editor. After adding it, install the package \"code\"."},
    ]
    if platform.machine() == "x86_64":
        presets.append(
            {"id": "chrome", "title": "Google Chrome", "alias": "google-chrome", "name": "Google Chrome",
             "url": "https://dl.google.com/linux/chrome/rpm/stable/x86_64", "priority": 99,
             "key_url": "https://dl.google.com/linux/linux_signing_key.pub", "match": "dl.google.com/linux/chrome",
             "about": "Google's web browser. After adding it, install the package \"google-chrome-stable\"."})
    return presets


def alias_from_name(name: str) -> str:
    alias = re.sub(r"[^A-Za-z0-9._-]+", "-", name.strip()).strip("-._").lower()
    return alias[:60] or "repository"


class RepoEditDialog(QDialog):
    """Change one repository: name, on or off, automatic refresh, priority."""

    def __init__(self, parent: QWidget, repo: dict) -> None:
        super().__init__(parent)
        self.repo = repo
        self.setWindowTitle(f"Edit {repo['name']}")
        self.setMinimumWidth(520)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.name_edit = QLineEdit(repo["name"])
        form.addRow("Name:", self.name_edit)
        address = QLabel(html.escape(repo["url"]))
        address.setWordWrap(True)
        address.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow("Address:", address)
        form.addRow("Alias:", QLabel(html.escape(repo["alias"])))
        self.priority_spin = QSpinBox()
        self.priority_spin.setRange(1, 200)
        self.priority_spin.setValue(repo["priority"])
        form.addRow("Priority:", self.priority_spin)
        layout.addLayout(form)
        self.enabled_box = QCheckBox("Use this repository (enabled)")
        self.enabled_box.setChecked(repo["enabled"])
        self.refresh_box = QCheckBox("Refresh it automatically")
        self.refresh_box.setChecked(repo["autorefresh"])
        layout.addWidget(self.enabled_box)
        layout.addWidget(self.refresh_box)
        hint = QLabel("A lower priority number wins: when two repositories offer the same package, it comes from "
                      "the one with the lower number. 99 is normal; Packman is usually 90 so its codec versions "
                      "win.")
        hint.setWordWrap(True)
        hint.setObjectName("Muted")
        layout.addWidget(hint)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def changes(self) -> list[str]:
        """repo-modify arguments for what was changed."""
        args = []
        if self.enabled_box.isChecked() != self.repo["enabled"]:
            args.append("--enable" if self.enabled_box.isChecked() else "--disable")
        if self.refresh_box.isChecked() != self.repo["autorefresh"]:
            args.append("--refresh" if self.refresh_box.isChecked() else "--no-refresh")
        if self.priority_spin.value() != self.repo["priority"]:
            args += ["--priority", str(self.priority_spin.value())]
        name = self.name_edit.text().strip()
        if name and name != self.repo["name"]:
            args += ["--name", name]
        return args


class RepoAddDialog(QDialog):
    """Add a repository: a well-known one, or any address."""

    def __init__(self, parent: QWidget, presets: list[dict], existing: list[dict]) -> None:
        super().__init__(parent)
        self.presets = presets
        self.existing = existing
        self.setWindowTitle("Add a Repository")
        self.setMinimumWidth(640)
        layout = QVBoxLayout(self)
        choose = QHBoxLayout()
        choose.addWidget(QLabel("Repository:"))
        self.preset_combo = QComboBox()
        for preset in presets:
            self.preset_combo.addItem(preset["title"])
        self.preset_combo.addItem("Another repository (enter its address)")
        choose.addWidget(self.preset_combo, 1)
        layout.addLayout(choose)
        self.about = QLabel()
        self.about.setWordWrap(True)
        self.about.setObjectName("Muted")
        layout.addWidget(self.about)
        form = QFormLayout()
        self.name_edit = QLineEdit()
        self.alias_edit = QLineEdit()
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("https://…")
        self.key_edit = QLineEdit()
        self.key_edit.setPlaceholderText("Leave empty to use the repository's own key (repodata/repomd.xml.key)")
        self.priority_spin = QSpinBox()
        self.priority_spin.setRange(1, 200)
        form.addRow("Name:", self.name_edit)
        form.addRow("Alias (short name):", self.alias_edit)
        form.addRow("Address:", self.url_edit)
        form.addRow("Signing key address:", self.key_edit)
        form.addRow("Priority:", self.priority_spin)
        layout.addLayout(form)
        self.refresh_box = QCheckBox("Refresh it automatically")
        self.refresh_box.setChecked(True)
        layout.addWidget(self.refresh_box)
        self.warning = QLabel()
        self.warning.setWordWrap(True)
        self.warning.setStyleSheet("color:#fbbf24")
        layout.addWidget(self.warning)
        hint = QLabel("Packages from a repository are installed with administrator rights, so add only repositories "
                      "from people you trust. Before anything is added you see its signing key and decide whether "
                      "to trust it.")
        hint.setWordWrap(True)
        hint.setObjectName("Muted")
        layout.addWidget(hint)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Next…")
        self.buttons.accepted.connect(self._check)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.alias_touched = False
        self.alias_edit.textEdited.connect(lambda _t: setattr(self, "alias_touched", True))
        self.name_edit.textEdited.connect(self._name_edited)
        self.url_edit.textChanged.connect(self._show_warning)
        self.preset_combo.currentIndexChanged.connect(self._preset_chosen)
        self._preset_chosen(0)

    def preset(self) -> dict | None:
        index = self.preset_combo.currentIndex()
        return self.presets[index] if index < len(self.presets) else None

    def _preset_chosen(self, _index: int) -> None:
        preset = self.preset()
        custom = preset is None
        for widget in (self.alias_edit, self.url_edit, self.key_edit):
            widget.setReadOnly(not custom)
        if custom:
            self.about.setText("Enter the repository's address, as its website gives it for openSUSE. Addresses may "
                               "use $releasever for the openSUSE version.")
            for widget in (self.name_edit, self.alias_edit, self.url_edit, self.key_edit):
                widget.clear()
            self.priority_spin.setValue(99)
            self.alias_touched = False
        else:
            self.about.setText(preset["about"])
            self.name_edit.setText(preset["name"])
            self.alias_edit.setText(preset["alias"])
            self.url_edit.setText(preset["url"])
            self.key_edit.setText(preset.get("key_url", ""))
            self.priority_spin.setValue(preset["priority"])
        self._show_warning()

    def _name_edited(self, text: str) -> None:
        if self.preset() is None and not self.alias_touched:
            self.alias_edit.setText(alias_from_name(text))

    def already_added(self) -> dict | None:
        preset = self.preset()
        url = self.url_edit.text().strip().rstrip("/").lower()
        for repo in self.existing:
            repo_url = repo["url"].rstrip("/").lower()
            if (preset and preset["match"].lower() in repo_url) or (url and repo_url == url):
                return repo
        return None

    def _show_warning(self) -> None:
        repo = self.already_added()
        self.warning.setText(f"Already added as \"{repo['name']}\" ({repo['alias']})." if repo else "")

    def _check(self) -> None:
        name, alias = self.name_edit.text().strip(), self.alias_edit.text().strip()
        url = self.url_edit.text().strip()
        problem = ""
        if not name or name.startswith("-") or not name.isprintable():
            problem = "Give the repository a name."
        elif not re.match(r"^[A-Za-z0-9][A-Za-z0-9._:+@-]{0,99}$", alias):
            problem = "The alias may contain letters, digits and . _ - : + @ (no spaces)."
        elif any(r["alias"] == alias for r in self.existing):
            problem = f"A repository with the alias {alias} already exists."
        elif not re.match(r"^(https?|ftps?)://\S+$", url):
            problem = "The address must start with https:// (or http:// or ftp://)."
        if problem:
            QMessageBox.warning(self, "Add a Repository", problem)
            return
        repo = self.already_added()
        if repo:
            answer = QMessageBox.question(
                self, "Add it again?", f"This repository seems to be added already, as \"{repo['name']}\". Two "
                "copies of a repository slow down every update. Add it anyway?",
                QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.Cancel)
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.accept()

    def values(self) -> dict:
        preset = self.preset() or {}
        url = self.url_edit.text().strip()
        return {"name": self.name_edit.text().strip(), "alias": self.alias_edit.text().strip(), "url": url,
                "key_url": self.key_edit.text().strip(), "priority": self.priority_spin.value(),
                "autorefresh": self.refresh_box.isChecked(), "preset": preset.get("id"),
                "switch": bool(preset.get("switch"))}


def table(headers: list[str], stretch: int) -> QTableWidget:
    widget = QTableWidget(0, len(headers))
    widget.setHorizontalHeaderLabels(headers)
    widget.verticalHeader().setVisible(False)
    widget.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    widget.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    widget.setAlternatingRowColors(True)
    widget.horizontalHeader().setSectionResizeMode(stretch, QHeaderView.ResizeMode.Stretch)
    return widget


class RepositoriesTab(QWidget):
    """The Repositories tab: see, add, change, remove and refresh repositories. Changes run in the
    administrator helper, in the main window's log."""

    def __init__(self, window: "UpdaterWindow") -> None:
        super().__init__()
        self.window = window
        self.repos: list[dict] = []
        self.loaded = False
        self.key_dir: tempfile.TemporaryDirectory | None = None
        layout = QVBoxLayout(self)
        intro = QLabel("Where your software comes from. openSUSE's own repositories come with the system; "
                       "others, such as Packman for multimedia codecs or NVIDIA for graphics drivers, are run "
                       "by other people.")
        intro.setWordWrap(True)
        intro.setObjectName("Muted")
        layout.addWidget(intro)
        self.table = table(["Name", "Provided by", "Priority", "Enabled", "Auto-refresh", "Address"], 5)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.table.itemDoubleClicked.connect(lambda _item: self.edit())
        layout.addWidget(self.table, 1)
        self.status = QLabel()
        self.status.setObjectName("Muted")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        row = QHBoxLayout()
        self.add_button = QPushButton("Add…")
        self.add_button.clicked.connect(self.add)
        self.edit_button = QPushButton("Edit…")
        self.edit_button.setToolTip("Name, priority, on or off, automatic refresh")
        self.edit_button.clicked.connect(self.edit)
        self.remove_button = QPushButton("Remove…")
        self.remove_button.clicked.connect(self.remove)
        self.refresh_button = QPushButton("Refresh Selected")
        self.refresh_button.setToolTip("Download the selected repositories' package lists again")
        self.refresh_button.clicked.connect(self.refresh)
        self.switch_button = QPushButton("Switch Packages to It…")
        self.switch_button.setToolTip("Replace installed packages with this repository's versions "
                                      "(zypper dup --from … --allow-vendor-change), as Packman needs")
        self.switch_button.clicked.connect(lambda: self.switch())
        self.reload_button = QPushButton("Reload List")
        self.reload_button.clicked.connect(self.load)
        for button in (self.add_button, self.edit_button, self.remove_button, self.refresh_button, self.switch_button):
            row.addWidget(button)
        row.addStretch()
        row.addWidget(self.reload_button)
        layout.addLayout(row)
        self.set_enabled(True)

    # ---------------------------------------------------------------- the list

    def load(self) -> None:
        repos = list_repositories()
        self.loaded = True
        if repos is None:
            self.status.setText("Couldn't read the repositories (zypper may be busy). Press Reload List to try again.")
            return
        self.repos = sorted(repos, key=lambda r: (not r["enabled"], r["priority"], r["name"].lower()))
        self.table.setRowCount(len(self.repos))
        for i, repo in enumerate(self.repos):
            kind = repo_kind(repo["url"])
            cells = [repo["name"], kind, str(repo["priority"]), "Yes" if repo["enabled"] else "No",
                     "Yes" if repo["autorefresh"] else "No", repo["url"]]
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setToolTip(f"Alias: {repo['alias']}\n{repo['url']}"
                                + ("" if repo["gpgcheck"] else "\nSignature checks are OFF for this repository."))
                if not repo["enabled"]:
                    item.setForeground(QColor("#6b7280"))
                elif c == 1 and kind == "Third party":
                    item.setForeground(QColor("#fbbf24"))
                elif c == 1 and kind == "Community (OBS)":
                    item.setForeground(QColor("#93c5fd"))
                if c == 2:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(i, c, item)
        self.table.resizeColumnsToContents()
        self.table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        enabled = sum(r["enabled"] for r in self.repos)
        others = sum(r["enabled"] and repo_kind(r["url"]) != "openSUSE" for r in self.repos)
        unsigned = [r["name"] for r in self.repos if r["enabled"] and not r["gpgcheck"]]
        text = f"{len(self.repos)} repositories, {enabled} enabled ({others} not from openSUSE)."
        if unsigned:
            text += " Signature checks are off for: " + ", ".join(unsigned) + "."
        self.status.setText(text)
        self._selection_changed()

    def selected(self) -> list[dict]:
        rows = sorted({index.row() for index in self.table.selectionModel().selectedRows()})
        return [self.repos[r] for r in rows if r < len(self.repos)]

    def set_enabled(self, enabled: bool) -> None:
        self.idle = enabled
        self.add_button.setEnabled(enabled)
        self.reload_button.setEnabled(enabled)
        self._selection_changed()

    def _selection_changed(self) -> None:
        chosen = self.selected()
        idle = getattr(self, "idle", True)
        self.edit_button.setEnabled(idle and len(chosen) == 1)
        self.remove_button.setEnabled(idle and bool(chosen))
        self.refresh_button.setEnabled(idle and bool(chosen) and all(r["enabled"] for r in chosen))
        self.switch_button.setEnabled(idle and len(chosen) == 1 and chosen[0]["enabled"])

    def _run(self, arguments: list[str], action: str, shown: str, done: str) -> None:
        """Run a helper job in the main log; reload the list when it ends."""
        if self.window.busy():
            return

        def finished(code: int) -> None:
            self._drop_key_file()
            self.load()
            self.window.keys_tab.load()
            if code == 0:
                self.status.setText(done)
            else:
                self.status.setText(f"That didn't work (exit code {code}). The Updates tab shows what happened.")
                self.window.main_tabs.setCurrentIndex(0)

        if self.window.run_helper(arguments, action, shown):
            self.window.after_finish = finished
            self.status.setText(f"{action[0].upper()}{action[1:]}… (details on the Updates tab)")
        else:
            self._drop_key_file()

    def _drop_key_file(self) -> None:
        if self.key_dir:
            self.key_dir.cleanup()
            self.key_dir = None

    # ---------------------------------------------------------------- jobs

    def add(self) -> None:
        if self.window.busy():
            return
        dialog = RepoAddDialog(self, repo_presets(self.window.os_info, self.window.platform), self.repos)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        values = dialog.values()
        key_url = values["key_url"] or values["url"].rstrip("/") + "/repodata/repomd.xml.key"
        key_url = expand_repo_variables(key_url, self.window.os_info)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            data, problem = download_key(key_url), ""
        except (OSError, ValueError) as e:
            data, problem = b"", str(getattr(e, "reason", "") or e)
        finally:
            QApplication.restoreOverrideCursor()
        args = ["repo-add", "--alias", values["alias"], "--name", values["name"], "--url", values["url"],
                "--priority", str(values["priority"])]
        if not values["autorefresh"]:
            args.append("--no-refresh")
        shown = (f"sudo zypper addrepo --priority {values['priority']} --name {shlex.quote(values['name'])} "
                 f"{'--refresh' if values['autorefresh'] else '--no-refresh'} {values['url']} {values['alias']}")
        if data:
            key_args = self._approve_key(data, values, key_url)
            if key_args is None:
                return
            args += key_args
            if key_args:
                shown = "sudo rpmkeys --import <the key you approved> && " + shown
        else:
            answer = QMessageBox.warning(
                self, "No signing key found",
                f"Couldn't download the repository's signing key from\n{key_url}\n({problem}).\n\n"
                "Without its key, zypper refuses the repository's packages until you import the key on the "
                "Signing Keys tab. Add the repository anyway?",
                QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.Cancel)
            if answer != QMessageBox.StandardButton.Yes:
                return
        self._run(args, f"adding {values['name']}", shown, f"Added {values['name']}.")
        if values["switch"] and self.window.after_finish:
            previous = self.window.after_finish

            def then_offer(code: int) -> None:
                if previous:
                    previous(code)
                if code == 0:
                    QTimer.singleShot(0, lambda: self.switch(values["alias"], just_added=True))
            self.window.after_finish = then_offer

    def _approve_key(self, data: bytes, values: dict, key_url: str) -> list[str] | None:
        """Show the downloaded key and ask whether to trust it. Returns helper arguments ([] when rpm trusts
        the key already), or None when the user said no."""
        self._drop_key_file()
        self.key_dir = tempfile.TemporaryDirectory(prefix="chameleon-updater-key-")
        path = os.path.join(self.key_dir.name, "key.asc")
        with open(path, "wb") as f:
            f.write(data)
        keys = describe_key_file(path)
        if not keys:
            self._drop_key_file()
            QMessageBox.warning(self, "Not a signing key", f"The file at\n{key_url}\nisn't a signing key. Nothing "
                                "was changed.")
            return None
        trusted = {k["id"] for k in list_keys()}
        if all(k["fingerprint"][-8:].lower() in trusted for k in keys):
            self._drop_key_file()
            return []
        expected = KNOWN_KEYS.get(values.get("preset") or "")
        lines = []
        for k in keys:
            lines.append(f"{k['owner'] or '(no name)'}\nFingerprint: {group_fingerprint(k['fingerprint'])}\n"
                         f"Created {k['created'] or '?'}"
                         + (f", expires {k['expires']}" if k["expires"] else ", doesn't expire"))
        text = (f"\"{values['name']}\" signs its packages with this key:\n\n" + "\n\n".join(lines) + "\n\n")
        icon = QMessageBox.Icon.Question
        default = QMessageBox.StandardButton.Yes
        if expected and any(k["fingerprint"] == expected for k in keys):
            text += "This is the key this app expects for this repository.\n\n"
        elif expected:
            text += ("WARNING: this is NOT the key this app expects for this repository "
                     f"({group_fingerprint(expected)}). Someone may have changed the download, or the repository "
                     "changed its key. Don't trust it unless the repository's website shows this fingerprint.\n\n")
            icon, default = QMessageBox.Icon.Warning, QMessageBox.StandardButton.No
        else:
            text += ("Compare the fingerprint with the one on the repository's website. Trust it only if you trust "
                     "the people who run this repository: their packages will be installed with administrator "
                     "rights.\n\n")
        text += "Trust this key and add the repository?"
        box = QMessageBox(icon, "Trust this signing key?", text,
                          QMessageBox.StandardButton.No | QMessageBox.StandardButton.Yes, self)
        box.button(QMessageBox.StandardButton.Yes).setText("Trust and Add")
        box.button(QMessageBox.StandardButton.No).setText("Cancel")
        box.setDefaultButton(default)
        if box.exec() != QMessageBox.StandardButton.Yes:
            self._drop_key_file()
            return None
        args = ["--key", path]
        for k in keys:
            args += ["--fingerprint", k["fingerprint"]]
        return args

    def edit(self) -> None:
        chosen = self.selected()
        if len(chosen) != 1 or self.window.busy():
            return
        repo = chosen[0]
        dialog = RepoEditDialog(self, repo)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        changes = dialog.changes()
        if not changes:
            return
        if "--disable" in changes and repo_kind(repo["url"]) == "openSUSE":
            answer = QMessageBox.warning(
                self, "Turn off an openSUSE repository?",
                f"\"{repo['name']}\" is one of openSUSE's own repositories. Without it you may miss updates or "
                "security fixes. Turn it off anyway?",
                QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.Cancel)
            if answer != QMessageBox.StandardButton.Yes:
                return
        self._run(["repo-modify", repo["alias"]] + changes, f"changing {repo['name']}",
                  "sudo zypper modifyrepo " + shlex.join(changes) + " " + repo["alias"], f"Saved {repo['name']}.")

    def remove(self) -> None:
        chosen = self.selected()
        if not chosen or self.window.busy():
            return
        names = "\n".join(f"  {r['name']} ({r['url']})" for r in chosen)
        text = f"Remove these repositories?\n\n{names}\n\nInstalled packages stay installed, but get no more updates from them."
        if any(repo_kind(r["url"]) == "openSUSE" for r in chosen):
            text += ("\n\nOne of them is openSUSE's own repository: without it the system misses updates. To stop "
                     "using it for a while, turn it off with Edit instead.")
        answer = QMessageBox.warning(self, "Remove repositories?", text,
                                     QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Yes,
                                     QMessageBox.StandardButton.Cancel)
        if answer != QMessageBox.StandardButton.Yes:
            return
        aliases = [r["alias"] for r in chosen]
        self._run(["repo-remove"] + aliases, "removing repositories", "sudo zypper removerepo " + " ".join(aliases),
                  f"Removed {', '.join(r['name'] for r in chosen)}.")

    def refresh(self) -> None:
        chosen = self.selected()
        if not chosen or self.window.busy():
            return
        aliases = [r["alias"] for r in chosen]
        self._run(["repo-refresh", "--force"] + aliases, "refreshing repositories",
                  "sudo zypper refresh --force " + " ".join(aliases), "Refreshed.")

    def switch(self, alias: str | None = None, just_added: bool = False) -> None:
        if alias is None:
            chosen = self.selected()
            if len(chosen) != 1:
                return
            repo = chosen[0]
        else:
            repo = next((r for r in self.repos if r["alias"] == alias), None)
            if not repo:
                return
        if self.window.busy():
            return
        intro = (f"\"{repo['name']}\" was added.\n\nSwitch your installed packages to it now? " if just_added
                 else f"Switch installed packages to \"{repo['name']}\"? ")
        answer = QMessageBox.question(
            self, "Switch packages?",
            intro + "Every installed package this repository also offers is replaced by its version, even when "
            "that version comes from another vendor. For Packman this is what makes the full codecs work.\n\n"
            f"Command: sudo zypper dup --from {repo['alias']} --allow-vendor-change\n\n"
            "You see the result on the Updates tab. Save your work first.",
            QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Yes,
            QMessageBox.StandardButton.Yes if just_added else QMessageBox.StandardButton.Cancel)
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.window.main_tabs.setCurrentIndex(0)
        self.window.start_switch(repo["alias"])


class KeysTab(QWidget):
    """The Signing Keys tab: the keys rpm trusts to check packages; import and remove them."""

    def __init__(self, window: "UpdaterWindow") -> None:
        super().__init__()
        self.window = window
        self.keys: list[dict] = []
        self.loaded = False
        self.key_dir: tempfile.TemporaryDirectory | None = None
        self.idle = True
        layout = QVBoxLayout(self)
        intro = QLabel("Every package is signed. zypper installs packages only when a key in this list made the "
                       "signature, so each key here is someone you trust to install software on this computer.")
        intro.setWordWrap(True)
        intro.setObjectName("Muted")
        layout.addWidget(intro)
        self.table = table(["Owner", "Key ID", "Created", ""], 0)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        layout.addWidget(self.table, 1)
        self.status = QLabel()
        self.status.setObjectName("Muted")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        row = QHBoxLayout()
        self.file_button = QPushButton("Import from File…")
        self.file_button.clicked.connect(self.import_file)
        self.url_button = QPushButton("Import from Web Address…")
        self.url_button.clicked.connect(self.import_url)
        self.remove_button = QPushButton("Remove…")
        self.remove_button.clicked.connect(self.remove)
        self.reload_button = QPushButton("Reload List")
        self.reload_button.clicked.connect(self.load)
        for button in (self.file_button, self.url_button, self.remove_button):
            row.addWidget(button)
        row.addStretch()
        row.addWidget(self.reload_button)
        layout.addLayout(row)
        self._selection_changed()

    def load(self) -> None:
        self.loaded = True
        self.keys = sorted(list_keys(), key=lambda k: (not key_is_openSUSE(k["owner"]), k["owner"].lower()))
        self.table.setRowCount(len(self.keys))
        for i, key in enumerate(self.keys):
            system = key_is_openSUSE(key["owner"])
            cells = [key["owner"], key["id"], key["created"], "openSUSE / SUSE" if system else ""]
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setToolTip(key["package"])
                if system:
                    item.setForeground(QColor("#9ca3af"))
                self.table.setItem(i, c, item)
        self.table.resizeColumnsToContents()
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        others = sum(not key_is_openSUSE(k["owner"]) for k in self.keys)
        self.status.setText(f"{len(self.keys)} trusted keys, {others} not from openSUSE or SUSE.")
        self._selection_changed()

    def selected(self) -> list[dict]:
        rows = sorted({index.row() for index in self.table.selectionModel().selectedRows()})
        return [self.keys[r] for r in rows if r < len(self.keys)]

    def set_enabled(self, enabled: bool) -> None:
        self.idle = enabled
        for button in (self.file_button, self.url_button, self.reload_button):
            button.setEnabled(enabled)
        self._selection_changed()

    def _selection_changed(self) -> None:
        self.remove_button.setEnabled(self.idle and bool(self.selected()))

    def _drop_key_file(self) -> None:
        if self.key_dir:
            self.key_dir.cleanup()
            self.key_dir = None

    def _run(self, arguments: list[str], action: str, shown: str, done: str) -> None:
        def finished(code: int) -> None:
            self._drop_key_file()
            self.load()
            if code == 0:
                self.status.setText(done)
            else:
                self.status.setText(f"That didn't work (exit code {code}). The Updates tab shows what happened.")
                self.window.main_tabs.setCurrentIndex(0)

        if self.window.run_helper(arguments, action, shown):
            self.window.after_finish = finished
        else:
            self._drop_key_file()

    def import_file(self) -> None:
        if self.window.busy():
            return
        path, _ = QFileDialog.getOpenFileName(self, "Import a Signing Key", str(Path.home()),
                                              "Key files (*.asc *.key *.pub *.gpg);;All files (*)")
        if not path:
            return
        try:
            if os.path.getsize(path) > MAX_KEY_SIZE:
                raise ValueError("the file is too big to be a signing key")
            data = Path(path).read_bytes()
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, "Import a Signing Key", f"Couldn't read {path}: {e}")
            return
        self._import(data, Path(path).name)

    def import_url(self) -> None:
        if self.window.busy():
            return
        url, ok = QInputDialog.getText(self, "Import a Signing Key", "The key's web address (https://…):")
        url = url.strip()
        if not ok or not url:
            return
        if not re.match(r"^https?://\S+$", url):
            QMessageBox.warning(self, "Import a Signing Key", "The address must start with https://.")
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            data, problem = download_key(url), ""
        except (OSError, ValueError) as e:
            data, problem = b"", str(getattr(e, "reason", "") or e)
        finally:
            QApplication.restoreOverrideCursor()
        if not data:
            QMessageBox.warning(self, "Import a Signing Key", f"Couldn't download {url}: {problem}")
            return
        self._import(data, url)

    def _import(self, data: bytes, source: str) -> None:
        self._drop_key_file()
        self.key_dir = tempfile.TemporaryDirectory(prefix="chameleon-updater-key-")
        path = os.path.join(self.key_dir.name, "key.asc")
        with open(path, "wb") as f:
            f.write(data)
        keys = describe_key_file(path)
        if not keys:
            self._drop_key_file()
            QMessageBox.warning(self, "Not a signing key", f"{source} isn't a signing key. Nothing was changed.")
            return
        trusted = {k["id"] for k in self.keys or list_keys()}
        new = [k for k in keys if k["fingerprint"][-8:].lower() not in trusted]
        if not new:
            self._drop_key_file()
            QMessageBox.information(self, "Already trusted", "This key is in the list already.")
            return
        lines = [f"{k['owner'] or '(no name)'}\nFingerprint: {group_fingerprint(k['fingerprint'])}\nCreated "
                 f"{k['created'] or '?'}" + (f", expires {k['expires']}" if k["expires"] else ", doesn't expire")
                 for k in keys]
        box = QMessageBox(QMessageBox.Icon.Question, "Trust this signing key?",
                          f"{source} holds:\n\n" + "\n\n".join(lines) + "\n\nCompare the fingerprint with the one "
                          "its owner publishes. Packages signed with a trusted key are installed without "
                          "questions.\n\nTrust this key?",
                          QMessageBox.StandardButton.No | QMessageBox.StandardButton.Yes, self)
        box.button(QMessageBox.StandardButton.Yes).setText("Trust")
        box.button(QMessageBox.StandardButton.No).setText("Cancel")
        if box.exec() != QMessageBox.StandardButton.Yes:
            self._drop_key_file()
            return
        args = ["key-import", path]
        for k in keys:
            args += ["--fingerprint", k["fingerprint"]]
        self._run(args, "importing a signing key", "sudo rpmkeys --import " + shlex.quote(source),
                  f"Imported the key of {keys[0]['owner'] or 'this key'}.")

    def remove(self) -> None:
        chosen = self.selected()
        if not chosen or self.window.busy():
            return
        names = "\n".join(f"  {k['owner']} ({k['id']})" for k in chosen)
        text = (f"Stop trusting these keys?\n\n{names}\n\nPackages signed with them can no longer be installed or "
                "updated, and repositories signed with them stop refreshing, until you import the key again.")
        icon = QMessageBox.Icon.Question
        if any(key_is_openSUSE(k["owner"]) for k in chosen):
            text += ("\n\nWARNING: one of them is an openSUSE or SUSE key. Without it, openSUSE's own updates "
                     "can't be installed.")
            icon = QMessageBox.Icon.Warning
        box = QMessageBox(icon, "Remove signing keys?", text,
                          QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Yes, self)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        if box.exec() != QMessageBox.StandardButton.Yes:
            return
        packages = [k["package"] for k in chosen]
        self._run(["key-remove"] + packages, "removing signing keys", "sudo rpm -e " + " ".join(packages),
                  "Removed.")


class UpdaterWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.process: QProcess | None = None
        self.action_name = ""
        self.pending_upgrade = False
        self.after_success = None       # called once when the running command succeeds
        self.after_finish = None        # called once with the exit code when the running command ends
        self.upgrade_from: str | None = None    # "Switch Packages to It": zypper dup --from this repository
        self.interactive = False        # the running zypper reads answers from us (not --non-interactive)
        self.prompt_pending = False     # a question of zypper's is being answered
        self.solver_answers: list[tuple[str, str]] = []   # (problem, solution text) chosen before the rerun
        self.updates_available: bool | None = None   # from the last check; None = not known
        self.tray: QSystemTrayIcon | None = None
        self.quitting = False
        self.told_about_tray = False
        self.last_notified = (0, 0)     # (system, Flatpak) updates the last notification was about
        self.system_count: int | None = None
        self.system_stale = False
        self.flatpak_count: int | None = None
        self.flatpak_available: bool | None = None
        self.flatpak_output_start = 0
        self.flatpak_steps: list[tuple[str, list[str], str]] = []
        self.duplicate_probe: QProcess | None = None
        self.duplicates_reported: set[str] = set()     # leftover entries already shown this session
        self.check_timer = QTimer(self)
        self.check_timer.timeout.connect(self.background_check)
        self.os_info = read_os_release()
        self.platform, self.app_name, self.system_name, self.system_version = detect_platform(self.os_info)

        self.setWindowTitle(f"{self.app_name} {VERSION}")
        self.setMinimumSize(820, 600)
        icon = Path(__file__).with_name("tumbleweed-updater.svg")
        self.app_icon = QIcon(str(icon)) if icon.exists() else QIcon.fromTheme("system-software-update")
        self.setWindowIcon(self.app_icon)

        self._build_ui()
        self._apply_style()
        self._check_platform()
        self.apply_tray_settings()
        self._watch_own_files()

    # ------------------------------------------------------------------ a new version installed

    def _watch_own_files(self) -> None:
        """Notice when a package update (from this app or from a terminal) replaces this app's files: then
        close and start the new version, once nothing is running."""
        self.own_file = Path(__file__).resolve()
        self.own_stamp = self._file_stamp()
        self.restart_asked = False
        self.own_watcher = QFileSystemWatcher([str(self.own_file.parent)], self)
        self.restart_timer = QTimer(self)
        self.restart_timer.setSingleShot(True)
        self.restart_timer.setInterval(5000)    # let rpm finish writing all files first
        self.restart_timer.timeout.connect(self.restart_if_replaced)
        self.own_watcher.directoryChanged.connect(lambda _path: self.restart_timer.start())

    def _file_stamp(self) -> tuple[int, int] | None:
        try:
            info = self.own_file.stat()
            return info.st_ino, info.st_mtime_ns
        except OSError:
            return None

    def _installed_version(self) -> str:
        try:
            match = re.search(r'^VERSION = "([^"]+)"', self.own_file.read_text(encoding="utf-8"), re.MULTILINE)
            return match.group(1) if match else ""
        except OSError:
            return ""

    def restart_if_replaced(self) -> None:
        stamp = self._file_stamp()
        if stamp is None or stamp == self.own_stamp or self.restart_asked:
            return      # unchanged, or being replaced right now (the timer fires again), or already asked
        if self.process and self.process.state() != QProcess.ProcessState.NotRunning:
            return      # called again when the running operation's checks are finished
        new_version = self._installed_version() or "a new version"
        if self.isVisible() and self.output.toPlainText().strip():
            # keep the user's update details on screen until they choose
            self.restart_asked = True
            self._append(f"\n{self.app_name} itself was updated to {new_version}.\n")
            answer = QMessageBox.question(
                self, "Restart Chameleon Updater?",
                f"{self.app_name} itself was updated to {new_version}. Close this version and start the new one "
                "now?\n\nThe update details shown now will be cleared.",
                QMessageBox.StandardButton.No | QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.Yes)
            if answer != QMessageBox.StandardButton.Yes:
                self._append("Close and open the updater again to use the new version.\n")
                return
        self.restart_into_new_version()

    def restart_into_new_version(self) -> None:
        launcher = shutil.which("tumbleweed-updater")
        program, arguments = (launcher, []) if launcher else (sys.executable, [str(self.own_file)])
        # the window open: open it again (with a fresh check); only in the tray: start in the tray again
        arguments += [] if self.isVisible() else ["--tray", "--restart"]
        server = getattr(self, "copy_server", None)
        if server:
            server.close()      # so the new copy doesn't hand over to this one
        if QProcess.startDetached(program, arguments)[0]:
            self.quit_app()
        elif server:
            server.listen(f"tumbleweed-updater-{os.getuid()}")

    # ------------------------------------------------------------------ system tray

    def tray_wanted(self) -> bool:
        return setting_bool("tray/enabled", False) and QSystemTrayIcon.isSystemTrayAvailable()

    def apply_tray_settings(self) -> None:
        """Create or remove the tray icon and the periodic check, as the preferences say."""
        app = QApplication.instance()
        if self.tray_wanted():
            if self.tray is None:
                self.tray = QSystemTrayIcon(self.app_icon, self)
                menu = QMenu(self)
                menu.addAction("Open " + self.app_name, self.bring_to_front)
                menu.addAction("Check for Updates", self.background_check)
                menu.addSeparator()
                menu.addAction("Quit", self.quit_app)
                self.tray.setContextMenu(menu)
                self.tray.activated.connect(self._tray_activated)
                self.tray.messageClicked.connect(self.bring_to_front)
                self._update_tray_tooltip()
                self.tray.show()
            self.check_timer.start(setting_int("tray/interval_hours", 6, 1, 24) * 3600 * 1000)
            if app:
                app.setQuitOnLastWindowClosed(False)
        else:
            self.check_timer.stop()
            if self.tray is not None:
                self.tray.hide()
                self.tray.deleteLater()
                self.tray = None
            if app:
                app.setQuitOnLastWindowClosed(True)
        set_autostart(self.tray_wanted() and setting_bool("tray/autostart", False))

    def _tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            if self.isVisible() and not self.isMinimized():
                self.hide()
            else:
                self.bring_to_front()

    def _update_tray_tooltip(self) -> None:
        if not self.tray:
            return
        parts = []
        if self.system_count:
            parts.append(f"{self.system_count} system update{'s' if self.system_count != 1 else ''}")
        if flatpak_wanted() and self.flatpak_count:
            parts.append(f"{self.flatpak_count} Flatpak update{'s' if self.flatpak_count != 1 else ''}")
        if parts:
            text = " and ".join(parts) + " available"
        elif self.system_count == 0 and (self.flatpak_count == 0 or not flatpak_wanted()):
            text = "Everything is up to date"
        else:
            text = "Updates not checked yet"
        self.tray.setToolTip(f"{self.app_name}: {text}")

    def bring_to_front(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def background_check(self) -> None:
        if self.process and self.process.state() != QProcess.ProcessState.NotRunning:
            return                          # something is running; the next timer round checks again
        self.check_updates()

    def _notify(self, system: int, flatpak: int) -> None:
        """A desktop notification when there are more updates than last time: not on every check."""
        previous = self.last_notified
        if system <= previous[0] and flatpak <= previous[1]:
            self.last_notified = (system, flatpak)      # fewer (some installed) or the same: no new notification
            return
        if not self.tray or not setting_bool("tray/notify", True):
            return
        if self.isVisible() and self.isActiveWindow():
            self.last_notified = (system, flatpak)      # the window shows it already
            return
        self.last_notified = (system, flatpak)
        parts = []
        if system:
            parts.append(f"{system} system update{'s' if system != 1 else ''}")
        if flatpak:
            parts.append(f"{flatpak} Flatpak update{'s' if flatpak != 1 else ''}")
        verb = "is" if system + flatpak == 1 else "are"
        self.tray.showMessage("Updates available", f"{' and '.join(parts)} {verb} available. Click to open {self.app_name}.",
                              self.app_icon, 15000)

    def busy_with_system_change(self) -> bool:
        """Installing updates, refreshing or changing a preference (a check can simply be stopped)."""
        return bool(self.process and self.process.state() != QProcess.ProcessState.NotRunning
                    and self.action_name not in ("checking", "checking-flatpak"))

    def quit_app(self) -> None:
        if self.process and self.process.state() != QProcess.ProcessState.NotRunning and not self.busy_with_system_change():
            self.process.kill()                 # only a check: stop it
            self.process.waitForFinished(2000)
        if self.process and self.process.state() != QProcess.ProcessState.NotRunning:
            self.bring_to_front()
            QMessageBox.information(self, self.app_name, "An update operation is still running. Wait until it has finished.")
            return
        self.quitting = True
        QApplication.instance().quit()

    def _build_menu(self) -> None:
        settings_menu = self.menuBar().addMenu("&Settings")
        preferences = QAction("&Preferences…", self)
        preferences.setShortcut(QKeySequence.StandardKey.Preferences)
        preferences.triggered.connect(self.show_preferences)
        settings_menu.addAction(preferences)
        space = QAction("&Disk Space && Snapshots…", self)
        space.triggered.connect(lambda: self.show_space_dialog())
        settings_menu.addAction(space)

    def _build_ui(self) -> None:
        self._build_menu()
        root = QWidget()
        layout = QVBoxLayout(root)
        layout.setContentsMargins(20, 10, 20, 12)
        layout.setSpacing(8)

        title_row = QHBoxLayout()
        title_group = QVBoxLayout()
        title = QLabel(self.app_name)
        title.setObjectName("Title")
        if self.platform == "tumbleweed":
            subtitle_text = "A clear, focused way to run your Tumbleweed distribution upgrade"
        elif self.platform == "leap":
            subtitle_text = "A clear, focused way to install updates on openSUSE Leap"
        else:
            subtitle_text = "A graphical updater for openSUSE Leap and Tumbleweed"
        subtitle = QLabel(subtitle_text)
        subtitle.setObjectName("Subtitle")
        title_group.addWidget(title)
        title_group.addWidget(subtitle)
        title_row.addLayout(title_group)
        title_row.addStretch()
        self.status_badge = QLabel("READY")
        self.status_badge.setObjectName("Badge")
        self.status_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title_row.addWidget(self.status_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(title_row)

        info_card = QFrame()
        info_card.setObjectName("Card")
        info_layout = QHBoxLayout(info_card)
        info_layout.setContentsMargins(12, 6, 12, 6)
        info_layout.setSpacing(12)
        self.system_label = QLabel(
            f"<b>System</b><br>{html.escape(self.system_name)}"
            f" <span style='color:#9ca3af'>{html.escape(self.system_version)}</span>"
        )
        self.last_check_label = QLabel("<b>Last checked</b><br>Not checked yet")
        self.update_count_label = QLabel("<b>Updates</b><br>Unknown")
        self.drive_label = QLabel()
        self.drive_label.setToolTip("Free space on the drive the system is installed on. "
                                    "Settings > Disk Space & Snapshots helps free some up.")
        self._show_drive_space()
        for widget in (self.system_label, self.last_check_label, self.update_count_label, self.drive_label):
            widget.setTextFormat(Qt.TextFormat.RichText)
            widget.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            info_layout.addWidget(widget, 1)
        layout.addWidget(info_card)

        self.main_tabs = QTabWidget()
        updates_page = QWidget()
        updates_layout = QVBoxLayout(updates_page)
        updates_layout.setContentsMargins(10, 8, 10, 8)
        updates_layout.setSpacing(8)
        self.main_tabs.addTab(updates_page, "Updates")
        self.repos_tab = RepositoriesTab(self)
        self.keys_tab = KeysTab(self)
        self.main_tabs.addTab(self.repos_tab, "Repositories")
        self.main_tabs.addTab(self.keys_tab, "Signing Keys")
        self.main_tabs.currentChanged.connect(self._tab_shown)
        layout.addWidget(self.main_tabs, 1)
        outer_layout, layout = layout, updates_layout

        controls = QHBoxLayout()
        self.check_button = QPushButton("Check for Updates")
        self.check_button.clicked.connect(self.check_updates)
        self.refresh_button = QPushButton("Refresh Repositories")
        self.refresh_button.clicked.connect(self.refresh_repositories)
        self.upgrade_button = QPushButton("Install Updates")
        self.upgrade_button.setObjectName("PrimaryButton")
        self.upgrade_button.clicked.connect(self.confirm_upgrade)
        controls.addWidget(self.check_button)
        controls.addWidget(self.refresh_button)
        controls.addStretch()
        controls.addWidget(self.upgrade_button)
        self.flatpak_button = QPushButton("Update Flatpak Apps")
        self.flatpak_button.setObjectName("PrimaryButton")
        self.flatpak_button.clicked.connect(self.confirm_flatpak_update)
        self.flatpak_button.setVisible(flatpak_wanted())
        controls.addWidget(self.flatpak_button)
        layout.addLayout(controls)

        options = QHBoxLayout()
        output_label = QLabel("Update details")
        output_label.setObjectName("SectionLabel")
        options.addWidget(output_label)
        options.addStretch()
        self.license_checkbox = QCheckBox("Automatically accept package license agreements")
        self.license_checkbox.setToolTip(
            "Adds --auto-agree-with-licenses. Leave this off if you want zypper to stop when a new license requires review."
        )
        options.addWidget(self.license_checkbox)
        layout.addLayout(options)

        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        mono = QFont("monospace")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        self.output.setFont(mono)
        self.output.setPlaceholderText("Update information will appear here.")
        layout.addWidget(self.output, 1)
        layout = outer_layout

        self.progress = QProgressBar()
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(5)
        layout.addWidget(self.progress)

        footer = QHBoxLayout()
        self.command_label = QLabel("Command: zypper list-updates")
        self.command_label.setObjectName("Muted")
        self.version_label = QLabel(f"Updater Version {VERSION}")
        self.version_label.setObjectName("Muted")
        self.changelog_button = QPushButton("Change Log")
        self.changelog_button.clicked.connect(self.show_changelog)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self.cancel_process)
        footer.addWidget(self.command_label)
        footer.addStretch()
        footer.addWidget(self.changelog_button)
        footer.addWidget(self.version_label)
        footer.addWidget(self.cancel_button)
        layout.addLayout(footer)

        self.setCentralWidget(root)

    def _tab_shown(self, index: int) -> None:
        """The Repositories and Signing Keys lists are read the first time their tab is opened."""
        page = self.main_tabs.widget(index)
        if page in (self.repos_tab, self.keys_tab) and not page.loaded and not self.busy(quiet=True):
            page.load()

    def busy(self, quiet: bool = False) -> bool:
        """True (and says so, unless quiet) while a command runs: zypper allows one at a time."""
        if self.process and self.process.state() != QProcess.ProcessState.NotRunning:
            if not quiet:
                QMessageBox.information(self, self.app_name, "Wait until the running operation has finished.")
            return True
        return False

    def start_switch(self, alias: str) -> None:
        """Replace installed packages with one repository's versions (zypper dup --from ALIAS
        --allow-vendor-change), through the same steps as an update: space check, licenses, problems."""
        self.upgrade_from = alias
        self._start_upgrade()

    def _apply_style(self) -> None:
        self.setStyleSheet(
            """
            QMainWindow, QWidget { background: #111827; color: #e5e7eb; }
            QLabel#Title { font-size: 28px; font-weight: 700; color: #f9fafb; }
            QLabel#Subtitle, QLabel#Muted { color: #9ca3af; }
            QLabel#SectionLabel { font-size: 16px; font-weight: 600; }
            QLabel#Badge {
                background: #064e3b; color: #6ee7b7; border-radius: 12px;
                padding: 6px 14px; font-weight: 700;
            }
            QFrame#Card {
                background: #1f2937; border: 1px solid #374151;
                border-radius: 10px; padding: 0px;
            }
            QFrame#Card QLabel { background: transparent; }
            QPushButton {
                background: #374151; border: 1px solid #4b5563; border-radius: 7px;
                padding: 9px 16px; color: #f9fafb;
            }
            QPushButton:hover { background: #4b5563; }
            QPushButton:disabled { color: #6b7280; background: #1f2937; }
            QPushButton#PrimaryButton {
                background: #0d9488; border-color: #14b8a6; font-weight: 700;
            }
            QPushButton#PrimaryButton:hover { background: #0f766e; }
            QPushButton#PrimaryButton:disabled {
                background: #1f2937; border-color: #374151; color: #6b7280; font-weight: 400;
            }
            QPlainTextEdit {
                background: #030712; border: 1px solid #374151; border-radius: 8px;
                padding: 10px; color: #d1fae5; selection-background-color: #0f766e;
            }
            QProgressBar { border: 0; background: #1f2937; height: 5px; }
            QProgressBar::chunk { background: #14b8a6; }
            QCheckBox { color: #d1d5db; spacing: 8px; }
            QMenuBar { background: #111827; color: #e5e7eb; }
            QMenuBar::item:selected, QMenu::item:selected { background: #374151; }
            QMenu { background: #1f2937; color: #e5e7eb; border: 1px solid #374151; }
            QDialog { background: #111827; }
            QTabWidget::pane { border: 1px solid #374151; border-radius: 8px; top: -1px; }
            QTabBar::tab {
                background: #1f2937; color: #9ca3af; border: 1px solid #374151; border-bottom: 0;
                padding: 7px 16px; margin-right: 2px; border-top-left-radius: 7px; border-top-right-radius: 7px;
            }
            QTabBar::tab:selected { background: #111827; color: #f9fafb; font-weight: 600; }
            QTableWidget {
                background: #030712; alternate-background-color: #0b1220; border: 1px solid #374151;
                gridline-color: #1f2937; selection-background-color: #0f766e;
            }
            QHeaderView::section { background: #1f2937; color: #d1d5db; border: 0; padding: 5px; }
            QLineEdit, QSpinBox, QComboBox {
                background: #030712; border: 1px solid #4b5563; border-radius: 5px; padding: 4px; color: #f9fafb;
            }
            """
        )

    def _check_platform(self) -> None:
        if self.platform == "unsupported":
            self._append("WARNING: This app supports openSUSE Leap and openSUSE Tumbleweed.\n")
            self.upgrade_button.setEnabled(False)
        if not shutil.which("zypper"):
            self._append("ERROR: zypper was not found.\n")
            self._set_buttons(False)

    def _append(self, text: str) -> None:
        clean = MORE_PROMPT.sub("", ANSI_ESCAPE.sub("", text)).replace("\r", "")
        if not clean:
            return
        self.output.moveCursor(QTextCursor.MoveOperation.End)
        self.output.insertPlainText(clean)
        self.output.moveCursor(QTextCursor.MoveOperation.End)

    def _set_busy(self, busy: bool, label: str = "") -> None:
        self._set_buttons(not busy)
        # Never offer to interrupt an active package installation. Killing the
        # authentication wrapper does not guarantee that rpm has stopped.
        self.cancel_button.setEnabled(busy and self.action_name != "upgrading")
        if busy:
            self.progress.setRange(0, 0)
            self.status_badge.setText(label.upper())
            self.status_badge.setStyleSheet("background:#78350f;color:#fde68a;")
        else:
            self.progress.setRange(0, 1)
            self.progress.setValue(1)

    def _set_buttons(self, enabled: bool) -> None:
        self.repos_tab.set_enabled(enabled)
        self.keys_tab.set_enabled(enabled)
        self.check_button.setEnabled(enabled)
        self.refresh_button.setEnabled(enabled)
        self.upgrade_button.setEnabled(
            enabled and self.platform in {"leap", "tumbleweed"} and self.updates_available is not False
        )
        self.flatpak_button.setVisible(flatpak_wanted())
        self.flatpak_button.setEnabled(enabled and flatpak_wanted() and self.flatpak_available is not False)

    def _show_update_state(self, count: int | None, stale: bool) -> None:
        """The Install button after a check: no updates (greyed out) or how many there are."""
        if count is None or stale:
            self.updates_available = None          # unknown, or the list may miss updates: leave it usable
            self.upgrade_button.setText("Install Updates")
        elif count == 0:
            self.updates_available = False
            self.upgrade_button.setText("No Updates Available")
        else:
            self.updates_available = True
            self.upgrade_button.setText(f"Install Updates ({count})")
        self._update_tray_tooltip()
        self._set_buttons(not (self.process and self.process.state() != QProcess.ProcessState.NotRunning))

    def _run(self, program: str, arguments: list[str], action: str, display_command: str, clear: bool = True,
             interactive: bool = False) -> None:
        if self.process and self.process.state() != QProcess.ProcessState.NotRunning:
            return
        self.action_name = action
        self.interactive, self.prompt_pending = interactive, False
        if clear:
            self.output.clear()
        else:
            self._append("\n")
        self._append(f"$ {display_command}\n\n")
        self.command_label.setText(f"Command: {display_command}")
        self._set_busy(True, action.replace("-", " "))

        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.process.readyReadStandardOutput.connect(self._read_output)
        self.process.finished.connect(self._process_finished)
        self.process.errorOccurred.connect(self._process_error)
        if interactive:
            # zypper reads answers only from a terminal (from a pipe it gets "bad stream or EOF"): script(1)
            # runs it in a pseudo-terminal and passes on what we write. TERM=dumb keeps zypper's output plain
            # lines, without colours or progress bars redrawn in place.
            environment = QProcessEnvironment.systemEnvironment()
            environment.insert("TERM", "dumb")
            self.process.setProcessEnvironment(environment)
            # The terminal is made very tall: zypper shows license texts with "more", which then prints them in
            # full and quits instead of stopping at "--More--" for a key press nobody can give.
            arguments = ["-qfec", "stty rows 10000 cols 160 2>/dev/null; exec " + shlex.join([program] + arguments),
                         "/dev/null"]
            program = "/usr/bin/script"
        self.process.start(program, arguments)

    def _read_output(self) -> None:
        if self.process:
            data = bytes(self.process.readAllStandardOutput()).decode("utf-8", errors="replace")
            if self.interactive and MORE_PROMPT.search(data):
                self.process.write(b" ")     # zypper's pager ("more") waits for a key: show the next page
            self._append(data)
            if self.interactive and not self.prompt_pending and data and not data.endswith("\n"):
                self._check_prompt()

    def _check_prompt(self) -> None:
        """zypper prints a question without a newline and waits: answer it on its standard input."""
        text = ANSI_ESCAPE.sub("", self.output.toPlainText())
        last = text.rsplit("\n", 1)[-1]
        match = PROMPT_LINE.search(last)
        if not match:
            return
        self.prompt_pending = True
        if SOLVER_QUESTION in last:
            QTimer.singleShot(0, lambda: self._answer_solver(text))
        elif last.lstrip().startswith("Continue?") and match.group("default") == "y":
            self._answer("y")       # the summary's "Continue? [y/n/v/...]": Install Updates already said yes
        else:
            QTimer.singleShot(0, lambda: self._answer_other(text, last, match))

    def _answer(self, answer: str) -> None:
        if self.process and self.process.state() != QProcess.ProcessState.NotRunning:
            self.process.write((answer + "\n").encode())     # the terminal echoes it into the output
        self.prompt_pending = False

    def _answer_solver(self, text: str) -> None:
        problem = solver_problem(text)
        if not problem:
            self._answer("c")
            return
        for chosen_problem, chosen_text in self.solver_answers:
            if same_text(chosen_problem, problem["problem"]):
                for number, solution in problem["solutions"]:
                    if same_text(solution, chosen_text):
                        self._answer(number)
                        return
        dialog = SolutionDialog(self, problem, waiting=True)
        dialog.exec()
        choice = dialog.choice()
        self._answer(choice[0] if choice else "c")

    def _answer_other(self, text: str, question: str, match: re.Match) -> None:
        """A question this app doesn't know: show it and let the user answer."""
        context = "\n".join(text.splitlines()[-12:-1])
        options = [option for option in match.group("options").split("/") if option and "?" not in option]
        answer, ok = QInputDialog.getText(
            self, "zypper asks",
            f"{context}\n\n{question.strip()}\n\nAnswer (one of: {', '.join(options)}):",
            text=match.group("default"))
        if ok and answer.strip():
            self._answer(answer.strip())
            return
        for safe in ("c", "n", "no", "a"):      # closed the dialog: cancel, say no or abort
            if safe in options:
                self._answer(safe)
                return
        self.prompt_pending = False
        if self.process:
            self.process.terminate()

    def _process_error(self, error: QProcess.ProcessError) -> None:
        if error == QProcess.ProcessError.FailedToStart:
            self._append("\nCould not start the command. Make sure zypper and pkexec are installed.\n")

    def _process_finished(self, exit_code: int, _status: QProcess.ExitStatus) -> None:
        self._read_output()
        self._set_busy(False)
        self._show_drive_space()
        if self.after_finish:
            finish, self.after_finish = self.after_finish, None
            QTimer.singleShot(0, lambda: finish(exit_code))
        if self.action_name == "upgrading" and exit_code in (0, 102, 103):
            self.upgrade_from = None        # a switch is done; the next update is a normal one
        now = datetime.now().strftime("%b %d, %Y at %I:%M %p")

        # zypper uses informational success codes in addition to zero:
        # 100 = updates available, 102 = reboot suggested, 103 = restart suggested.
        successful_codes = {0, 100, 102, 103}
        if exit_code in successful_codes:
            self.status_badge.setText("COMPLETE")
            self.status_badge.setStyleSheet("background:#064e3b;color:#6ee7b7;")
            self._append(f"\nCompleted successfully at {now}.\n")
            if self.action_name == "checking":
                text = self.output.toPlainText()
                count = count_table_rows(text)
                stale = stale_repositories(text)
                if stale:
                    self._append(
                        f"\n{len(stale)} repositories are out of date, so this list may miss updates. "
                        "Press Refresh Repositories to update them; the check runs again afterwards.\n"
                    )
                self.system_count, self.system_stale = count, bool(stale)
                self._show_update_state(count, bool(stale))
                self.last_check_label.setText(f"<b>Last checked</b><br>{now}")
                if self.platform == "tumbleweed" and count:
                    self._append(
                        "On Tumbleweed, Install Updates runs zypper dup, which can also remove or replace packages "
                        "that this list doesn't show.\n"
                    )
            if exit_code == 102:
                self._append("A system reboot is recommended to finish applying updates.\n")
            elif exit_code == 103:
                self._append("Some running applications or services should be restarted.\n")
            if self.after_success:
                callback, self.after_success = self.after_success, None
                callback()
            if self.action_name == "checking-flatpak":
                text = self.output.toPlainText()[self.flatpak_output_start:]
                self.flatpak_count = count_flatpak_updates(text)
                if self.flatpak_count:
                    self._append(f"{self.flatpak_count} Flatpak apps and runtimes can be updated.\n")
                self._finish_check()
            if self.action_name == "checking":
                self.process = None
                if flatpak_wanted():
                    QTimer.singleShot(0, self.check_flatpak)
                else:
                    self._finish_check()
                return
            if self.action_name == "updating-flatpak" and self.flatpak_steps:
                self.process = None
                QTimer.singleShot(0, self._next_flatpak_step)
                return
            if self.action_name in ("refreshing", "upgrading", "updating-flatpak"):
                self.process = None
                QTimer.singleShot(0, self._check_after_change)
                return
        else:
            self.after_success = None
            self.flatpak_steps = []
            if self.action_name == "checking":
                self.system_count, self.system_stale = None, False
                self._show_update_state(None, False)     # the check failed: don't claim there are no updates
                self._finish_check()
            elif self.action_name == "checking-flatpak":
                self.flatpak_count = None
                self._finish_check()
            elif self.action_name == "upgrading" and exit_code == NOT_ENOUGH_SPACE \
                    and space_marker(self.output.toPlainText()):
                QTimer.singleShot(0, self._offer_space)
            elif self.action_name == "upgrading" and needs_license(self.output.toPlainText()):
                QTimer.singleShot(0, self._offer_license_retry)
            elif self.action_name == "upgrading" and cuda_driver_conflict(self.output.toPlainText()):
                QTimer.singleShot(0, self._offer_cuda_lock)
            elif self.action_name == "upgrading" and not self.interactive and needs_solution(self.output.toPlainText()):
                QTimer.singleShot(0, self._offer_solutions)
            self.status_badge.setText("ATTENTION")
            self.status_badge.setStyleSheet("background:#7f1d1d;color:#fecaca;")
            self._append(f"\nCommand ended with exit code {exit_code}. Review the details above.\n")
        self.process = None

    def show_preferences(self) -> None:
        if self.process and self.process.state() != QProcess.ProcessState.NotRunning:
            QMessageBox.information(self, self.app_name, "Wait until the running operation has finished.")
            return
        state = packagekit_state()
        discover_off = state == "masked"
        flatpak_first = discover_prefers_flatpak()
        dialog = PreferencesDialog(self, discover_off, state != "absent", flatpak_first,
                                   discover_flatpak_available())
        dialog.space_button.clicked.connect(lambda: self.show_space_dialog(dialog))
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        store = settings()
        store.setValue("tray/enabled", dialog.tray_checkbox.isChecked())
        store.setValue("tray/autostart", dialog.autostart_checkbox.isChecked())
        store.setValue("tray/notify", dialog.notify_checkbox.isChecked())
        store.setValue("tray/interval_hours", dialog.interval_spin.value())
        store.setValue("flatpak/enabled", dialog.flatpak_checkbox.isChecked())
        store.sync()
        self.apply_tray_settings()
        if self.system_count is not None:
            self._finish_check()
        else:
            self._set_buttons(True)
        if dialog.flathub_checkbox.isEnabled() and dialog.flathub_checkbox.isChecked() != flatpak_first:
            self._append(set_discover_prefers_flatpak(dialog.flathub_checkbox.isChecked()) + "\n")
        want_off = dialog.discover_checkbox.isChecked()
        if want_off == discover_off:
            if want_off and not notifier_hidden():      # PackageKit off already; make sure the pop-ups are too
                self._append(set_notifier_hidden(True) + "\n")
            return
        if not shutil.which("pkexec"):
            QMessageBox.critical(self, self.app_name, "pkexec is required for graphical administrator authentication.")
            return
        if want_off:
            args = [systemctl_path(), "mask", "--now", PACKAGEKIT_UNIT]
            shown = f"sudo systemctl mask --now {PACKAGEKIT_UNIT}"
            label = "turning off Discover updates"
        else:
            args = [systemctl_path(), "unmask", PACKAGEKIT_UNIT]
            shown = f"sudo systemctl unmask {PACKAGEKIT_UNIT}"
            label = "turning on Discover updates"
        self.after_success = lambda: self._append(
            set_notifier_hidden(want_off) + "\n"
            + ("Discover's system updates are off: update with this app.\n" if want_off
               else "Discover's system updates are on again.\n"))
        self._run("/usr/bin/pkexec", args, label, shown)

    def _show_drive_space(self) -> None:
        free, total = drive_space("/")
        if not total:
            self.drive_label.setText("<b>System drive</b><br>Unknown")
            return
        low = free < LOW_SPACE or free < total * 0.1
        colour = "#fca5a5" if low else "#9ca3af"
        self.drive_label.setText(
            f"<b>System drive</b><br>{human_size(free)} free"
            f" <span style='color:{colour}'>{'(low on space)' if low else 'of ' + human_size(total)}</span>")

    def show_space_dialog(self, parent: QWidget | None = None) -> None:
        if self.process and self.process.state() != QProcess.ProcessState.NotRunning:
            QMessageBox.information(parent or self, self.app_name, "Wait until the running operation has finished.")
            return
        SpaceDialog(self, parent).exec()

    def run_helper(self, arguments: list[str], action: str, display_command: str, clear: bool = True) -> bool:
        """Run the administrator helper (snapper limits, deleting snapshots, freeing space) in the log."""
        helper = helper_path()
        if not helper or not shutil.which("pkexec"):
            QMessageBox.critical(self, self.app_name,
                                 "The administrator helper (chameleon-updater-helper) or pkexec isn't installed.")
            return False
        self._run("/usr/bin/pkexec", [helper] + arguments, action, display_command, clear=clear)
        return True

    def look_for_duplicates(self) -> None:
        """Packages rpm lists twice, left over when an update was interrupted (rpm crashed or the power
        went off between installing the new version and removing the old one). Reading the package
        database needs no password."""
        helper = helper_path()
        if not helper or (self.duplicate_probe and self.duplicate_probe.state() != QProcess.ProcessState.NotRunning):
            return
        self.duplicate_probe = QProcess(self)
        self.duplicate_probe.finished.connect(self._duplicates_found)
        self.duplicate_probe.start(helper, ["duplicates"])

    def _duplicates_found(self, code: int, _status) -> None:
        probe, self.duplicate_probe = self.duplicate_probe, None
        try:
            found = json.loads(bytes(probe.readAllStandardOutput()).decode()) if probe and code == 0 else []
        except ValueError:
            found = []
        new = [d for d in found if d["old"] not in self.duplicates_reported]
        if not new or not self.isVisible() or (self.process and self.process.state() != QProcess.ProcessState.NotRunning):
            return      # in the tray, or busy: offered at the next check with the window open
        self.duplicates_reported |= {d["old"] for d in new}
        safe = [d for d in new if d["safe"]]
        unsafe = [d for d in new if not d["safe"]]
        listed = "\n".join(f"  {d['name']}: {d['old_version']} and {d['keep_version']}" for d in new)
        text = ("The package database lists two versions of:\n\n" + listed + "\n\n"
                "This happens when an update is interrupted after a package's new version was installed but "
                "before its old version was removed. It can make later updates report conflicts.")
        self._append("\n" + text + "\n")
        for d in unsafe:
            self._append(f"{d['name']} {d['old_version']} can't be removed safely by this app: {d['reason']}. "
                         "Running the update again often clears it.\n")
        if not safe:
            QMessageBox.information(self, "Leftover package entries", text + "\n\nThe old entries can't be removed "
                                    "safely here (details in the output panel). Running the update again often "
                                    "clears them.")
            return
        names = ", ".join(d["name"] for d in safe)
        answer = QMessageBox.question(
            self, "Remove leftover package entries?",
            text + f"\n\nFor {names}, every file of the old version also belongs to the new one and the old "
            "version has no scripts, so its entry can be removed from the package database without touching "
            "any files.\n\nRemove the old entries?\n\nCommand: sudo rpm -e --justdb --nodeps "
            + " ".join(d["old"] for d in safe),
            QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.Yes)
        if answer == QMessageBox.StandardButton.Yes:
            self.run_helper(["fix-duplicates"] + [d["old"] for d in safe], "removing leftover package entries",
                            "sudo rpm -e --justdb --nodeps " + " ".join(d["old"] for d in safe), clear=False)

    def remove_unused_flatpaks(self) -> None:
        """flatpak uninstall --unused: runtimes and extensions no installed app needs any more."""
        flatpak = flatpak_path()
        if not flatpak:
            return
        self._run(flatpak, ["uninstall", "--unused", "-y", "--noninteractive"], "removing unused Flatpaks",
                  "flatpak uninstall --unused", clear=self.output.toPlainText() == "")

    def _offer_space(self) -> None:
        """The helper stopped the update before it started: it doesn't fit on the system drive."""
        report = space_marker(self.output.toPlainText()) or {}
        need, free = report.get("need", 0), report.get("free", 0)
        short = max(0, need - free)
        text = (f"The update needs about {human_size(need)} of free space on the system drive, but only "
                f"{human_size(free)} is free. Nothing was changed.")
        if report.get("tried"):
            text += ("\n\nRemoving old update snapshots and downloaded packages didn't free enough. The rest of "
                     "the space is used by files that only you can decide about")
            text += (", for example in your home folder, which is on the same drive." if home_on_system_drive()
                     else ".")
            text += (" Disk Space & Snapshots also lists the remaining snapshots, and can shrink the system log "
                     "and remove unused Flatpak runtimes.")
        else:
            count = report.get("snapshots")
            if count:
                text += f"\n\nThere are {count} snapshots; old ones often hold most of the missing {human_size(short)}."
        self._append("\n" + text + "\n")
        box = QMessageBox(QMessageBox.Icon.Warning, "Not enough free space", text, parent=self)
        free_button = None
        if not report.get("tried"):
            free_button = box.addButton("Free Up Space and Update", QMessageBox.ButtonRole.AcceptRole)
            free_button.setToolTip("Removes snapshots beyond the limits, downloaded packages, then the oldest update "
                                   "snapshots (keeping the newest pair and the running system) until it fits.")
        manage = box.addButton("Disk Space && Snapshots…", QMessageBox.ButtonRole.ActionRole)
        anyway = box.addButton("Update Anyway", QMessageBox.ButtonRole.DestructiveRole)
        anyway.setToolTip("If the drive fills up during the update, it stops half-way and the system may not start.")
        box.addButton(QMessageBox.StandardButton.Cancel)
        if free_button:
            box.setDefaultButton(free_button)
        box.exec()
        clicked = box.clickedButton()
        if free_button and clicked == free_button:
            self._start_upgrade(space="auto")
        elif clicked == manage:
            self.show_space_dialog()
        elif clicked == anyway:
            sure = QMessageBox.warning(
                self, "Update without enough space?",
                "If the drive fills up while packages are being installed, the update stops half-way and the "
                "system may not start. A snapshot rollback can usually repair that, but freeing space first is "
                "safer.\n\nUpdate anyway?",
                QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.Cancel)
            if sure == QMessageBox.StandardButton.Yes:
                self._start_upgrade(space="skip")

    def _check_after_change(self) -> None:
        """After a refresh or an upgrade: check again, keeping the previous output above the new check's."""
        previous = self.output.toPlainText()
        self.check_updates()
        if previous:
            self.output.moveCursor(QTextCursor.MoveOperation.Start)
            self.output.insertPlainText(previous.rstrip() + "\n\n")
            self.output.moveCursor(QTextCursor.MoveOperation.End)

    def check_flatpak(self) -> None:
        self.flatpak_output_start = len(self.output.toPlainText())
        self._run(flatpak_path() or "flatpak", ["remote-ls", "--updates", "--columns=application,branch"],
                  "checking-flatpak", "flatpak remote-ls --updates", clear=False)

    def _finish_check(self) -> None:
        """Both checks are done (or failed): the Updates card, the buttons, the tray and a notification."""
        if self.system_count is None:
            system = "System: not known (the check failed)"
        elif self.system_count == 0:
            system = "System: up to date"
        else:
            system = f"System: {self.system_count}"
        parts = [system]
        if flatpak_wanted():
            if self.flatpak_count is None:
                parts.append("Flatpak: not known")
                self.flatpak_available = None
            elif self.flatpak_count == 0:
                parts.append("Flatpak: up to date")
                self.flatpak_available = False
            else:
                parts.append(f"Flatpak: {self.flatpak_count}")
                self.flatpak_available = True
            self.flatpak_button.setText(
                f"Update Flatpak Apps ({self.flatpak_count})" if self.flatpak_count
                else "Flatpak Apps Up to Date" if self.flatpak_count == 0 else "Update Flatpak Apps")
        stale = ("<br><span style='color:#fbbf24'>Repositories out of date: refresh them</span>"
                 if self.system_stale else "")
        self.update_count_label.setText("<b>Updates</b><br>" + " · ".join(parts) + stale)
        self._update_tray_tooltip()
        self._set_buttons(not (self.process and self.process.state() != QProcess.ProcessState.NotRunning))
        system_new = self.system_count if (self.system_count and not self.system_stale) else 0
        self._notify(system_new, (self.flatpak_count or 0) if flatpak_wanted() else 0)
        QTimer.singleShot(0, self.restart_if_replaced)     # an update just installed may have replaced this app
        QTimer.singleShot(0, self.look_for_duplicates)

    def confirm_flatpak_update(self) -> None:
        """Apps installed for all users (system) need administrator rights: flatpak run through pkexec, with one
        password prompt. (Run as the user with --noninteractive, flatpak may not ask, so it was refused:
        "Flatpak system operation Deploy not allowed for user".) The user's own apps need no password."""
        flatpak = flatpak_path()
        if not flatpak:
            return
        steps = []
        if flatpak_installed_refs(flatpak, "--system"):
            steps.append(("/usr/bin/pkexec", [flatpak, "update", "--system", "--noninteractive", "-y"],
                          "sudo flatpak update --system --noninteractive -y"))
        if flatpak_installed_refs(flatpak, "--user"):
            steps.append((flatpak, ["update", "--user", "--noninteractive", "-y"],
                          "flatpak update --user --noninteractive -y"))
        if not steps:
            QMessageBox.information(self, self.app_name, "No Flatpak apps are installed.")
            return
        if steps[0][0] == "/usr/bin/pkexec" and not shutil.which("pkexec"):
            QMessageBox.critical(self, self.app_name, "pkexec is required for graphical administrator authentication.")
            return
        commands = "\n".join(display for _program, _args, display in steps)
        password = "\n\nApps installed for all users need your administrator password." if steps[0][0] == "/usr/bin/pkexec" else ""
        answer = QMessageBox.question(
            self,
            "Update Flatpak apps?",
            f"This updates all Flatpak apps and runtimes.\n\nCommand:\n{commands}{password}",
            QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Yes,
            QMessageBox.StandardButton.Cancel,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.flatpak_steps = steps[1:]
            program, args, display = steps[0]
            self._run(program, args, "updating-flatpak", display)

    def _next_flatpak_step(self) -> bool:
        """After one Flatpak installation is updated: start the next one (True), or there is none left (False)."""
        if not self.flatpak_steps:
            return False
        program, args, display = self.flatpak_steps.pop(0)
        self._run(program, args, "updating-flatpak", display, clear=False)
        return True

    def check_updates(self) -> None:
        self._run(
            "/usr/bin/zypper",
            ["--non-interactive", "list-updates"],
            "checking",
            "zypper --non-interactive list-updates",
        )

    def refresh_repositories(self) -> None:
        if not shutil.which("pkexec"):
            QMessageBox.critical(self, self.app_name, "pkexec is required for graphical administrator authentication.")
            return
        self._run(
            "/usr/bin/pkexec",
            ["/usr/bin/zypper", "--non-interactive", "refresh"],
            "refreshing",
            "sudo zypper --non-interactive refresh",
        )

    def confirm_upgrade(self) -> None:
        subcommand = "dup" if self.platform == "tumbleweed" else "update"
        command = f"sudo zypper --non-interactive {subcommand}"
        if self.license_checkbox.isChecked():
            command = f"sudo zypper --non-interactive {subcommand} --auto-agree-with-licenses"
        operation_text = (
            "This will download and install the current Tumbleweed distribution snapshot."
            if self.platform == "tumbleweed"
            else "This will download and install all current updates for this Leap release."
        )
        answer = QMessageBox.question(
            self,
            "Install system updates?",
            f"{operation_text}\n\n"
            f"Command: {command}\n\n"
            "Close other applications and save your work before continuing.",
            QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Yes,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.upgrade_from = None
        self._start_upgrade()

    def _offer_license_retry(self) -> None:
        """zypper stopped because a package asks to accept its license, which it can't ask about here."""
        nvidia = "nvidia" in self.output.toPlainText().lower()
        which = (" It is probably the NVIDIA graphics driver from NVIDIA's repository, whose updates come with "
                 "NVIDIA's license.") if nvidia else ""
        self._append(
            "\nThe update stopped because a package asks you to accept its license agreement." + which +
            " Nothing was changed.\n")
        answer = QMessageBox.question(
            self,
            "License agreement needed",
            "The update stopped because a package asks you to accept its license agreement." + which +
            " Nothing was changed.\n\n"
            "Accept the license agreements and run the update again?\n"
            "(This ticks \"Automatically accept package license agreements\".)",
            QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Yes,
            QMessageBox.StandardButton.Yes,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.license_checkbox.setChecked(True)
            self._start_upgrade()

    def _offer_cuda_lock(self) -> None:
        """CUDA's driver libraries would replace files of the NVIDIA driver from NVIDIA's openSUSE repository."""
        names = cuda_driver_conflict(self.output.toPlainText())
        if not names:
            return
        listed = ", ".join(names)
        explanation = (
            f"The update stopped because NVIDIA's CUDA repository offers its own driver libraries ({listed}) "
            "that would replace files of your NVIDIA driver from NVIDIA's openSUSE repository. Mixing the two "
            "driver versions breaks the NVIDIA driver (nvidia-smi, CUDA), so zypper stopped. Nothing was changed."
        )
        self._append("\n" + explanation + "\n")
        answer = QMessageBox.question(
            self,
            "NVIDIA driver conflict",
            explanation + "\n\n"
            f"Lock {listed}, so zypper never installs them (your NVIDIA driver and CUDA keep working), and run "
            f"the update again?\n\nCommand: sudo zypper addlock {' '.join(names)}\n"
            f"(Undo later with: sudo zypper removelock {' '.join(names)})",
            QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Yes,
            QMessageBox.StandardButton.Yes,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        if not shutil.which("pkexec"):
            QMessageBox.critical(self, self.app_name, "pkexec is required for graphical administrator authentication.")
            return
        # the update starts once the lock is in place (a moment later: this command's output is finished first)
        self.after_success = lambda: QTimer.singleShot(0, self._start_upgrade)
        self._run("/usr/bin/pkexec", ["/usr/bin/zypper", "--non-interactive", "addlock"] + names,
                  "locking", f"sudo zypper addlock {' '.join(names)}", clear=False)

    def _offer_solutions(self) -> None:
        """zypper --non-interactive cancelled at a dependency problem: let the user choose and run it again."""
        problem = solver_problem(self.output.toPlainText())
        if not problem:
            return
        dialog = SolutionDialog(self, problem, waiting=False)
        dialog.exec()
        choice = dialog.choice()
        if not choice:
            return
        self.solver_answers = [(problem["problem"], choice[1])]
        self._append(f"\nRunning the update again with solution {choice[0]}; you'll be asked about any other problem.\n")
        self._start_upgrade(interactive=True)

    def _start_upgrade(self, interactive: bool = False, space: str = "") -> None:
        if not shutil.which("pkexec"):
            QMessageBox.critical(self, self.app_name, "pkexec is required for graphical administrator authentication.")
            return
        subcommand = "dup" if self.platform == "tumbleweed" else "update"
        command = f"sudo zypper --non-interactive {subcommand}"
        if self.license_checkbox.isChecked():
            command = f"sudo zypper --non-interactive {subcommand} --auto-agree-with-licenses"
        # --auto-agree-with-licenses is an option of dup/update: it goes after the subcommand (before it,
        # zypper stops with "The flag --auto-agree-with-licenses is not known", exit code 2)
        args = ["/usr/bin/zypper", "--non-interactive", subcommand]
        if self.license_checkbox.isChecked():
            args.append("--auto-agree-with-licenses")
        if self.upgrade_from:
            # switch installed packages to one repository: dup on Leap too
            args[2] = "dup"
            args += ["--from", self.upgrade_from, "--allow-vendor-change"]
            command = command.replace(f" {subcommand}", " dup", 1) + f" --from {self.upgrade_from} --allow-vendor-change"
        if interactive:
            # zypper asks its questions and reads the answers from standard input (see _check_prompt)
            args[args.index("--non-interactive")] = "--no-color"
            command = command.replace(" --non-interactive", "")
        else:
            self.solver_answers = []
        helper = helper_path()
        if helper:
            # the helper checks the free space first (and can make room), then runs zypper itself
            if not space:
                if interactive or not setting_bool("space/check", True):
                    space = "skip"
                else:
                    space = "auto" if setting_bool("space/auto", False) else "check"
            options = {"check": ["--check"], "auto": ["--check", "--auto-free"], "skip": ["--no-check"]}[space]
            args = [helper, "update"] + options + ["--"] + args[1:]
            if space != "skip":
                command = "check free space, then " + command
        self._run("/usr/bin/pkexec", args, "upgrading", command, clear=not interactive, interactive=interactive)

    def cancel_process(self) -> None:
        if not self.process:
            return
        answer = QMessageBox.warning(
            self,
            "Cancel running operation?",
            "Interrupting zypper during package installation can leave the system in an unfinished state.\n\n"
            "Cancel only if the process is clearly stuck.",
            QMessageBox.StandardButton.No | QMessageBox.StandardButton.Yes,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes and self.process:
            self.process.terminate()

    def show_changelog(self) -> None:
        data_home = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
        candidates = (
            data_home / "tumbleweed-updater" / "CHANGELOG.txt",
            Path(__file__).with_name("CHANGELOG.txt"),
            Path("/usr/share/doc/tumbleweed-updater/CHANGELOG.txt"),
        )
        for changelog in candidates:
            try:
                if changelog.is_file():
                    text = changelog.read_text(encoding="utf-8")
                    dialog = QDialog(self)
                    dialog.setWindowTitle(f"{self.app_name} Change Log")
                    dialog.resize(680, 480)
                    layout = QVBoxLayout(dialog)
                    heading = QLabel("Updater change history")
                    heading.setObjectName("SectionLabel")
                    viewer = QPlainTextEdit()
                    viewer.setReadOnly(True)
                    viewer.setPlainText(text)
                    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
                    buttons.rejected.connect(dialog.reject)
                    layout.addWidget(heading)
                    layout.addWidget(viewer, 1)
                    layout.addWidget(buttons)
                    dialog.exec()
                    return
            except OSError:
                continue
        QMessageBox.information(self, self.app_name, "The external CHANGELOG.txt file could not be found.")

    def closeEvent(self, event) -> None:  # type: ignore[override]
        if self.quitting:
            event.accept()
            return
        if self.tray:                   # keep running in the tray, also while an operation runs
            event.ignore()
            self.hide()
            if not self.told_about_tray:
                self.told_about_tray = True
                self.tray.showMessage(self.app_name, "Still running in the system tray. Quit it from the tray icon's menu.",
                                      self.app_icon, 5000)
            return
        if self.process and self.process.state() != QProcess.ProcessState.NotRunning:
            QMessageBox.information(self, self.app_name, "An update operation is still running. Cancel it before closing.")
            event.ignore()
            return
        event.accept()


def listen_for_other_copies(window: "UpdaterWindow", server_name: str) -> QLocalServer:
    """Requests from other copies: show (started from the menu) and quit (from the installer)."""
    QLocalServer.removeServer(server_name)      # left over from a copy that crashed
    server = QLocalServer()
    server.listen(server_name)

    def other_copy_started() -> None:
        connection = server.nextPendingConnection()
        if not connection:
            return
        connection.disconnected.connect(connection.deleteLater)

        def message() -> None:
            request = bytes(connection.readAll()).decode(errors="replace").strip()
            if request == "quit":               # from the installer, before it replaces this version
                if window.busy_with_system_change():
                    connection.write(b"busy\n")
                    connection.flush()
                    return
                connection.write(b"ok\n")
                connection.flush()
                connection.waitForBytesWritten(500)
                server.close()
                window.quit_app()
            elif request == "show":
                window.bring_to_front()
        connection.readyRead.connect(message)
    server.newConnection.connect(other_copy_started)
    return server


def quit_running_copy(server_name: str) -> int:
    """--quit (used by the installer): ask the running copy to close.
    0 = closed or not running, 2 = it is installing updates, 3 = it didn't answer (an older version)."""
    other = QLocalSocket()
    other.connectToServer(server_name)
    if not other.waitForConnected(500):
        return 0
    other.write(b"quit\n")
    other.waitForBytesWritten(1000)
    if not other.waitForReadyRead(3000):
        return 3
    answer = bytes(other.readAll()).decode(errors="replace").strip()
    if answer == "busy":
        return 2
    for _ in range(50):                  # wait until it has gone
        probe = QLocalSocket()
        probe.connectToServer(server_name)
        if not probe.waitForConnected(100):
            return 0
        probe.disconnectFromServer()
        time.sleep(0.1)
    return 3


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName(GENERIC_APP_NAME)
    app.setOrganizationName("Gumshoe.Tech")
    arguments = sys.argv[1:]
    start_in_tray = "--tray" in arguments
    restarted = "--restart" in arguments        # started again by the installer after an update
    server_name = f"tumbleweed-updater-{os.getuid()}"

    if "--quit" in arguments:
        return quit_running_copy(server_name)

    # One copy per user: a second start (from the menu) brings up the running one, e.g. the one in the tray.
    other = QLocalSocket()
    other.connectToServer(server_name)
    if other.waitForConnected(500):
        if not start_in_tray and not restarted:
            other.write(b"show\n")
            other.waitForBytesWritten(500)
        other.disconnectFromServer()
        return 0
    window = UpdaterWindow()
    server = listen_for_other_copies(window, server_name)
    window.copy_server = server

    if start_in_tray or (restarted and window.tray_wanted()):
        if not window.tray_wanted():
            return 0                    # the tray was turned off since this autostart entry was written
        # at login, give the network a moment; after an update, check soon
        QTimer.singleShot((5 if restarted else 90) * 1000, window.background_check)
    else:
        window.show()
        QTimer.singleShot(350, window.check_updates)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
