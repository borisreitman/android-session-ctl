#!/usr/bin/env bash
# Start the sample app afresh: on the home screen, with nothing typed. Saved data stays.
#
#   restart_app.sh <device nickname>
set -euo pipefail
[[ $# == 1 && -n $1 ]] || { echo "usage: ${0##*/} <device nickname>" >&2; exit 2; }
DEVICE=$1
cd "$(dirname "$0")"
ctl() { android-session-ctl -d "$DEVICE" --plugin-dir ../automation "$@"; }

ctl plugin.sample restart   # its output is kept, to show why if it fails
sleep 1
