#!/usr/bin/env bash
# Look at the screen, then fill the name field and press Greet, by ref, id and text. Starts and ends on the home screen.
#
#   greet_by_hand.sh <device nickname>
set -euo pipefail
[[ $# == 1 && -n $1 ]] || { echo "usage: ${0##*/} <device nickname>" >&2; exit 2; }
DEVICE=$1
source "$(dirname "$0")/common.sh"
ref_of() { awk -v id="$1" '$2 == id { print $1; exit }' <<<"$LAST"; }

run wait --fragment HomeFragment --timeout 10
run snapshot --text
GREET=$(ref_of greet_button)
run find greet_button
run type name_input "Ada"
run click "$GREET"
run wait --text "Hello, Ada" --timeout 10
run type name_input " Lovelace" --append
run click greet_button
run type name_input "Zoë 👋"
run click Greet
run text
run type name_input "Grace"
run type --focused " Hopper" --submit
run click greet_button
run hide-keyboard
