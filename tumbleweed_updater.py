#!/usr/bin/env python3
"""A friendly graphical front end for openSUSE Leap and Tumbleweed updates."""

from __future__ import annotations

import html
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

try:
    from PyQt6.QtCore import QProcess, QProcessEnvironment, QSettings, Qt, QTimer
    from PyQt6.QtNetwork import QLocalServer, QLocalSocket
    from PyQt6.QtGui import QAction, QColor, QFont, QIcon, QKeySequence, QTextCursor
    from PyQt6.QtWidgets import (
        QApplication,
        QCheckBox,
        QDialog,
        QDialogButtonBox,
        QFrame,
        QHBoxLayout,
        QLabel,
        QMainWindow,
        QMessageBox,
        QPlainTextEdit,
        QProgressBar,
        QPushButton,
        QRadioButton,
        QButtonGroup,
        QInputDialog,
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
VERSION = "Beta .11"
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


class UpdaterWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.process: QProcess | None = None
        self.action_name = ""
        self.pending_upgrade = False
        self.after_success = None       # called once when the running command succeeds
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

    def _build_ui(self) -> None:
        self._build_menu()
        root = QWidget()
        layout = QVBoxLayout(root)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(16)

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
        title_row.addWidget(self.status_badge)
        layout.addLayout(title_row)

        info_card = QFrame()
        info_card.setObjectName("Card")
        info_layout = QHBoxLayout(info_card)
        self.system_label = QLabel(
            f"<b>System</b><br>{html.escape(self.system_name)}"
            f"<br><span style='color:#9ca3af'>Version {html.escape(self.system_version)}</span>"
        )
        self.last_check_label = QLabel("<b>Last checked</b><br>Not checked yet")
        self.update_count_label = QLabel("<b>Updates</b><br>Unknown")
        for widget in (self.system_label, self.last_check_label, self.update_count_label):
            widget.setTextFormat(Qt.TextFormat.RichText)
            info_layout.addWidget(widget, 1)
        layout.addWidget(info_card)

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
        self.license_checkbox = QCheckBox("Automatically accept package license agreements")
        self.license_checkbox.setToolTip(
            "Adds --auto-agree-with-licenses. Leave this off if you want zypper to stop when a new license requires review."
        )
        options.addWidget(self.license_checkbox)
        options.addStretch()
        layout.addLayout(options)

        output_label = QLabel("Update details")
        output_label.setObjectName("SectionLabel")
        layout.addWidget(output_label)

        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        mono = QFont("monospace")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        self.output.setFont(mono)
        self.output.setPlaceholderText("Update information will appear here.")
        layout.addWidget(self.output, 1)

        self.progress = QProgressBar()
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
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
                border-radius: 10px; padding: 10px;
            }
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
        if self.system_stale:
            system += "<br><span style='color:#fbbf24'>Repositories out of date: refresh them</span>"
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
        self.update_count_label.setText("<b>Updates</b><br>" + "<br>".join(parts))
        self._update_tray_tooltip()
        self._set_buttons(not (self.process and self.process.state() != QProcess.ProcessState.NotRunning))
        system_new = self.system_count if (self.system_count and not self.system_stale) else 0
        self._notify(system_new, (self.flatpak_count or 0) if flatpak_wanted() else 0)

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

    def _start_upgrade(self, interactive: bool = False) -> None:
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
        if interactive:
            # zypper asks its questions and reads the answers from standard input (see _check_prompt)
            args[args.index("--non-interactive")] = "--no-color"
            command = command.replace(" --non-interactive", "")
        else:
            self.solver_answers = []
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
