#!/usr/bin/env bash
# Check that Erase data is guarded, then go back. Starts on Settings; ends on the home screen.
#
#   check_guards.sh <device nickname>
set -euo pipefail
[[ $# == 1 && -n $1 ]] || { echo "usage: ${0##*/} <device nickname>" >&2; exit 2; }
DEVICE=$1
source "$(dirname "$0")/common.sh"

run wait --fragment SettingsFragment --timeout 10
refused click erase_button
refused plugin.sample erase
run press back
run wait --fragment HomeFragment --timeout 10
