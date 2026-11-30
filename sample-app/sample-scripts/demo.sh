#!/usr/bin/env bash
# An automation demo on the sample app, filmed with `record start` / `record stop`, with notes in the recording's
# history saying what each part tests. Each part is a script here, which can also be run by itself.
#
#   sample-app/sample-scripts/demo.sh <device nickname> [<output folder>]
#
# It needs `android-session-ctl` on the PATH. The phone must be registered, unlocked, and have the resident helper and
# the sample app on it. The demo ERASES the sample app's saved data. The video shows whatever is on the screen,
# notifications and the home screen included. The output folder is ~/Movies/android-session-ctl unless given.
set -euo pipefail
[[ ($# == 1 || $# == 2) && -n $1 ]] || { echo "usage: ${0##*/} <device nickname> [<output folder>]" >&2; exit 2; }
DEVICE=$1
OUT=${2:-$HOME/Movies/android-session-ctl}
mkdir -p "$OUT"
OUT=$(cd "$OUT" && pwd)
SHOTS="$OUT/demo-screenshots"
cd "$(dirname "$0")"
ctl() { android-session-ctl -d "$DEVICE" "$@"; }

./restart_app.sh "$DEVICE"   # not part of the film

ctl record start --session demo --dir "$OUT" --time-limit 180
trap 'ctl record stop' EXIT
sleep 1.5

ctl recording-annotation "First, check the phone, the helper and the sample app, then restart the app"
./check_app.sh "$DEVICE"
MARK=$(ctl logs mark | python3 -c 'import json,sys; print(json.load(sys.stdin)["mark"])')

ctl recording-annotation "Look at the screen, then fill the name field and press Greet, by ref, id and text"
./greet_by_hand.sh "$DEVICE"

ctl recording-annotation "Now, test waiting for slow loading. A disabled button and an ambiguous target must be refused"
./load_items.sh "$DEVICE" "$SHOTS"

ctl recording-annotation "Open Settings by tapping coordinates. An old ref must be refused as stale. The PIN is redacted in this log"
./open_settings.sh "$DEVICE"

ctl recording-annotation "Erase data is guarded: both of these must be refused. Then go back"
./check_guards.sh "$DEVICE"

ctl recording-annotation "Now, the same app through its plugin, ending with the guarded erase allowed by --yes, and the logs"
./use_plugin.sh "$DEVICE" "$SHOTS" "$MARK"
sleep 1.5
