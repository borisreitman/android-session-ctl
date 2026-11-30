#!/usr/bin/env bash
# The sample app through its plugin, ending with the guarded erase allowed by --yes, and the logs. Starts on any screen of
# the app; ends on the home screen. It ERASES the sample app's saved data.
#
#   use_plugin.sh <device nickname> <screenshot folder> [<log mark>]
#
# The logs shown are those since the mark, from `logs mark`; without one, since the script began.
set -euo pipefail
[[ ($# == 2 || $# == 3) && -n $1 && -n $2 ]] || {
    echo "usage: ${0##*/} <device nickname> <screenshot folder> [<log mark>]" >&2; exit 2; }
DEVICE=$1
source "$(dirname "$0")/common.sh"
SHOTS=$(absolute "$2")
MARK=${3:-}
if [[ -z $MARK ]]; then
    run logs mark
    MARK=$(python3 -c 'import json,sys; print(json.load(sys.stdin)["mark"])' <<<"$LAST")
fi

run plugin.sample help
run plugin.sample status
run plugin.sample greet Android
run plugin.sample load
run plugin.sample screen
run plugin.sample open settings
run plugin.sample screen
run plugin.sample state
run screenshot "$SHOTS/settings.png"
run --yes plugin.sample erase
run plugin.sample restart
run plugin.sample greet "$DEVICE"
run plugin.sample logs "$MARK"
run logs --tag SAMPLE --since "$MARK" --text
run logs --crash --since "$MARK"
