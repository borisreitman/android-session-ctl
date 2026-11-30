#!/usr/bin/env bash
# Check that Erase data is guarded, then go back. Starts on Settings; ends on the home screen.
#
#   check_guards.sh <device nickname>
set -euo pipefail
[[ $# == 1 && -n $1 ]] || { echo "usage: ${0##*/} <device nickname>" >&2; exit 2; }
DEVICE=$1
cd "$(dirname "$0")"
ctl() {
    printf '\n$ %s\n' "$*" >&2
    android-session-ctl -d "$DEVICE" --plugin-dir ../automation "$@" && sleep "${PAUSE:-0.8}"
}
# A step that is meant to be refused or to time out.
refused() {
    if ctl "$@"; then echo "UNEXPECTED SUCCESS: $*"; exit 1; fi
    sleep "${PAUSE:-1}"
}

ctl wait --fragment SettingsFragment --timeout 10
refused click erase_button
refused plugin.sample erase
ctl press back
ctl wait --fragment HomeFragment --timeout 10
