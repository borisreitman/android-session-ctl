# Known gaps

Status (2026-11-29): the two gaps in the resident helper's design are **closed**; the others are **open**.

## Open: guards can be bypassed

Guards are checked only by `click` and `tap` (and by `type` when it taps its target field), in `android_session_ctl/driver.py`. Found
by reading the code; not tried on a phone.

- `swipe` checks none. A swipe that starts and ends on the same point should act as a tap, or a long press, on a
  guarded control. It is a command line action; plugins are not given `swipe`.
- `press enter` checks none, so it can activate a guarded control that has the focus. The same applies to other keys
  that activate a control, and to `type --submit`. Plugins can do both.

`README.md` says that these do not check guards.

To do:

1. [ ] Confirm both on a phone or emulator, with the sample app's `erase_button`.
2. [ ] `swipe`: check guards at the start point, at least when the movement is too short to be a scroll.
3. [ ] Keys that activate: check guards against the focused element.
4. [ ] Or decide that guards cover only `click` and `tap`, and say so where plugins declare them.

## Open: what a helper tap does not recheck

The helper taps only if the active window's elements under the point are as they were when checked. It does not look
again at:

- a window other than the active one lying over the point, such as a notification banner;
- the keyboard, if it came up after the check;
- the fragment that a guard depends on.

Without the helper, none of this is rechecked either. Found by reading the code.

1. [ ] Decide whether the helper should also refuse when another window covers the point.

## Open: apps on the phone can notice and block the helper

Tried with a test app on the A13. An app can tell the helper is running (accessibility reads as enabled, and connecting
to its socket is refused differently). It can take the socket's name while the helper is down, so that it cannot start
and commands fall back to `uiautomator`. It receives no key, request or text.

1. [ ] Decide whether this is acceptable. A name that changes at each start was tried and dropped for a fixed one.

## Open: smaller points about the helper

- A frozen helper took about 16 s to replace in one run. [ ] Shorten the waits if it happens in practice.
- On a second computer, `helper status` shows a helper built for the first one as not running; `forThisComputer: false`
  is the clue. [ ] Say that it is running.
- Text set directly may not trigger what key presses would. [ ] Consider a way to ask `type` for key presses without
  stopping the helper.

## Closed: one-step tap

A tap that found its element on the phone would have skipped the checks made on the computer (stale ref, disabled, under
the keyboard, the plugin's own app, guards).

- [x] Built so that the computer checks as before, then the helper taps only if what is under the point is unchanged. A
  tap against an old screen was refused on the A13.

## Closed: fallback while the helper is hung

A helper alive but hung would still hold UI Automation, so `uiautomator dump` would fail too.

- [x] It is killed before falling back, or replaced.
- [x] Tried with a frozen helper: an earlier build fell back; the final one started a new helper.
