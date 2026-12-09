# Chameleon Updater

**Updater Version Beta .10**

Part of [Chameleon Tweaks](https://github.com/nhaas11/chameleon-tweaks):
everyday system settings for openSUSE.

A focused Qt 6 desktop interface for checking and installing updates on openSUSE
Leap and Tumbleweed. It detects the platform automatically and displays its
version in the System card.

## Features

- Checks for available package updates at startup
- Refreshes repositories with graphical administrator authentication
- Runs `zypper dup` on Tumbleweed or `zypper update` on Leap
- Displays live, readable zypper output
- Offers to pin the updater to the KDE Plasma taskbar during installation
- Reads an independently editable plain-text change log
- Requires confirmation before making system changes
- Optional automatic acceptance of package license agreements
- Prevents the window from closing while an operation is running
- Warns before interrupting a package operation
- **Settings › Preferences** can turn off system updates in KDE Discover, so they
  run only through this app (see below)
- Also checks for and installs **Flatpak** app updates (can be turned off)
- Optionally runs in the **system tray**, checks for updates on a schedule and
  shows a notification when updates are available (see below)

## Install

The easiest way is the `chameleon-updater` package from the Chameleon Tweaks
repository; see [Chameleon Tweaks](https://github.com/nhaas11/chameleon-tweaks).
Updates then arrive with your normal system updates.

Or install it with the script: download all files into a folder.

Open a terminal in this folder and run:

```bash
chmod +x install.sh uninstall.sh
./install.sh
```

Then search the Plasma application menu for **Chameleon Updater**. The System
card shows whether it is running on Tumbleweed or Leap.

The installer adds `python3-qt6` if it is not already installed.

If Chameleon Updater is running (also in the system tray), the installer closes
it first. Afterwards it starts the new version in the system tray when **Keep
running in the system tray** is on, also if it wasn't running at that moment. While it is installing updates,
the installer stops without changing anything: run it again when they're done.

The installer also enables `tumbleweed-updater-refresh.timer`, which refreshes
the repositories every 6 hours so the system tray's checks see new updates.

The installer asks whether to add the updater to the Plasma taskbar. Answer
**Yes** or **No**. Automatic pinning requires a running KDE Plasma session.

## Preferences: turn off Discover's system updates

KDE Discover installs system updates through PackageKit, and PackageKit often
conflicts with zypper ("System management is locked", half-finished updates).
**Settings › Preferences… › Turn off system updates in Discover** (Ctrl+,):

- stops PackageKit and keeps it from starting
  (`sudo systemctl mask --now packagekit.service`, through the password dialog),
- hides Discover's update notifications for your user
  (`~/.config/autostart/org.kde.discover.notifier.desktop` with `Hidden=true`).

Discover can still install Flatpak apps (from Flathub) and firmware updates,
but not apps from the openSUSE repositories: install those with zypper. Other
tools that use PackageKit stop working too, such as Cockpit's Software Updates
page. Untick the option to undo both (`systemctl unmask packagekit.service`, and
the notifier starts again).

**Open apps from Flathub first in Discover** makes Flathub Discover's default
source: when an app is in both Flathub and the openSUSE repositories, Discover
shows and installs the Flathub version, which works with PackageKit turned off.
The other source stays on the app's page. It's the same setting as the
"Make default" button in Discover's Settings (`currentApplicationBackend` in
`~/.config/discoverrc`, written with `kwriteconfig6`), needs no password, and
unticking it lets Discover choose again. Reopen Discover after changing it.

## Flatpak apps

zypper doesn't see Flatpak apps, so the updater checks them separately with
`flatpak remote-ls --updates` (as your user, no password) and shows both counts:
**System** and **Flatpak**. **Update Flatpak Apps** updates
apps installed for all users with `sudo flatpak update --system` (through the
password dialog, one prompt), then your own apps with `flatpak update --user`
(no password). Notifications include both. Turn it off in
**Settings › Preferences… › Flatpak**. The button is hidden when Flatpak isn't
installed.

## Preferences: system tray and notifications

**Settings › Preferences… › System tray:**

- **Keep running in the system tray**: closing the window keeps the app in the
  tray; click the icon to open it, or use its menu (Open, Check for Updates,
  Quit). It checks for updates every 1 to 24 hours (6 by default).
- **Start in the system tray when I log in**: adds
  `~/.config/autostart/tumbleweed-updater.desktop` (removed again when you turn
  it off). The first check runs 90 seconds after login.
- **Show a notification when updates are available**: once for each new number
  of updates, not on every check. Clicking it opens the app.

Starting the app from the menu while it runs in the tray brings up that window
instead of a second copy. The preferences are kept in
`~/.config/Gumshoe.Tech/openSUSE Updater.conf` (the file keeps the app's earlier
name, so settings carry over).

The check runs as your user, which can't refresh the repositories. So the
installer also adds a timer that refreshes them every 6 hours as root
(`tumbleweed-updater-refresh.timer`; it only downloads repository data and
installs nothing). Without it, checks only see new updates after **Refresh
Repositories** or another refresh.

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
`--auto-agree-with-licenses` after the `dup` or `update` subcommand (it is an
option of those subcommands). For example, Tumbleweed uses:

```bash
sudo zypper --non-interactive dup --auto-agree-with-licenses
```

Without it, an update that needs a license accepted (for example a new NVIDIA
driver from NVIDIA's repository) stops with "Aborting installation due to the
need for license confirmation". The app then explains this and offers to accept
the licenses and run the update again.

With NVIDIA's CUDA repository added next to NVIDIA's openSUSE driver
repository, `zypper dup` can stop with a file conflict: CUDA's own driver
libraries (`libnvidia-ml`, `libnvidia-cfg-G07`) would replace files of the
installed driver. The app recognizes this and offers to lock those packages
(`sudo zypper addlock libnvidia-ml libnvidia-cfg-G07`) and run the update again.

If zypper requires an interactive decision that cannot be safely answered in
non-interactive mode, it stops and reports the issue in the output panel.

## Uninstall

```bash
./uninstall.sh
```

## Name

This app was called openSUSE Updater until Beta .08. openSUSE and the Geeko
are trademarks of SUSE LLC; Chameleon Updater is a community project, not an
official openSUSE or SUSE product.
