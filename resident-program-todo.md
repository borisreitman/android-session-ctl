# Resident helper on the phone: status and to-do

Status (2026-11-29): **built, not pushed.** The command around it was rewritten from JavaScript to Python on branch
`python`; the program on the phone is unchanged. Tried only on a Galaxy A13 (Android 13). How to use it is in
`README.md`; gaps are in `gaps-todo.md`.

## Problem

Without the helper, every look at the screen runs `uiautomator dump`, which starts, connects to Android's UI Automation,
waits for the screen to be still, dumps and exits. A plugin method often needs several: `plugin.sample greet` needs at
least four.

Measured on the A13:

| Operation | Time |
|---|---|
| `uiautomator dump` | 2.3 s (3 runs) |
| `dumpsys activity top` | 0.33 s |
| an empty `adb shell` command | 0.04 s |

The A13's own `uiautomator` waits for 1 s without a UI event, at most 10 s (read from its code).

## What was built

A small program that stays running on the phone, connects to UI Automation once and answers requests.

```
without:  CLI --adb--> uiautomator: start, connect, wait, dump, exit           (every time)
with:     CLI --adb forward (port 8767)--> helper, already connected --> dump
```

- `helper/Helper.java`, compiled with `d8` on the computer, pushed to `/data/local/tmp/android-session-ctl`.
- Started detached with `app_process` as the `shell` user. No APK, nothing added to the tested app, no sidecar.
- `android_session_ctl/helper.py` builds, starts, stops and asks it. `helper install | upgrade | start | stop | status`.
- Operations: ping (with version), dump, changed (wait for a UI event), tap, set-text, stop.

| Request | With the helper | State |
|---|---|---|
| What is on screen? | the same XML, by the same Android class, after 500 ms of quiet (at most 3 s) | done |
| Tell me when X appears | core `wait` on text or ids reads again on a UI event | done; plugins' `waitFor` and `waitForElement` still poll |
| Set this field | taps it, then sets its text, any characters; key presses if refused | done; the keyboard still opens, because of the tap |
| Tap this element | checks on the computer, then taps only if unchanged under that point | done |
| What windows are up? | | not built |

It knows nothing about any app. Screens, state and guards stay in the plugins.

## Keeping it running

- Required: no command drives a phone without it, and there is no fallback to `uiautomator`. `helper install` once for
  each phone; after `helper stop`, commands fail until `helper start`.
- Each phone keeps a port of its own on the computer, from 8767 on, in `helper-ports.json`.
- Exits after 10 idle minutes (`start --idle`). The next command, or one that loses it half way, starts it again.
- A tap or text entry that was sent but not answered is not repeated.
- One that does not answer is killed, and the next request starts another.
- Copying or replacing it stays explicit (`install`, `upgrade`). A command warns when the version differs.
- It does not survive a reboot.

## Security

Decided during the build, in place of the per-start token first planned:

- Ed25519 signatures both ways. The computer's private key stays on the computer; the public half is built into the
  helper. The helper makes its own pair at each start and puts the public half where only `shell` can read it.
- Fixed socket name on the phone; on the computer, a fixed port for each phone.
- The phone's socket accepts only the `shell` and root users.
- It connects without suspending accessibility services such as TalkBack (flag set; not tried with TalkBack on).
- A phone's helper obeys one computer; another one has to run `helper upgrade`.

## Measured with the helper

Taken with the JavaScript version of the command, before request signing was added, and not repeated since.

| | without | with |
|---|---|---|
| `snapshot` command | 2.4 s | 0.6 s |
| `plugin.sample greet` | 10.4 s | 3.2 s |

## Tried on the A13

With the Python version of the command: install, `snapshot`, `plugin.sample greet`, `click`, setting text with accents,
an emoji and quotes, restart after the process was killed, `status` and `stop`.

With the final build of the JavaScript version:

- Refused: unsigned, wrong-key, replayed, altered and reflected requests.
- An app that took the socket name received only random numbers.
- Idle exit and restart; killed or frozen during a command; `stop`; another port, and a taken one; `adb reconnect`; two
  commands starting it at once. `uiautomator dump` is killed while it runs, and works after `stop`.

With earlier builds only (before signing; the operations themselves have not changed since):

- The XML was identical to `uiautomator dump`'s on the screen compared.
- Text entry: non-ASCII, quotes, append, clearing, `--submit`, a password field.
- Sample plugin methods, a guard refusal, a target under the keyboard, `wait`, a tap refused after the screen changed.

## To do

1. [ ] Remove redundant dumps in the core and plugins (nothing needed on the phone). Count dumps per method before and
       after.
2. [ ] Prototype and timing: built and timed on still screens. Still open: an animating screen with the helper (the
       one run was spoiled by the phone locking).
3. [x] Decide: build it.
4. [ ] How long it lives. Done: command exit, idle exit, `adb reconnect`. Open: unplugging, screen off, an idle hour,
       debugging off, reboot, an emulator.
5. [ ] Coexistence with UI Automator tests and Appium. Only `uiautomator dump` tried.
6. [x] Protocol, with the peer check and authentication.
7. [x] CLI commands; `Driver.ui()` uses it. The fallback was later removed. Existing plugins need no changes.
8. [ ] Repeat the text entry tests and the timings with the final build (keep it short: the phone keeps locking).
9. [ ] Try other Android versions. Ed25519 may be missing before Android 13.
10. [ ] If wanted: list the windows; let plugins wait on UI events.
