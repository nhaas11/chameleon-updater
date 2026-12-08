# openSUSE Leap and Tumbleweed Updater

**Updater Version Beta .03**

A focused Qt 6 desktop interface for checking and installing updates on openSUSE
Leap and Tumbleweed. It detects the platform automatically and displays its
version in the System card.

## Features

- Checks for available package updates at startup
- Refreshes repositories with graphical administrator authentication
- Calls itself **Tumbleweed Updater** or **Leap Updater**, based on the system
- Runs `zypper dup` on Tumbleweed or `zypper update` on Leap
- Displays live, readable zypper output
- Offers to pin the updater to the KDE Plasma taskbar during installation
- Reads an independently editable plain-text change log
- Requires confirmation before making system changes
- Optional automatic acceptance of package license agreements
- Prevents the window from closing while an operation is running
- Warns before interrupting a package operation

## Install

Download all files into a Directory, then.

Open a terminal in this folder and run:

```bash
chmod +x install.sh uninstall.sh
./install.sh
```

Then search the Plasma application menu for **openSUSE Updater**. The window
title changes automatically to **Tumbleweed Updater** or **Leap Updater**.

The installer adds `python3-qt6` if it is not already installed.

The installer asks whether to add the updater to the Plasma taskbar. Answer
**Yes** or **No**. Automatic pinning requires a running KDE Plasma session.

## Editable change log

The app's **Change Log** button reads this plain-text file:

```text
~/.local/share/tumbleweed-updater/CHANGELOG.txt
```

You can edit that file at any time. Running the installer again does not
overwrite it. If `XDG_DATA_HOME` is set, the file is stored there instead of
`~/.local/share`.

## Run without installing

```bash
sudo zypper install python3-qt6
python3 tumbleweed_updater.py
```

## Security and command behavior

The interface shows familiar `sudo zypper ...` command text, but launches the
privileged command through `pkexec`. This provides a desktop authentication
dialog and prevents the application from handling or retaining your password.

On Tumbleweed, the update command is equivalent to:

```bash
sudo zypper --non-interactive dup
```

On Leap, the update command is equivalent to:

```bash
sudo zypper --non-interactive update
```

If automatic license acceptance is selected, the app adds
`--auto-agree-with-licenses` before the `dup` or `update` subcommand. For
example, Tumbleweed uses:

```bash
sudo zypper --non-interactive --auto-agree-with-licenses dup
```

If zypper requires an interactive decision that cannot be safely answered in
non-interactive mode, it stops and reports the issue in the output panel.

## Uninstall

```bash
./uninstall.sh
```
