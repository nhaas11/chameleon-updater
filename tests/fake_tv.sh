#!/bin/bash
# Stands in for zypper, flatpak and pkexec in the Update Now tests (CHAMELEON_TV_FAKE): $1 is the step.
case "$1" in
check-system)
    printf 'S | Repository | Name | Current | Available | Arch\n--+------------+------+---------+-----------+-----\n'
    for i in 1 2 3; do echo "v | Slowroll | pkg$i | 1 | 2 | x86_64"; done ;;
check-flatpak) printf 'org.example.App\tstable\n' ;;
system)
    for i in 1 2 3; do echo "Retrieving: pkg$i-2.x86_64 (Slowroll) ($i/3), 1.2 MiB"; done
    for i in 1 2 3; do echo "($i/3) Installing: pkg$i-2.x86_64 ....[done]"; done
    case "${FAKE_SYSTEM:-ok}" in
    ok) exit 0 ;;
    reboot) exit 102 ;;
    space) echo 'CHAMELEON-SPACE {"need": 5368709120, "free": 1073741824, "total": 10737418240, "download": 1, "tried": false}'; exit 75 ;;
    license) echo "Aborting installation due to the need for license confirmation."; exit 4 ;;
    conflict) echo "Problem: 1: the installed foo conflicts with bar"; exit 4 ;;
    cancel) exit 126 ;;
    esac ;;
flatpak-system|flatpak-user) echo "Updating org.example.App"; exit 0 ;;
esac
