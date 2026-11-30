# What the scripts here share. They source it after setting DEVICE to a device nickname; it is not run by itself.
# It changes to the repository. Set ASC to run another `android-session-ctl`, and PAUSE to the seconds to wait after
# each step.
CALLER=$PWD
cd "$(dirname "${BASH_SOURCE[0]}")/../.." || exit 1   # the repository
SCRIPTS=sample-app/sample-scripts
APP=com.example.sessionctl
ASC=${ASC:-.venv/bin/android-session-ctl}

ctl() { "$ASC" -d "$DEVICE" --plugin-dir sample-app/automation "$@"; }

# A path as meant where the script was run from.
absolute() {
    case $1 in
        /*) printf '%s\n' "$1" ;;
        *) printf '%s\n' "$CALLER/$1" ;;
    esac
}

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
