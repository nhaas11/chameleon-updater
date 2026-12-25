#!/usr/bin/env python3
"""A friendly graphical front end for openSUSE Leap and Tumbleweed updates."""

from __future__ import annotations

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
    from PyQt6.QtCore import (
        QEventLoop, QFileSystemWatcher, QMetaObject, QObject, QProcess, QProcessEnvironment, QSettings, Qt, QTimer, QUrl,
        pyqtProperty, pyqtSignal, pyqtSlot,
    )
    from PyQt6.QtGui import QIcon, QWindow
    from PyQt6.QtNetwork import QLocalServer, QLocalSocket
    from PyQt6.QtQml import QQmlApplicationEngine
    from PyQt6.QtWidgets import QApplication, QFileDialog, QMenu, QSystemTrayIcon
except ImportError:
    print(
        "PyQt6 is required. Install it with:\n"
        "  sudo zypper install python3-qt6\n",
        file=sys.stderr,
    )
    raise SystemExit(1)


GENERIC_APP_NAME = "Chameleon Updater"
VERSION = "Beta .93"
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


INSTALLER_NAME = "chameleon-updater-install"
PASSWORD_FREE_FILE = Path("/var/lib/chameleon-updater/password-free-users")   # written by the helper


def installer_path() -> str | None:
    """The update installer, which polkit can let users run without a password. Only the installed copy: the
    polkit action names its path."""
    candidate = Path("/usr/libexec/tumbleweed-updater") / INSTALLER_NAME
    return str(candidate) if candidate.is_file() and os.access(candidate, os.X_OK) else None


def password_free(path: Path = PASSWORD_FREE_FILE) -> bool:
    """This user may install updates without a password (Preferences)."""
    import getpass
    try:
        return getpass.getuser() in path.read_text(encoding="utf-8").split()
    except (OSError, KeyError):
        return False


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


class Space(QObject):
    """Disk space and snapshots: the free-space check before updates, snapper's limits, the snapshot list,
    and freeing up space. Changes that need the administrator password run in the main window, so their
    output shows on the Updates tab."""

    changed = pyqtSignal()

    def __init__(self, updater: "Updater") -> None:
        super().__init__(updater)
        self.updater = updater
        self.loader: QProcess | None = None
        self.rows: list[dict] = []
        self.free = self.total = 0
        self.config: dict[str, str] = {}
        self._list_text = "Seeing the snapshots asks for your administrator password."
        self._loading = False
        self._listed = False
        self.reload()

    @pyqtSlot()
    def reload(self) -> None:
        """Read the drive and snapper's settings again (each time the page opens)."""
        self.free, self.total = drive_space("/")
        self.config = read_snapper_config()
        self.changed.emit()

    # ---------------------------------------------------------------- what the page shows
    @pyqtProperty(str, notify=changed)
    def driveText(self) -> str:
        share = round(100 * (self.total - self.free) / self.total) if self.total else 0
        return f"{human_size(self.free)} free of {human_size(self.total)} ({share}% used)"

    @pyqtProperty(float, notify=changed)
    def driveUsed(self) -> float:
        return (self.total - self.free) / self.total if self.total else 0.0

    @pyqtProperty(bool, notify=changed)
    def driveLow(self) -> bool:
        return self.free < LOW_SPACE or bool(self.total and self.free < self.total * 0.1)

    @pyqtProperty(bool, constant=True)
    def homeOnDrive(self) -> bool:
        return home_on_system_drive()

    @pyqtProperty(bool, constant=True)
    def helperPresent(self) -> bool:
        return helper_path() is not None

    @pyqtProperty(bool, notify=changed)
    def checkBefore(self) -> bool:
        return setting_bool("space/check", True)

    @pyqtProperty(bool, notify=changed)
    def autoFree(self) -> bool:
        return setting_bool("space/auto", False)

    @pyqtProperty(bool, notify=changed)
    def hasSnapper(self) -> bool:
        return bool(self.config) and shutil.which("snapper") is not None

    @pyqtProperty(bool, notify=changed)
    def quota(self) -> bool:
        return bool(self.config.get("QGROUP"))

    @pyqtProperty("QVariantMap", notify=changed)
    def limits(self) -> dict:
        c = self.config
        return {"number": limit_maximum(c.get("NUMBER_LIMIT", ""), 10),
                "important": limit_maximum(c.get("NUMBER_LIMIT_IMPORTANT", ""), 10),
                "space": percent(c.get("SPACE_LIMIT"), 50), "free": percent(c.get("FREE_LIMIT"), 20),
                "timeline": c.get("TIMELINE_CREATE", "no") == "yes"}

    @pyqtProperty("QVariantList", constant=True)
    def presets(self) -> list:
        return [{"name": name, "number": v[0], "important": v[1], "space": v[2], "free": v[3], "timeline": v[4]}
                for name, v in SNAPSHOT_PRESETS.items()]

    @pyqtProperty(str, notify=changed)
    def listText(self) -> str:
        return self._list_text

    @pyqtProperty(bool, notify=changed)
    def loading(self) -> bool:
        return self._loading

    @pyqtProperty(bool, notify=changed)
    def listed(self) -> bool:
        return self._listed

    @pyqtProperty("QVariantList", notify=changed)
    def snapshots(self) -> list:
        kinds = {"pre": "Before update", "post": "After update", "single": "Single"}
        rows = []
        for r in self.rows:
            notes = [n for n, on in (("running now", r["active"]), ("default", r["default"]),
                                     ("important", r["important"])) if on]
            rows.append({"number": r["number"], "date": r["date"][:16], "kind": kinds.get(r["type"], r["type"]),
                         "description": r["description"], "notes": ", ".join(notes),
                         "used": human_size(r["used"]) if r.get("used") is not None else "",
                         "locked": bool(r["active"] or r["default"])})
        return rows

    # ---------------------------------------------------------------- changes
    @pyqtSlot(bool, bool)
    def saveChoices(self, check: bool, auto: bool) -> None:
        store = settings()
        store.setValue("space/check", check)
        store.setValue("space/auto", auto)
        store.sync()
        self.changed.emit()

    @pyqtSlot("QVariantMap")
    def saveLimits(self, values: dict) -> None:
        if self.updater.busy():
            return
        pairs = [f"NUMBER_LIMIT=2-{int(values['number'])}", f"NUMBER_LIMIT_IMPORTANT=2-{int(values['important'])}",
                 f"TIMELINE_CREATE={'yes' if values['timeline'] else 'no'}"]
        if self.quota:
            pairs += [f"SPACE_LIMIT={int(values['space']) / 100:.2f}", f"FREE_LIMIT={int(values['free']) / 100:.2f}"]
        answer = self.updater.ask(
            "Save snapshot limits?",
            "Save these snapshot limits? Snapshots beyond them are removed right away (the running system's "
            "snapshot is never removed).\n\n" + "\n".join(pairs),
            [("save", "Save")], default="save")
        if not answer:
            return
        self.updater.leave_pages()
        self.updater.run_helper(["set-config"] + pairs, "saving snapshot limits",
                                "sudo snapper -c root set-config " + " ".join(pairs) + " && sudo snapper cleanup number")

    @pyqtSlot()
    def loadSnapshots(self) -> None:
        helper = helper_path()
        if not helper or (self.loader and self.loader.state() != QProcess.ProcessState.NotRunning):
            return
        self._loading = True
        self._list_text = "Reading the snapshots…"
        self.changed.emit()
        self.loader = QProcess(self)
        self.loader.finished.connect(self._loaded)
        self.loader.start("/usr/bin/pkexec", [helper, "status"])

    def _loaded(self, code: int, _status) -> None:
        self._loading = False
        raw = bytes(self.loader.readAllStandardOutput()).decode("utf-8", errors="replace") if self.loader else ""
        try:
            data = json.loads(raw.strip().splitlines()[-1]) if code == 0 and raw.strip() else None
        except ValueError:
            data = None
        if not data:
            self._list_text = "Couldn't read the snapshots (the password was cancelled, or snapper failed)."
            self.changed.emit()
            return
        self.free, self.total = data["free"], data["total"]
        self.rows = sorted((r for r in data.get("snapshots", []) if r["number"] != 0),
                           key=lambda r: r["number"], reverse=True)
        sizes = [r["used"] for r in self.rows if r.get("used") is not None]
        held = f"; they hold about {human_size(sum(sizes))} that only they use" if sizes else ""
        extra = []
        if data.get("package_cache", 0) > 200 * 1000 ** 2:
            extra.append(f"downloaded packages {human_size(data['package_cache'])}")
        if data.get("journal", 0) > 300 * 1000 ** 2:
            extra.append(f"system log {human_size(data['journal'])}")
        self._list_text = f"{len(self.rows)} snapshots{held}." + (f" Also: {', '.join(extra)}." if extra else "")
        self._listed = True
        self.changed.emit()

    @pyqtSlot("QVariantList")
    def deleteSnapshots(self, chosen: list) -> None:
        by_number = {r["number"]: r for r in self.rows}
        numbers = [int(n) for n in chosen if int(n) in by_number
                   and not (by_number[int(n)]["active"] or by_number[int(n)]["default"])]
        if not numbers or self.updater.busy():
            return
        # a "before" snapshot without its "after" one (or the other way round) is of little use: offer both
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
        if not self.updater.ask("Delete snapshots?", text, [("delete", "Delete")], kind="warning",
                                destructive="delete"):
            return
        todo = sorted(set(numbers) | partners)
        self.updater.leave_pages()
        self.updater.run_helper(["delete"] + [str(n) for n in todo], "deleting snapshots",
                                "sudo snapper -c root delete --sync " + " ".join(map(str, todo)))

    @pyqtSlot("QVariantMap")
    def freeUp(self, choices: dict) -> None:
        if self.updater.busy():
            return
        flags = [flag for flag, key in (("--limits", "limits"), ("--cache", "cache"), ("--journal", "journal"),
                                        ("--balance", "balance")) if choices.get(key)]
        if "--limits" in flags and not self.hasSnapper:
            flags.remove("--limits")
        want_flatpak = bool(choices.get("flatpak")) and bool(flatpak_path())
        if not flags and not want_flatpak:
            return
        self.updater.leave_pages()
        if want_flatpak and flags:
            self.updater.after_success = lambda: QTimer.singleShot(0, self.updater.remove_unused_flatpaks)
        if flags:
            self.updater.run_helper(["free-space"] + flags, "freeing space", "Free up space: " + " ".join(flags))
        else:
            self.updater.remove_unused_flatpaks()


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


def repo_problem(name: str, alias: str, url: str, existing: list[dict]) -> str:
    """Why a new repository can't be added as entered ('' when it can)."""
    if not name or name.startswith("-") or not name.isprintable():
        return "Give the repository a name."
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._:+@-]{0,99}$", alias):
        return "The alias may contain letters, digits and . _ - : + @ (no spaces)."
    if any(r["alias"] == alias for r in existing):
        return f"A repository with the alias {alias} already exists."
    if not re.match(r"^(https?|ftps?)://\S+$", url):
        return "The address must start with https:// (or http:// or ftp://)."
    return ""


def already_added(preset: dict | None, url: str, existing: list[dict]) -> dict | None:
    """The configured repository that a preset or an address is already added as, if any."""
    url = url.strip().rstrip("/").lower()
    for repo in existing:
        repo_url = repo["url"].rstrip("/").lower()
        if (preset and preset["match"].lower() in repo_url) or (url and repo_url == url):
            return repo
    return None


def repo_changes(repo: dict, name: str, priority: int, enabled: bool, autorefresh: bool) -> list[str]:
    """repo-modify arguments for what was changed."""
    args = []
    if enabled != repo["enabled"]:
        args.append("--enable" if enabled else "--disable")
    if autorefresh != repo["autorefresh"]:
        args.append("--refresh" if autorefresh else "--no-refresh")
    if priority != repo["priority"]:
        args += ["--priority", str(priority)]
    name = name.strip()
    if name and name != repo["name"]:
        args += ["--name", name]
    return args


def key_lines(keys: list[dict]) -> str:
    return "\n\n".join(f"{k['owner'] or '(no name)'}\nFingerprint: {group_fingerprint(k['fingerprint'])}\n"
                       f"Created {k['created'] or '?'}" + (f", expires {k['expires']}" if k["expires"]
                                                          else ", doesn't expire") for k in keys)


class Repositories(QObject):
    """The Repositories tab: see, add, change, remove and refresh repositories. Changes run in the
    administrator helper, in the Updates tab's details."""

    changed = pyqtSignal()

    def __init__(self, updater: "Updater") -> None:
        super().__init__(updater)
        self.updater = updater
        self.repos: list[dict] = []
        self._loaded = False
        self._status = ""
        self.key_dir: tempfile.TemporaryDirectory | None = None

    @pyqtProperty(bool, notify=changed)
    def loaded(self) -> bool:
        return self._loaded

    @pyqtProperty(str, notify=changed)
    def status(self) -> str:
        return self._status

    @pyqtProperty("QVariantList", notify=changed)
    def rows(self) -> list:
        return [dict(r, kind=repo_kind(r["url"])) for r in self.repos]

    @pyqtProperty("QVariantList", constant=True)
    def presets(self) -> list:
        return repo_presets(self.updater.os_info, self.updater.platform)

    def set_status(self, text: str) -> None:
        self._status = text
        self.changed.emit()

    @pyqtSlot()
    def load(self) -> None:
        repos = list_repositories()
        self._loaded = True
        if repos is None:
            self.set_status("Couldn't read the repositories (zypper may be busy). Press Reload to try again.")
            return
        self.repos = sorted(repos, key=lambda r: (not r["enabled"], r["priority"], r["name"].lower()))
        enabled = sum(r["enabled"] for r in self.repos)
        others = sum(r["enabled"] and repo_kind(r["url"]) != "openSUSE" for r in self.repos)
        unsigned = [r["name"] for r in self.repos if r["enabled"] and not r["gpgcheck"]]
        text = f"{len(self.repos)} repositories, {enabled} enabled ({others} not from openSUSE)."
        if unsigned:
            text += " Signature checks are off for: " + ", ".join(unsigned) + "."
        self.set_status(text)

    def chosen(self, aliases: list) -> list[dict]:
        wanted = set(aliases)
        return [r for r in self.repos if r["alias"] in wanted]

    def _run(self, arguments: list[str], action: str, shown: str, done: str) -> None:
        """Run a helper job in the Updates tab's details; reload the list when it ends."""
        if self.updater.busy():
            return

        def finished(code: int) -> None:
            self._drop_key_file()
            self.load()
            self.updater.keys.load()
            if code == 0:
                self.set_status(done)
            else:
                self.set_status(f"That didn't work (exit code {code}). The Updates tab shows what happened.")
                self.updater.showTab.emit(0)

        if self.updater.run_helper(arguments, action, shown):
            self.updater.after_finish = finished
            self.set_status(f"{action[0].upper()}{action[1:]}… (details on the Updates tab)")
        else:
            self._drop_key_file()

    def _drop_key_file(self) -> None:
        if self.key_dir:
            self.key_dir.cleanup()
            self.key_dir = None

    # ---------------------------------------------------------------- the Add dialog asks these
    @pyqtSlot(int, str, result=str)
    def alreadyAdded(self, preset_index: int, url: str) -> str:
        presets = self.presets
        preset = presets[preset_index] if 0 <= preset_index < len(presets) else None
        repo = already_added(preset, url, self.repos)
        return f"Already added as \"{repo['name']}\" ({repo['alias']})." if repo else ""

    @pyqtSlot(str, str, str, result=str)
    def problem(self, name: str, alias: str, url: str) -> str:
        return repo_problem(name.strip(), alias.strip(), url.strip(), self.repos)

    @pyqtSlot(str, result=str)
    def aliasFor(self, name: str) -> str:
        return alias_from_name(name)

    # ---------------------------------------------------------------- jobs
    @pyqtSlot("QVariantMap", result=bool)
    def add(self, entered: dict) -> bool:
        """Add a repository from the Add dialog's values; False keeps the dialog open (a problem was shown)."""
        if self.updater.busy():
            return False
        presets = self.presets
        index = int(entered.get("preset", -1))
        preset = presets[index] if 0 <= index < len(presets) else None
        values = {"name": str(entered.get("name", "")).strip(), "alias": str(entered.get("alias", "")).strip(),
                  "url": str(entered.get("url", "")).strip(), "key_url": str(entered.get("keyUrl", "")).strip(),
                  "priority": max(1, min(200, int(entered.get("priority", 99)))),
                  "autorefresh": bool(entered.get("autorefresh", True)),
                  "preset": preset["id"] if preset else None, "switch": bool(preset and preset.get("switch"))}
        problem = repo_problem(values["name"], values["alias"], values["url"], self.repos)
        if problem:
            self.updater.notice.emit(problem, "warning")
            return False
        repo = already_added(preset, values["url"], self.repos)
        if repo and not self.updater.ask(
                "Add it again?", f"This repository seems to be added already, as \"{repo['name']}\". Two copies of a "
                "repository slow down every update. Add it anyway?", [("add", "Add Anyway")]):
            return False
        QTimer.singleShot(0, lambda: self._add(values))
        return True

    def _add(self, values: dict) -> None:
        key_url = values["key_url"] or values["url"].rstrip("/") + "/repodata/repomd.xml.key"
        key_url = expand_repo_variables(key_url, self.updater.os_info)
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
        elif not self.updater.ask(
                "No signing key found",
                f"Couldn't download the repository's signing key from\n{key_url}\n({problem}).\n\n"
                "Without its key, zypper refuses the repository's packages until you import the key on the "
                "Signing Keys tab. Add the repository anyway?", [("add", "Add Anyway")], kind="warning"):
            return
        self._run(args, f"adding {values['name']}", shown, f"Added {values['name']}.")
        if values["switch"] and self.updater.after_finish:
            previous = self.updater.after_finish

            def then_offer(code: int) -> None:
                if previous:
                    previous(code)
                if code == 0:
                    QTimer.singleShot(0, lambda: self.switchTo(values["alias"], just_added=True))
            self.updater.after_finish = then_offer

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
            self.updater.notice.emit(f"The file at {key_url} isn't a signing key. Nothing was changed.", "warning")
            return None
        trusted = {k["id"] for k in list_keys()}
        if all(k["fingerprint"][-8:].lower() in trusted for k in keys):
            self._drop_key_file()
            return []
        expected = KNOWN_KEYS.get(values.get("preset") or "")
        text = f"\"{values['name']}\" signs its packages with this key:\n\n" + key_lines(keys) + "\n\n"
        kind, default = "question", "trust"
        if expected and any(k["fingerprint"] == expected for k in keys):
            text += "This is the key this app expects for this repository.\n\n"
        elif expected:
            text += ("WARNING: this is NOT the key this app expects for this repository "
                     f"({group_fingerprint(expected)}). Someone may have changed the download, or the repository "
                     "changed its key. Don't trust it unless the repository's website shows this fingerprint.\n\n")
            kind, default = "warning", None
        else:
            text += ("Compare the fingerprint with the one on the repository's website. Trust it only if you trust "
                     "the people who run this repository: their packages will be installed with administrator "
                     "rights.\n\n")
        text += "Trust this key and add the repository?"
        if not self.updater.ask("Trust this signing key?", text, [("trust", "Trust and Add")], kind=kind,
                                default=default):
            self._drop_key_file()
            return None
        args = ["--key", path]
        for k in keys:
            args += ["--fingerprint", k["fingerprint"]]
        return args

    @pyqtSlot(str, str, int, bool, bool)
    def save(self, alias: str, name: str, priority: int, enabled: bool, autorefresh: bool) -> None:
        """The Edit dialog's Save."""
        chosen = self.chosen([alias])
        if len(chosen) != 1 or self.updater.busy():
            return
        repo = chosen[0]
        changes = repo_changes(repo, name, max(1, min(200, priority)), enabled, autorefresh)
        if not changes:
            return
        if "--disable" in changes and repo_kind(repo["url"]) == "openSUSE" and not self.updater.ask(
                "Turn off an openSUSE repository?",
                f"\"{repo['name']}\" is one of openSUSE's own repositories. Without it you may miss updates or "
                "security fixes. Turn it off anyway?", [("off", "Turn Off")], kind="warning"):
            return
        self._run(["repo-modify", repo["alias"]] + changes, f"changing {repo['name']}",
                  "sudo zypper modifyrepo " + shlex.join(changes) + " " + repo["alias"], f"Saved {repo['name']}.")

    @pyqtSlot("QStringList")
    def remove(self, aliases: list) -> None:
        chosen = self.chosen(aliases)
        if not chosen or self.updater.busy():
            return
        names = "\n".join(f"  {r['name']} ({r['url']})" for r in chosen)
        text = f"Remove these repositories?\n\n{names}\n\nInstalled packages stay installed, but get no more updates from them."
        if any(repo_kind(r["url"]) == "openSUSE" for r in chosen):
            text += ("\n\nOne of them is openSUSE's own repository: without it the system misses updates. To stop "
                     "using it for a while, turn it off with Edit instead.")
        if not self.updater.ask("Remove repositories?", text, [("remove", "Remove")], kind="warning",
                                destructive="remove"):
            return
        aliases = [r["alias"] for r in chosen]
        self._run(["repo-remove"] + aliases, "removing repositories", "sudo zypper removerepo " + " ".join(aliases),
                  f"Removed {', '.join(r['name'] for r in chosen)}.")

    @pyqtSlot("QStringList")
    def refresh(self, aliases: list) -> None:
        chosen = [r for r in self.chosen(aliases) if r["enabled"]]
        if not chosen or self.updater.busy():
            return
        aliases = [r["alias"] for r in chosen]
        self._run(["repo-refresh", "--force"] + aliases, "refreshing repositories",
                  "sudo zypper refresh --force " + " ".join(aliases), "Refreshed.")

    @pyqtSlot(str)
    def switchTo(self, alias: str, just_added: bool = False) -> None:
        repo = next((r for r in self.repos if r["alias"] == alias and r["enabled"]), None)
        if not repo or self.updater.busy():
            return
        intro = (f"\"{repo['name']}\" was added.\n\nSwitch your installed packages to it now? " if just_added
                 else f"Switch installed packages to \"{repo['name']}\"? ")
        if not self.updater.ask(
                "Switch packages?",
                intro + "Every installed package this repository also offers is replaced by its version, even when "
                "that version comes from another vendor. For Packman this is what makes the full codecs work.\n\n"
                f"Command: sudo zypper dup --from {repo['alias']} --allow-vendor-change\n\n"
                "You see the result on the Updates tab. Save your work first.",
                [("switch", "Switch Packages")], default="switch" if just_added else None):
            return
        self.updater.showTab.emit(0)
        self.updater.start_switch(repo["alias"])


class Keys(QObject):
    """The Signing Keys tab: the keys rpm trusts to check packages; import and remove them."""

    changed = pyqtSignal()

    def __init__(self, updater: "Updater") -> None:
        super().__init__(updater)
        self.updater = updater
        self.keys: list[dict] = []
        self._loaded = False
        self._status = ""
        self.key_dir: tempfile.TemporaryDirectory | None = None

    @pyqtProperty(bool, notify=changed)
    def loaded(self) -> bool:
        return self._loaded

    @pyqtProperty(str, notify=changed)
    def status(self) -> str:
        return self._status

    @pyqtProperty("QVariantList", notify=changed)
    def rows(self) -> list:
        return [dict(k, system=key_is_openSUSE(k["owner"])) for k in self.keys]

    def set_status(self, text: str) -> None:
        self._status = text
        self.changed.emit()

    @pyqtSlot()
    def load(self) -> None:
        self._loaded = True
        self.keys = sorted(list_keys(), key=lambda k: (not key_is_openSUSE(k["owner"]), k["owner"].lower()))
        others = sum(not key_is_openSUSE(k["owner"]) for k in self.keys)
        self.set_status(f"{len(self.keys)} trusted keys, {others} not from openSUSE or SUSE.")

    def _drop_key_file(self) -> None:
        if self.key_dir:
            self.key_dir.cleanup()
            self.key_dir = None

    def _run(self, arguments: list[str], action: str, shown: str, done: str) -> None:
        def finished(code: int) -> None:
            self._drop_key_file()
            self.load()
            if code == 0:
                self.set_status(done)
            else:
                self.set_status(f"That didn't work (exit code {code}). The Updates tab shows what happened.")
                self.updater.showTab.emit(0)

        if self.updater.run_helper(arguments, action, shown):
            self.updater.after_finish = finished
        else:
            self._drop_key_file()

    @pyqtSlot()
    def importFile(self) -> None:
        if self.updater.busy():
            return
        path, _ = QFileDialog.getOpenFileName(None, "Import a Signing Key", str(Path.home()),
                                              "Key files (*.asc *.key *.pub *.gpg);;All files (*)")
        if not path:
            return
        try:
            if os.path.getsize(path) > MAX_KEY_SIZE:
                raise ValueError("the file is too big to be a signing key")
            data = Path(path).read_bytes()
        except (OSError, ValueError) as e:
            self.updater.notice.emit(f"Couldn't read {path}: {e}", "warning")
            return
        self._import(data, Path(path).name)

    @pyqtSlot(str)
    def importUrl(self, url: str) -> None:
        url = url.strip()
        if self.updater.busy() or not url:
            return
        if not re.match(r"^https?://\S+$", url):
            self.updater.notice.emit("The key's address must start with https://.", "warning")
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            data, problem = download_key(url), ""
        except (OSError, ValueError) as e:
            data, problem = b"", str(getattr(e, "reason", "") or e)
        finally:
            QApplication.restoreOverrideCursor()
        if not data:
            self.updater.notice.emit(f"Couldn't download {url}: {problem}", "warning")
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
            self.updater.notice.emit(f"{source} isn't a signing key. Nothing was changed.", "warning")
            return
        trusted = {k["id"] for k in self.keys or list_keys()}
        if not [k for k in keys if k["fingerprint"][-8:].lower() not in trusted]:
            self._drop_key_file()
            self.updater.notice.emit("This key is in the list already.", "information")
            return
        if not self.updater.ask(
                "Trust this signing key?",
                f"{source} holds:\n\n" + key_lines(keys) + "\n\nCompare the fingerprint with the one its owner "
                "publishes. Packages signed with a trusted key are installed without questions.\n\nTrust this key?",
                [("trust", "Trust")]):
            self._drop_key_file()
            return
        args = ["key-import", path]
        for k in keys:
            args += ["--fingerprint", k["fingerprint"]]
        self._run(args, "importing a signing key", "sudo rpmkeys --import " + shlex.quote(source),
                  f"Imported the key of {keys[0]['owner'] or 'this key'}.")

    @pyqtSlot("QStringList")
    def remove(self, packages: list) -> None:
        wanted = set(packages)
        chosen = [k for k in self.keys if k["package"] in wanted]
        if not chosen or self.updater.busy():
            return
        names = "\n".join(f"  {k['owner']} ({k['id']})" for k in chosen)
        text = (f"Stop trusting these keys?\n\n{names}\n\nPackages signed with them can no longer be installed or "
                "updated, and repositories signed with them stop refreshing, until you import the key again.")
        kind = "question"
        if any(key_is_openSUSE(k["owner"]) for k in chosen):
            text += ("\n\nWARNING: one of them is an openSUSE or SUSE key. Without it, openSUSE's own updates "
                     "can't be installed.")
            kind = "warning"
        if not self.updater.ask("Remove signing keys?", text, [("remove", "Remove")], kind=kind,
                                destructive="remove"):
            return
        packages = [k["package"] for k in chosen]
        self._run(["key-remove"] + packages, "removing signing keys", "sudo rpm -e " + " ".join(packages),
                  "Removed.")


class Updater(QObject):
    """Everything the window shows and does. The window itself is Kirigami QML (qml/Main.qml)."""

    changed = pyqtSignal()
    outputAppended = pyqtSignal(str)        # more text at the end of the update details
    outputReplaced = pyqtSignal(str)        # the update details from scratch
    notice = pyqtSignal(str, str)           # a message for the banner: text, kind (positive, information, warning, error)
    askRequested = pyqtSignal("QVariantMap")    # a question for the question dialog; answered with answer()
    showTab = pyqtSignal(int)
    showPage = pyqtSignal(str)              # "space"
    leavePages = pyqtSignal()               # back from Preferences or Disk Space to the tabs

    def __init__(self) -> None:
        super().__init__()
        self.window: QWindow | None = None
        self.process: QProcess | None = None
        self.action_name = ""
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
        self.asks: dict[int, tuple[QEventLoop, list]] = {}
        self.ask_count = 0
        self.output_text = ""
        self._status = ("READY", "ready")
        self._last_checked = "Not checked yet"
        self._updates_text = "Unknown"
        self._command = "zypper list-updates"
        self._licenses = False
        self._busy = False
        self._enabled = True
        self._install_text = "Install Updates"
        self._flatpak_text = "Update Flatpak Apps"
        self._drive = ("Unknown", False)
        self.check_timer = QTimer(self)
        self.check_timer.timeout.connect(self.background_check)
        self.os_info = read_os_release()
        self.platform, self.app_name, self.system_name, self.system_version = detect_platform(self.os_info)
        icon = Path(__file__).with_name("tumbleweed-updater.svg")
        self.app_icon = QIcon(str(icon)) if icon.exists() else QIcon.fromTheme("system-software-update")
        self.repos = Repositories(self)
        self.keys = Keys(self)
        self.space = Space(self)
        self._show_drive_space()
        self._check_platform()

    def start(self, window: QWindow) -> None:
        """The window is loaded: the tray, and watching for a new version of this app."""
        self.window = window
        self.apply_tray_settings()
        self._watch_own_files()

    # ------------------------------------------------------------------ what the window shows
    @pyqtProperty(str, constant=True)
    def appName(self) -> str:
        return self.app_name

    @pyqtProperty(str, constant=True)
    def version(self) -> str:
        return VERSION

    @pyqtProperty(str, constant=True)
    def systemName(self) -> str:
        return self.system_name

    @pyqtProperty(str, constant=True)
    def systemVersion(self) -> str:
        return self.system_version

    @pyqtProperty(QObject, constant=True)
    def repositories(self) -> QObject:
        return self.repos

    @pyqtProperty(QObject, constant=True)
    def signingKeys(self) -> QObject:
        return self.keys

    @pyqtProperty(QObject, constant=True)
    def diskSpace(self) -> QObject:
        return self.space

    @pyqtProperty(str, notify=changed)
    def statusText(self) -> str:
        return self._status[0]

    @pyqtProperty(str, notify=changed)
    def statusKind(self) -> str:
        return self._status[1]

    @pyqtProperty(str, notify=changed)
    def lastChecked(self) -> str:
        return self._last_checked

    @pyqtProperty(str, notify=changed)
    def updatesText(self) -> str:
        return self._updates_text

    @pyqtProperty(bool, notify=changed)
    def stale(self) -> bool:
        return self.system_stale

    @pyqtProperty(str, notify=changed)
    def driveText(self) -> str:
        return self._drive[0]

    @pyqtProperty(bool, notify=changed)
    def driveLow(self) -> bool:
        return self._drive[1]

    @pyqtProperty(str, notify=changed)
    def command(self) -> str:
        return self._command

    @pyqtProperty(bool, notify=changed)
    def busyNow(self) -> bool:
        return self._busy

    @pyqtProperty(bool, notify=changed)
    def idle(self) -> bool:
        return self._enabled

    @pyqtProperty(bool, notify=changed)
    def canCancel(self) -> bool:
        # Never offer to interrupt an active package installation. Killing the authentication wrapper does not
        # guarantee that rpm has stopped.
        return self._busy and self.action_name != "upgrading"

    @pyqtProperty(bool, notify=changed)
    def canInstall(self) -> bool:
        return self._enabled and self.platform in {"leap", "tumbleweed"} and self.updates_available is not False

    @pyqtProperty(str, notify=changed)
    def installText(self) -> str:
        return self._install_text

    @pyqtProperty(bool, notify=changed)
    def flatpakShown(self) -> bool:
        return flatpak_wanted()

    @pyqtProperty(bool, notify=changed)
    def canUpdateFlatpak(self) -> bool:
        return self._enabled and flatpak_wanted() and self.flatpak_available is not False

    @pyqtProperty(str, notify=changed)
    def flatpakText(self) -> str:
        return self._flatpak_text

    @pyqtProperty(bool, notify=changed)
    def licenses(self) -> bool:
        return self._licenses

    @licenses.setter
    def licenses(self, on: bool) -> None:
        if on != self._licenses:
            self._licenses = on
            self.changed.emit()

    @pyqtProperty(str, constant=True)
    def outputSoFar(self) -> str:
        return self.output_text

    # ------------------------------------------------------------------ questions and the window
    def ask(self, title: str, text: str, buttons: list[tuple[str, str]], default: str | None = "",
            kind: str = "question", destructive: str = "", field: str | None = None, field_label: str = "",
            choices: list[dict] | None = None, mono: bool = False) -> dict | None:
        """Ask in the window's question dialog and wait for the answer (as a message box would): the button's
        key, the text typed and the choice picked, or None when the dialog was cancelled or closed.
        default: the highlighted button's key; "" means the first button, None none."""
        if self.window and not self.window.isVisible():
            self.bring_to_front()
        self.ask_count += 1
        ask_id = self.ask_count
        loop, result = QEventLoop(), [None]
        self.asks[ask_id] = (loop, result)
        if default == "":
            default = buttons[0][0] if buttons else None
        self.askRequested.emit({
            "id": ask_id, "title": title, "text": text, "kind": kind, "mono": mono,
            "buttons": [{"key": key, "label": label, "primary": key == default, "destructive": key == destructive}
                        for key, label in buttons],
            "field": field is not None, "fieldText": field or "", "fieldLabel": field_label,
            "choices": choices or [], "choice": max(0, len(choices) - 1) if choices else -1,
        })
        loop.exec()
        del self.asks[ask_id]
        return result[0]

    @pyqtSlot(int, str, str, int)
    def answer(self, ask_id: int, key: str, text: str, choice: int) -> None:
        if ask_id not in self.asks:
            return
        loop, result = self.asks[ask_id]
        result[0] = {"button": key, "text": text, "choice": choice} if key else None
        loop.quit()

    def isVisible(self) -> bool:
        return bool(self.window and self.window.isVisible())

    def hide(self) -> None:
        if self.window:
            self.window.hide()

    def bring_to_front(self) -> None:
        if not self.window:
            return
        if self.window.visibility() == QWindow.Visibility.Minimized:
            self.window.showNormal()
        self.window.show()
        self.window.raise_()
        self.window.requestActivate()

    def leave_pages(self) -> None:
        self.leavePages.emit()
        self.showTab.emit(0)

    @pyqtSlot(result=bool)
    def closing(self) -> bool:
        """The window is being closed: True lets it close (and quit), False keeps it."""
        if self.quitting:
            return True
        if self.tray:                   # keep running in the tray, also while an operation runs
            QTimer.singleShot(0, self.hide)
            if not self.told_about_tray:
                self.told_about_tray = True
                self.tray.showMessage(self.app_name, "Still running in the system tray. Quit it from the tray icon's menu.",
                                      self.app_icon, 5000)
            return False
        if self.process and self.process.state() != QProcess.ProcessState.NotRunning:
            self.notice.emit("An update operation is still running. Cancel it before closing.", "information")
            return False
        return True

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
        if not hasattr(self, "own_file"):
            return
        stamp = self._file_stamp()
        if stamp is None or stamp == self.own_stamp or self.restart_asked:
            return      # unchanged, or being replaced right now (the timer fires again), or already asked
        if self.process and self.process.state() != QProcess.ProcessState.NotRunning:
            return      # called again when the running operation's checks are finished
        new_version = self._installed_version() or "a new version"
        if self.isVisible() and self.output_text.strip():
            # keep the user's update details on screen until they choose
            self.restart_asked = True
            self._append(f"\n{self.app_name} itself was updated to {new_version}.\n")
            if not self.ask("Restart Chameleon Updater?",
                            f"{self.app_name} itself was updated to {new_version}. Close this version and start "
                            "the new one now?\n\nThe update details shown now will be cleared.",
                            [("restart", "Restart")]):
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
                self.tray_menu = QMenu()
                self.tray_menu.addAction("Open " + self.app_name, self.bring_to_front)
                self.tray_menu.addAction("Check for Updates", self.background_check)
                self.tray_menu.addSeparator()
                self.tray_menu.addAction("Quit", self.quit_app)
                self.tray.setContextMenu(self.tray_menu)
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
            if self.isVisible() and self.window.visibility() != QWindow.Visibility.Minimized:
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

    @pyqtSlot()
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
        if self.isVisible() and self.window.isActive():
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
            self.notice.emit("An update operation is still running. Wait until it has finished.", "information")
            return
        self.quitting = True
        QApplication.instance().quit()

    def busy(self, quiet: bool = False) -> bool:
        """True (and says so, unless quiet) while a command runs: zypper allows one at a time."""
        if self.process and self.process.state() != QProcess.ProcessState.NotRunning:
            if not quiet:
                self.notice.emit("Wait until the running operation has finished.", "information")
            return True
        return False

    def start_switch(self, alias: str) -> None:
        """Replace installed packages with one repository's versions (zypper dup --from ALIAS
        --allow-vendor-change), through the same steps as an update: space check, licenses, problems."""
        self.upgrade_from = alias
        self._start_upgrade()

    def _check_platform(self) -> None:
        if self.platform == "unsupported":
            self._append("WARNING: This app supports openSUSE Leap and openSUSE Tumbleweed.\n")
        if not shutil.which("zypper"):
            self._append("ERROR: zypper was not found.\n")
            self._set_buttons(False)

    def _append(self, text: str) -> None:
        clean = MORE_PROMPT.sub("", ANSI_ESCAPE.sub("", text)).replace("\r", "")
        if not clean:
            return
        self.output_text += clean
        self.outputAppended.emit(clean)

    def _clear(self) -> None:
        self.output_text = ""
        self.outputReplaced.emit("")

    def _set_status(self, text: str, kind: str) -> None:
        self._status = (text, kind)
        self.changed.emit()

    def _set_busy(self, busy: bool, label: str = "") -> None:
        self._busy = busy
        if busy:
            self._status = (label.upper(), "busy")
        self._set_buttons(not busy)

    def _set_buttons(self, enabled: bool) -> None:
        self._enabled = enabled
        self.changed.emit()

    def _show_update_state(self, count: int | None, stale: bool) -> None:
        """The Install button after a check: no updates (greyed out) or how many there are."""
        if count is None or stale:
            self.updates_available = None          # unknown, or the list may miss updates: leave it usable
            self._install_text = "Install Updates"
        elif count == 0:
            self.updates_available = False
            self._install_text = "No Updates Available"
        else:
            self.updates_available = True
            self._install_text = f"Install Updates ({count})"
        self._update_tray_tooltip()
        self._set_buttons(not (self.process and self.process.state() != QProcess.ProcessState.NotRunning))

    def _run(self, program: str, arguments: list[str], action: str, display_command: str, clear: bool = True,
             interactive: bool = False) -> None:
        if self.process and self.process.state() != QProcess.ProcessState.NotRunning:
            return
        self.action_name = action
        self.interactive, self.prompt_pending = interactive, False
        if clear:
            self._clear()
        else:
            self._append("\n")
        self._append(f"$ {display_command}\n\n")
        self._command = display_command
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
        text = ANSI_ESCAPE.sub("", self.output_text)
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

    def choose_solution(self, problem: dict, waiting: bool) -> tuple[str, str] | None:
        """Let the user pick one of zypper's solutions for a dependency problem: (number, text), or None."""
        choices = [{"title": f"Solution {number}", "text": text} for number, text in problem["solutions"]]
        choices.append({"title": "Cancel the update (change nothing)", "text": ""})
        answer = self.ask(
            "Choose a solution",
            ("zypper is waiting for your answer. " if waiting else
             "The update stopped because zypper can't solve this dependency problem on its own. Nothing was "
             "changed. ") + "Choose how to solve it. Read each solution carefully: some remove packages or keep "
            "old versions.\n\n" + (problem["problem"] or "(zypper gave no details)"),
            [("ok", "Continue")], choices=choices)
        if not answer or not 0 <= answer["choice"] < len(problem["solutions"]):
            return None
        return problem["solutions"][answer["choice"]]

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
        choice = self.choose_solution(problem, waiting=True)
        self._answer(choice[0] if choice else "c")

    def _answer_other(self, text: str, question: str, match: re.Match) -> None:
        """A question this app doesn't know: show it and let the user answer."""
        context = "\n".join(text.splitlines()[-12:-1])
        options = [option for option in match.group("options").split("/") if option and "?" not in option]
        answer = self.ask("zypper asks", f"{context}\n\n{question.strip()}", [("ok", "Answer")],
                          field=match.group("default"), field_label=f"Answer (one of: {', '.join(options)})",
                          mono=True)
        if answer and answer["text"].strip():
            self._answer(answer["text"].strip())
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
            self._set_status("COMPLETE", "ready")
            self._append(f"\nCompleted successfully at {now}.\n")
            if self.action_name == "checking":
                text = self.output_text
                count = count_table_rows(text)
                stale = stale_repositories(text)
                if stale:
                    self._append(
                        f"\n{len(stale)} repositories are out of date, so this list may miss updates. "
                        "Press Refresh Repositories to update them; the check runs again afterwards.\n"
                    )
                self.system_count, self.system_stale = count, bool(stale)
                self._show_update_state(count, bool(stale))
                self._last_checked = now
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
                text = self.output_text[self.flatpak_output_start:]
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
                    and space_marker(self.output_text):
                QTimer.singleShot(0, self._offer_space)
            elif self.action_name == "upgrading" and needs_license(self.output_text):
                QTimer.singleShot(0, self._offer_license_retry)
            elif self.action_name == "upgrading" and cuda_driver_conflict(self.output_text):
                QTimer.singleShot(0, self._offer_cuda_lock)
            elif self.action_name == "upgrading" and not self.interactive and needs_solution(self.output_text):
                QTimer.singleShot(0, self._offer_solutions)
            self._set_status("ATTENTION", "attention")
            self._append(f"\nCommand ended with exit code {exit_code}. Review the details above.\n")
        self.process = None
        self.changed.emit()

    # ------------------------------------------------------------------ preferences
    @pyqtSlot(result="QVariantMap")
    def preferences(self) -> dict:
        state = packagekit_state()
        tray = QSystemTrayIcon.isSystemTrayAvailable()
        free, total = drive_space("/")
        if not tray:
            tray_text = "This desktop has no system tray."
        else:
            tray_text = "Closing the window keeps the app in the tray; quit it from the tray icon's menu."
            if refresh_timer_enabled():
                tray_text += " The repositories are refreshed every 6 hours by the timer installed with the app."
            else:
                tray_text += (" The repositories aren't refreshed automatically (the timer from install.sh isn't "
                              "enabled), so checks may miss new updates until you press Refresh Repositories.")
        return {
            "discoverOff": state == "masked", "packagekitPresent": state != "absent",
            "flathubFirst": discover_prefers_flatpak(), "flathubFirstAvailable": discover_flatpak_available(),
            "flatpak": setting_bool("flatpak/enabled", True), "flatpakInstalled": flatpak_path() is not None,
            "trayAvailable": tray, "tray": setting_bool("tray/enabled", False),
            "autostart": setting_bool("tray/autostart", False), "notify": setting_bool("tray/notify", True),
            "interval": setting_int("tray/interval_hours", 6, 1, 24), "trayText": tray_text,
            "tvNotice": setting_bool("tv/notice", True), "inBigscreen": in_bigscreen(),
            "passwordFreeAvailable": installer_path() is not None and helper_path() is not None,
            "driveText": f"{human_size(free)} free of {human_size(total)}",
        }

    @pyqtProperty(bool, notify=changed)
    def passwordFree(self) -> bool:
        return password_free()

    @pyqtSlot(bool)
    def setPasswordFree(self, on: bool) -> None:
        """Asks for the password once; the helper writes (or removes) the polkit rule for this user."""
        helper = helper_path()
        if on == password_free() or not helper or self.busy():
            self.changed.emit()             # the switch shows the real state again
            return
        if not shutil.which("pkexec"):
            self.notice.emit("pkexec is required for graphical administrator authentication.", "error")
            self.changed.emit()
            return
        if on and not self.ask(
                "Install updates without a password?",
                "Anyone using this computer as you, at the computer itself, can then install system and app "
                "updates without typing the administrator password: handy on a TV with a remote.\n\n"
                "Only installing updates is allowed. Repositories, signing keys, snapshots and everything else "
                "still ask for the password, and so does a connection over the network (SSH).\n\n"
                "Updates that need a decision (a package conflict) still ask for the password.",
                [("allow", "Allow")], default=None):
            self.changed.emit()
            return
        self.after_finish = lambda _code: self.changed.emit()
        self._run("/usr/bin/pkexec", [helper, "password-free", "on" if on else "off"],
                  "changing the password setting",
                  f"sudo chameleon-updater-helper password-free {'on' if on else 'off'}")

    @pyqtSlot("QVariantMap")
    def savePreferences(self, chosen: dict) -> None:
        if self.busy():
            return
        before = self.preferences()
        store = settings()
        store.setValue("tray/enabled", bool(chosen.get("tray")))
        store.setValue("tray/autostart", bool(chosen.get("autostart")))
        store.setValue("tray/notify", bool(chosen.get("notify")))
        store.setValue("tray/interval_hours", max(1, min(24, int(chosen.get("interval", 6)))))
        store.setValue("flatpak/enabled", bool(chosen.get("flatpak")))
        store.setValue("tv/notice", bool(chosen.get("tvNotice", True)))
        store.sync()
        self.apply_tray_settings()
        if self.system_count is not None:
            self._finish_check()
        else:
            self._set_buttons(True)
        self.leave_pages()
        flathub = bool(chosen.get("flathubFirst"))
        if before["flathubFirstAvailable"] and flathub != before["flathubFirst"]:
            self._append(set_discover_prefers_flatpak(flathub) + "\n")
        want_off, discover_off = bool(chosen.get("discoverOff")), before["discoverOff"]
        if not before["packagekitPresent"] or want_off == discover_off:
            if want_off and not notifier_hidden():      # PackageKit off already; make sure the pop-ups are too
                self._append(set_notifier_hidden(True) + "\n")
            return
        if not shutil.which("pkexec"):
            self.notice.emit("pkexec is required for graphical administrator authentication.", "error")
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
            self._drive = ("Unknown", False)
        else:
            low = free < LOW_SPACE or free < total * 0.1
            self._drive = (f"{human_size(free)} free" + (" (low on space)" if low else f" of {human_size(total)}"), low)
        self.changed.emit()

    @pyqtSlot(result=bool)
    def openSpace(self) -> bool:
        """Disk Space & Snapshots may open (nothing is running)."""
        if self.busy():
            return False
        self.space.reload()
        return True

    def run_helper(self, arguments: list[str], action: str, display_command: str, clear: bool = True) -> bool:
        """Run the administrator helper (snapper limits, deleting snapshots, freeing space) in the log."""
        helper = helper_path()
        if not helper or not shutil.which("pkexec"):
            self.notice.emit("The administrator helper (chameleon-updater-helper) or pkexec isn't installed.", "error")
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
            self.notice.emit("The package database lists leftover entries that can't be removed safely here "
                             "(details below). Running the update again often clears them.", "warning")
            return
        names = ", ".join(d["name"] for d in safe)
        if self.ask(
                "Remove leftover package entries?",
                text + f"\n\nFor {names}, every file of the old version also belongs to the new one and the old "
                "version has no scripts, so its entry can be removed from the package database without touching "
                "any files.\n\nRemove the old entries?\n\nCommand: sudo rpm -e --justdb --nodeps "
                + " ".join(d["old"] for d in safe), [("remove", "Remove Old Entries")]):
            self.run_helper(["fix-duplicates"] + [d["old"] for d in safe], "removing leftover package entries",
                            "sudo rpm -e --justdb --nodeps " + " ".join(d["old"] for d in safe), clear=False)

    def remove_unused_flatpaks(self) -> None:
        """flatpak uninstall --unused: runtimes and extensions no installed app needs any more."""
        flatpak = flatpak_path()
        if not flatpak:
            return
        self._run(flatpak, ["uninstall", "--unused", "-y", "--noninteractive"], "removing unused Flatpaks",
                  "flatpak uninstall --unused", clear=self.output_text == "")

    def _offer_space(self) -> None:
        """The helper stopped the update before it started: it doesn't fit on the system drive."""
        report = space_marker(self.output_text) or {}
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
        buttons = [] if report.get("tried") else [("free", "Free Up Space and Update")]
        buttons += [("manage", "Disk Space & Snapshots…"), ("anyway", "Update Anyway")]
        answer = self.ask("Not enough free space", text, buttons, kind="warning",
                          default=None if report.get("tried") else "free", destructive="anyway")
        clicked = answer["button"] if answer else ""
        if clicked == "free":
            self._start_upgrade(space="auto")
        elif clicked == "manage":
            if self.openSpace():
                self.showPage.emit("space")
        elif clicked == "anyway" and self.ask(
                "Update without enough space?",
                "If the drive fills up while packages are being installed, the update stops half-way and the "
                "system may not start. A snapshot rollback can usually repair that, but freeing space first is "
                "safer.\n\nUpdate anyway?", [("anyway", "Update Anyway")], kind="warning", default=None,
                destructive="anyway"):
            self._start_upgrade(space="skip")

    def _check_after_change(self) -> None:
        """After a refresh or an upgrade: check again, keeping the previous output above the new check's."""
        previous = self.output_text
        self.check_updates()
        if previous:
            self.output_text = previous.rstrip() + "\n\n" + self.output_text
            self.outputReplaced.emit(self.output_text)

    def check_flatpak(self) -> None:
        self.flatpak_output_start = len(self.output_text)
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
            self._flatpak_text = (f"Update Flatpak Apps ({self.flatpak_count})" if self.flatpak_count
                                  else "Flatpak Apps Up to Date" if self.flatpak_count == 0 else "Update Flatpak Apps")
        self._updates_text = " · ".join(parts)
        self._update_tray_tooltip()
        self._set_buttons(not (self.process and self.process.state() != QProcess.ProcessState.NotRunning))
        system_new = self.system_count if (self.system_count and not self.system_stale) else 0
        self._notify(system_new, (self.flatpak_count or 0) if flatpak_wanted() else 0)
        QTimer.singleShot(0, self.restart_if_replaced)     # an update just installed may have replaced this app
        QTimer.singleShot(0, self.look_for_duplicates)

    @pyqtSlot()
    def confirmFlatpakUpdate(self) -> None:
        """Apps installed for all users (system) need administrator rights: flatpak run through pkexec, with one
        password prompt. (Run as the user with --noninteractive, flatpak may not ask, so it was refused:
        "Flatpak system operation Deploy not allowed for user".) The user's own apps need no password."""
        flatpak = flatpak_path()
        if not flatpak or self.busy():
            return
        steps = []
        if flatpak_installed_refs(flatpak, "--system"):
            installer = installer_path()
            if installer and password_free():
                steps.append(("/usr/bin/pkexec", [installer, "flatpak"],
                              "sudo flatpak update --system --noninteractive -y   (no password: allowed in Preferences)"))
            else:
                steps.append(("/usr/bin/pkexec", [flatpak, "update", "--system", "--noninteractive", "-y"],
                              "sudo flatpak update --system --noninteractive -y"))
        if flatpak_installed_refs(flatpak, "--user"):
            steps.append((flatpak, ["update", "--user", "--noninteractive", "-y"],
                          "flatpak update --user --noninteractive -y"))
        if not steps:
            self.notice.emit("No Flatpak apps are installed.", "information")
            return
        if steps[0][0] == "/usr/bin/pkexec" and not shutil.which("pkexec"):
            self.notice.emit("pkexec is required for graphical administrator authentication.", "error")
            return
        commands = "\n".join(display for _program, _args, display in steps)
        password = "\n\nApps installed for all users need your administrator password." \
            if steps[0][0] == "/usr/bin/pkexec" and steps[0][1][1:2] != ["flatpak"] else ""
        if self.ask("Update Flatpak apps?", f"This updates all Flatpak apps and runtimes.\n\nCommand:\n{commands}{password}",
                    [("update", "Update")], default=None):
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

    @pyqtSlot()
    def check_updates(self) -> None:
        self._run(
            "/usr/bin/zypper",
            ["--non-interactive", "list-updates"],
            "checking",
            "zypper --non-interactive list-updates",
        )

    @pyqtSlot()
    def refreshRepositories(self) -> None:
        if not shutil.which("pkexec"):
            self.notice.emit("pkexec is required for graphical administrator authentication.", "error")
            return
        self._run(
            "/usr/bin/pkexec",
            ["/usr/bin/zypper", "--non-interactive", "refresh"],
            "refreshing",
            "sudo zypper --non-interactive refresh",
        )

    def upgrade_command(self) -> str:
        subcommand = "dup" if self.platform == "tumbleweed" else "update"
        command = f"sudo zypper --non-interactive {subcommand}"
        if self._licenses:
            command += " --auto-agree-with-licenses"
        return command

    @pyqtSlot()
    def confirmUpgrade(self) -> None:
        if self.busy():
            return
        operation_text = (
            "This will download and install the current Tumbleweed distribution snapshot."
            if self.platform == "tumbleweed"
            else "This will download and install all current updates for this Leap release."
        )
        if not self.ask("Install system updates?",
                        f"{operation_text}\n\nCommand: {self.upgrade_command()}\n\n"
                        "Close other applications and save your work before continuing.",
                        [("install", "Install Updates")], default=None):
            return
        self.upgrade_from = None
        self._start_upgrade()

    def _offer_license_retry(self) -> None:
        """zypper stopped because a package asks to accept its license, which it can't ask about here."""
        nvidia = "nvidia" in self.output_text.lower()
        which = (" It is probably the NVIDIA graphics driver from NVIDIA's repository, whose updates come with "
                 "NVIDIA's license.") if nvidia else ""
        self._append(
            "\nThe update stopped because a package asks you to accept its license agreement." + which +
            " Nothing was changed.\n")
        if self.ask("License agreement needed",
                    "The update stopped because a package asks you to accept its license agreement." + which +
                    " Nothing was changed.\n\nAccept the license agreements and run the update again?\n"
                    "(This turns on \"Accept license agreements\".)", [("accept", "Accept and Update")]):
            self.licenses = True
            self._start_upgrade()

    def _offer_cuda_lock(self) -> None:
        """CUDA's driver libraries would replace files of the NVIDIA driver from NVIDIA's openSUSE repository."""
        names = cuda_driver_conflict(self.output_text)
        if not names:
            return
        listed = ", ".join(names)
        explanation = (
            f"The update stopped because NVIDIA's CUDA repository offers its own driver libraries ({listed}) "
            "that would replace files of your NVIDIA driver from NVIDIA's openSUSE repository. Mixing the two "
            "driver versions breaks the NVIDIA driver (nvidia-smi, CUDA), so zypper stopped. Nothing was changed."
        )
        self._append("\n" + explanation + "\n")
        if not self.ask("NVIDIA driver conflict",
                        explanation + "\n\n"
                        f"Lock {listed}, so zypper never installs them (your NVIDIA driver and CUDA keep working), "
                        f"and run the update again?\n\nCommand: sudo zypper addlock {' '.join(names)}\n"
                        f"(Undo later with: sudo zypper removelock {' '.join(names)})",
                        [("lock", "Lock and Update")]):
            return
        if not shutil.which("pkexec"):
            self.notice.emit("pkexec is required for graphical administrator authentication.", "error")
            return
        # the update starts once the lock is in place (a moment later: this command's output is finished first)
        self.after_success = lambda: QTimer.singleShot(0, self._start_upgrade)
        self._run("/usr/bin/pkexec", ["/usr/bin/zypper", "--non-interactive", "addlock"] + names,
                  "locking", f"sudo zypper addlock {' '.join(names)}", clear=False)

    def _offer_solutions(self) -> None:
        """zypper --non-interactive cancelled at a dependency problem: let the user choose and run it again."""
        problem = solver_problem(self.output_text)
        if not problem:
            return
        choice = self.choose_solution(problem, waiting=False)
        if not choice:
            return
        self.solver_answers = [(problem["problem"], choice[1])]
        self._append(f"\nRunning the update again with solution {choice[0]}; you'll be asked about any other problem.\n")
        self._start_upgrade(interactive=True)

    def _start_upgrade(self, interactive: bool = False, space: str = "") -> None:
        if not shutil.which("pkexec"):
            self.notice.emit("pkexec is required for graphical administrator authentication.", "error")
            return
        subcommand = "dup" if self.platform == "tumbleweed" else "update"
        command = self.upgrade_command()
        # --auto-agree-with-licenses is an option of dup/update: it goes after the subcommand (before it,
        # zypper stops with "The flag --auto-agree-with-licenses is not known", exit code 2)
        args = ["/usr/bin/zypper", "--non-interactive", subcommand]
        if self._licenses:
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
        installer = installer_path()
        if installer and password_free() and not interactive and not self.upgrade_from:
            # no password (Preferences): the installer chooses zypper's arguments itself
            if not space:
                space = "skip" if not setting_bool("space/check", True) else \
                    ("auto" if setting_bool("space/auto", False) else "check")
            args = [installer, "system"] + {"check": [], "auto": ["--auto-free"], "skip": ["--no-check"]}[space]
            if self._licenses:
                args.append("--licenses")
            if space != "skip":
                command = "check free space, then " + command
            self._run("/usr/bin/pkexec", args, "upgrading", command + "   (no password: allowed in Preferences)")
            return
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

    @pyqtSlot()
    def cancelProcess(self) -> None:
        if not self.process:
            return
        if self.ask("Cancel running operation?",
                    "Interrupting zypper during package installation can leave the system in an unfinished state.\n\n"
                    "Cancel only if the process is clearly stuck.", [("stop", "Stop It")], kind="warning",
                    default=None, destructive="stop") and self.process:
            self.process.terminate()

    @pyqtSlot(result=str)
    def changelog(self) -> str:
        data_home = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
        candidates = (
            data_home / "tumbleweed-updater" / "CHANGELOG.txt",
            Path(__file__).with_name("CHANGELOG.txt"),
            Path("/usr/share/doc/tumbleweed-updater/CHANGELOG.txt"),
            Path("/usr/share/doc/packages/chameleon-updater/CHANGELOG.txt"),
        )
        for changelog in candidates:
            try:
                if changelog.is_file():
                    return changelog.read_text(encoding="utf-8")
            except OSError:
                continue
        return "The CHANGELOG.txt file could not be found."


def listen_for_other_copies(window: "Updater", server_name: str) -> QLocalServer:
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


def qml_file(name: str = "Main.qml") -> Path:
    return Path(__file__).resolve().with_name("qml") / name


# ---------------------------------------------------------------------- TV notice (Plasma Bigscreen)
# Bigscreen has no system tray and shows no desktop notifications, so --tv-notice (started at login by
# /etc/xdg/autostart) checks in the background and puts a small "Updates available" in a corner of the TV.

BIGSCREEN_SHELL = "org.kde.plasma.bigscreen"
TV_CHECK_HOURS = 3                  # the repositories are refreshed every 6 hours by the timer
TV_RETRY_MINUTES = 5                # a video plays or the screen saver runs: try again later
TV_REPEAT_HOURS = 24                # the same updates are mentioned again after a day


def in_bigscreen(environ=os.environ) -> bool:
    return (environ.get("PLASMA_DEFAULT_SHELL") == BIGSCREEN_SHELL
            or environ.get("DESKTOP_SESSION", "").startswith("plasma-bigscreen"))


def updates_text(system: int, flatpak: int) -> str:
    """'3 system updates and 1 app update' (Flatpaks are the TV's apps)."""
    parts = []
    if system:
        parts.append(f"{system} system update{'s' if system != 1 else ''}")
    if flatpak:
        parts.append(f"{flatpak} app update{'s' if flatpak != 1 else ''}")
    return " and ".join(parts)


def tv_notice_due(system: int, flatpak: int, last: dict, now: float) -> bool:
    """Show the notice: there are updates, and more than were last shown or the last notice is a day old."""
    if system + flatpak == 0:
        return False
    if system > last.get("system", 0) or flatpak > last.get("flatpak", 0):
        return True
    return now - last.get("time", 0) >= TV_REPEAT_HOURS * 3600


def tv_last_notice() -> dict:
    store = settings()
    try:
        return {"time": float(store.value("tv/last_time", 0)), "system": int(store.value("tv/last_system", 0)),
                "flatpak": int(store.value("tv/last_flatpak", 0))}
    except (TypeError, ValueError):
        return {"time": 0.0, "system": 0, "flatpak": 0}


def tv_save_notice(last: dict) -> None:
    store = settings()
    store.setValue("tv/last_time", last["time"])
    store.setValue("tv/last_system", last["system"])
    store.setValue("tv/last_flatpak", last["flatpak"])
    store.sync()


def screen_in_use() -> bool:
    """Something keeps the screen on (a video plays, a game runs) or the screen saver shows: not now."""
    try:
        from PyQt6.QtDBus import QDBusArgument, QDBusConnection, QDBusInterface
    except ImportError:
        return False
    bus = QDBusConnection.sessionBus()
    policy = QDBusInterface("org.kde.Solid.PowerManagement", "/org/kde/Solid/PowerManagement/PolicyAgent",
                            "org.kde.Solid.PowerManagement.PolicyAgent", bus)
    if policy.isValid():
        from PyQt6.QtCore import QMetaType
        reply = policy.call("HasInhibition", QDBusArgument(4, QMetaType.Type.UInt.value))  # 4 = the screen
        if reply.arguments() and reply.arguments()[0] is True:
            # Bigscreen's own "keep the screen on" (on by default) is always there: then only apps count
            if not bigscreen_keeps_screen_on() or app_inhibitions(list_inhibitions()):
                return True
    saver = QDBusInterface("org.freedesktop.ScreenSaver", "/ScreenSaver", "org.freedesktop.ScreenSaver", bus)
    if saver.isValid():
        reply = saver.call("GetActive")
        if reply.arguments() and reply.arguments()[0] is True:
            return True
    return media_playing(bus)


def bigscreen_keeps_screen_on(config_dirs: list | None = None) -> bool:
    """Plasma Bigscreen's setting (plasmabigscreenrc [General] pmInhibitionEnabled, true unless set): its home
    screen keeps the screen on and the computer awake all the time."""
    import configparser
    if config_dirs is None:
        config_dirs = [os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")]
        config_dirs += (os.environ.get("XDG_CONFIG_DIRS") or "/etc/xdg").split(":")
    for folder in config_dirs:      # the first file that sets it wins, as in KConfig
        parser = configparser.ConfigParser(strict=False, interpolation=None)
        try:
            parser.read(Path(folder) / "plasmabigscreenrc", encoding="utf-8")
        except (OSError, configparser.Error):
            continue
        if parser.has_option("General", "pmInhibitionEnabled"):
            return parser.get("General", "pmInhibitionEnabled").strip().lower() in ("true", "1", "yes")
    return True


def list_inhibitions() -> list:
    """PowerDevil's inhibitions: [[who, why], ...] (busctl, because PyQt's D-Bus can't unpack a(ss) simply)."""
    try:
        result = subprocess.run(["busctl", "--user", "--json=short", "call", "org.kde.Solid.PowerManagement",
                                 "/org/kde/Solid/PowerManagement/PolicyAgent", "org.kde.Solid.PowerManagement.PolicyAgent",
                                 "ListInhibitions"], capture_output=True, text=True, timeout=5)
        return json.loads(result.stdout)["data"][0] if result.returncode == 0 else []
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, IndexError):
        return []


def app_inhibitions(inhibitions: list) -> list:
    """Leave out the Plasma shell's own (Bigscreen's home screen holds one while its setting is on)."""
    return [entry for entry in inhibitions
            if entry and str(entry[0]).lower() not in ("plasmashell", "org.kde.plasmashell", "plasma-bigscreen")]


def media_playing(bus) -> bool:
    """A media player (Chrome, VacuumTube, Plank Stream…) says over MPRIS that it is playing, also music
    with the screen allowed to turn off."""
    from PyQt6.QtDBus import QDBusInterface
    names = bus.interface().registeredServiceNames()
    for name in (names.value() if hasattr(names, "value") else names) or []:
        if not name.startswith("org.mpris.MediaPlayer2."):
            continue
        properties = QDBusInterface(name, "/org/mpris/MediaPlayer2", "org.freedesktop.DBus.Properties", bus)
        properties.setTimeout(1000)
        reply = properties.call("Get", "org.mpris.MediaPlayer2.Player", "PlaybackStatus")
        status = reply.arguments()[0] if reply.arguments() else None
        status = status.variant() if hasattr(status, "variant") else status
        if status == "Playing":
            return True
    return False


class TvNotice(QObject):
    """Checks without administrator rights (zypper list-updates, flatpak remote-ls) and shows the notice."""

    def __init__(self, first_check_seconds: int = 90) -> None:
        super().__init__()
        self.engine: QQmlApplicationEngine | None = None
        self.window = None
        self.process: QProcess | None = None
        self.system = 0
        self.flatpak = 0
        self.pending = False
        self.check_timer = QTimer(self)
        self.check_timer.timeout.connect(self.check)
        self.check_timer.start(TV_CHECK_HOURS * 3600 * 1000)
        self.retry_timer = QTimer(self)
        self.retry_timer.setSingleShot(True)
        self.retry_timer.timeout.connect(self.show_if_due)
        QTimer.singleShot(first_check_seconds * 1000, self.check)

    def check(self) -> None:
        if not setting_bool("tv/notice", True) or (self.process and self.process.state() != QProcess.ProcessState.NotRunning):
            return
        self._run("/usr/bin/zypper", ["--non-interactive", "list-updates"], self._zypper_done)

    def _run(self, program: str, args: list, done) -> None:
        process = QProcess(self)
        environment = QProcessEnvironment.systemEnvironment()
        environment.insert("LC_ALL", "C")
        process.setProcessEnvironment(environment)
        process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        process.finished.connect(lambda code, _status: done(code, bytes(process.readAll()).decode(errors="replace")))
        process.finished.connect(process.deleteLater)
        self.process = process
        process.start(program, args)
        if not process.waitForStarted(3000):
            self.process = None
            process.deleteLater()

    def _zypper_done(self, code: int, text: str) -> None:
        if code != 0:               # zypper is busy (an update runs) or failed: the next round checks again
            self.process = None
            return
        self.system = count_table_rows(text)
        if flatpak_wanted():
            self._run(flatpak_path() or "flatpak", ["remote-ls", "--updates", "--columns=application,branch"],
                      self._flatpak_done)
        else:
            self._flatpak_done(0, "")

    def _flatpak_done(self, code: int, text: str) -> None:
        self.process = None
        self.flatpak = count_flatpak_updates(text) if code == 0 else 0
        last = tv_last_notice()
        if self.system < last["system"] or self.flatpak < last["flatpak"]:
            # some were installed: count from here, so new ones are mentioned again
            last["system"], last["flatpak"] = min(self.system, last["system"]), min(self.flatpak, last["flatpak"])
            tv_save_notice(last)
        self.pending = tv_notice_due(self.system, self.flatpak, last, time.time())
        self.show_if_due()

    def show_if_due(self) -> None:
        if not self.pending or not setting_bool("tv/notice", True):
            return
        if screen_in_use():
            try:        # test hook: seconds between tries
                retry = int(os.environ.get("CHAMELEON_TV_NOTICE_RETRY", TV_RETRY_MINUTES * 60))
            except ValueError:
                retry = TV_RETRY_MINUTES * 60
            self.retry_timer.start(retry * 1000)
            return
        self.pending = False
        tv_save_notice({"time": time.time(), "system": self.system, "flatpak": self.flatpak})
        verb = "is" if self.system + self.flatpak == 1 else "are"
        self.show(f"{updates_text(self.system, self.flatpak)} {verb} ready. "
                  "Open Update Now from Applications to install them.")

    def show(self, message: str) -> None:
        if self.window is None:
            self.engine = QQmlApplicationEngine()
            for name in ("TvNoticeLayer.qml", "TvNotice.qml"):      # layer-shell when it is installed
                self.engine.load(QUrl.fromLocalFile(str(qml_file(name))))
                if self.engine.rootObjects():
                    break
            if not self.engine.rootObjects():
                print("The TV notice couldn't be loaded.", file=sys.stderr)
                return
            self.window = self.engine.rootObjects()[0]
        self.window.setProperty("heading", "Updates available")
        self.window.setProperty("message", message)
        QMetaObject.invokeMethod(self.window, "present")


def run_tv_notice(app: QApplication) -> int:
    """--tv-notice: only in Plasma Bigscreen, one per user, and not when turned off in Preferences."""
    forced = os.environ.get("CHAMELEON_TV_NOTICE_FORCE") == "1"         # test hook: any session
    if not (in_bigscreen() or forced) or not setting_bool("tv/notice", True):
        return 0
    server_name = f"chameleon-updater-tv-{os.getuid()}"
    other = QLocalSocket()
    other.connectToServer(server_name)
    if other.waitForConnected(500):
        return 0
    QLocalServer.removeServer(server_name)
    server = QLocalServer()
    server.listen(server_name)
    app.setQuitOnLastWindowClosed(False)
    try:
        first = int(os.environ.get("CHAMELEON_TV_NOTICE_FIRST", "90"))   # test hook: seconds before the first check
    except ValueError:
        first = 90
    notice = TvNotice(first)
    app.tv_notice = (notice, server)        # kept alive with the app
    return app.exec()


# ---------------------------------------------------------------------- Update Now (TV)
# tumbleweed-updater --tv (the "Update Now" tile): a full-screen page for the remote. It checks, installs the
# updates with chameleon-updater-install (no password when allowed in Preferences), shows the progress, and
# offers a restart. What needs a decision is left to the full window.

ZYPPER_STEP = re.compile(r"\((\d+)/(\d+)\)")
ZYPPER_ITEM = re.compile(r"(Retrieving|Installing|Removing)(?: package)?:?\s+(\S+)")


def zypper_progress(line: str) -> tuple[str, int, int, str] | None:
    """('Installing', 12, 15, 'name-1.2') from a zypper output line, or None."""
    step, item = ZYPPER_STEP.search(line), ZYPPER_ITEM.search(line)
    if not step or not item:
        return None
    return item.group(1), int(step.group(1)), int(step.group(2)), item.group(2)


def progress_fraction(phase: str, done: int, total: int) -> float:
    """Downloading is the first third of the bar, installing the rest."""
    part = done / total if total else 0.0
    return part / 3 if phase == "Retrieving" else 1 / 3 + 2 * part / 3


class TvUpdate(QObject):
    changed = pyqtSignal()

    def __init__(self) -> None:
        super().__init__()
        self._state, self._heading, self._message, self._detail = "checking", "", "", ""
        self._progress = -1.0
        self.system = self.flatpak = 0
        self.steps: list = []
        self.process: QProcess | None = None
        self.output = ""
        self.pending = ""
        self.licenses = False
        self.make_room = False
        self.restart_needed = False
        self.window = None
        os_info = read_os_release()
        self.platform = detect_platform(os_info)[0]
        self.fake = os.environ.get("CHAMELEON_TV_FAKE")         # test hook: a script standing in for the commands

    # ---------------------------------------------------------------- properties for the page
    @pyqtProperty(str, notify=changed)
    def state(self) -> str:
        return self._state

    @pyqtProperty(str, notify=changed)
    def heading(self) -> str:
        return self._heading

    @pyqtProperty(str, notify=changed)
    def message(self) -> str:
        return self._message

    @pyqtProperty(str, notify=changed)
    def detail(self) -> str:
        return self._detail

    @pyqtProperty(float, notify=changed)
    def progress(self) -> float:
        return self._progress

    def _show(self, state: str, heading: str, message: str = "", detail: str = "", progress: float = -1.0) -> None:
        self._state, self._heading, self._message, self._detail, self._progress = state, heading, message, detail, progress
        self.changed.emit()

    # ---------------------------------------------------------------- running commands
    def _start(self, kind: str, program: str, args: list, done) -> None:
        if self.fake:
            program, args = self.fake, [kind]
        process = QProcess(self)
        environment = QProcessEnvironment.systemEnvironment()
        environment.insert("LC_ALL", "C")
        process.setProcessEnvironment(environment)
        process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.output, self.pending = "", ""
        process.readyRead.connect(lambda: self._read(process))
        process.finished.connect(lambda code, _status: self._finished(process, code, done))
        self.process = process
        process.start(program, args)

    def _read(self, process: QProcess) -> None:
        text = bytes(process.readAll()).decode(errors="replace")
        self.output += text
        self.pending += text.replace("\r", "\n")
        *lines, self.pending = self.pending.split("\n")
        for line in lines:
            found = zypper_progress(line) if self._state == "updating" else None
            if found:
                phase, done, total, name = found
                verb = {"Retrieving": "Downloading", "Installing": "Installing", "Removing": "Removing"}[phase]
                self._detail = f"{verb} {done} of {total}: {name}"
                self._progress = progress_fraction(phase, done, total)
                self.changed.emit()

    def _finished(self, process: QProcess, code: int, done) -> None:
        self._read(process)
        process.deleteLater()
        self.process = None
        done(code, self.output)

    # ---------------------------------------------------------------- checking
    @pyqtSlot()
    def check(self) -> None:
        self._show("checking", "Looking for updates…")
        self._start("check-system", "/usr/bin/zypper", ["--non-interactive", "list-updates"], self._system_checked)

    def _system_checked(self, code: int, text: str) -> None:
        if code != 0:
            self._show("failed", "Couldn't look for updates",
                       "Another update may be running, or the network isn't ready. Try again in a moment.")
            return
        self.system = count_table_rows(text)
        if flatpak_wanted():
            self._start("check-flatpak", flatpak_path() or "flatpak",
                        ["remote-ls", "--updates", "--columns=application,branch"], self._flatpak_checked)
        else:
            self._flatpak_checked(0, "")

    def _flatpak_checked(self, code: int, text: str) -> None:
        self.flatpak = count_flatpak_updates(text) if code == 0 else 0
        if self.system + self.flatpak == 0:
            self._show("none", "Everything is up to date", "There are no updates to install.")
            return
        verb = "is" if self.system + self.flatpak == 1 else "are"
        note = "" if password_free() or self.fake else " You'll be asked for the administrator password."
        self._show("ready", "Updates are ready",
                   f"{updates_text(self.system, self.flatpak)} {verb} ready to install. This takes a few minutes: "
                   f"don't turn off the TV while updating.{note}")

    # ---------------------------------------------------------------- updating
    def _system_step(self) -> tuple:
        installer = installer_path()
        if installer:
            args = [installer, "system"] + (["--auto-free"] if self.make_room else []) \
                + (["--licenses"] if self.licenses else [])
        else:   # a source checkout: the helper (always asks for the password)
            sub = "dup" if self.platform == "tumbleweed" else "update"
            args = [helper_path() or HELPER_NAME, "update", "--check"] + (["--auto-free"] if self.make_room else []) \
                + ["--", "--non-interactive", sub] + (["--auto-agree-with-licenses"] if self.licenses else [])
        return ("system", "/usr/bin/pkexec", args)

    def _flatpak_steps(self) -> list:
        flatpak = flatpak_path()
        if not flatpak or not self.flatpak or not flatpak_wanted():
            return []
        steps = []
        if self.fake or flatpak_installed_refs(flatpak, "--system"):
            installer = installer_path()
            args = [installer, "flatpak"] if installer else [flatpak, "update", "--system", "--noninteractive", "-y"]
            steps.append(("flatpak-system", "/usr/bin/pkexec", args))
        if self.fake or flatpak_installed_refs(flatpak, "--user"):
            steps.append(("flatpak-user", flatpak, ["update", "--user", "--noninteractive", "-y"]))
        return steps

    @pyqtSlot()
    def updateNow(self) -> None:
        if self.process:
            return
        self.restart_needed = False
        self.steps = ([self._system_step()] if self.system else []) + self._flatpak_steps()
        self._next_step()

    @pyqtSlot()
    def retryWithRoom(self) -> None:
        self.make_room = True
        self.updateNow()

    @pyqtSlot()
    def acceptLicenses(self) -> None:
        self.licenses = True
        self.updateNow()

    def _next_step(self) -> None:
        if not self.steps:
            self._all_done()
            return
        kind, program, args = self.steps.pop(0)
        heading = "Installing system updates…" if kind == "system" else "Updating apps…"
        self._show("updating", heading, "Don't turn off the TV until this has finished.", "", -1.0)
        self._start(kind, program, args, lambda code, text: self._step_done(kind, code, text))

    def _step_done(self, kind: str, code: int, text: str) -> None:
        if code in (126, 127) and kind != "flatpak-user":     # the steps run through pkexec
            # 126: the password prompt was closed (or not allowed); 127: no authentication agent
            self.steps = []
            self._show("ready", "Updates are ready", "The administrator password wasn't given, so nothing was installed.")
            return
        if kind == "system":
            if code in (0, 102, 103):
                self.system = 0
                self.restart_needed = self.restart_needed or code == 102
            elif code == NOT_ENOUGH_SPACE and not self.make_room:
                self.steps = []
                marker = space_marker(text) or {}
                need = human_size(marker.get("need", 0)) if marker.get("need") else "more"
                self._show("space", "Not enough free space",
                           f"The update needs about {need} of free space. Chameleon Updater can make room by removing "
                           "downloaded packages and the oldest update snapshots (it keeps the last one).")
                return
            elif needs_license(text) and not self.licenses:
                self.steps = []
                self._show("licenses", "A license needs to be accepted",
                           "Some packages in this update come with a license to accept (for example drivers or codecs).")
                return
            else:
                self.steps = []
                self._show("problem", "This update needs a decision",
                           "zypper stopped with a question it can't answer by itself, such as a package conflict. "
                           "Finish it in Chameleon Updater with a keyboard and mouse. Nothing was changed.")
                return
        elif code != 0:
            self.steps = []
            self._show("failed", "The apps couldn't be updated",
                       "The Flatpak update stopped. Try again in a moment.", text.strip().splitlines()[-1][:160] if text.strip() else "")
            return
        self._next_step()

    def _all_done(self) -> None:
        settings().setValue("tv/last_system", 0)      # the TV notice counts from here
        settings().setValue("tv/last_flatpak", 0)
        if self.restart_needed:
            self._show("restart", "Updates are installed", "Restart the TV to finish. Until then it keeps running the old system.")
        else:
            self._show("done", "Updates are installed", "Everything is up to date.")

    # ---------------------------------------------------------------- the buttons
    @pyqtSlot()
    def restart(self) -> None:
        if self.fake:
            QProcess.startDetached(self.fake, ["restart"])
        else:
            try:
                from PyQt6.QtDBus import QDBusConnection, QDBusInterface
                shutdown = QDBusInterface("org.kde.Shutdown", "/Shutdown", "org.kde.Shutdown", QDBusConnection.sessionBus())
                if shutdown.isValid():
                    shutdown.call("logoutAndReboot")       # Plasma ends the session cleanly, then restarts
                    return
            except ImportError:
                pass
            QProcess.startDetached(systemctl_path(), ["reboot"])

    @pyqtSlot()
    def openUpdater(self) -> None:
        installed = shutil.which("tumbleweed-updater")
        if installed:
            QProcess.startDetached(installed, [])
        else:
            QProcess.startDetached(sys.executable, [str(Path(__file__).resolve())])
        self.close()

    @pyqtSlot()
    def close(self) -> None:
        if self.process:
            return                  # never in the middle of an update
        QApplication.instance().quit()


def run_tv_update(app: QApplication) -> int:
    """--tv: the Update Now page (one at a time)."""
    server_name = f"chameleon-updater-tvupdate-{os.getuid()}"
    other = QLocalSocket()
    other.connectToServer(server_name)
    if other.waitForConnected(500):
        return 0
    QLocalServer.removeServer(server_name)
    server = QLocalServer()
    server.listen(server_name)
    tv = TvUpdate()
    engine = QQmlApplicationEngine()
    engine.setInitialProperties({"backend": tv})
    engine.load(QUrl.fromLocalFile(str(qml_file("TvUpdate.qml"))))
    if not engine.rootObjects():
        print("The Update Now page couldn't be loaded.", file=sys.stderr)
        return 1
    app.tv_update = (tv, engine, server)
    QTimer.singleShot(300, tv.check)
    return app.exec()


def main() -> int:
    # Plasma's look for the window's controls, unless the user chose another style
    os.environ.setdefault("QT_QUICK_CONTROLS_STYLE", "org.kde.desktop")
    app = QApplication(sys.argv)
    app.setApplicationName(GENERIC_APP_NAME)
    app.setOrganizationName("Gumshoe.Tech")
    arguments = sys.argv[1:]
    start_in_tray = "--tray" in arguments
    restarted = "--restart" in arguments        # started again by the installer after an update
    server_name = f"tumbleweed-updater-{os.getuid()}"

    if "--quit" in arguments:
        return quit_running_copy(server_name)
    if "--tv-notice" in arguments:
        return run_tv_notice(app)
    if "--tv" in arguments:
        return run_tv_update(app)

    # One copy per user: a second start (from the menu) brings up the running one, e.g. the one in the tray.
    other = QLocalSocket()
    other.connectToServer(server_name)
    if other.waitForConnected(500):
        if not start_in_tray and not restarted:
            other.write(b"show\n")
            other.waitForBytesWritten(500)
        other.disconnectFromServer()
        return 0
    updater = Updater()
    app.setWindowIcon(updater.app_icon)
    engine = QQmlApplicationEngine()
    engine.setInitialProperties({"backend": updater})
    engine.load(QUrl.fromLocalFile(str(qml_file())))
    if not engine.rootObjects():
        print("The window couldn't be loaded. Are kf6-kirigami-imports and kirigami-addons6 installed?",
              file=sys.stderr)
        return 1
    updater.start(engine.rootObjects()[0])
    server = listen_for_other_copies(updater, server_name)
    updater.copy_server = server

    if start_in_tray or (restarted and updater.tray_wanted()):
        if not updater.tray_wanted():
            return 0                    # the tray was turned off since this autostart entry was written
        # at login, give the network a moment; after an update, check soon
        QTimer.singleShot((5 if restarted else 90) * 1000, updater.background_check)
    else:
        updater.bring_to_front()
        QTimer.singleShot(350, updater.check_updates)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
