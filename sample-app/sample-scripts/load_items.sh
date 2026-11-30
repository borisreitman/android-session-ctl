#!/usr/bin/env bash
# Load the items and wait for them, with refusals and a timeout on the way. Starts and ends on the home screen.
#
#   load_items.sh <device nickname> <screenshot folder>
set -euo pipefail
[[ $# == 2 && -n $1 && -n $2 ]] || { echo "usage: ${0##*/} <device nickname> <screenshot folder>" >&2; exit 2; }
DEVICE=$1
SHOTS=$2
[[ $SHOTS == /* ]] || SHOTS=$PWD/$SHOTS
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
PAUSE=0 ctl click load_button
PAUSE=0 refused click load_button
ctl wait --text "Loading" --gone --timeout 10
ctl wait --text "Loaded 3 items" --id item_name --timeout 10
refused click item_name
ctl scroll down
ctl scroll up
ctl swipe 540 1500 540 900 300   # fits screens 720 pixels wide and up
ctl screenshot "$SHOTS/home.png"
refused wait --text "Nothing like this" --timeout 2
