#!/usr/bin/env bash
# Check the phone, the helper and the sample app, then restart the app. Starts anywhere; ends on the home screen.
#
#   check_app.sh <device nickname>
set -euo pipefail
[[ $# == 1 && -n $1 ]] || { echo "usage: ${0##*/} <device nickname>" >&2; exit 2; }
DEVICE=$1
source "$(dirname "$0")/common.sh"

run status
run helper status
run app $APP
run restart $APP
run wait --fragment HomeFragment --timeout 10
run screen $APP
