# Chameleon Updater

**Updater Version Beta .92**

Part of [Chameleon Tweaks](https://github.com/nhaas11/chameleon-tweaks):
everyday system settings for openSUSE.

A focused desktop app for checking and installing updates on openSUSE Leap and
Tumbleweed, built with Kirigami like the other Chameleon apps. It detects the
platform automatically and displays its version in the System card. The window
has three tabs (Updates, Repositories, Signing Keys); Preferences, Disk Space &
Snapshots and the Change Log are in the menu (⋮) at the top right.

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
- **the menu (⋮) › Preferences** can turn off system updates in KDE Discover, so they
  run only through this app (see below)
- Also checks for and installs **Flatpak** app updates (can be turned off)
- Optionally runs in the **system tray**, checks for updates on a schedule and
  shows a notification when updates are available (see below)
- Checks that an update **fits on the system drive** before installing it, and
  manages **snapshots** and free space (see below)
- **Repositories** and **Signing Keys** tabs: add, remove, prioritize and
  refresh repositories such as Packman or NVIDIA, switch packages to a
  repository, and manage the keys rpm trusts (see below)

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

The installer adds `python3-qt6` and the Kirigami packages the window needs (`kf6-kirigami-imports`, `kf6-qqc2-desktop-style`, `kirigami-addons6`, `qt6-declarative-imports`) if they are missing.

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
**the menu (⋮) › Preferences… › Turn off system updates in Discover** (Ctrl+,):

- stops PackageKit and keeps it from starting
  (`sudo systemctl mask --now packagekit.service`, through the password dialog),
- hides Discover's update notifications for your user
  (`~/.config/autostart/org.kde.discover.notifier.desktop` with `Hidden=true`).

Discover can still install Flatpak apps (from Flathub) and firmware updates,
but not apps from the openSUSE repositories: install those with zypper. Other
tools that use PackageKit stop working too. Cockpit hides its Software Updates
page and its line in the Health card ("Checking for package updates…", which
would otherwise never finish) while PackageKit is off: the package installs
`/etc/cockpit/packagekit.override.json`, which shows the page only when
PackageKit isn't masked, so it comes back by itself when PackageKit is turned
on again, whatever turned it off. Untick the option to undo both (`systemctl unmask packagekit.service`, and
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
**the menu (⋮) › Preferences… › Flatpak**. The button is hidden when Flatpak isn't
installed.

## Preferences: system tray and notifications

**the menu (⋮) › Preferences… › System tray:**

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

## Preferences: install updates without a password

**the menu (⋮) › Preferences… › Password › Install updates without asking for
my password** lets you install system and Flatpak updates without typing the
administrator password, for example on a TV with only a remote.

- No password is stored. Switching the option on asks for the password once
  and writes a polkit rule, `/etc/polkit-1/rules.d/49-chameleon-updater.rules`.
- The rule covers one program, `chameleon-updater-install`, which only installs
  updates: it sets zypper's arguments itself (`dup` on Tumbleweed and Slowroll,
  `update` on Leap, after the free-space check) or runs
  `flatpak update --system`.
- It applies only to your user, and only at the computer itself. A connection
  over the network (SSH) still needs the password.
- Repositories, signing keys, snapshots, switching packages and updates that
  need a decision (a package conflict) still ask for the password.
- Switching the option off, or removing the package, deletes the rule.

## On the TV (Plasma Bigscreen)

Plasma Bigscreen has no system tray and shows no desktop notifications. In a
Bigscreen session Chameleon Updater starts a small background check at login
(`tumbleweed-updater --tv-notice`, from `/etc/xdg/autostart`). Every 3 hours
it looks for system and Flatpak updates, without administrator rights, and
shows **Updates available** in the top right corner of the TV for 12 seconds.
The notice never takes the remote's focus.

- It shows when there are more updates than last time, otherwise at most once
  a day.
- It waits while something plays (an app keeps the screen on, or a media player
  such as Chrome or VacuumTube reports over MPRIS that it is playing) or the
  screen saver runs, and shows after playback stops. Bigscreen's own "keep the
  screen on" setting doesn't count.
- It is drawn above full-screen apps through layer-shell when
  `layer-shell-qt6-imports` is installed, otherwise as an ordinary window that
  stays on top.
- Turn it off in **Preferences › TV (Plasma Bigscreen)**.

In other Plasma sessions the background check ends at once.

**Update Now** (in Bigscreen's Applications row; `tumbleweed-updater --tv`) is
one full-screen page made for the remote: it says how many updates are ready,
installs them with **Update now**, shows a large progress bar, and offers
**Restart now** when the update needs it. Arrows move between the buttons, OK
presses one, Back closes the page (not while updating). It asks for the
administrator password unless **Install updates without asking for my
password** is on (see above). When there isn't enough free space it can make
room and try again, and it can accept a package license; a question zypper
can't answer by itself, such as a package conflict, is left to the main
window, which it opens.

## Disk space and snapshots

On a btrfs system with snapper, every update leaves a "before" and an "after"
snapshot. The old files stay on the drive as long as the "before" snapshot
exists, so snapshots can fill the drive until updates fail and the desktop
stops working.

Before installing updates, the updater asks zypper how big the update is
(`zypper dup --dry-run`) and compares that with the free space. It counts
about three times the download size: the downloaded packages, the new files,
and the old files the "before" snapshot keeps, plus 1 GiB. If the update
doesn't fit, nothing is changed and the updater offers to:

- **Free Up Space and Update**: remove snapshots beyond snapper's limits
  (`snapper cleanup number`), the downloaded packages (`zypper clean --all`),
  then the oldest update snapshots, a before/after pair at a time, until the
  update fits. The newest pair, the running system's snapshot and the default
  snapshot are always kept.
- open **Disk Space & Snapshots**, or **Update Anyway**.

**the menu (⋮) › Disk Space & Snapshots** (also in Preferences) has:

- whether to check before updates, and whether to free up space automatically
  instead of asking;
- snapper's limits in `/etc/snapper/configs/root`: how many update snapshots
  and important snapshots to keep (`NUMBER_LIMIT`, `NUMBER_LIMIT_IMPORTANT`),
  how much of the drive snapshots may use and how much to keep free
  (`SPACE_LIMIT`, `FREE_LIMIT`, only with btrfs quotas on), and hourly
  snapshots (`TIMELINE_CREATE`), with presets, including one for drives under
  64 GB. Saving runs `snapper cleanup number` straight away;
- the list of snapshots with the space only each one uses, and deleting the
  selected ones (with their before/after partner). The running and default
  snapshots can't be deleted;
- **Free Up Space**: snapshots beyond the limits, downloaded packages, the
  system log down to 200 MB (`journalctl --vacuum-size=200M`), unused Flatpak
  runtimes (`flatpak uninstall --unused`) and compacting the drive
  (`btrfs balance start -dusage=50 /`).

These steps run in `/usr/libexec/tumbleweed-updater/chameleon-updater-helper`
through `pkexec`. Its polkit action, `tech.gumshoe.chameleon-updater.helper`,
asks for the administrator password and remembers it for a few minutes. The
helper accepts only these jobs; for updates it runs zypper only with `dup` or
`update` and the options the app uses (`--from` only with `dup` and an existing
repository).

Your home folder is often on the same drive. If freeing up system space isn't
enough, look for large files there (for example with Filelight).

## Repositories and signing keys

The **Repositories** tab lists every repository with who provides it
(openSUSE, a community project on the openSUSE Build Service, or a third
party), its priority, and whether it's enabled and refreshed automatically.
Reading the list needs no password.

- **Add…**: well-known repositories with the right address for your openSUSE
  version (Packman, NVIDIA, Chameleon Tweaks, Visual Studio Code, Google
  Chrome on x86_64), or any address. The app downloads the repository's
  signing key and shows its owner and fingerprint before anything is added;
  for the well-known repositories it also says whether the key is the one it
  expects, and warns if it isn't. Only a key you approve is imported
  (`rpmkeys --import`), then `zypper addrepo` and `zypper refresh` run.
  After adding Packman it offers to switch your packages to it.
- **Edit…** (or double-click): name, priority (a lower number wins; 99 is
  normal), enabled, automatic refresh (`zypper modifyrepo`).
- **Remove…** (`zypper removerepo`), **Refresh Selected**
  (`zypper refresh --force`).
- **Switch Packages to It…**: `zypper dup --from ALIAS --allow-vendor-change`,
  run like an update (free-space check, licenses, dependency problems).

Turning off or removing one of openSUSE's own repositories asks first.

The **Signing Keys** tab lists the keys rpm trusts to check packages
(`gpg-pubkey` entries), openSUSE's and SUSE's own first. Import a key from a
file or a web address (you see its fingerprint first), or remove keys; removing
an openSUSE or SUSE key warns that openSUSE's own updates would stop.

Changes run in the administrator helper (below), and their output shows on
the Updates tab. The helper imports a key only if the file holds exactly the
keys you approved, and changes only repositories that exist.

## Leftover package entries

If an update is interrupted between installing a package's new version and
removing the old one (for example rpm crashes with "Segmentation fault"), rpm
lists both versions, and later updates can report conflicts. After each update
check the updater runs `chameleon-updater-helper duplicates` (no password
needed) to find packages installed twice with the same name and architecture,
skipping kernels and other packages meant to be installed in several versions.

When every file of the older entry also belongs to the newer one and the older
entry has no scripts, it offers to remove only the database entry:

```bash
sudo rpm -e --justdb --nodeps <old package>
```

The helper checks those conditions again as root before doing it. Otherwise
it explains what it found and changes nothing.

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
sudo zypper install python3-qt6 kf6-kirigami-imports kf6-qqc2-desktop-style kirigami-addons6 qt6-declarative-imports
python3 tumbleweed_updater.py
python3 -m unittest discover -s tests     # the tests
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
