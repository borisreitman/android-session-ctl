#!/usr/bin/env bash
# Open Settings by tapping coordinates, check that a ref from the screen left behind is stale, and fill in the settings.
# Starts on the home screen, with Settings in view; ends on Settings.
#
#   open_settings.sh <device nickname>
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

ctl wait --fragment HomeFragment --timeout 10
MATCHES=$(ctl find settings_button) || { echo "$MATCHES"; exit 1; }
echo "$MATCHES"
FOUND=$(python3 -c 'import json,sys; e=json.load(sys.stdin)[0]; print(e["ref"], *e["center"])' <<<"$MATCHES")
read -r REF X Y <<<"$FOUND"
ctl tap "$X" "$Y"
ctl wait --fragment SettingsFragment --timeout 10
refused click "$REF"
ctl text
ctl click notify_checkbox
ctl type pin_input "1234"
ctl hide-keyboard
