#!/usr/bin/env bash
# Open Settings by tapping coordinates, check that a ref from the screen left behind is stale, and fill in the settings.
# Starts on the home screen, with Settings in view; ends on Settings.
#
#   open_settings.sh <device nickname>
set -euo pipefail
[[ $# == 1 && -n $1 ]] || { echo "usage: ${0##*/} <device nickname>" >&2; exit 2; }
DEVICE=$1
source "$(dirname "$0")/common.sh"

run wait --fragment HomeFragment --timeout 10
run find settings_button
FOUND=$(python3 -c 'import json,sys; e=json.load(sys.stdin)[0]; print(e["ref"], *e["center"])' <<<"$LAST")
read -r REF X Y <<<"$FOUND"
run tap "$X" "$Y"
run wait --fragment SettingsFragment --timeout 10
refused click "$REF"
run text
run click notify_checkbox
run type pin_input "1234"
run hide-keyboard
