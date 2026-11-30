#!/usr/bin/env bash
# Look at the screen, then fill the name field and press Greet, by ref, id and text. Starts and ends on the home screen.
#
#   greet_by_hand.sh <device nickname>
set -euo pipefail
[[ $# == 1 && -n $1 ]] || { echo "usage: ${0##*/} <device nickname>" >&2; exit 2; }
DEVICE=$1
cd "$(dirname "$0")"
ctl() {
    printf '\n$ %s\n' "$*" >&2
    android-session-ctl -d "$DEVICE" --plugin-dir ../automation "$@" && sleep "${PAUSE:-0.8}"
}

ctl wait --fragment HomeFragment --timeout 10
SNAPSHOT=$(ctl snapshot --text) || { echo "$SNAPSHOT"; exit 1; }
echo "$SNAPSHOT"
GREET=$(awk '$2 == "greet_button" { print $1; exit }' <<<"$SNAPSHOT")
ctl find greet_button
ctl type name_input "Ada"
ctl click "$GREET"
ctl wait --text "Hello, Ada" --timeout 10
ctl type name_input " Lovelace" --append
ctl click greet_button
ctl type name_input "Zoë 👋"
ctl click Greet
ctl text
ctl type name_input "Grace"
ctl type --focused " Hopper" --submit
ctl click greet_button
ctl hide-keyboard
