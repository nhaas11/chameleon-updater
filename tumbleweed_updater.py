#!/usr/bin/env python3
"""A friendly graphical front end for openSUSE Leap and Tumbleweed updates."""

from __future__ import annotations

import html
import os
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

try:
    from PyQt6.QtCore import QProcess, Qt, QTimer
    from PyQt6.QtGui import QColor, QFont, QIcon, QTextCursor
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


GENERIC_APP_NAME = "openSUSE Updater"
VERSION = "Beta .03"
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
        return "tumbleweed", "Tumbleweed Updater", "openSUSE Tumbleweed", version
    if "leap" in searchable:
        return "leap", "Leap Updater", "openSUSE Leap", version
    return "unsupported", GENERIC_APP_NAME, os_info.get("NAME", "Unknown Linux system"), version


class UpdaterWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.process: QProcess | None = None
        self.action_name = ""
        self.pending_upgrade = False
        self.os_info = read_os_release()
        self.platform, self.app_name, self.system_name, self.system_version = detect_platform(self.os_info)

        self.setWindowTitle(f"{self.app_name} {VERSION}")
        self.setMinimumSize(820, 600)
        icon = Path(__file__).with_name("tumbleweed-updater.svg")
        if icon.exists():
            self.setWindowIcon(QIcon(str(icon)))

        self._build_ui()
        self._apply_style()
        self._check_platform()
        QTimer.singleShot(350, self.check_updates)

    def _build_ui(self) -> None:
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
            QPlainTextEdit {
                background: #030712; border: 1px solid #374151; border-radius: 8px;
                padding: 10px; color: #d1fae5; selection-background-color: #0f766e;
            }
            QProgressBar { border: 0; background: #1f2937; height: 5px; }
            QProgressBar::chunk { background: #14b8a6; }
            QCheckBox { color: #d1d5db; spacing: 8px; }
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
        clean = ANSI_ESCAPE.sub("", text).replace("\r", "")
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
        self.upgrade_button.setEnabled(enabled and self.platform in {"leap", "tumbleweed"})

    def _run(self, program: str, arguments: list[str], action: str, display_command: str) -> None:
        if self.process and self.process.state() != QProcess.ProcessState.NotRunning:
            return
        self.action_name = action
        self.output.clear()
        self._append(f"$ {display_command}\n\n")
        self.command_label.setText(f"Command: {display_command}")
        self._set_busy(True, action)

        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.process.readyReadStandardOutput.connect(self._read_output)
        self.process.finished.connect(self._process_finished)
        self.process.errorOccurred.connect(self._process_error)
        self.process.start(program, arguments)

    def _read_output(self) -> None:
        if self.process:
            data = bytes(self.process.readAllStandardOutput()).decode("utf-8", errors="replace")
            self._append(data)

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
                shown = str(count) if count else "System current or none listed"
                if stale:
                    shown += "<br><span style='color:#fbbf24'>Repositories out of date: refresh them</span>"
                    self._append(
                        f"\n{len(stale)} repositories are out of date, so this list may miss updates. "
                        "Press Refresh Repositories to update them; the check runs again afterwards.\n"
                    )
                self.update_count_label.setText(f"<b>Updates</b><br>{shown}")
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
            if self.action_name in ("refreshing", "upgrading"):
                self.process = None
                QTimer.singleShot(0, self._check_after_change)
                return
        else:
            self.status_badge.setText("ATTENTION")
            self.status_badge.setStyleSheet("background:#7f1d1d;color:#fecaca;")
            self._append(f"\nCommand ended with exit code {exit_code}. Review the details above.\n")
        self.process = None

    def _check_after_change(self) -> None:
        """After a refresh or an upgrade: check again, keeping the previous output above the new check's."""
        previous = self.output.toPlainText()
        self.check_updates()
        if previous:
            self.output.moveCursor(QTextCursor.MoveOperation.Start)
            self.output.insertPlainText(previous.rstrip() + "\n\n")
            self.output.moveCursor(QTextCursor.MoveOperation.End)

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
            command = f"sudo zypper --non-interactive --auto-agree-with-licenses {subcommand}"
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
        if not shutil.which("pkexec"):
            QMessageBox.critical(self, self.app_name, "pkexec is required for graphical administrator authentication.")
            return

        args = ["/usr/bin/zypper", "--non-interactive"]
        if self.license_checkbox.isChecked():
            args.append("--auto-agree-with-licenses")
        args.append(subcommand)
        self._run("/usr/bin/pkexec", args, "upgrading", command)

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
        if self.process and self.process.state() != QProcess.ProcessState.NotRunning:
            QMessageBox.information(self, self.app_name, "An update operation is still running. Cancel it before closing.")
            event.ignore()
            return
        event.accept()


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName(GENERIC_APP_NAME)
    app.setOrganizationName("Gumshoe.Tech")
    window = UpdaterWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
