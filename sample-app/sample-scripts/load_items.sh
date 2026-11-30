#!/usr/bin/env bash
# Load the items and wait for them, with refusals and a timeout on the way. Starts and ends on the home screen.
#
#   load_items.sh <device nickname> <screenshot folder>
set -euo pipefail
[[ $# == 2 && -n $1 && -n $2 ]] || { echo "usage: ${0##*/} <device nickname> <screenshot folder>" >&2; exit 2; }
DEVICE=$1
source "$(dirname "$0")/common.sh"
SHOTS=$(absolute "$2")

run wait --fragment HomeFragment --timeout 10
PAUSE=0 run click load_button
PAUSE=0 refused click load_button
run wait --text "Loading" --gone --timeout 10
run wait --text "Loaded 3 items" --id item_name --timeout 10
refused click item_name
run scroll down
run scroll up
run swipe 540 1500 540 900 300   # fits screens 720 pixels wide and up
run screenshot "$SHOTS/home.png"
refused wait --text "Nothing like this" --timeout 2
