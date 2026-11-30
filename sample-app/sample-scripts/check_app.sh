#!/usr/bin/env bash
# Check the phone, the helper and the sample app, then restart the app. Starts anywhere; ends on the home screen.
#
#   check_app.sh <device nickname>
set -euo pipefail
[[ $# == 1 && -n $1 ]] || { echo "usage: ${0##*/} <device nickname>" >&2; exit 2; }
DEVICE=$1
cd "$(dirname "$0")"
ctl() {
    printf '\n$ %s\n' "$*" >&2
    android-session-ctl -d "$DEVICE" --plugin-dir ../automation "$@" && sleep "${PAUSE:-0.8}"
}
APP=com.example.sessionctl

ctl status
ctl helper status
ctl app $APP
ctl restart $APP
ctl wait --fragment HomeFragment --timeout 10
ctl screen $APP
