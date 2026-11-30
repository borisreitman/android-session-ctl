#!/usr/bin/env bash
# An automation demo on the sample app, filmed with `record start` / `record stop`, with notes in the recording's
# history saying what each part tests. Each part is a script here, which can also be run by itself.
#
#   sample-app/sample-scripts/demo.sh <device nickname> [<output folder>]
#
# The phone must be registered, unlocked, and have the resident helper and the sample app on it. The demo ERASES the
# sample app's saved data. The video shows whatever is on the screen, notifications and the home screen included.
# The output folder is ~/Movies/android-session-ctl unless given. Set ASC to run another `android-session-ctl`.
set -euo pipefail
[[ ($# == 1 || $# == 2) && -n $1 ]] || { echo "usage: ${0##*/} <device nickname> [<output folder>]" >&2; exit 2; }
DEVICE=$1
source "$(dirname "$0")/common.sh"
OUT=$(absolute "${2:-$HOME/Movies/android-session-ctl}")
mkdir -p "$OUT"
OUT=$(cd "$OUT" && pwd)
SHOTS="$OUT/demo-screenshots"

recording=0
finish() {
    if [[ $recording == 1 ]]; then
        recording=0
        ctl record stop
    fi
}
trap finish EXIT

# A note for whoever reads the history.
note() {
    printf '\n# %s\n' "$*"
    ctl recording-annotation "$*" || { echo "FAILED: annotation"; exit 1; }
    sleep 0.5
}

# Not part of the film.
"$SCRIPTS/restart_app.sh" "$DEVICE"

ctl record start --session demo --dir "$OUT" --time-limit 180
recording=1
sleep 1.5

note "First, check the phone, the helper and the sample app, then restart the app"
"$SCRIPTS/check_app.sh" "$DEVICE"
run logs mark
MARK=$(python3 -c 'import json,sys; print(json.load(sys.stdin)["mark"])' <<<"$LAST")

note "Look at the screen, then fill the name field and press Greet, by ref, id and text"
"$SCRIPTS/greet_by_hand.sh" "$DEVICE"

note "Now, test waiting for slow loading. A disabled button and an ambiguous target must be refused"
"$SCRIPTS/load_items.sh" "$DEVICE" "$SHOTS"

note "Open Settings by tapping coordinates. An old ref must be refused as stale. The PIN is redacted in this log"
"$SCRIPTS/open_settings.sh" "$DEVICE"

note "Erase data is guarded: both of these must be refused. Then go back"
"$SCRIPTS/check_guards.sh" "$DEVICE"

note "Now, the same app through its plugin, ending with the guarded erase allowed by --yes, and the logs"
"$SCRIPTS/use_plugin.sh" "$DEVICE" "$SHOTS" "$MARK"
sleep 1.5

finish
