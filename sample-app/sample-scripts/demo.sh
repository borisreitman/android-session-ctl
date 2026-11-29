#!/usr/bin/env bash
# An automation demo on the sample app, filmed with `record start` / `record stop`, with notes in the recording's
# history saying what each part tests.
#
#   sample-app/sample-scripts/demo.sh <device nickname> [<output folder>]
#
# The phone must be registered, unlocked, and have the resident helper and the sample app on it. The demo ERASES the
# sample app's saved data. The video shows whatever is on the screen, notifications and the home screen included.
# The output folder is ~/Movies/android-session-ctl unless given. Set ASC to run another `android-session-ctl`.
set -u
DEVICE=${1:?usage: demo.sh <device nickname> [<output folder>]}
OUT=${2:-$HOME/Movies/android-session-ctl}
mkdir -p "$OUT" || exit 1
OUT=$(cd "$OUT" && pwd)
cd "$(dirname "$0")/../.." || exit 1   # the repository
SHOTS="$OUT/demo-screenshots"
APP=com.example.sessionctl
ASC=${ASC:-.venv/bin/android-session-ctl}

ctl() { "$ASC" -d "$DEVICE" --plugin-dir sample-app/automation "$@"; }

recording=0
finish() {
    if [ "$recording" = 1 ]; then
        recording=0
        ctl record stop
    fi
}
trap finish EXIT

# A step that must succeed. LAST holds what it printed.
run() {
    printf '\n$ %s\n' "$*"
    LAST=$(ctl "$@") || { printf '%s\n' "$LAST"; echo "FAILED: $*"; exit 1; }
    printf '%s\n' "$LAST"
    sleep "${PAUSE:-0.8}"
}
# A step that is meant to be refused or to time out.
refused() {
    printf '\n$ %s    (expected to fail)\n' "$*"
    if LAST=$(ctl "$@"); then
        printf '%s\n' "$LAST"; echo "UNEXPECTED SUCCESS: $*"; exit 1
    fi
    printf '%s\n' "$LAST"
    sleep "${PAUSE:-1}"
}
# A note for whoever reads the history.
note() {
    printf '\n# %s\n' "$*"
    ctl recording-annotation "$*" || { echo "FAILED: annotation"; exit 1; }
    sleep 0.5
}
ref_of() { printf '%s\n' "$LAST" | awk -v id="$1" '$2 == id { print $1; exit }'; }

# Start from the home screen with nothing typed. Not part of the film.
ctl plugin.sample restart || exit 1   # its output is kept, to show why if it fails
sleep 1

ctl record start --session demo --dir "$OUT" --time-limit 180 || exit 1
recording=1
sleep 1.5

# 1. The phone and the app
note "First, check the phone, the helper and the sample app, then restart the app"
run status
run helper status
run app $APP
run restart $APP
run wait --fragment HomeFragment --timeout 10
run screen $APP
run logs mark
MARK=$(printf '%s' "$LAST" | python3 -c 'import json,sys; print(json.load(sys.stdin)["mark"])')

# 2. Looking and acting
note "Look at the screen, then fill the name field and press Greet, by ref, id and text"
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

# 3. Waiting, disabled controls, ambiguous targets
note "Now, test waiting for slow loading. A disabled button and an ambiguous target must be refused"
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

# 4. Another screen, by coordinates
note "Open Settings by tapping coordinates. An old ref must be refused as stale. The PIN is redacted in this log"
run find settings_button
read -r X Y <<<"$(printf '%s' "$LAST" | python3 -c 'import json,sys; print(*json.load(sys.stdin)[0]["center"])')"
run tap "$X" "$Y"
run wait --fragment SettingsFragment --timeout 10
refused click "$GREET"
run text
run click notify_checkbox
run type pin_input "1234"
run hide-keyboard

# 5. Guards
note "Erase data is guarded: both of these must be refused"
refused click erase_button
refused plugin.sample erase

# 6. The plugin's logical view
note "Now, the same app through its plugin, ending with the guarded erase allowed by --yes, and the logs"
run press back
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
sleep 1.5

finish
