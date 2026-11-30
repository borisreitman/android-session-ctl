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
SHOTS=$2
[[ $SHOTS == /* ]] || SHOTS=$PWD/$SHOTS
cd "$(dirname "$0")"
ctl() {
    printf '\n$ %s\n' "$*" >&2
    android-session-ctl -d "$DEVICE" --plugin-dir ../automation "$@" && sleep "${PAUSE:-0.8}"
}
MARK=${3:-}
if [[ -z $MARK ]]; then
    ANSWER=$(ctl logs mark) || { echo "$ANSWER"; exit 1; }
    echo "$ANSWER"
    MARK=$(python3 -c 'import json,sys; print(json.load(sys.stdin)["mark"])' <<<"$ANSWER")
fi

ctl plugin.sample help
ctl plugin.sample status
ctl plugin.sample greet Android
ctl plugin.sample load
ctl plugin.sample screen
ctl plugin.sample open settings
ctl plugin.sample screen
ctl plugin.sample state
ctl screenshot "$SHOTS/settings.png"
ctl --yes plugin.sample erase
ctl plugin.sample restart
ctl plugin.sample greet "$DEVICE"
ctl plugin.sample logs "$MARK"
ctl logs --tag SAMPLE --since "$MARK" --text
ctl logs --crash --since "$MARK"
